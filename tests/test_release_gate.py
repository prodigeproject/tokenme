"""Release gate and workflow (P4-3).

Dry runs of scripts/release_gate.py on fixture trees: a README cost number
without a confirmatory anchor makes it refuse to publish; version and soak
rules are checked on temp git repos with back-dated tags. The workflow
itself (.github/workflows/release.yml) is only checked structurally here;
no tag has been pushed and nothing has been published.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _support import ROOT, sandbox_env  # noqa: E402

GATE = ROOT / "scripts" / "release_gate.py"
WF = ROOT / ".github" / "workflows" / "release.yml"
GIT = shutil.which("git")


def _gate_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("release_gate", str(GATE))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestGateDryRun(unittest.TestCase):

    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-relgate-"))
        self.addCleanup(shutil.rmtree, str(self.root), True)
        (self.root / "scripts").mkdir()
        shutil.copyfile(str(ROOT / "scripts" / "claims_lint.py"),
                        str(self.root / "scripts" / "claims_lint.py"))
        (self.root / "docs").mkdir()
        (self.root / "docs" / "claims_allowlist.txt").write_text("", encoding="utf-8")
        (self.root / "pyproject.toml").write_text('[project]\nversion = "0.5.0rc1"\n',
                                                  encoding="utf-8")

    def gate(self, *args):
        return subprocess.run([sys.executable, str(GATE), "--root", str(self.root)]
                              + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=sandbox_env(self.root / "env"), timeout=300)

    def test_refuses_when_a_fixture_breaks_claims_lint(self):
        (self.root / "README.md").write_text(
            "# Fixture\n\nTokenMe saves 12% of tokens.\n", encoding="utf-8")
        proc = self.gate("--only", "claims_lint", "--tag", "v0.5.0rc1")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        out = proc.stdout.decode("utf-8")
        self.assertIn("REFUSED claims_lint", out)
        self.assertIn("refusing to publish v0.5.0rc1", out)

    def test_refuses_exploratory_readme_cost_number(self):
        (self.root / "ev.json").write_text('{"x": 1}', encoding="utf-8")
        (self.root / "README.md").write_text(
            "TokenMe saves 12% of tokens, exploratory and in-sample.\n"
            "<!-- evidence: ev.json#x class=exploratory -->\n", encoding="utf-8")
        proc = self.gate("--only", "claims_lint", "--tag", "v0.5.0rc1")
        self.assertEqual(proc.returncode, 1, proc.stdout)

    def test_clean_fixture_passes(self):
        (self.root / "README.md").write_text("# Fixture\n\nNo numbers here.\n",
                                             encoding="utf-8")
        proc = self.gate("--only", "claims_lint", "--only", "version", "--tag", "v0.5.0rc1")
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_p43_review_freeze_tag_is_not_a_release(self):
        """P4-3 review: v0.5.0-rc1 is the protocol freeze tag (bench/prereg.py
        FREEZE_TAG); the gate refuses to publish it."""
        proc = self.gate("--only", "version", "--tag", "v0.5.0-rc1")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn(b"protocol freeze", proc.stdout)

    def test_version_mismatch_refuses(self):
        proc = self.gate("--only", "version", "--tag", "v0.5.0")
        self.assertEqual(proc.returncode, 1)
        self.assertIn(b"is not the tag's 0.5.0", proc.stdout)

    def test_usage_error(self):
        proc = self.gate("--only", "nonsense")
        self.assertEqual(proc.returncode, 2)

    def test_pep440(self):
        g = _gate_module()
        self.assertIsNone(g.pep440("v0.5.0-rc1"))           # the freeze tag
        self.assertEqual(g.pep440("v0.5.0rc2"), ("0.5.0rc2", "0.5.0", "rc2"))
        self.assertEqual(g.pep440("v0.5.0"), ("0.5.0", "0.5.0", None))
        self.assertIsNone(g.pep440("release-1"))


@unittest.skipUnless(GIT, "git not installed")
class TestSoak(unittest.TestCase):

    def setUp(self):
        self.repo = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-soak-"))
        self.addCleanup(shutil.rmtree, str(self.repo), True)
        self.env = sandbox_env(self.repo / ".env",
                               {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
        self.git("init", "-q")
        (self.repo / "a.txt").write_text("a", encoding="utf-8")
        self.git("add", "a.txt")
        self.now = _dt.datetime(2026, 11, 20, 12, 0, tzinfo=_dt.timezone.utc)

    def git(self, *args, when=None):
        env = dict(self.env)
        if when:
            env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = when.strftime(
                "%Y-%m-%dT%H:%M:%S+00:00")
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t",
                               "-c", "user.email=t@example.invalid",
                               "-c", "commit.gpgsign=false"] + list(args),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                              timeout=60, check=True)

    def tag_rc(self, days_ago, name="v0.5.0rc1", final=True):
        when = self.now - _dt.timedelta(days=days_ago)
        self.git("commit", "-q", "--allow-empty", "-m", "rc", when=when)
        self.git("tag", "-a", "-m", name, name, when=when)
        if final:
            self.git("tag", "-f", "v0.5.0")

    def soak(self, blockers=0):
        return _gate_module().check_soak(str(self.repo), "v0.5.0", blockers, self.now)

    def test_p43_review_lightweight_backdated_rc_refuses(self):
        """P4-3 review: a lightweight rc tag on an old commit, created today,
        carries the commit's date; it is refused, not counted as soaked."""
        when = self.now - _dt.timedelta(days=30)
        self.git("commit", "-q", "--allow-empty", "-m", "old", when=when)
        self.git("tag", "v0.5.0rc1")
        self.git("tag", "v0.5.0")
        self.assertTrue(any("lightweight" in p for p in self.soak()), self.soak())

    def test_p43_review_final_must_point_at_soaked_rc(self):
        self.tag_rc(8, final=False)
        self.git("commit", "-q", "--allow-empty", "-m", "new untested fix")
        self.git("tag", "v0.5.0")
        self.assertTrue(any("not at the soaked candidate" in p for p in self.soak()),
                        self.soak())

    def test_p43_review_old_commit_rc_tagged_today_refuses(self):
        """An annotated rc tag made today on an old commit soaks from today."""
        when = self.now - _dt.timedelta(days=30)
        self.git("commit", "-q", "--allow-empty", "-m", "old", when=when)
        self.git("tag", "-a", "-m", "rc", "v0.5.0rc1", when=self.now - _dt.timedelta(hours=1))
        self.git("tag", "v0.5.0")
        self.assertTrue(any("0.0 days old" in p for p in self.soak()), self.soak())

    def test_p43_review_freeze_tag_does_not_count_as_soak(self):
        self.git("commit", "-q", "--allow-empty", "-m", "freeze",
                 when=self.now - _dt.timedelta(days=30))
        self.git("tag", "-a", "-m", "freeze", "v0.5.0-rc1",
                 when=self.now - _dt.timedelta(days=30))
        self.git("tag", "v0.5.0")
        self.assertTrue(any("no release candidate" in p for p in self.soak()), self.soak())

    def test_rc_needs_no_soak(self):
        self.assertEqual(_gate_module().check_soak(str(self.repo), "v0.5.0rc1", None,
                                                   self.now), [])

    def test_final_without_rc_refuses(self):
        self.git("commit", "-q", "-m", "x")
        self.assertTrue(any("no release candidate" in p for p in self.soak()))

    def test_final_too_soon_refuses(self):
        self.tag_rc(3)
        self.assertTrue(any("3.0 days old" in p for p in self.soak()), self.soak())

    def test_final_after_seven_days_passes(self):
        self.tag_rc(8)
        self.assertEqual(self.soak(), [])

    def test_open_blockers_refuse(self):
        self.tag_rc(8)
        self.assertTrue(any("1 open P0/P1" in p for p in self.soak(1)))
        self.assertTrue(any("not counted" in p for p in self.soak(None)))


