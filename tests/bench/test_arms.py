"""Benchmark arms (P2-4): bench/arms/*.toml, activation probes, vendor
recipes and the --wiring check, with the MOCK agent only.

Nothing here installs a competitor, runs a host CLI or calls `py`: the
install recipes are only planned, `execute` is checked for its refusals, and
the wiring check's host snapshot is replaced by a fake.
"""
from __future__ import annotations

import copy
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from ._benchsupport import BENCH, ROOT, call, sandboxed, write_json

import arms_path  # noqa: F401,E402
import activation  # noqa: E402
import prereg  # noqa: E402
import runner  # noqa: E402

try:
    import armlib  # noqa: E402
    import install  # noqa: E402
    HAVE_TOML = armlib.tomllib is not None
except ImportError:          # pragma: no cover
    HAVE_TOML = False

from tokenme import policy  # noqa: E402

ARMS_DIR = BENCH / "arms"
SHIPPED = ("normal", "normal_b", "neutral_ctrl", "tm_c1", "tm_c2", "tm_c3", "tm_hint_v01",
           "ponytail", "rtk", "caveman", "squeez")


def _arm(**over):
    base = {"schema_version": 1, "id": "x", "title": "x", "kind": "competitor",
            "family": "descriptive", "hosts": ["claude-code"], "install_method": "vendor",
            "injection": {"kind": "none"},
            "vendor": {"name": "x", "version": "1.0.0", "sha": "abcdef0", "license": "MIT",
                       "source": "https://example.invalid/x", "run_as": "plugin",
                       "vendored": False, "verified": False,
                       "install": {"claude-code": ["git clone x"]}},
            "activation": {"threshold": 0.9, "probes": [
                {"kind": "transcript_regex", "pattern": "x", "example": "x"}]}}
    base.update(over)
    return base


