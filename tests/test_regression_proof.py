"""P0-1: self-test of scripts/regression_proof.py on synthetic trees.

A vacuous @regression test (passes on the old tree too) must fail the job, and
so must one that fails on the old tree only by ImportError ('not proven').
Run: python -m unittest discover -s tests
"""
from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "regression_proof.py"

_SUPPORT = (ROOT / "tests" / "_support.py").read_text(encoding="utf-8")

_PKG_NEW = textwrap.dedent('''
    def clamp(x):
        return max(0, min(10, x))

    def helper():
        return 1
''')
_PKG_OLD = textwrap.dedent('''
    def clamp(x):
        return x          # the bug: no clamping
''')
_HEAD = {
    "proven": '''
        @regression("TM-90")
        def test_clamps(self):
            self.assertEqual(fakepkg.clamp(99), 10)
    ''',
    "vacuous": '''
        @regression("TM-91")
        def test_vacuous(self):
            self.assertEqual(fakepkg.clamp(5), 5)
    ''',
    "import": '''
        @regression("TM-92")
        def test_new_api(self):
            from fakepkg import helper
            self.assertEqual(helper(), 1)
    ''',
    "attr": '''
        @regression("TM-93")
        def test_new_attr(self):
            self.assertEqual(fakepkg.helper(), 1)
    ''',
    "untagged": '''
        def test_tm94_untagged_vacuous(self):
            self.assertEqual(fakepkg.clamp(5), 5)
    ''',
}


def _test_module(*kinds):
    body = "".join(textwrap.indent(textwrap.dedent(_HEAD[k]), "    ") for k in kinds)
    return ("import unittest\nimport fakepkg\nfrom _support import regression\n\n\n"
            "class T(unittest.TestCase):\n" + body)


class TestRegressionProof(unittest.TestCase):

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-rp-"))

    def tearDown(self):
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def build(self, *kinds):
        base = pathlib.Path(tempfile.mkdtemp(dir=str(self.tmp)))
        head, old = base / "head", base / "old"
        for tree, src in ((head, _PKG_NEW), (old, _PKG_OLD)):
            (tree / "fakepkg").mkdir(parents=True)
            (tree / "fakepkg" / "__init__.py").write_text(src, encoding="utf-8")
        (head / "tests").mkdir()
        (head / "tests" / "_support.py").write_text(_SUPPORT, encoding="utf-8")
        (head / "tests" / "test_fake.py").write_text(_test_module(*kinds),
                                                     encoding="utf-8")
        return head, old

    def run_job(self, *kinds, extra=()):
        head, old = self.build(*kinds)
        r = subprocess.run([sys.executable, str(SCRIPT), "--head-tree", str(head),
                            "--old-tree", str(old)] + list(extra),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           stdin=subprocess.DEVNULL, timeout=300)
        return r.returncode, r.stdout.decode("utf-8", "replace") + \
            r.stderr.decode("utf-8", "replace")

    def test_proven_test_passes_job(self):
        rc, out = self.run_job("proven")
        self.assertEqual(rc, 0, out)
        self.assertIn("proven", out)

    def test_vacuous_test_fails_job(self):
        rc, out = self.run_job("proven", "vacuous")
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"vacuous\s+TM-91")

    def test_import_error_only_is_not_proven(self):
        rc, out = self.run_job("proven", "import")
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"not proven\s+TM-92.*ImportError")

    def test_attribute_error_only_is_not_proven(self):
        rc, out = self.run_job("attr")
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"not proven\s+TM-93.*AttributeError")

    def test_untagged_tests_ignored_unless_census(self):
        rc, out = self.run_job("proven", "untagged")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("TM-94", out)
        rc, out = self.run_job("proven", "untagged", extra=["--census"])
        self.assertEqual(rc, 0, out)          # census only reports
        self.assertRegex(out, r"vacuous\s+TM-94")

    def test_regression_decorator_rejects_bad_ids(self):
        sys.path.insert(0, str(ROOT / "tests"))
        from _support import regression
        with self.assertRaises(ValueError):
            regression("14")


if __name__ == "__main__":
    unittest.main()
