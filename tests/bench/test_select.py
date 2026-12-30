"""Dev candidate selection, decision log and freeze (P3-9), MOCK agent only.

No dev run has been made. The rule tests use synthetic analyze reports; the
end-to-end test drives design -> runner (mock) -> ledger verify -> combine ->
select -> log-entry -> check-log -> freeze -> verify-freeze on temp roots.
The mock's numbers say nothing about any host.
"""
from __future__ import annotations

import copy
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from ._benchsupport import BENCH, GIT, ROOT, call, git, sandboxed

import ledger  # noqa: E402
import selection  # noqa: E402

try:
    import tomllib  # noqa: F401
    HAVE_TOML = True
except ImportError:          # pragma: no cover
    HAVE_TOML = False


def arm_row(arm, vs, ratio, n=20):
    return {"arm": arm, "vs": vs, "ratio": ratio, "n_tasks": n}


def total(arm, rate):
    return {"arm": arm, "solve_rate": rate}


def host_report(host="claude-code", ratios=None, rates=None, compress=None, k=2, n=20,
                below_kpi=(), mode="EXPLORATORY", status="complete"):
    """A synthetic analyze.py report: ratios {arm: (vs neutral, vs control)}."""
    p = selection.PREFIX[host]
    ctrl, neu = p + "_normal", p + "_neutral"
    ratios = ratios or {}
    rates = rates or {}
    arms = [{"id": ctrl, "family": "control", "neutral": None},
            {"id": neu, "family": "neutral", "neutral": None}]
    dec, att, tot = [], [], [total(ctrl, rates.get(ctrl, 0.8)), total(neu, 0.8)]
    for arm, (vs_n, vs_c) in ratios.items():
        arms.append({"id": arm, "family": "decision", "neutral": neu})
        att.append(arm_row(arm, neu, vs_n, n))
        dec.append(arm_row(arm, ctrl, vs_c, n))
        tot.append(total(arm, rates.get(arm, 0.8)))
    if compress is not None:
        arms.append({"id": "cc_compress", "family": "decision", "neutral": None})
        dec.append(arm_row("cc_compress", ctrl, compress, n))
        tot.append(total("cc_compress", rates.get("cc_compress", 0.8)))
    return {"generator": "bench/analyze.py", "host": host, "run_id": "dev-" + p, "mode": mode,
            "run_status": status, "k": k, "arms": arms, "below_kpi": list(below_kpi),
            "itt": {"totals": tot, "families": {"decision": dec, "attribution": att,
                                                "descriptive": []}}}


def dev_report(cc, cx=None):
    hosts = {"claude-code": cc}
    if cx is not None:
        hosts["codex"] = cx
    return {"schema": selection.SCHEMA_REPORT, "hosts": hosts, "sources": {}}