class TestReleaseWorkflow(unittest.TestCase):

    def setUp(self):
        self.text = WF.read_text(encoding="utf-8")

    def test_gate_runs_before_any_publish(self):
        self.assertIn("python scripts/release_gate.py", self.text)
        try:
            import yaml  # type: ignore
        except ImportError:
            self.skipTest("PyYAML not installed (dev-only check)")
        doc = yaml.safe_load(self.text)
        jobs = doc["jobs"]
        self.assertEqual(jobs["build"]["needs"], "gate")
        for name in ("publish-testpypi", "publish-pypi"):
            self.assertEqual(jobs[name]["permissions"], {"id-token": "write"})
        self.assertEqual(doc["permissions"], {"contents": "read"})

    def test_p43_review_freeze_tag_does_not_trigger_release(self):
        """P4-3 review: pushing the protocol freeze tag v0.5.0-rc1 must not
        start the release pipeline (GitHub's '!' tag filter excludes it)."""
        import fnmatch
        line = [ln for ln in self.text.splitlines() if ln.strip().startswith("tags:")][0]
        pats = json.loads(line.split(":", 1)[1].strip())
        self.assertEqual(pats, ["v*", "!v*-rc*"])

        def fires(tag):
            hit = False
            for p in pats:
                if p.startswith("!"):
                    hit = hit and not fnmatch.fnmatchcase(tag, p[1:])
                else:
                    hit = hit or fnmatch.fnmatchcase(tag, p)
            return hit
        self.assertFalse(fires("v0.5.0-rc1"))
        self.assertTrue(fires("v0.5.0rc1"))
        self.assertTrue(fires("v0.5.0"))

    def test_trusted_publishing_and_three_os_smoke(self):
        self.assertIn("pypa/gh-action-pypi-publish", self.text)
        self.assertIn("https://test.pypi.org/legacy/", self.text)
        for os_name in ("ubuntu-latest", "windows-latest", "macos-latest"):
            self.assertIn(os_name, self.text)
        self.assertIn("-m tokenme selfcheck", self.text)
        self.assertNotIn("password:", self.text)       # no API token, OIDC only


if __name__ == "__main__":
    unittest.main()
