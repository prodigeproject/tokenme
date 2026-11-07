"""Gate-driven defaults and generated claims (P4-3).

- tokenme/_defaults_generated.py, hooks/hooks.json and the generated README
  and CLAIMS.md blocks match bench/results/c1/gates.json, or the no-run
  baseline (everything off) while there is none;
- for every feature in gates.json, tokenme.defaults.<feature>_enabled ==
  gates.json[feature]['passed'];
- fixture gates: a failed compress gate keeps compression out of the plugin
  and print-hooks defaults; a passed policy gate turns the policy default on;
- a passed gate without a prereg-hashed confirmatory report is refused;
- README cost/token numbers need a confirmatory anchor with a prereg hash.

No benchmark is run: the fixture reports are hand-built report.json shapes.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib
import importlib.util
import io
import json
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tokenme import _defaults_generated, cli, defaults, layer4, policy  # noqa: E402
from tokenme.compress import policy_state  # noqa: E402
from _support import ROOT  # noqa: E402

BENCH = ROOT / "bench"
if str(BENCH) not in sys.path:
    sys.path.insert(0, str(BENCH))
import report  # noqa: E402

GATES = ROOT / "bench" / "results" / "c1" / "gates.json"


def _lint():
    spec = importlib.util.spec_from_file_location(
        "claims_lint", str(ROOT / "scripts" / "claims_lint.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _row(arm, ratio, lo, hi, holm, ni_lb, strata=None):
    return {"arm": arm, "vs": "normal", "ratio": ratio, "lo": lo, "hi": hi,
            "holm_p": holm, "mde_holm": 0.08,
            "ni": {"lb95_pp": ni_lb, "holds": ni_lb > -7.5, "margin_pp": 7.5},
            "strata": strata or {"code": {"solve_diff_pp": 0.0}}, "harm_alarm": []}


def _report(run_id, host, prereg_sha, rows, mode="CONFIRMATORY", agent="real"):
    return {"run_id": run_id, "runs": [run_id], "mode": mode, "agent": agent, "host": host,
            "prereg_sha256": prereg_sha, "run_status": "complete", "aa_valid": True,
            "cells_planned": 10, "cells_with_terminal_attempt": 10, "below_kpi": [],
            "activation": {r["arm"]: {"cells": 10, "activated": 10, "unprobed": 0, "rate": 1.0}
                           for r in rows},
            "itt": {"aa": [{"arm": "normal_b", "valid": True}],
                    "families": {"decision": rows, "attribution": [], "descriptive": []}}}


def _prereg(host, arms):
    return {"run_id": "p-" + host, "mode": "confirmatory", "host": {"name": host},
            "arms": arms, "decision_rules": {}}


POLICY_C2 = {"id": "tm_c2", "family": "decision", "injection": {"kind": "policy", "id": "C2"}}
COMPRESS = {"id": "cc_compress", "family": "decision", "injection": {"kind": "none"},
            "spec": {"env": {"TOKENME_COMPRESS": "bash"}}}


def _write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(obj, indent=2, sort_keys=True) + "\n"
    path.write_text(data, encoding="utf-8")
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


class _Fixture(unittest.TestCase):
    """A temp repo with two confirmatory reports: policy C2 passes on both
    hosts, compression fails on Claude Code (CI upper bound above 1.00)."""

    def setUp(self):
        self.repo = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-p43-"))
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        for rel in ("README.md", "CLAIMS.md", "hooks/hooks.json",
                    "tokenme/_defaults_generated.py", "tokenme/data/offline_gate.json"):
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(str(ROOT / rel), str(self.repo / rel))
        res = self.repo / "bench" / "results" / "c1"
        cc_p = _write(res / "cc" / "prereg.json", _prereg("claude-code", [POLICY_C2, COMPRESS]))
        cx_p = _write(res / "cx" / "prereg.json", _prereg("codex", [POLICY_C2]))
        _write(res / "cc" / "report.json", _report("c1-cc", "claude-code", cc_p, [
            _row("tm_c2", 0.90, 0.85, 0.95, 0.01, -3.0),
            _row("cc_compress", 0.97, 0.90, 1.04, 0.20, -2.0)]))
        _write(res / "cx" / "report.json", _report("c1-cx", "codex", cx_p, [
            _row("tm_c2", 0.92, 0.86, 0.97, 0.02, -4.0)]))
        self.pairs = [(str(res / "cc" / "report.json"), str(res / "cc" / "prereg.json")),
                      (str(res / "cx" / "report.json"), str(res / "cx" / "prereg.json"))]

    def gates(self):
        g = report.compute_gates(self.pairs, str(self.repo))
        _write(self.repo / report.GATES_REL, g)
        return g

    @contextlib.contextmanager
    def generated(self, gates):
        """tokenme.defaults reloaded from the module --sync renders for *gates*."""
        ns = {}
        exec(compile(report.render_defaults(gates, report.GATES_REL, "0" * 64),
                     "_defaults_generated", "exec"), ns)
        try:
            with mock.patch.object(_defaults_generated, "GATES", ns["GATES"]), \
                    mock.patch.object(_defaults_generated, "SOURCE", ns["SOURCE"]):
                importlib.reload(defaults)
                yield defaults
        finally:
            # back to the shipped module, also when the body failed
            importlib.reload(defaults)


class TestShippedDefaultsMatchGates(unittest.TestCase):

    def test_generated_files_are_current(self):
        """--sync --check: nothing stale (defaults module, hooks.json, README
        and CLAIMS blocks), so the README block hash equals the generated one."""
        self.assertEqual(report.sync(str(ROOT), check=True), [])

    def test_every_feature_matches_its_gate(self):
        if GATES.is_file():
            gates = json.loads(GATES.read_text(encoding="utf-8"))
            for feature in report.FEATURES:
                with self.subTest(feature=feature):
                    self.assertEqual(getattr(defaults, feature + "_enabled"),
                                     gates[feature]["passed"])
            self.assertEqual(defaults.SOURCE, report.GATES_REL)
        else:
            # no confirmatory run yet (P4-2 not executed): everything is off
            for feature in defaults.FEATURES:
                self.assertFalse(defaults.enabled(feature), feature)
            self.assertIsNone(defaults.SOURCE)
            self.assertIsNone(defaults.policy_candidate)

    def test_readme_block_hash(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        block = report.block_of(text, "README.md")
        self.assertIsNotNone(block)
        gates = json.loads(GATES.read_text("utf-8")) if GATES.is_file() else None
        self.assertEqual(block, report.readme_block(gates, str(ROOT)))
        inner = block.split("\n", 2)[2].rsplit("\n", 1)[0]
        self.assertIn("sha256=" + hashlib.sha256(inner.encode("utf-8")).hexdigest(), block)

    def test_features_are_the_documented_ones(self):
        self.assertEqual(sorted(defaults.FEATURES), sorted(report.FEATURES))


class TestFixtureGates(_Fixture):

    def test_gate_decisions(self):
        g = self.gates()
        self.assertTrue(g["policy"]["passed"])
        self.assertEqual(g["policy"]["candidate"], "C2")
        self.assertFalse(g["compress"]["passed"])
        self.assertIn("cost CI upper bound 1.040", " ".join(
            g["compress"]["evidence"][0]["reasons"]))
        self.assertFalse(g["continuity"]["passed"])
        self.assertEqual(report.defaults_problems(g, str(self.repo)), [])

    def test_compress_fails_plugin_and_print_hooks_exclude_it(self):
        g = self.gates()
        with self.generated(g) as d:
            self.assertFalse(d.compress_enabled)
            self.assertFalse(policy_state.hook_enabled({}))
            doc = d.plugin_hooks()
            cmds = json.dumps(doc)
            for mode in ("post-tool-use", "post-tool-batch"):
                self.assertNotIn(mode, cmds)
            self.assertNotIn("PostToolBatch", doc["hooks"])
            out = self.print_hooks("--host-version", "2.1.100")
            self.assertNotIn("post-tool-use", out)
            self.assertNotIn("PostToolBatch", out)

    def test_policy_passes_default_is_on(self):
        g = self.gates()
        with self.generated(g) as d:
            self.assertTrue(d.policy_enabled)
            self.assertEqual(policy.selected({}), "C2")
            self.assertIsNone(policy.selected({"TOKENME_POLICY": "off"}))
            self.assertEqual(policy.selected({"TOKENME_POLICY": "c3"}), "C3")
            # the plugin drops the TOKENME_POLICY guard; print-hooks adds the entries
            for e in d.plugin_hooks()["hooks"]["SessionStart"]:
                self.assertNotIn("TOKENME_POLICY", e["hooks"][0]["command"])
            doc = json.loads(self.print_hooks())
            self.assertIn("SessionStart", doc["hooks"])
            self.assertIn("SubagentStart", doc["hooks"])
        # back to the shipped module: off again
        self.assertIsNone(policy.selected({}))

    def test_continuity_default_follows_gate(self):
        g = self.gates()
        g["continuity"] = dict(g["continuity"], passed=True)
        with self.generated(g) as d:
            self.assertTrue(layer4.continuity_enabled({}))
            self.assertFalse(layer4.continuity_enabled({"TOKENME_CONTINUITY": "0"}))
            self.assertIn("PreCompact", d.plugin_hooks()["hooks"])
        self.assertFalse(layer4.continuity_enabled({}))

    def print_hooks(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(["print-hooks", "--host", "claude-code", "--shell", "bash",
                           "--python", sys.executable] + list(extra))
        self.assertEqual(rc, 0, err.getvalue())
        return out.getvalue()

    def test_sync_writes_and_checks(self):
        self.gates()
        self.update_handwritten_readme()
        stale = report.sync(str(self.repo))
        self.assertIn("tokenme/_defaults_generated.py", stale)
        self.assertIn("README.md", stale)
        self.assertEqual(report.sync(str(self.repo), check=True), [])
        gen = (self.repo / "tokenme" / "_defaults_generated.py").read_text("utf-8")
        self.assertIn('"policy": {"passed": True, "candidate": \'C2\'}', gen)
        self.assertIn('"compress": {"passed": False}', gen)
        readme = (self.repo / "README.md").read_text("utf-8")
        self.assertIn("class=confirmatory", readme)
        self.assertIn("tm_c2: reduced cost by 10.0%", readme)
        claims = (self.repo / "CLAIMS.md").read_text("utf-8")
        self.assertIn("| R01 | tm_c2 on claude-code: reduced cost", claims)
        hooks = json.loads((self.repo / "hooks" / "hooks.json").read_text("utf-8"))
        self.assertNotIn("TOKENME_POLICY", json.dumps(hooks))
        # the generated README passes the lint: its anchors carry the prereg hash
        lint = _lint()
        linter = lint.Linter(str(self.repo), [])
        block = report.block_of(readme, "README.md")
        self.assertEqual(linter.lint_text("README.md", block), [])
        # a hand edit inside the block is stale
        (self.repo / "README.md").write_text(readme.replace("reduced cost by 10.0%",
                                                            "reduced cost by 30.0%"),
                                             encoding="utf-8")
        self.assertEqual(report.sync(str(self.repo), check=True), ["README.md"])

    def update_handwritten_readme(self):
        """What the maintainer does when the policy gate passes: the
        hand-written sections stop calling the policy off by default."""
        path = self.repo / "README.md"
        text = path.read_text("utf-8")
        for old, new in (("Policy injection, off by default", "Policy injection"),
                         ("Policy injection (opt-in, off by default)",
                          "Policy injection (gate-driven)"),
                         ("No candidate is on by default", "Only the gated candidate is on")):
            self.assertIn(old, text)
            text = text.replace(old, new)
        path.write_text(text, encoding="utf-8")

    def test_p43_review_readme_prose_must_not_contradict_defaults(self):
        """P4-3 review: a passed policy gate is refused by --sync (and
        --sync --check) while the hand-written README still says the policy
        is off by default."""
        self.gates()
        for check in (False, True):
            with self.assertRaises(report.Refused) as cm:
                report.sync(str(self.repo), check=check)
            self.assertIn("policy is off by default", str(cm.exception))
        # nothing was written by the refused sync
        gen = (self.repo / "tokenme" / "_defaults_generated.py").read_text("utf-8")
        self.assertIn('"policy": {"passed": False', gen)
        self.update_handwritten_readme()
        report.sync(str(self.repo))
        self.assertEqual(report.sync(str(self.repo), check=True), [])
        # continuity is still off, so its 'off by default' heading is fine
        self.assertIn("Compaction continuity (opt-in, off by default)",
                      (self.repo / "README.md").read_text("utf-8"))

    def test_passed_gate_without_prereg_hash_is_refused(self):
        g = self.gates()
        g["_meta"]["reports"][0]["prereg_sha256"] = None
        _write(self.repo / report.GATES_REL, g)
        self.assertTrue(report.defaults_problems(g, str(self.repo)))
        with self.assertRaises(report.Refused):
            report.sync(str(self.repo), check=True)

    def test_hand_written_pass_without_report_is_refused(self):
        g = {"_meta": {"reports": []}, "policy": {"passed": True, "candidate": "C2"},
             "compress": {"passed": False}, "continuity": {"passed": False}}
        problems = report.defaults_problems(g, str(self.repo))
        self.assertIn("a passed gate without a confirmatory report", problems)

    def test_report_changed_after_gates_is_refused(self):
        g = self.gates()
        p = pathlib.Path(self.pairs[0][0])
        p.write_text(p.read_text("utf-8").replace("0.9,", "0.8,"), encoding="utf-8")
        problems = report.defaults_problems(g, str(self.repo))
        self.assertTrue(any("changed since gates.json" in x for x in problems), problems)

    def test_mismatched_prereg_is_refused(self):
        with self.assertRaises(report.Refused):
            report.compute_gates([(self.pairs[0][0], self.pairs[1][1])], str(self.repo))

    def test_invalid_run_passes_nothing(self):
        p = pathlib.Path(self.pairs[0][0])
        doc = json.loads(p.read_text("utf-8"))
        doc["aa_valid"] = False
        p.write_text(json.dumps(doc), encoding="utf-8")
        g = report.compute_gates(self.pairs, str(self.repo))
        self.assertFalse(g["policy"]["passed"])

    def _extra_run(self, run_id, host, arms, rows, **kw):
        res = self.repo / "bench" / "results" / "c1" / run_id
        psha = _write(res / "prereg.json", dict(_prereg(host, arms), run_id=run_id))
        doc = _report(run_id, host, psha, rows)
        doc.update(kw)
        _write(res / "report.json", doc)
        return str(res / "report.json"), str(res / "prereg.json")

    def test_p43_review_failing_run_is_not_outvoted(self):
        """P4-3 review: one listed run failing a feature's gate on a host keeps
        it off, even when another listed run on that host passes."""
        g0 = self.gates()
        self.assertTrue(g0["policy"]["passed"])
        win = self._extra_run("c1-cc-win", "claude-code", [POLICY_C2, COMPRESS], [
            _row("tm_c2", 1.10, 1.02, 1.20, 0.9, -12.0),
            _row("cc_compress", 0.90, 0.85, 0.95, 0.01, -2.0)])
        # compress: c1-cc fails, c1-cc-win passes -> off
        g = report.compute_gates(self.pairs + [win], str(self.repo))
        self.assertFalse(g["compress"]["passed"])
        self.assertIn("c1-cc", g["compress"]["reason"])
        # policy: C2 passes c1-cc and codex but fails c1-cc-win -> off
        self.assertFalse(g["policy"]["passed"])
        self.assertEqual(g["policy"]["reason"], "no candidate passed on both hosts")
        # a hand-flipped gates.json with failing evidence is refused
        g["compress"]["passed"] = True
        problems = report.defaults_problems(g, str(self.repo))
        self.assertTrue(any("c1-cc failed its gate" in p for p in problems), problems)

    def test_p43_review_terminal_share_and_budget_stop(self):
        """P4-3 review: the prereg's terminal_share_min (0.95) and the
        pre-declared budget stop decide validity, not 100% / 'complete'."""
        rep = _report("r", "claude-code", "a" * 64, [])
        rep.update(run_status="budget_stop", cells_planned=100, cells_with_terminal_attempt=97)
        self.assertEqual(report.validity_problems(rep), [])
        rep["cells_with_terminal_attempt"] = 94
        self.assertTrue(any("95%" in p for p in report.validity_problems(rep)))
        rep.update(cells_with_terminal_attempt=97, run_status="incomplete")
        self.assertTrue(report.validity_problems(rep))
        # a stricter prereg rule is honoured
        rep["run_status"] = "complete"
        rules = dict(report._rules(None), terminal_share_min=0.99)
        self.assertTrue(report.validity_problems(rep, rules))

    def test_p43_review_holm_family_max(self):
        rows = [_row("tm_c%d" % i, 0.9, 0.85, 0.95, 0.01, -3.0) for i in range(1, 5)]
        rep = _report("r", "claude-code", "a" * 64, rows)
        self.assertTrue(any("at most 3" in p for p in report.validity_problems(rep)))
        rep = _report("r", "codex", "a" * 64, rows[:2])
        self.assertTrue(any("at most 1" in p for p in report.validity_problems(rep)))
        self.assertEqual(report.validity_problems(
            _report("r", "codex", "a" * 64, rows[:1])), [])

    def test_p43_review_missing_aa_arm_is_invalid(self):
        p = pathlib.Path(self.pairs[0][0])
        doc = json.loads(p.read_text("utf-8"))
        doc["aa_valid"] = None
        doc["itt"]["aa"] = []
        p.write_text(json.dumps(doc), encoding="utf-8")
        g = report.compute_gates(self.pairs, str(self.repo))
        self.assertFalse(g["policy"]["passed"])

    def test_p43_review_activation_min(self):
        p = pathlib.Path(self.pairs[1][0])
        doc = json.loads(p.read_text("utf-8"))
        doc["activation"]["tm_c2"]["rate"] = 0.98
        p.write_text(json.dumps(doc), encoding="utf-8")
        g = report.compute_gates(self.pairs, str(self.repo))
        self.assertFalse(g["policy"]["passed"])
        cx = [e for e in g["policy"]["evidence"] if e["host"] == "codex"][0]
        self.assertTrue(any("below 0.99" in r for r in cx["reasons"]), cx["reasons"])
        del doc["activation"]
        p.write_text(json.dumps(doc), encoding="utf-8")
        g = report.compute_gates(self.pairs, str(self.repo))
        self.assertFalse(g["policy"]["passed"])

    def test_one_host_policy_does_not_pass(self):
        g = report.compute_gates(self.pairs[:1], str(self.repo))
        self.assertFalse(g["policy"]["passed"])
        self.assertIn("tested on claude-code only", g["policy"]["reason"])

    def test_stratum_floor_and_ni(self):
        rules = report._rules(None)
        row = _row("tm_c2", 0.9, 0.85, 0.95, 0.01, -3.0,
                   strata={"prose": {"solve_diff_pp": -15.0}})
        self.assertTrue(any("at or below" in r for r in report.row_gate(row, rules)))
        row = _row("tm_c2", 0.9, 0.85, 0.95, 0.01, -8.0)
        self.assertTrue(any("non-inferiority" in r for r in report.row_gate(row, rules)))


class TestReadmeClaimsLint(unittest.TestCase):

    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-p43-lint-"))
        self.addCleanup(shutil.rmtree, str(self.root), True)
        _write(self.root / "ev.json", {"x": {"pct": 12}})
        _write(self.root / "rep.json", {"prereg_sha256": "a" * 64, "x": 1})
        self.lint = _lint()

    def findings(self, rel, text):
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_text(text, encoding="utf-8")
        return [f["problem"] for f in self.lint.Linter(str(self.root), []).lint_file(rel)]

    def test_readme_cost_statement_needs_confirmatory_anchor(self):
        text = ("TokenMe used 12% fewer tokens, exploratory and in-sample.\n"
                "<!-- evidence: ev.json#x.pct class=exploratory -->\n")
        self.assertTrue(any("confirmatory" in p for p in self.findings("README.md", text)))
        # the same paragraph is fine outside the README
        self.assertEqual(self.findings("docs/notes.md", text), [])

    def test_readme_confirmatory_anchor_with_prereg_passes(self):
        text = ("TokenMe used 12% fewer tokens.\n"
                "<!-- evidence: rep.json#x class=confirmatory -->\n")
        self.assertEqual(self.findings("README.md", text), [])

    def test_confirmatory_anchor_without_prereg_hash_fails(self):
        text = ("TokenMe used 12% fewer tokens.\n"
                "<!-- evidence: ev.json#x.pct class=confirmatory -->\n")
        problems = self.findings("docs/notes.md", text)
        self.assertTrue(any("no prereg_sha256" in p for p in problems), problems)

    def test_readme_non_cost_number_keeps_old_rule(self):
        text = ("The scanner caught 40% of risky diffs.\n"
                "<!-- evidence: ev.json#x.pct class=offline -->\n")
        self.assertEqual(self.findings("README.md", text), [])


if __name__ == "__main__":
    unittest.main()