class RuleTest(unittest.TestCase):

    def test_rule_hash_logged_in_decisions(self):
        text = (BENCH / "DECISIONS.md").read_text(encoding="utf-8")
        self.assertEqual(selection.parse_log(text)["rule"], [selection.RULE_SHA256])
        self.assertEqual(selection.RULE["ratio_max"], 0.97)
        self.assertEqual(selection.RULE["solve_drop_max_pp"], 5.0)
        self.assertEqual((selection.RULE["n_tasks"], selection.RULE["k"]), (20, 2))
        self.assertEqual(selection.RULE["max_advanced"], {"claude-code": 3, "codex": 1})

    def test_repo_log_is_consistent_with_no_dev_results(self):
        # the shipped template: no dev root, both hosts 'pending'
        empty = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, empty, True)
        self.assertEqual(selection.check_log(str(BENCH / "DECISIONS.md"), empty), [])

    def test_thresholds_are_inclusive(self):
        rep = host_report(ratios={"cc_C1": (0.97, 0.95), "cc_C2": (0.9701, 0.90)},
                          rates={"cc_normal": 0.80, "cc_C1": 0.75})
        v = selection.evaluate_host(rep)
        by = {c["arm"]: c for c in v["candidates"]}
        self.assertTrue(by["cc_C1"]["advances"], by["cc_C1"]["reasons"])
        self.assertFalse(by["cc_C2"]["advances"])
        self.assertEqual(v["advanced"], ["cc_C1"])
        rep = host_report(ratios={"cc_C1": (0.90, 0.90)},
                          rates={"cc_normal": 0.80, "cc_C1": 0.749})
        self.assertEqual(selection.evaluate_host(rep)["advanced"], [])

    def test_winner_lowest_vs_control_with_tie_band(self):
        rep = host_report(ratios={"cc_C1": (0.95, 0.905), "cc_C2": (0.90, 0.90),
                                  "cc_C3": (0.80, 0.85)})
        self.assertEqual(selection.evaluate_host(rep)["policy_winner"], "cc_C3")
        rep = host_report(ratios={"cc_C1": (0.95, 0.909), "cc_C2": (0.90, 0.90)})
        v = selection.evaluate_host(rep)
        self.assertEqual(v["policy_winner"], "cc_C1")     # within 0.01: shorter text
        loser = [c for c in v["candidates"] if c["arm"] == "cc_C2"][0]
        self.assertIn("not the claude-code policy winner", loser["reasons"][-1])

    def test_claude_code_caps_at_three_with_compress(self):
        rep = host_report(ratios={"cc_C2": (0.9, 0.9)}, compress=0.95)
        self.assertEqual(selection.evaluate_host(rep)["advanced"],
                         ["cc_C2", "cc_compress", "cc_C2+compress"])
        rep = host_report(ratios={"cc_C2": (0.99, 0.9)}, compress=0.95)
        v = selection.evaluate_host(rep)
        self.assertEqual(v["advanced"], ["cc_compress"])
        self.assertEqual(v["null_check"], "cc_C2")

    def test_codex_at_most_one(self):
        rep = host_report("codex", ratios={"cx_C1": (0.9, 0.9), "cx_C3": (0.8, 0.8)})
        self.assertEqual(selection.evaluate_host(rep)["advanced"], ["cx_C3"])

    def test_none_advances_names_null_check(self):
        rep = host_report(ratios={"cc_C1": (1.02, 1.0), "cc_C2": (0.98, 1.0),
                                  "cc_C3": (1.10, 1.1)})
        v = selection.evaluate_host(rep)
        self.assertEqual((v["advanced"], v["null_check"]), ([], "cc_C2"))

    def test_activation_and_design_deviation_reject(self):
        rep = host_report(ratios={"cc_C1": (0.9, 0.9)}, below_kpi=["cc_C1"])
        self.assertEqual(selection.evaluate_host(rep)["advanced"], [])
        rep = host_report(ratios={"cc_C1": (0.9, 0.9)}, k=3)
        v = selection.evaluate_host(rep)
        self.assertEqual(v["advanced"], [])
        self.assertIn("k is 3", v["candidates"][0]["reasons"][0])

    def test_refuses_confirmatory_or_incomplete(self):
        for kw in ({"mode": "CONFIRMATORY"}, {"status": "budget_stop"}):
            with self.subTest(**kw), self.assertRaises(selection.SelectError):
                selection.evaluate_host(host_report(ratios={"cc_C1": (0.9, 0.9)}, **kw))

    def test_select_is_deterministic_and_cli_matches(self):
        rep = dev_report(host_report(ratios={"cc_C2": (0.9, 0.9)}),
                         host_report("codex", ratios={"cx_C2": (0.96, 0.9),
                                                      "cx_C3": (1.0, 1.0)}))
        a, b = selection.select(rep), selection.select(copy.deepcopy(rep))
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = pathlib.Path(tmp) / "report.json"
        path.write_text(json.dumps(rep), encoding="utf-8")
        rc, out, err = call(selection.main, [str(path), "--json"])
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out), {"claude-code": ["cc_C2"], "codex": ["cx_C2"]})

    def test_codex_candidates_from_cc_report(self):
        rep = dev_report(host_report(ratios={"cc_C1": (0.99, 0.9), "cc_C2": (0.92, 0.9),
                                             "cc_C3": (0.95, 0.9)}))
        self.assertEqual(selection.best_from_report(rep, 2), ["C2", "C3"])


