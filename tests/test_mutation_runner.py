"""P0-1, TM-30: the mutation runner and the 18 targeted mutants stay usable.
Every targeted mutant must still anchor to exactly one spot in the code, so a
refactor that moves the code fails here instead of silently voiding the
ratchet. The full mutation run is nightly (tests/mutation/run_mutants.py).
Run: python -m unittest discover -s tests
"""
from __future__ import annotations

import ast
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
MUT = ROOT / "tests" / "mutation"
sys.path.insert(0, str(MUT))

import run_mutants  # noqa: E402


class TestTargetedMutants(unittest.TestCase):

    def setUp(self):
        self.doc = json.loads((MUT / "targeted_mutants.json").read_text(encoding="utf-8"))

    def test_tm30_eighteen_unique_mutants(self):
        ids = [m["id"] for m in self.doc["mutants"]]
        self.assertEqual(len(ids), 18)
        self.assertEqual(len(set(ids)), 18)
        self.assertEqual(self.doc["baseline"]["v0.1.0"], "4/18")

    def test_tm30_each_mutant_anchors_once_and_parses(self):
        for m in self.doc["mutants"]:
            src = (ROOT / m["file"]).read_text(encoding="utf-8")
            self.assertEqual(src.count(m["find"]), 1, m["id"])
            self.assertNotEqual(m["find"], m["replace"], m["id"])
            ast.parse(src.replace(m["find"], m["replace"], 1))

    def test_apply_mutant_refuses_ambiguous_find(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "m.py"
            p.write_text("x = 1\nx = 1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                run_mutants.apply_mutant(tmp, {"id": "t", "file": "m.py",
                                               "find": "x = 1", "replace": "x = 2"})


class TestRandomMutants(unittest.TestCase):

    SRC = ("import re\n"
           "PAT = re.compile(r'(foo|bar|baz)')\n"
           "def f(a, b):\n"
           "    if a < b and b:\n"
           "        return True\n"
           "    return a == 3\n")

    def test_operators_cover_all_kinds(self):
        kinds = {m["kind"] for m in run_mutants.candidates("m.py", self.SRC)}
        self.assertEqual(kinds, {"compare", "boolean", "constant", "guard",
                                 "return", "regex"})

    def test_every_candidate_is_valid_and_changes_source(self):
        for m in run_mutants.candidates("m.py", self.SRC):
            new = self.SRC[:m["start"]] + m["replace"] + self.SRC[m["end"]:]
            self.assertNotEqual(new, self.SRC, m["id"])
            ast.parse(new, feature_version=(3, 8))

    def test_regex_alternative_deletion(self):
        drop = run_mutants._drop_alternative
        self.assertEqual(drop(r"(foo|bar|baz)"), r"(bar|baz)")
        self.assertEqual(drop(r"a|b"), "b")
        self.assertEqual(drop(r"\b(?:try|except)\b"), r"\b(?:except)\b")
        self.assertIsNone(drop(r"[a|b]\|c"))

    def test_non_ascii_columns(self):
        # col_offset is in UTF-8 bytes; spans must still land on the node.
        src = "S = '\u2192'\nif S == 'x':\n    pass\n"
        ms = [m for m in run_mutants.candidates("m.py", src) if m["kind"] == "compare"]
        self.assertEqual(ms[0]["original"], "S == 'x'")

    def test_random_draw_is_seeded(self):
        mods = ["tokenme/_lock.py"]
        a, pool = run_mutants.random_mutants(mods, 10, 7)
        b, _ = run_mutants.random_mutants(mods, 10, 7)
        self.assertEqual([m["id"] for m in a], [m["id"] for m in b])
        self.assertGreater(pool, 20)


class TestRunnerCli(unittest.TestCase):

    def _run(self, *args):
        return subprocess.run([sys.executable, str(MUT / "run_mutants.py")] + list(args),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              stdin=subprocess.DEVNULL, timeout=120)

    def test_list_targeted(self):
        r = self._run("--targeted", "--list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(r.stdout.decode("utf-8").splitlines()), 18)

    def test_unknown_id_is_usage_error(self):
        r = self._run("--targeted", "--only", "nope", "--list")
        self.assertEqual(r.returncode, 2)


class TestScratchTree(unittest.TestCase):
    """Review fix (P0-1/P0-6): the scratch tree holds everything the suite reads.

    The runner used to copy only tokenme/, hooks/, tests/, scripts/, bin/ and
    skills/, so the unmutated baseline failed (no docs/, .github/, bench/,
    benchmark/, CLAIMS.md) and no score could ever be reported.
    """

    NEEDED = (".github/workflows/ci.yml", ".github/workflows/nightly.yml",
              "docs/LOCAL_DATA.md", "bench/charter.json", "benchmark/recompute.py",
              "benchmark/redact.py", "CLAIMS.md", "CHANGELOG.md", "BENCHMARK_RESULTS.md",
              "tokenme/cli.py", "tests/test_invariants.py", "pyproject.toml")

    def test_tm30_repo_files_cover_what_tests_read(self):
        files = {f.replace("\\", "/") for f in run_mutants.repo_files()}
        for rel in self.NEEDED:
            if (ROOT / rel).is_file():
                self.assertIn(rel, files)
        for f in files:
            parts = f.split("/")
            self.assertNotIn(".git", parts, f)
            self.assertNotIn(".venv", parts, f)
            self.assertNotIn("__pycache__", parts, f)

    def test_walk_fallback_skips_vcs_and_venvs(self):
        files = {f.replace("\\", "/") for f in run_mutants._walk_files()}
        self.assertIn("tokenme/cli.py", files)
        self.assertIn("CLAIMS.md", files)
        self.assertFalse(any(f.split("/")[0] in (".git", ".venv") for f in files))

    def test_copy_tree_copies_listed_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_mutants._copy_tree(tmp)
            for rel in self.NEEDED:
                if (ROOT / rel).is_file():
                    self.assertTrue((pathlib.Path(tmp) / rel).is_file(), rel)

    def test_nightly_never_skips_the_baseline(self):
        # Without a baseline a suite that already fails "kills" every
        # mutant, a no-op one included.
        wf = (ROOT / ".github" / "workflows" / "nightly.yml").read_text(encoding="utf-8")
        self.assertIn("run_mutants.py", wf)
        self.assertNotIn("--no-baseline", wf)


if __name__ == "__main__":
    unittest.main()
