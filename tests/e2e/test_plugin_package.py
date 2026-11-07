"""P1-2 / TM-25: the Claude Code plugin, the wheel, and the v0.1.0 upgrade path.

  - .claude-plugin/plugin.json, marketplace.json and hooks/hooks.json validate
    against hand-written schema subsets (tests/fixtures/schema/); no
    mcpServers; the plugin hooks call tokenme/hooks/entry.py under
    ${CLAUDE_PLUGIN_ROOT}.
  - `pip wheel . --no-deps` (built from a temp copy, offline, with an
    interpreter that has setuptools) ships tokenme/hooks/entry.py,
    hooks/hooks.json and skills/tokenme/SKILL.md.
  - Upgrade: plugin over a v0.1.0 settings.json. doctor exits 1 until the
    entries it prints are removed; then 10 replayed Bash payloads record
    exactly 10 events (20 before: double registration).
  - scripts/live_smoke_claude.py through an offline mock host (plumbing only;
    the paid nightly run is the real check).
Run: python -m unittest discover -s tests
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts"))

from tokenme import __version__  # noqa: E402
from _support import find_bash, run_cli, sandbox_env  # noqa: E402
from e2e.test_hook_commands import _validate  # noqa: E402

SCHEMA = ROOT / "tests" / "fixtures" / "schema"
PLUGIN = ROOT / ".claude-plugin"
HOOKS_JSON = ROOT / "hooks" / "hooks.json"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
PY313 = r"C:\Users\Pc\AppData\Local\Programs\Python\Python313\python.exe"


def _load(p):
    return json.loads(pathlib.Path(p).read_text(encoding="utf-8"))


def _has_setuptools(python):
    try:
        r = subprocess.run([python, "-c", "import setuptools, pip"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    except OSError:
        return False
    return r.returncode == 0


def _builder():
    """An interpreter with setuptools and pip (the wheel test needs both)."""
    named = os.environ.get("TOKENME_WHEEL_PYTHON", "")
    cands = [sys.executable, shutil.which(named) if named else ""]
    if os.name == "nt":
        cands.append(PY313)
    for c in cands:
        if c and os.path.isfile(c) and _has_setuptools(c):
            return c
    return None


class TestManifests(unittest.TestCase):

    def test_plugin_json_validates(self):
        doc = _load(PLUGIN / "plugin.json")
        self.assertEqual(_validate(doc, _load(SCHEMA / "claude-plugin.subset.schema.json")), [])
        self.assertNotIn("mcpServers", doc)
        self.assertEqual(doc["name"], "tokenme")
        self.assertRegex(doc["name"], NAME_RE)
        self.assertEqual(doc["version"], __version__)
        self.assertEqual(doc["license"], "MIT")

    def test_schema_rejects_mcp_servers(self):
        doc = dict(_load(PLUGIN / "plugin.json"), mcpServers={"x": {"command": "y"}})
        self.assertTrue(_validate(doc, _load(SCHEMA / "claude-plugin.subset.schema.json")))

    def test_marketplace_json_validates(self):
        doc = _load(PLUGIN / "marketplace.json")
        self.assertEqual(_validate(doc, _load(SCHEMA / "claude-marketplace.subset.schema.json")),
                         [])
        self.assertRegex(doc["name"], NAME_RE)
        entry = doc["plugins"][0]
        self.assertEqual(entry["name"], "tokenme")
        self.assertTrue(entry["source"].startswith("./"))
        self.assertNotIn("..", entry["source"])
        self.assertTrue((ROOT / entry["source"] / ".claude-plugin" / "plugin.json").is_file())

    def test_hooks_json_validates_and_uses_plugin_root(self):
        doc = _load(HOOKS_JSON)
        self.assertEqual(_validate(doc, _load(SCHEMA / "claude-code-hooks.subset.schema.json")),
                         [])
        cmds = [h["command"] for groups in doc["hooks"].values() for g in groups
                for h in g["hooks"]]
        # 3 record-only entries + 2 policy injections (P1-7, off without TOKENME_POLICY)
        self.assertEqual(len(cmds), 5)
        for c in cmds:
            self.assertIn('"${CLAUDE_PLUGIN_ROOT}/tokenme/hooks/entry.py"', c)
            self.assertNotIn("TOKENME_DIR", c)
            self.assertNotIn("hook_record.py", c)
            self.assertTrue(c.endswith("|| true"))
            self.assertRegex(c, r"entry\.py\" (record|response|session-start|subagent-start) ")
            if "-start" in c:
                self.assertIn('[ -n \"$TOKENME_POLICY\" ]', c)
        self.assertTrue((ROOT / "tokenme" / "hooks" / "entry.py").is_file())
        self.assertTrue((ROOT / "skills" / "tokenme" / "SKILL.md").is_file())

    def test_no_codex_plugin_manifest_until_probed(self):
        # docs/host-conformance.md group 5: the Codex plugin-root variable is
        # undocumented, so Codex is wired with `print-hooks --host codex`
        self.assertFalse((ROOT / ".codex-plugin").exists())


class TestWheel(unittest.TestCase):

    def test_wheel_contains_entry_hooks_and_skill(self):
        py = _builder()
        if py is None:
            self.skipTest("no interpreter with setuptools + pip (set TOKENME_WHEEL_PYTHON)")
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-wheel-"))
        self.addCleanup(shutil.rmtree, str(tmp), True)
        src = tmp / "src"
        src.mkdir()
        for name in ("pyproject.toml", "README.md", "LICENSE"):
            shutil.copy2(str(ROOT / name), str(src / name))
        for d in ("tokenme", "hooks", "skills", ".claude-plugin"):
            shutil.copytree(str(ROOT / d), str(src / d),
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        # offline: no build isolation, no index (pip would fetch setuptools)
        proc = subprocess.run([py, "-m", "pip", "wheel", str(src), "--no-deps",
                               "--no-build-isolation", "--no-index", "-q",
                               "-w", str(tmp / "dist")],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              cwd=str(tmp), timeout=300,
                              env=dict(os.environ, PIP_NO_INPUT="1",
                                       PIP_DISABLE_PIP_VERSION_CHECK="1"))
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        wheels = list((tmp / "dist").glob("tokenme-*.whl"))
        self.assertEqual(len(wheels), 1)
        names = zipfile.ZipFile(str(wheels[0])).namelist()
        self.assertIn("tokenme/hooks/entry.py", names)
        self.assertIn("tokenme/hooks/__init__.py", names)
        for suffix in ("hooks/hooks.json", "skills/tokenme/SKILL.md",
                       ".claude-plugin/plugin.json"):
            self.assertTrue(any(n.endswith(suffix) for n in names), (suffix, names))
        self.assertFalse(any(n.endswith("hook_record.py") for n in names))


class TestUpgradeFromV010(unittest.TestCase):

    def setUp(self):
        self.bash = find_bash()
        if not self.bash:
            self.skipTest("no bash (the plugin and v0.1.0 hooks are bash commands)")
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-upgrade-"))
        self.addCleanup(shutil.rmtree, str(self.base), True)
        self.project = self.base / "project"
        self.project.mkdir()
        user = self.base / ("userprofile" if os.name == "nt" else "home")
        self.settings = user / ".claude" / "settings.json"
        self.settings.parent.mkdir(parents=True)
        from test_doctor import V010_HOOKS
        self.settings.write_text(json.dumps(
            {"hooks": V010_HOOKS, "enabledPlugins": {"tokenme@tokenme": True}}, indent=2),
            encoding="utf-8")
        self.env = sandbox_env(self.base, {"TOKENME_PYTHON": sys.executable,
                                           "TOKENME_DIR": str(ROOT)})
        # v0.1.0 commands call python3; give them one that is this interpreter
        shim = self.base / "bin"
        shim.mkdir()
        (shim / "python3").write_text('#!/bin/sh\nexec "%s" "$@"\n'
                                      % sys.executable.replace("\\", "/"), encoding="utf-8")
        os.chmod(str(shim / "python3"), 0o755)
        self.shim_dir = str(shim)

    def doctor(self):
        proc = run_cli(["doctor", "--json", "--project", str(self.project)], self.base,
                       env={"TOKENME_PYTHON": sys.executable})
        return proc.returncode, json.loads(proc.stdout.decode("utf-8"))

    def replay(self, n, session):
        """Fire every matching PostToolUse hook (plugin + settings) n times."""
        plugin = _load(HOOKS_JSON)["hooks"]["PostToolUse"]
        user = _load(self.settings).get("hooks", {}).get("PostToolUse", [])
        env = dict(self.env, CLAUDE_PLUGIN_ROOT=str(ROOT).replace("\\", "/"))
        prefix = "export PATH=\"$(cygpath -u '%s' 2>/dev/null || echo '%s'):$PATH\"; " % (
            self.shim_dir, self.shim_dir)
        for i in range(n):
            payload = json.dumps({"session_id": session, "hook_event_name": "PostToolUse",
                                  "tool_name": "Bash",
                                  "tool_input": {"command": "echo %d" % i},
                                  "tool_response": {"stdout": "out %d\n" % i, "stderr": "",
                                                    "interrupted": False,
                                                    "isImage": False}}).encode("utf-8")
            for group in plugin + user:
                if not re.fullmatch(group.get("matcher", ".*"), "Bash"):
                    continue
                for h in group["hooks"]:
                    r = subprocess.run([self.bash, "-c", prefix + h["command"]],
                                       input=payload, env=env, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, timeout=60)
                    self.assertEqual((r.returncode, r.stdout), (0, b""))
        f = pathlib.Path(self.env["TOKENME_HOME"]) / "sessions" / (session + ".jsonl")
        return len(f.read_text(encoding="utf-8").splitlines()) if f.exists() else 0

    def test_upgrade_plugin_over_v010_config(self):
        rc, rep = self.doctor()
        self.assertEqual(rc, 1)
        checks = {c["id"]: c for c in rep["checks"]}
        self.assertEqual(checks["legacy_entries"]["status"], "FAIL")
        self.assertEqual(checks["double_registration"]["status"], "WARN")
        self.assertEqual(self.replay(3, "before-upgrade"), 6)     # doubled
        # remove exactly what doctor printed, nothing else
        doc = _load(self.settings)
        for r in sorted(checks["legacy_entries"]["remediation"]["remove"],
                        key=lambda r: -r["index"]):
            self.assertEqual(os.path.normcase(r["file"]), os.path.normcase(str(self.settings)))
            self.assertEqual(doc["hooks"][r["event"]][r["index"]], r["entry"])
            del doc["hooks"][r["event"]][r["index"]]
        doc["hooks"] = {k: v for k, v in doc["hooks"].items() if v}
        self.settings.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        rc, rep = self.doctor()
        self.assertEqual(rc, 0, json.dumps(rep, indent=2))
        self.assertEqual(self.replay(10, "after-upgrade"), 10)


class TestLiveSmokeMock(unittest.TestCase):

    def test_live_smoke_plumbing_with_mock_host(self):
        bash = find_bash()
        if not bash:
            self.skipTest("no bash")
        import live_smoke_claude
        old = os.environ.get("TOKENME_MOCK_BASH")
        os.environ["TOKENME_MOCK_BASH"] = bash
        try:
            res = live_smoke_claude.run(str(ROOT), mock=str(
                ROOT / "tests" / "fixtures" / "host" / "mock_claude_smoke.py"))
        finally:
            if old is None:
                os.environ.pop("TOKENME_MOCK_BASH", None)
            else:
                os.environ["TOKENME_MOCK_BASH"] = old
        self.addCleanup(shutil.rmtree, res["tokenme_home"], True)
        self.assertTrue(res["mock"])
        self.assertEqual(res["events"], 1, res)
        self.assertTrue(res["passed"])

    def test_live_smoke_refuses_without_opt_in(self):
        import live_smoke_claude
        env = {k: v for k, v in os.environ.items() if k != live_smoke_claude.SPEND_ENV}
        from unittest import mock
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(live_smoke_claude.subprocess, "run") as spawn:
            with self.assertRaises(SystemExit):
                live_smoke_claude.run(str(ROOT))
        spawn.assert_not_called()

    def test_codex_smoke_dry_run(self):
        import live_smoke_codex
        res = live_smoke_codex.run(dry_run=True)
        for d in (res["codex_home"], res["tokenme_home"]):
            self.addCleanup(shutil.rmtree, d, True)
        self.assertIsNone(res["passed"])
        self.assertIn("PostToolUse", res["hooks_json"]["hooks"])
        self.assertEqual(os.listdir(res["codex_home"]), [])     # nothing written


if __name__ == "__main__":
    unittest.main()
