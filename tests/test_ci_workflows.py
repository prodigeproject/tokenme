"""P0-1, TM-30: the CI workflows implement the documented matrix and only run
tooling that exists. CI cannot run locally; this checks its configuration.
Structural checks need PyYAML (dev only) and skip without it; the text
checks always run.
Run: python -m unittest discover -s tests
"""
from __future__ import annotations

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
WF = ROOT / ".github" / "workflows"

try:
    import yaml  # type: ignore
except ImportError:  # stdlib-only interpreters
    yaml = None

GATING = ["3.8", "3.9", "3.10", "3.11", "3.12", "3.13", "3.14"]
_SCRIPT_REF = re.compile(r"\bpython\s+(?:-\w+\s+)*((?:scripts|tests|benchmark|bench)/[\w./-]+\.py)")
_GUARD = re.compile(r"hashFiles\('([^']+)'\)")


def _workflows():
    return sorted(WF.glob("*.yml"))


def _load(path):
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    # YAML 1.1 reads the bare key `on` as True.
    if True in doc and "on" not in doc:
        doc["on"] = doc.pop(True)
    return doc


def _steps(doc):
    for name, job in doc["jobs"].items():
        for step in job.get("steps", []):
            yield name, step


class TestWorkflowText(unittest.TestCase):

    def test_workflows_exist(self):
        names = {p.name for p in _workflows()}
        self.assertTrue({"ci.yml", "nightly.yml"} <= names, names)

    def test_no_tabs_or_bom(self):
        for p in _workflows():
            data = p.read_bytes()
            self.assertNotIn(b"\t", data, p.name)
            self.assertFalse(data.startswith(b"\xef\xbb\xbf"), p.name)

    def test_referenced_scripts_exist_or_are_guarded(self):
        for p in _workflows():
            text = p.read_text(encoding="utf-8")
            guarded = set(_GUARD.findall(text))
            for ref in _SCRIPT_REF.findall(text):
                if ref in guarded:
                    continue
                self.assertTrue((ROOT / ref).is_file(),
                                "%s runs missing %s" % (p.name, ref))

    def test_schemastore_schema_is_fetched_and_required(self):
        # review fix: the SchemaStore test used to skip on every CI leg.
        text = (WF / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("https://json.schemastore.org/claude-code-settings.json", text)
        self.assertIn("tests/fixtures/schema/claude-code-settings.schema.json", text)
        self.assertIn('TOKENME_REQUIRE_SCHEMASTORE: "1"', text)
        self.assertIn("e2e.test_hook_commands.TestSchema", text)

    def test_no_bare_python3_or_py_launcher(self):
        # After setup-python, `python` is the matrix interpreter; `python3`
        # and `py` may resolve elsewhere on the runner.
        bad = re.compile(r"(?m)^\s*(?:-\s*run:\s*)?(?:python3|py)(?:\s|$)")
        for p in _workflows():
            self.assertIsNone(bad.search(p.read_text(encoding="utf-8")), p.name)


@unittest.skipIf(yaml is None, "PyYAML not installed (dev-only check)")
class TestWorkflowStructure(unittest.TestCase):

    def setUp(self):
        self.ci = _load(WF / "ci.yml")
        self.nightly = _load(WF / "nightly.yml")

    def test_all_parse_with_read_only_permissions(self):
        for p in _workflows():
            doc = _load(p)
            self.assertEqual(doc.get("permissions"), {"contents": "read"}, p.name)
            self.assertIn("jobs", doc)
            for name, job in doc["jobs"].items():
                self.assertIn("runs-on", job, "%s:%s" % (p.name, name))
                self.assertIn("timeout-minutes", job, "%s:%s" % (p.name, name))

    def test_tm30_unit_matrix_covers_policy(self):
        unit = self.ci["jobs"]["unit"]
        m = unit["strategy"]["matrix"]
        self.assertEqual(m["python"], GATING)
        self.assertEqual(set(m["os"]), {"ubuntu-latest", "windows-latest", "macos-latest"})
        self.assertEqual(m["advisory"], [False])
        advisory = [i for i in m["include"] if i.get("advisory")]
        self.assertEqual({(i["os"], i["python"]) for i in advisory},
                         {("ubuntu-latest", "3.15"), ("windows-latest", "3.15")})
        self.assertEqual(unit["continue-on-error"], "${{ matrix.advisory }}")
        runs = " ".join(s.get("run", "") for s in unit["steps"])
        self.assertIn("python -m unittest discover -s tests", runs)
        self.assertIn("python -m tokenme selfcheck", runs)
        self.assertIn("sys.version_info[:2]", runs)

    def test_gating_jobs_never_continue_on_error(self):
        for name, job in self.ci["jobs"].items():
            if name == "unit":
                continue
            self.assertNotIn("continue-on-error", job, name)

    def test_exact_leg_never_downloads_bpe(self):
        job = self.ci["jobs"]["exact-tokenizer"]
        restore = [s for s in job["steps"] if "cache/restore" in s.get("uses", "")]
        self.assertEqual(len(restore), 1)
        self.assertTrue(restore[0]["with"]["fail-on-cache-miss"])
        run = [s for s in job["steps"] if "TIKTOKEN_CACHE_DIR" in s.get("env", {})]
        self.assertEqual(len(run), 1)
        self.assertIn("netdeny", run[0]["env"]["PYTHONPATH"])

    def test_tm31_launcher_job_checks_eol(self):
        runs = " ".join(s.get("run", "") for s in self.ci["jobs"]["launchers"]["steps"])
        self.assertIn("git ls-files --eol bin/tokenme", runs)
        self.assertIn("bash bin/tokenme --version", runs)

    def test_regression_proof_uses_full_history(self):
        job = self.ci["jobs"]["regression-proof"]
        co = job["steps"][0]
        self.assertEqual(co["with"]["fetch-depth"], 0)
        runs = " ".join(s.get("run", "") for s in job["steps"])
        self.assertIn("scripts/regression_proof.py --ref", runs)

    def test_nightly_runs_targeted_mutants(self):
        runs = " ".join(s.get("run", "") for _, s in _steps(self.nightly))
        self.assertIn("tests/mutation/run_mutants.py --targeted", runs)
        self.assertIn("--min-killed", runs)


if __name__ == "__main__":
    unittest.main()
