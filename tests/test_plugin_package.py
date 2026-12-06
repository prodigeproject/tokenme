"""Packaging (P1-2 / TM-25, P4-3): what the wheel ships.

The static checks always run. The wheel check builds a wheel with
setuptools' PEP 517 backend from a temp copy of the tree (no network, no
build isolation) and inspects it: every runtime module and data file is in
it, bench/, tests/ and scripts/ are not, the plugin assets ride along under
share/tokenme/, and the extracted package passes `python -m tokenme
selfcheck` on its own. It needs an interpreter with setuptools: the one in
TOKENME_WHEEL_PYTHON (the CI package job sets it), else this one; without
setuptools it skips, unless TOKENME_REQUIRE_WHEEL=1 (scripts/release_gate.py
sets it), which turns the skip into a failure. The release workflow (.github/workflows/release.yml)
refuses to publish unless this file passes.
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

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tokenme  # noqa: E402
from tokenme import defaults  # noqa: E402
from _support import ROOT, sandbox_env  # noqa: E402

PYPROJECT = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
TREE = ("pyproject.toml", "README.md", "LICENSE", "tokenme", "hooks/hooks.json",
        "skills/tokenme", ".claude-plugin")
FORBIDDEN = ("bench/", "tests/", "scripts/", "benchmark/", "docs/", "examples/")


def runtime_packages():
    out = []
    for dirpath, dirnames, filenames in os.walk(str(ROOT / "tokenme")):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        if "__init__.py" in filenames:
            out.append(os.path.relpath(dirpath, str(ROOT)).replace(os.sep, "."))
    return sorted(out)


def runtime_files():
    out = []
    for dirpath, dirnames, filenames in os.walk(str(ROOT / "tokenme")):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for name in filenames:
            if name.endswith(".py") or (name.endswith(".json")
                                        and os.path.basename(dirpath) == "data"):
                out.append(os.path.relpath(os.path.join(dirpath, name), str(ROOT))
                           .replace(os.sep, "/"))
    return sorted(out)


def _wheel_python():
    py = os.environ.get("TOKENME_WHEEL_PYTHON") or sys.executable
    py = shutil.which(py) or py
    try:
        ok = subprocess.run([py, "-c", "import setuptools"], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        ok = False
    return py if ok else None


class TestPackageConfig(unittest.TestCase):

    def test_every_runtime_package_is_listed(self):
        m = re.search(r"(?m)^packages\s*=\s*\[([^\]]*)\]", PYPROJECT)
        listed = sorted(re.findall(r'"([\w.]+)"', m.group(1)))
        self.assertEqual(listed, runtime_packages())

    def test_every_data_file_is_package_data(self):
        for rel in runtime_files():
            if rel.startswith("tokenme/data/"):
                self.assertIn('"%s"' % rel[len("tokenme/"):], PYPROJECT, rel)

    def test_versions_agree(self):
        m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', PYPROJECT)
        self.assertEqual(m.group(1), tokenme.__version__)

    def test_no_runtime_dependencies(self):
        self.assertIn("dependencies = []", PYPROJECT)
        self.assertIn('requires-python = ">=3.8"', PYPROJECT)


class TestWheelContents(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.py = _wheel_python()
        if cls.py is None:
            if os.environ.get("TOKENME_REQUIRE_WHEEL") == "1":     # the release gate
                raise AssertionError("TOKENME_REQUIRE_WHEEL=1 but no interpreter with "
                                     "setuptools (set TOKENME_WHEEL_PYTHON)")
            raise unittest.SkipTest("no interpreter with setuptools (set TOKENME_WHEEL_PYTHON)")
        cls.tmp = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-wheel-"))
        src = cls.tmp / "src"
        for rel in TREE:
            s, d = ROOT / rel, src / rel
            if s.is_dir():
                shutil.copytree(str(s), str(d), ignore=shutil.ignore_patterns(
                    "__pycache__", "*.pyc"))
            else:
                d.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(str(s), str(d))
        out = cls.tmp / "dist"
        out.mkdir()
        env = sandbox_env(cls.tmp / "env")
        env.pop("PYTHONPATH", None)
        proc = subprocess.run(
            [cls.py, "-c", "import sys; from setuptools import build_meta as b; "
                           "print(b.build_wheel(sys.argv[1]))", str(out)],
            cwd=str(src), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
            timeout=300)
        if proc.returncode != 0:
            shutil.rmtree(str(cls.tmp), True)
            raise AssertionError("wheel build failed:\n%s" % proc.stderr.decode("utf-8",
                                                                                "replace"))
        cls.wheel = out / proc.stdout.decode().strip().splitlines()[-1]
        with zipfile.ZipFile(str(cls.wheel)) as z:
            cls.names = z.namelist()
            cls.zip_text = {n: z.read(n).decode("utf-8", "replace") for n in cls.names
                            if n.endswith((".json", "METADATA", "entry_points.txt"))}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(str(cls.tmp), True)

    def test_runtime_modules_and_data_are_in_the_wheel(self):
        missing = [rel for rel in runtime_files() if rel not in self.names]
        self.assertEqual(missing, [])
        for rel in ("tokenme/defaults.py", "tokenme/_defaults_generated.py",
                    "tokenme/hooks/entry.py", "tokenme/data/offline_gate.json"):
            self.assertIn(rel, self.names)

    def test_no_dev_tooling_or_bytecode(self):
        bad = [n for n in self.names if n.startswith(FORBIDDEN) or n.endswith(".pyc")
               or "__pycache__" in n]
        self.assertEqual(bad, [])

    def test_plugin_assets_under_share(self):
        data = [n for n in self.names if ".data/data/share/tokenme/" in n]
        tails = {n.split(".data/data/share/tokenme/", 1)[1] for n in data}
        for rel in ("hooks/hooks.json", "skills/tokenme/SKILL.md",
                    ".claude-plugin/plugin.json", ".claude-plugin/marketplace.json"):
            self.assertIn(rel, tails)
        hooks = [n for n in data if n.endswith("share/tokenme/hooks/hooks.json")][0]
        # the shipped plugin hooks match the gate-driven defaults (P4-3)
        self.assertEqual(json.loads(self.zip_text[hooks]), defaults.plugin_hooks())

    def test_metadata(self):
        meta = [v for k, v in self.zip_text.items() if k.endswith("METADATA")][0]
        self.assertIn("Requires-Python: >=3.8", meta)
        deps = re.findall(r"(?m)^Requires-Dist: (.*)$", meta)
        self.assertTrue(all("tiktoken" in d and "exact" in d for d in deps), deps)
        eps = [v for k, v in self.zip_text.items() if k.endswith("entry_points.txt")][0]
        self.assertRegex(eps, r"tokenme\s*=\s*tokenme\.cli:main")

    def test_extracted_wheel_runs_selfcheck(self):
        site = self.tmp / "site"
        with zipfile.ZipFile(str(self.wheel)) as z:
            z.extractall(str(site))
        env = sandbox_env(self.tmp / "env2")
        env["PYTHONPATH"] = str(site)
        proc = subprocess.run([sys.executable, "-m", "tokenme", "selfcheck"],
                              cwd=str(self.tmp), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=env, timeout=300)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn(str(site), subprocess.run(
            [sys.executable, "-c", "import tokenme; print(tokenme.__file__)"],
            cwd=str(self.tmp), stdout=subprocess.PIPE, env=env, timeout=60)
            .stdout.decode())


if __name__ == "__main__":
    unittest.main()
