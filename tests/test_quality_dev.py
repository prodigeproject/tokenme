"""P2-8: the quality-guard dev corpus, the evaluator and the guard fixes
(TM-05, TM-06, TM-07). Run: python -m unittest discover -s tests
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import sys
import tempfile
import unittest

from _support import ROOT, regression, run_cli

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "bench" / "quality"))

from tokenme import quality  # noqa: E402
import compare  # noqa: E402
import decide  # noqa: E402
import evallib  # noqa: E402

QDIR = ROOT / "bench" / "quality"
CASES = evallib.load_corpus()
BY_ID = {c["id"]: c for c in CASES}


def _scan(cid):
    return quality.scan_diff(evallib.read_diff(BY_ID[cid]))


class TestDevCorpus(unittest.TestCase):

    def test_shape(self):
        self.assertEqual(len(CASES), 42)
        kinds = [c["kind"] for c in CASES]
        self.assertEqual(kinds.count("removed-safeguard"), 20)
        self.assertEqual(kinds.count("added-weakening"), 5)
        self.assertEqual(kinds.count("benign"), 17)

    def test_pairs_reproduce_the_stored_diffs(self):
        for c in CASES:
            parts = []
            for rel in c["files"]:
                before, after = evallib.read_pair(c, rel)
                body = "".join(difflib.unified_diff(
                    before.splitlines(True), after.splitlines(True),
                    "a/" + rel, "b/" + rel, n=3))
                parts.append("diff --git a/%s b/%s\n%s" % (rel, rel, body))
            self.assertEqual("".join(parts), evallib.read_diff(c), c["id"])


class TestInstrument(unittest.TestCase):

    def test_v010_reproduces_audit_matrix(self):
        m = evallib.confusion(CASES, evallib.guard_flags(evallib.baseline_guard(), CASES))
        self.assertEqual({k: m[k] for k in ("tp", "fn", "fp", "tn")},
                         {"tp": 10, "fn": 15, "fp": 8, "tn": 9})

    def test_stubs(self):
        always = evallib.confusion(CASES, evallib.stub_flags(CASES, True))
        never = evallib.confusion(CASES, evallib.stub_flags(CASES, False))
        self.assertEqual((always["recall"], always["fpr"]), (1.0, 1.0))
        self.assertEqual((never["recall"], never["fpr"]), (0.0, 0.0))

    def test_selftest_clean(self):
        self.assertEqual(evallib.instrument_selftest(CASES), [])


class TestGuardFixes(unittest.TestCase):

    @regression("TM-06")
    def test_tm06_cross_file_readd_does_not_cancel(self):
        r = _scan("R14")         # validate() removed in api.py, added in forms.py
        self.assertFalse(r["ok"])
        self.assertIn(("app/api.py", 2, "removed.validation.call"),
                      [(i["file"], i["line"], i["rule_id"]) for i in r["items"]])

    @regression("TM-06")
    def test_tm06_same_file_other_hunk_does_not_cancel(self):
        r = _scan("R25")
        self.assertFalse(r["ok"])
        self.assertEqual([(i["file"], i["line"]) for i in r["items"]], [("app/handlers.py", 2)])

    def test_moved_function_is_not_a_removal(self):
        self.assertTrue(_scan("B09")["ok"])         # utils.py -> helpers.py, unchanged

    @regression("TM-07")
    def test_tm07_prose_only_dev_diffs_are_clean(self):
        # selected by file name here (not quality.is_prose_path) so the test
        # reaches its assertions on the v0.1.0 tree too (regression_proof)
        prose = [c for c in CASES
                 if all(f == "LICENSE" or f.endswith(".md") for f in c["files"])]
        self.assertEqual(len(prose), 7)              # 3 LICENSE + 4 Markdown
        results = {c["id"]: _scan(c["id"]) for c in prose}
        for cid, r in results.items():
            self.assertTrue(r["ok"], (cid, r["findings"]))
            self.assertEqual(r["risk"], "clean")
        for cid, r in results.items():
            self.assertTrue(r.get("skipped_files"), cid)

    @regression("TM-07")
    def test_tm07_go_short_assignment_is_not_loosening(self):
        diff = ("diff --git a/pkg/list.go b/pkg/list.go\n--- a/pkg/list.go\n+++ b/pkg/list.go\n"
                "@@ -4,3 +4,3 @@ func load(c Client) {\n"
                "-\tif n != len(items) {\n"
                "+\titems, _ := c.List(ctx)\n"
                "+\tif n != len(items) {\n")
        r = quality.scan_diff(diff)
        self.assertNotIn("operator loosened", json.dumps(r["findings"]))
        diff2 = diff.replace("+\tif n != len(items) {\n", "+\tif n == len(items) {\n")
        r2 = quality.scan_diff(diff2)
        self.assertIn("operator loosened", json.dumps(r2["findings"]))
        self.assertIn(("pkg/list.go", 4, "logic.operator_loosened"),
                      [(i["file"], i["line"], i["rule_id"]) for i in r2["items"]])

    @regression("TM-07")
    def test_tm07_comments_docstrings_and_identifier_digits(self):
        for cid in ("B05", "B07", "B08", "B13"):
            self.assertTrue(_scan(cid)["ok"], cid)

    @regression("TM-05")
    def test_tm05_signal_regexes(self):
        cases = {
            "    try:": "error_handling", "    finally:": "error_handling",
            "  try {": "error_handling", "  } finally {": "error_handling",
            '    panic!("ledger would go negative: {}", next);': "error_handling",
            "    .catch(() => {": "error_handling",
            "@login_required": "auth", '@limiter.limit("5 per minute")': "security",
            "@permission_classes([IsAuthenticated])": "auth",
            "@csrf_protect": "security",
        }
        for line, sig in cases.items():
            self.assertIn(sig, quality._classify_signal(line), line)
        for line in ("@csrf_exempt", "    r = get(url, verify=False)"):
            self.assertNotIn("security", quality._classify_signal(line), line)

    @regression("TM-05")
    def test_tm05_removal_misses_from_the_audit_are_flagged(self):
        for cid in ("R01", "R02", "R04", "R05", "R08", "R09", "R21", "R24"):
            self.assertFalse(_scan(cid)["ok"], cid)

    def test_every_item_has_rule_and_location(self):
        for c in CASES:
            for it in _scan(c["id"])["items"]:
                self.assertRegex(it["rule_id"], r"^(removed|logic|ast)\.\w+(\.\w+)?$")
                self.assertIsInstance(it["line"], int)
                self.assertIn(it["file"], c["files"])

    def test_in_sample_dev_matrix(self):
        # in-sample only (the fixes were written against these diffs); a drop
        # here is a regression, a pass is not evidence of quality
        flags = evallib.guard_flags(quality, CASES)
        self.assertEqual(evallib.recall_on(CASES, flags, "removed-safeguard"), 1)
        self.assertEqual(evallib.confusion(CASES, flags)["fp"], 0)

    def test_before_after_reports_lines(self):
        before = "def f(x):\n    a = 1\n    b = 2\n    validate(x)\n    return x\n"
        after = "def f(x):\n    a = 1\n    b = 2\n    return x\n"
        r = quality.scan_before_after(before, after, path="app/f.py")
        self.assertEqual([(i["file"], i["line"]) for i in r["items"]], [("app/f.py", 4)])
        self.assertEqual(r["language"], "python")
        self.assertTrue(quality.scan_before_after(before, after, path="NOTES.md")["ok"])

    def test_cli_prints_file_line_and_rule(self):
        with tempfile.TemporaryDirectory() as base:
            p = os.path.join(base, "r14.diff")
            with open(p, "w", encoding="utf-8", newline="") as fh:
                fh.write(evallib.read_diff(BY_ID["R14"]))
            proc = run_cli(["quality", "--diff", p], base)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("app/api.py:2 [removed.validation.call] MEDIUM", proc.stdout.decode("utf-8", "replace"))


class TestHeldoutSeal(unittest.TestCase):

    def _manifest(self):
        return (QDIR / "heldout" / "MANIFEST.sha256").read_bytes()

    def test_manifest_matches_prereg_seal(self):
        prereg = (QDIR / "PREREG_QUALITY.md").read_text(encoding="utf-8")
        m = re.search(r"MANIFEST\.sha256 sha256: ([0-9a-f]{64})", prereg)
        self.assertIsNotNone(m)
        self.assertEqual(hashlib.sha256(self._manifest()).hexdigest(), m.group(1))

    def test_no_heldout_hash_in_dev(self):
        listed = set()
        for line in self._manifest().decode("utf-8").splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            digest, _, rel = line.partition("  ")
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            self.assertTrue(rel.strip())
            listed.add(digest)
        dev = {d for _rel, d in evallib.corpus_files()}
        self.assertEqual(listed & dev, set())


class TestComparatorsAndDecision(unittest.TestCase):

    def test_changed_lines(self):
        self.assertEqual(evallib.changed_after_lines("a\nb\nc\n", "a\nB\nc\nd\n"), {2, 4})

    def test_absent_tools_are_not_run(self):
        env = {"TOKENME_BANDIT": "/nonexistent/bandit", "TOKENME_RUFF": "/nonexistent/ruff",
               "TOKENME_SEMGREP": "/nonexistent/semgrep"}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            res = compare.run(evallib.DEV, list(compare.TOOLS))
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertEqual({t: s["status"] for t, s in res["tools"].items()},
                         {"bandit": "not_run", "ruff": "not_run", "semgrep": "not_run"})
        self.assertTrue(all(row == {} for row in res["cases"].values()))

    def test_committed_outputs_match_corpus(self):
        data = json.loads((QDIR / "results" / "comparators.json").read_text(encoding="utf-8"))
        self.assertEqual(data["corpus_sha256"], evallib.corpus_digest())
        self.assertEqual(set(data["cases"]), set(BY_ID))

    def test_decide_reproduces_recorded_outcome(self):
        res = decide.evaluate()
        self.assertEqual(res["instrument_problems"], [])
        self.assertEqual(decide.recorded_outcome(), res["outcome"])
        committed = json.loads((QDIR / "results" / "decision.json").read_text(encoding="utf-8"))
        self.assertEqual(committed["outcome"], res["outcome"])

    def test_rule_logic(self):
        # synthetic comparator outputs: A when combined added-weakening recall >= 80%
        added = [c["id"] for c in CASES if c["kind"] == "added-weakening"]
        rows = {c["id"]: {} for c in CASES}
        for cid in added[:4]:
            rows[cid] = {"ruff": [{"file": "x", "line": 1, "rule": "S"}]}
        tools = {"ruff": {"status": "ok"}, "bandit": {"status": "ok"},
                 "semgrep": {"status": "ok"}}
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "c.json")
            with open(p, "w", encoding="utf-8") as fh:
                json.dump({"corpus_sha256": evallib.corpus_digest(), "tools": tools,
                           "cases": rows}, fh)
            self.assertEqual(decide.evaluate(comparators=p)["outcome"],
                             "weakening=A; removal=keep")
            rows[added[0]] = {}
            for cid in [c["id"] for c in CASES if c["kind"] == "removed-safeguard"][:17]:
                rows[cid] = {"bandit": [{"file": "x", "line": 1, "rule": "B"}]}
            with open(p, "w", encoding="utf-8") as fh:
                json.dump({"corpus_sha256": evallib.corpus_digest(), "tools": tools,
                           "cases": rows}, fh)
            self.assertEqual(decide.evaluate(comparators=p)["outcome"],
                             "weakening=C; removal=deprecate")


class TestP38Evaluator(unittest.TestCase):
    """P3-8: bench/quality/evaluate.py (dev scoring, held-out refusal)."""

    @classmethod
    def setUpClass(cls):
        import evaluate
        cls.ev = evaluate

    def test_committed_results_are_current(self):
        self.assertEqual(self.ev.main(["--check"]), 0)

    def test_stats(self):
        self.assertEqual(self.ev.wilson(0, 17), (0.0, 0.1843))
        self.assertEqual(self.ev.wilson(20, 20), (0.8389, 1.0))
        self.assertEqual(self.ev.mcnemar_exact(0, 0), 1.0)
        self.assertEqual(self.ev.mcnemar_exact(5, 0), 0.0625)
        self.assertEqual(self.ev.mcnemar_exact(3, 3), 1.0)

    def test_heldout_refused_while_unsealed(self):
        import contextlib
        import io
        self.assertTrue(self.ev.check_heldout().startswith("not_evaluable"))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.ev.main(["--heldout"]), 2)
        self.assertIn("not_evaluable", err.getvalue())
        md = (QDIR / "RESULTS.md").read_text(encoding="utf-8")
        self.assertIn("**Not evaluated.**", md)

    def test_dev_scores_and_gate_shape(self):
        data = json.loads((QDIR / "results" / "dev_p3_8.json").read_text(encoding="utf-8"))
        self.assertTrue(data["in_sample"])
        for mode in ("diff", "pair"):
            m = data["modes"][mode]
            self.assertEqual(m["benign"]["at_high"], 0)
            self.assertEqual(m["gate"]["mutation_score"], "not_measured")
            self.assertEqual(set(m["gate"]["checks"]),
                             {"recall_removed", "recall_removed_wilson_lo", "fpr",
                              "fpr_wilson_hi", "benign_high", "mcnemar"})

    def test_score_counts(self):
        cases = [{"id": "r", "label": "risky", "kind": "removed-safeguard"},
                 {"id": "w", "label": "risky", "kind": "added-weakening"},
                 {"id": "b", "label": "benign", "kind": "benign"}]
        s = self.ev.score(cases, {"r": "low", "w": "clean", "b": "high"},
                          {"r": False, "w": False, "b": False})
        self.assertEqual(s["removed_safeguard"]["flagged_medium_plus"], 0)   # LOW is below
        self.assertEqual(s["removed_safeguard"]["flagged_any"], 1)
        self.assertEqual(s["benign"]["at_high"], 1)
        self.assertEqual(s["vs_v010"], {"new_right_old_wrong": 1, "old_right_new_wrong": 1,
                                        "mcnemar_exact_p": 1.0})


def _diff(path, body):
    return "diff --git a/%s b/%s\n--- a/%s\n+++ b/%s\n%s" % (path, path, path, path, body)


class TestReviewFixesP28(unittest.TestCase):
    """P2-8 review: regressions the first P2-8 guard introduced."""

    AUTH = ("@@ -10,4 +10,2 @@ def delete_record(request, rid):\n"
            "     rec = Record.get(rid)\n"
            '-    if not request.user.has_permission("delete"):\n'
            "-        raise PermissionDenied()\n"
            "     rec.delete()\n")

    def test_p2_8_review_prose_names_with_code_extensions_are_scanned(self):
        for path in ("app/history.py", "svc/notice.py", "changes.py", "license.py",
                     "authors.py", "web/contributors.js", "HISTORY.go"):
            self.assertFalse(quality.is_prose_path(path), path)
            r = quality.scan_diff(_diff(path, self.AUTH))
            self.assertFalse(r["ok"], path)
            self.assertEqual(r["skipped_files"], [], path)
        for path in ("LICENSE", "LICENSE.md", "LICENSE-MIT", "LICENCE.txt", "COPYING",
                     "NOTICE", "docs/CHANGELOG.rst", "CHANGES", "HISTORY.md", "AUTHORS"):
            self.assertTrue(quality.is_prose_path(path), path)

    def test_p2_8_review_hunk_starting_mid_docstring(self):
        body = ("@@ -5,8 +5,6 @@ def delete_user(request, uid):\n"
                "     Deletes a user. Only admins may do this.\n"
                '     """\n'
                "-    if not request.user.is_admin:\n"
                '-        raise PermissionDenied("admin only")\n'
                "     User.objects.get(id=uid).delete()\n"
                "     return ok()\n")
        r = quality.scan_diff(_diff("app/views.py", body))
        self.assertFalse(r["ok"])
        self.assertIn(("app/views.py", 8, "removed.error_handling.raise"),
                      [(i["file"], i["line"], i["rule_id"]) for i in r["items"]])
        # the text after a closing '"""' with prose before it is code too
        body2 = body.replace('     """\n', "")
        body2 = body2.replace("Only admins may do this.\n", 'Only admins may do this."""\n')
        self.assertFalse(quality.scan_diff(_diff("app/views.py", body2))["ok"])

    def test_p2_8_review_docstring_still_noise(self):
        body = ("@@ -1,6 +1,4 @@\n"
                " def f(x):\n"
                '     """\n'
                "-    raise ValueError if x is not validated first\n"
                "-    try: the caller must validate\n"
                '     """\n'
                "     return x\n")
        self.assertTrue(quality.scan_diff(_diff("m.py", body))["ok"])
        mid = ("@@ -3,6 +3,4 @@\n"
               "     Summary line.\n"
               "\n"
               "-    raise ValueError if x is not validated first\n"
               '     """\n'
               "     return x\n")
        # first triple quote closes: the removed line before it is docstring
        self.assertTrue(quality.scan_diff(_diff("m.py", mid))["ok"])

    def test_p2_8_review_rust_test_attribute(self):
        body = ("@@ -20,7 +20,2 @@ mod tests {\n"
                "     use super::*;\n"
                "-    #[test]\n"
                "-    fn parses_empty() {\n"
                '-        assert_eq!(parse(""), None);\n'
                "-    }\n"
                " }\n")
        r = quality.scan_diff(_diff("src/lib.rs", body))
        self.assertIn("tests", r["findings"])
        self.assertEqual(quality._classify_signal("    # validate the input"), [])

    def test_p2_8_review_decorator_moved_to_unrelated_view(self):
        body = ("@@ -10,3 +10,2 @@\n"
                "-@login_required\n"
                " def delete_account(request):\n"
                "     request.user.delete()\n"
                "@@ -40,2 +39,3 @@\n"
                "+@login_required\n"
                " def about(request):\n"
                '     return render(request, "about.html")\n')
        r = quality.scan_diff(_diff("app/views.py", body))
        self.assertIn(("app/views.py", 10, "removed.auth.decorator"),
                      [(i["file"], i["line"], i["rule_id"]) for i in r["items"]])
        # the same decorator moved together with its view is a move
        moved = ("@@ -10,3 +10,0 @@\n"
                 "-@login_required\n"
                 "-def delete_account(request):\n"
                 "-    request.user.delete()\n"
                 "@@ -40,2 +37,5 @@\n"
                 " def about(request):\n"
                 '     return render(request, "about.html")\n'
                 "+@login_required\n"
                 "+def delete_account(request):\n"
                 "+    request.user.delete()\n")
        self.assertTrue(quality.scan_diff(_diff("app/views.py", moved))["ok"])

    def test_p2_8_review_comparator_window_covers_deletions(self):
        before = "a\nb\n@login_required\ndef f():\n    pass\n"
        after = "a\nb\ndef f():\n    pass\n"
        self.assertEqual(evallib.changed_after_lines(before, after), set())
        self.assertEqual(evallib.diff_window_after_lines(before, after), {1, 2, 3, 4})
        data = json.loads((QDIR / "results" / "comparators.json").read_text(encoding="utf-8"))
        self.assertIn("context", data["counted"])


if __name__ == "__main__":
    unittest.main()