@unittest.skipUnless(HAVE_TOML, "tomllib (Python 3.11+) needed to read arm files")
class ArmSchemaTest(unittest.TestCase):

    def test_shipped_arms_are_valid(self):
        arms, problems = armlib.load_all()
        self.assertEqual(problems, {})
        self.assertEqual(sorted(arms), sorted(SHIPPED))
        self.assertNotIn("token-optimizer", arms)

    def test_arm_schema(self):
        """A competitor-named arm fails unless install_method is 'vendor' and it
        has an activation probe; token-optimizer always fails."""
        for name in ("ponytail", "rtk", "caveman", "squeez", "token-optimizer"):
            good = _arm(id=name, title=name)
            good["vendor"]["name"] = name
            errs = armlib.validate(good)
            if name == "token-optimizer":
                self.assertTrue(any("excluded" in e for e in errs), errs)
                continue
            self.assertEqual(errs, [], name)
            with self.subTest(name=name, case="imitation"):
                bad = _arm(id=name + "_imitation", title="%s look-alike" % name,
                           kind="tokenme", family="descriptive", install_method="repo_plugin")
                bad.pop("vendor")
                errs = armlib.validate(bad)
                self.assertTrue(any("must be 'vendor'" in e for e in errs), errs)
            with self.subTest(name=name, case="no probe"):
                bad = copy.deepcopy(good)
                bad["activation"]["probes"] = []
                errs = armlib.validate(bad)
                self.assertTrue(any("no activation probe" in e for e in errs), errs)
            with self.subTest(name=name, case="prompt text"):
                bad = copy.deepcopy(good)
                bad["injection"] = {"kind": "text", "path": "imitation.md"}
                self.assertTrue(armlib.validate(bad))

    def test_competitors_stay_descriptive(self):
        bad = _arm(id="rtk", title="rtk", family="decision")
        bad["vendor"]["name"] = "rtk"
        self.assertTrue(any("famil" in e for e in armlib.validate(bad)))

    def test_vendor_pins_and_never_vendored(self):
        arms, _ = armlib.load_all()
        pins = {"ponytail": ("5.3.3", "96608e0"), "rtk": ("0.49.0", "fcc2eb0"),
                "caveman": ("4.0.1", "2e068f7"), "squeez": ("1.49.2", "c40e510")}
        for name, (ver, sha) in pins.items():
            v = arms[name]["vendor"]
            self.assertEqual((v["version"], v["sha"]), (ver, sha))
            self.assertFalse(v["vendored"])
        self.assertEqual(arms["rtk"]["vendor"]["run_as"], "external_binary")
        self.assertIn("BUSL", arms["rtk"]["vendor"]["license"])
        self.assertTrue(arms["caveman"].get("stretch") and arms["squeez"].get("stretch"))

    def test_bad_probe_pattern_is_caught(self):
        bad = _arm(id="ponytail", title="ponytail")
        bad["vendor"]["name"] = "ponytail"
        bad["activation"]["probes"] = [{"kind": "transcript_regex", "pattern": "abc",
                                        "example": "xyz"}]
        self.assertTrue(any("does not match its example" in e for e in armlib.validate(bad)))

    def test_neutral_length(self):
        """Inside neutral_ctrl, the matched NEUTRAL_TEXT is within 5% of each
        candidate in o200k tokens (pinned counts, hash-checked)."""
        arms, _ = armlib.load_all()
        matched = arms["neutral_ctrl"]["injection"]["matched"]
        self.assertEqual(sorted(matched), sorted(policy.CANDIDATES))
        for cand, neutral in matched.items():
            c, mc = policy.token_count(cand)
            n, mn = policy.token_count(neutral)
            self.assertEqual((mc, mn), ("tiktoken:o200k_base", "tiktoken:o200k_base"))
            with self.subTest(candidate=cand):
                self.assertLessEqual(abs(n - c) / float(c), 0.05)
                self.assertEqual(policy.NEUTRAL_TEXT[cand], policy.body(neutral))

    def test_resolve_matches_neutral_to_candidate(self):
        res = armlib.design_arms(["normal", "normal_b", "tm_c3", "neutral_ctrl"], "claude-code")
        by = {a["id"]: a for a in res}
        self.assertEqual(by["neutral_ctrl"]["injection"], {"kind": "policy", "id": "N3"})
        self.assertEqual(by["neutral_ctrl"]["family"], "neutral")
        self.assertEqual(by["tm_c3"]["neutral"], "neutral_ctrl")
        fams = prereg.families(res)
        self.assertEqual(fams["attribution"], ["tm_c3"])
        with self.assertRaises(armlib.ArmError):
            armlib.design_arms(["normal", "tm_c1", "tm_c2", "neutral_ctrl"], "claude-code")
        with self.assertRaises(armlib.ArmError):
            armlib.design_arms(["normal", "tm_hint_v01"], "claude-code")   # Codex only

    def test_family_separation(self):
        res = armlib.design_arms(["normal", "normal_b", "tm_c2", "neutral_ctrl", "ponytail",
                                  "rtk"], "claude-code")
        fams = prereg.families(res)
        self.assertEqual(fams["decision"], ["tm_c2"])
        self.assertEqual(sorted(fams["descriptive"]), ["ponytail", "rtk"])
        comps = armlib.competitors(res)
        self.assertEqual(sorted(c["name"] for c in comps), ["ponytail", "rtk"])

    def test_tm_hint_v01_is_byte_identical(self):
        """tm_hint_v01 renders the recorded runs_v4_luna_2 hint for 10/10 tasks."""
        import hashlib
        import importlib.util
        expected = json.loads((ROOT / "tests" / "fixtures" / "router_v4_replication.json")
                              .read_text(encoding="utf-8"))["tasks"]
        spec = importlib.util.spec_from_file_location(
            "_tm_mech_tasks_arms", ROOT / "benchmark" / "provider_total" / "mechanism_tasks.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        tickets = {t["id"]: t["ticket"] for t in mod.task_pack()["tasks"]}
        for task_id, rec in sorted(expected.items()):
            text = armlib.hint_v01_text(tickets[task_id])
            self.assertEqual(hashlib.sha256(text.encode("utf-8")).hexdigest(),
                             rec["skill_sha256"], task_id)
        self.assertTrue(prereg.render_injection({"kind": "route_hint"}, str(ROOT))
                        .startswith("route_hint:v4:"))


@unittest.skipUnless(HAVE_TOML, "tomllib (Python 3.11+) needed to read arm files")
class InstallRecipeTest(unittest.TestCase):

    def test_plan_is_data_only(self):
        arms, _ = armlib.load_all()
        with mock.patch("subprocess.call") as called, mock.patch("subprocess.run") as ran:
            rc, out, err = call(install.main, ["plan"])
        self.assertEqual(rc, 0, err)
        self.assertFalse(called.called or ran.called)
        plans = {p["arm"]: p for p in json.loads(out)}
        self.assertEqual(sorted(plans), ["caveman", "ponytail", "rtk", "squeez"])
        self.assertIn("rtk init -g", " ".join(plans["rtk"]["per_cell_steps"]))
        self.assertEqual(plans["rtk"]["post_cell"], {"rtk_gain.txt": "rtk gain"})
        for p in plans.values():
            self.assertFalse(any(s.startswith("per cell") for s in p["container_steps"]))

    def test_execute_refuses_outside_container(self):
        with mock.patch("subprocess.call") as called:
            rc, out, err = call(install.main, ["execute", "ponytail", "--vendor-root",
                                               "/opt/vendor"])
        self.assertEqual(rc, 2)
        self.assertFalse(called.called)
        self.assertIn("refused", err)

    def test_execute_problems(self):
        arms, _ = armlib.load_all()
        ok_env = {install.CONTAINER_ENV: "1"}
        # the shipped recipes are unverified: refused even inside a container
        self.assertTrue(install.execute_problems(arms["ponytail"], "/opt/vendor", ok_env,
                                                 "linux", True))
        verified = copy.deepcopy(arms["ponytail"])
        verified["vendor"]["verified"] = True
        self.assertEqual(install.execute_problems(verified, "/opt/vendor", ok_env, "linux",
                                                  True), [])
        self.assertTrue(install.execute_problems(verified, "/opt/vendor", ok_env, "win32",
                                                 False))
        rtk = copy.deepcopy(arms["rtk"])
        rtk["vendor"]["verified"] = True        # still a placeholder source
        self.assertTrue(any("placeholder" in p for p in install.execute_problems(
            rtk, "/opt/vendor", ok_env, "linux", True)))


class ActivationRatesTest(unittest.TestCase):

    def _recs(self, arm, n_ok, n):
        return [{"kind": "attempt", "terminal": True, "arm": arm, "activated": i < n_ok}
                for i in range(n)]

    def test_gates(self):
        arms = [{"id": "rtk", "kind": "competitor", "activation": {"threshold": 0.9}},
                {"id": "ponytail", "kind": "competitor", "activation": {"threshold": 0.9}},
                {"id": "tm_c2", "kind": "tokenme", "activation": {"threshold": 0.99}},
                {"id": "normal", "kind": "baseline", "activation": {"threshold": None}}]
        recs = (self._recs("rtk", 9, 10) + self._recs("ponytail", 8, 10)
                + self._recs("tm_c2", 98, 100)
                + [{"kind": "attempt", "terminal": True, "arm": "normal", "activated": None}])
        r = activation.rates(recs, arms)
        self.assertEqual(r["rtk"]["status"], "functional")
        self.assertEqual(r["ponytail"]["status"], activation.NOT_FUNCTIONAL)
        self.assertFalse(r["ponytail"]["rankable"])
        self.assertEqual(r["tm_c2"]["status"], "below KPI")
        self.assertEqual(r["normal"]["status"], "n/a (no probe)")

    def test_bash_prefix_sees_through_cd(self):
        raw = "\n".join(json.dumps(x) for x in [
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "t1", "name": "Bash",
                 "input": {"command": "cd repo && rtk git log -n 5"}}]}},
            {"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "abc"}]}}]).encode()
        with tempfile.TemporaryDirectory() as d:
            pathlib.Path(d, "transcript.jsonl").write_bytes(raw)
            res = activation.run_probe({"kind": "bash_prefix", "prefix": "rtk "}, {}, d,
                                       "transcript.jsonl")
        self.assertTrue(res["ok"], res)


FAKE_SNAP = {"py_list": {"stdout": "-V:3.13 * C:\\Python313\\python.exe"}, "path": ["a"],
             "registry": [], "local_bin": {"entries": []}, "which": {}}


@unittest.skipUnless(HAVE_TOML, "tomllib (Python 3.11+) needed to read arm files")
class WiringTest(unittest.TestCase):
    """`runner.py --wiring` end to end with the MOCK agent (a dry run of the
    harness, not a wiring check of any host)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.env = sandboxed(self.tmp)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def wiring(self, arms, *extra, host="claude-code", snaps=None, root="w"):
        d = {"run_id": "wiring-" + root, "host": {"name": host, "model": "tokenme-mock-1"},
             "pack": "bench/tasks/dev/pack.json", "arms": arms,
             "design": {"k": 3, "seed": 7, "workers": 2}}
        path = write_json(self.tmp / ("design-%s.json" % root), d)
        seq = iter(snaps or [FAKE_SNAP, FAKE_SNAP])
        with mock.patch.object(runner, "HOSTCHECK_SNAPSHOT", lambda: next(seq)):
            rc, out, err = call(runner.main, ["--design", str(path), "--result-root",
                                              str(self.tmp / root), "--quiet", "--wiring"]
                                + list(extra))
        report = None
        wpath = self.tmp / root / "wiring.json"
        if wpath.exists():
            report = json.loads(wpath.read_text(encoding="utf-8"))
        return rc, out, err, report

    CC_ARMS = ["normal", "normal_b", "neutral_ctrl", "tm_c2", "ponytail", "rtk", "caveman",
               "squeez"]

    def test_wiring_all_arms_activate(self):
        rc, out, err, rep = self.wiring(self.CC_ARMS)
        self.assertEqual(rc, 0, out + err)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["hostcheck_changed"], [])
        for arm in self.CC_ARMS:
            e = rep["arms"][arm]
            self.assertEqual(e["cells"], 1, arm)        # 1 trial per arm, k forced to 1
            if arm.startswith("normal"):
                self.assertIsNone(e["rate"])
            else:
                self.assertEqual(e["rate"], 1.0, arm)
        recs = [json.loads(x) for x in (self.tmp / "w" / "attempts.jsonl").read_text(
            encoding="utf-8").splitlines()]
        self.assertEqual(len({r["task"] for r in recs}), 1)
        rtk = [r for r in recs if r["arm"] == "rtk"][0]
        self.assertEqual([p["ok"] for p in rtk["activation_probes"]], [True, True])

    def test_wiring_codex_arms(self):
        rc, out, err, rep = self.wiring(["normal", "normal_b", "neutral_ctrl", "tm_c1",
                                         "tm_hint_v01"], host="codex", root="cx")
        self.assertEqual(rc, 0, out + err)
        recs = [json.loads(x) for x in (self.tmp / "cx" / "attempts.jsonl").read_text(
            encoding="utf-8").splitlines()]
        hint = [r for r in recs if r["arm"] == "tm_hint_v01"][0]
        self.assertTrue(hint["activated"])
        self.assertEqual(hint["delivery"], "prompt-append")

    def test_inactive_arm_fails_wiring(self):
        rc, out, err, rep = self.wiring(["normal", "rtk", "tm_c2"], "--mock-inactive", "rtk",
                                        root="bad")
        self.assertEqual(rc, 1)
        self.assertEqual(rep["inactive_arms"], ["rtk"])
        self.assertEqual(rep["arms"]["rtk"]["status"], activation.NOT_FUNCTIONAL)
        self.assertEqual(rep["arms"]["tm_c2"]["status"], "meets KPI")

    def test_host_change_fails_wiring(self):
        changed = dict(FAKE_SNAP, py_list={"stdout": "-V:3.15 * C:\\Temp\\x\\python.exe"})
        rc, out, err, rep = self.wiring(["normal", "tm_c2"], snaps=[FAKE_SNAP, changed],
                                        root="host")
        self.assertEqual(rc, 1)
        self.assertEqual(rep["hostcheck_changed"], ["py_list"])


class HostcheckCompareTest(unittest.TestCase):

    def test_compare(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("_hc_arms",
                                                      ROOT / "scripts" / "hostcheck.py")
        hc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hc)
        a = dict(FAKE_SNAP, py_list={"stdout": "x", "rc": 0})
        b = dict(FAKE_SNAP, py_list={"stdout": "x", "rc": 1})      # noise only
        self.assertEqual(hc.compare(a, b), [])
        self.assertEqual(hc.compare(a, dict(a, path=["a", "b"])), ["path"])
        with tempfile.TemporaryDirectory() as d:
            p1, p2 = pathlib.Path(d, "a.json"), pathlib.Path(d, "b.json")
            p1.write_text(json.dumps(a), encoding="utf-8")
            p2.write_text(json.dumps(dict(a, registry=[{"tag": "3.15"}])), encoding="utf-8")
            self.assertEqual(call(hc.main, ["--compare", str(p1), str(p1)])[0], 0)
            rc, out, _ = call(hc.main, ["--compare", str(p1), str(p2)])
            self.assertEqual(rc, 1)
            self.assertEqual(json.loads(out)["changed"], ["registry"])


if __name__ == "__main__":
    unittest.main()