class ShimTest(unittest.TestCase):

    def test_select_shim_never_shadows_stdlib(self):
        # bench/ is on sys.path in these tests: `import select` must stay the stdlib's
        import select
        self.assertTrue(hasattr(select, "select"))
        self.assertNotEqual(pathlib.Path(getattr(select, "__file__", "x")).name, "select.py")
        proc = subprocess.run([sys.executable, str(BENCH / "select.py"), "--help"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(b"check-log", proc.stdout)


class DesignTest(unittest.TestCase):

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def fake_repo(self, gate, decision):
        repo = self.tmp / "repo"
        (repo / "tokenme" / "data").mkdir(parents=True, exist_ok=True)
        (repo / "bench").mkdir(exist_ok=True)
        (repo / "tokenme" / "data" / "offline_gate.json").write_text(
            json.dumps({"passed": gate}), encoding="utf-8")
        (repo / "bench" / "REPLAY_CEILING.json").write_text(
            json.dumps({"decision": {"cc_compress": decision}}), encoding="utf-8")
        return str(repo)

    def test_compress_gate(self):
        self.assertFalse(selection.compress_eligible()[0])        # the shipped tree
        self.assertFalse(selection.compress_eligible(self.fake_repo(True, "undecided"))[0])
        self.assertFalse(selection.compress_eligible(
            self.fake_repo(False, "schedule in P4-2"))[0])
        self.assertTrue(selection.compress_eligible(self.fake_repo(True, "schedule in P4-2"))[0])

    @unittest.skipUnless(HAVE_TOML, "tomllib (Python 3.11+) needed to read arm files")
    def test_design_arms(self):
        path, ids, arms = selection.write_design("claude-code", "m", str(self.tmp / "d"))
        self.assertEqual(arms, ["cc_normal", "cc_neutral", "cc_C1", "cc_C2", "cc_C3"])
        self.assertEqual(len(ids), 20)
        d = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
        self.assertEqual(d["design"]["k"], 2)
        self.assertEqual(d["mode"], "exploratory")
        by = {a["id"]: a for a in d["arms"]}
        self.assertEqual(by["cc_neutral"]["injection"], {"kind": "policy", "id": "N2"})
        self.assertEqual(by["cc_C3"]["neutral"], "cc_neutral")
        _, _, arms = selection.write_design("claude-code", "m", str(self.tmp / "e"),
                                            compress=True)
        self.assertEqual(arms[-1], "cc_compress")
        with self.assertRaises(selection.SelectError):
            selection.write_design("codex", "m", str(self.tmp / "f"), ["C1"])
        _, _, arms = selection.write_design("codex", "m", str(self.tmp / "f"), ["C1", "C3"])
        self.assertEqual(arms, ["cx_normal", "cx_neutral", "cx_C1", "cx_C3"])


class LedgerTreeTest(unittest.TestCase):

    def test_verify_tree(self):
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(tmp), True)
        self.assertEqual(call(ledger.main, ["verify", str(tmp)])[0], 2)
        for host in ("a", "b"):
            lg = ledger.Ledger(str(tmp / host / ledger.ATTEMPTS))
            lg.append({"kind": "attempt", "n": 1})
            lg.append({"kind": "attempt", "n": 2})
        rc, out, _ = call(ledger.main, ["verify", str(tmp)])
        self.assertEqual(rc, 0)
        self.assertIn("b/attempts.jsonl: 2 record(s)", out)
        p = tmp / "b" / ledger.ATTEMPTS
        p.write_bytes(p.read_bytes().replace(b'"n":2', b'"n":3'))
        rc, out, _ = call(ledger.main, ["verify", str(tmp)])
        self.assertEqual(rc, 1)
        self.assertIn("b/attempts.jsonl", out)


@unittest.skipUnless(HAVE_TOML, "tomllib (Python 3.11+) needed to read arm files")
class EndToEndMockTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.env = sandboxed(self.tmp)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def run_host(self, host, results, *extra, candidates=None):
        import runner
        argv = ["design", "--host", host, "--model", "tokenme-mock-1",
                "--out", str(results / "design")]
        if candidates:
            argv += ["--candidates", candidates]
        rc, out, err = call(selection.main, argv)
        self.assertEqual(rc, 0, err)
        design = results / "design" / ("dev-%s.design.json" % host)
        rc, out, err = call(runner.main, ["--design", str(design), "--result-root",
                                          str(results / host), "--quiet"] + list(extra))
        self.assertEqual(rc, 0, err)

    def test_dev_pipeline_log_and_freeze(self):
        results = self.tmp / "dev"
        self.run_host("claude-code", results, "--mock-log-sd", "0.05",
                      "--mock-arm-ratio", "cc_C2=0.85", "--mock-solve-rate", "1.0")
        self.run_host("codex", results, "--mock-log-sd", "0.05", "--mock-solve-rate", "1.0",
                      candidates="C2,C3")
        # acceptance 1: ledger verify over the whole dev tree exits 0
        self.assertEqual(call(ledger.main, ["verify", str(results)])[0], 0)
        report = results / "report.json"
        rc, out, err = call(selection.main, ["combine", str(results / "claude-code"),
                                             str(results / "codex"), "--out", str(report),
                                             "--B", "200"])
        self.assertEqual(rc, 0, err)
        rc, out, err = call(selection.main, [str(report), "--json"])
        self.assertEqual(rc, 0, err)
        advanced = json.loads(out)
        self.assertEqual(advanced["claude-code"], ["cc_C2"])
        self.assertEqual(advanced["codex"], [])
        # the log: template + generated entry; check-log finds 0 missing attempts
        log = self.tmp / "DECISIONS.md"
        template = (BENCH / "DECISIONS.md").read_text(encoding="utf-8")
        rc, entry, err = call(selection.main, ["log-entry", str(report),
                                               "--results", str(results)])
        self.assertEqual(rc, 0, err)
        log.write_text(template + "\n" + entry, encoding="utf-8")
        # acceptance 2: select reproduces exactly the advanced list in the log
        rc, out, err = call(selection.main, ["check-log", str(log), "--results", str(results)])
        self.assertEqual(rc, 0, out + err)
        # a run line dropped: its attempts are reported missing
        cut = "\n".join(l for l in (template + entry).splitlines()
                        if "root=codex " not in l)
        log.write_text(cut, encoding="utf-8")
        rc, out, _ = call(selection.main, ["check-log", str(log), "--results", str(results)])
        self.assertEqual(rc, 1)
        self.assertIn("codex: 160 attempt(s) not in the decision log", out)
        # the log lists fewer attempts than the ledger holds (e.g. a resumed run)
        log.write_text(template + "\n" + entry.replace("attempts=160", "attempts=159"),
                       encoding="utf-8")
        rc, out, _ = call(selection.main, ["check-log", str(log), "--results", str(results)])
        self.assertEqual(rc, 1)
        self.assertIn("(1 missing)", out)
        # a hand-edited advanced list no longer matches select.py
        ok = template + "\n" + entry.replace("ids=cc_C2", "ids=cc_C3")
        log.write_text(ok, encoding="utf-8")
        rc, out, _ = call(selection.main, ["check-log", str(log), "--results", str(results)])
        self.assertIn("select.py gives ['cc_C2']", out)
        # acceptance 3 (local part): freeze, then verify against a tagged repo
        prereg = self.tmp / "PREREG-C1.draft.md"
        shutil.copyfile(BENCH / "prereg" / "PREREG-C1.draft.md", prereg)
        rc, out, err = call(selection.main, ["verify-freeze", "--prereg", str(prereg)])
        self.assertEqual(rc, 1)                           # placeholder: nothing frozen
        rc, out, err = call(selection.main, ["freeze", str(report), "--prereg", str(prereg)])
        self.assertEqual(rc, 0, err)
        doc = selection.read_freeze(str(prereg))
        from tokenme import policy
        import hashlib
        frozen = doc["advanced"]["claude-code"][0]
        self.assertEqual(frozen["rendered_sha256"],
                         hashlib.sha256(policy.text("C2").encode("utf-8")).hexdigest())
        # the dev run injected exactly the frozen text
        recs = [r for r in ledger.read_records(str(results / "claude-code" / ledger.ATTEMPTS))
                if r.get("arm") == "cc_C2"]
        self.assertTrue(recs)
        self.assertEqual({r.get("rendered_sha256") for r in recs}, {frozen["rendered_sha256"]})
        self.assertEqual(call(selection.main, ["verify-freeze", "--prereg", str(prereg)])[0], 0)
        with mock.patch.object(policy, "text", lambda pid: "changed"):
            self.assertTrue(selection.verify_freeze(str(prereg)))
        with mock.patch.dict(selection.RULE, {"ratio_max": 0.98}):
            self.assertTrue(selection.verify_freeze(str(prereg)))
        self.check_tag(prereg)

    @unittest.skipUnless(GIT, "git needed")
    def check_tag(self, prereg):
        repo = self.tmp / "repo"
        files = list(selection.PINNED) + selection._compress_files(str(ROOT))
        for rel in files:
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, repo / rel)
        git(repo, "init", "-q")
        self.assertIn("tag v0.5.0-rc1 does not exist",
                      selection.verify_freeze(str(prereg), "v0.5.0-rc1", str(repo))[0])
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "rc")
        git(repo, "tag", "v0.5.0-rc1")
        self.assertEqual(selection.verify_freeze(str(prereg), "v0.5.0-rc1", str(repo)), [])
        with open(repo / "tokenme" / "policy.py", "a", encoding="utf-8") as f:
            f.write("\n# edited after the tag\n")
        self.assertEqual(selection.verify_freeze(str(prereg), "v0.5.0-rc1", str(repo)),
                         ["tokenme/policy.py differs from tag v0.5.0-rc1"])


if __name__ == "__main__":
    unittest.main()
