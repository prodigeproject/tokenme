"""Kind diagnostics: tsc, eslint, mypy, pyright, ruff, flake8, pylint.

ruff and mypy fixtures are real captures (tests/fixtures/compress_diag,
ruff 0.15.12 and mypy 2.0.0 on a generated 4-file package). tsc, eslint and
pyright are built from their documented formats.
"""
from __future__ import annotations

import os
import re
import unittest
from pathlib import Path

from ._compsupport import HomeMixin

from tokenme.compress import digest  # noqa: E402
from tokenme.compress.dispatch import parse_command  # noqa: E402
from tokenme.compress.kinds import diagnostics  # noqa: E402

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "compress_diag"


def _fixture(name):
    return (FIX / name).read_text(encoding="utf-8")


def tsc_plain(n=30):
    rows = ["src/mod%d.ts(%d,%d): error TS2322: Type 'string' is not assignable to type 'number'."
            % (i % 5, 10 + i, 3 + i % 7) for i in range(n)]
    return "\n".join(rows) + "\n"


def tsc_pretty(n=12):
    out = []
    for i in range(n):
        out += ["src/app%d.ts:%d:7 - error TS2345: Argument of type 'number' is not assignable "
                "to parameter of type 'string'." % (i % 3, 20 + i), "",
                "%d   greet(customerRecord.identifier, %d);" % (20 + i, i),
                "                ~~~~~~~~~~~~~~~~~~~~~~~~~", ""]
    out += ["", "Found %d errors in 3 files." % n, "", "Errors  Files"]
    out += ["     %d  src/app%d.ts:%d" % (n // 3, k, 20 + k) for k in range(3)]
    return "\n".join(out) + "\n"


def eslint_stylish(files=6, per=8):
    out = [""]
    for f in range(files):
        out.append("/home/dev/web/src/component%d.jsx" % f)
        for k in range(per):
            out.append("  %d:%d  error  'React' is defined but never used  no-unused-vars"
                       % (3 + k, 8 + k))
        out.append("")
    out.append("✖ %d problems (%d errors, 0 warnings)" % (files * per, files * per))
    out.append("")
    return "\n".join(out) + "\n"


def pyright(n=20):
    out = ["/home/dev/py/app.py"]
    out += ['  /home/dev/py/app.py:%d:12 - error: "name_%d" is not defined (reportUndefinedVariable)'
            % (4 + i, i) for i in range(n)]
    out.append("%d errors, 0 warnings, 0 informations " % n)
    return "\n".join(out) + "\n"


CASES = [
    ("ruff_full", lambda: _fixture("ruff_full.txt"), "ruff check pkg"),
    ("ruff_concise", lambda: _fixture("ruff_concise.txt"), "ruff check --output-format concise pkg"),
    ("mypy", lambda: _fixture("mypy.txt"), "mypy pkg"),
    ("tsc_plain", tsc_plain, "npx tsc --noEmit"),
    ("tsc_pretty", tsc_pretty, "npx tsc --noEmit --pretty"),
    ("eslint", eslint_stylish, "npx eslint src"),
    ("pyright", pyright, "pyright"),
]


class DispatchTest(unittest.TestCase):
    def test_programs_dispatch_to_diagnostics(self):
        for cmd in ("npx tsc --noEmit", "eslint src", "python -m mypy src", "ruff check .",
                    "npm run lint", "pnpm typecheck", "yarn run type-check", "flake8",
                    "uv run pyright", "pylint pkg"):
            with self.subTest(cmd=cmd):
                self.assertEqual(parse_command(cmd).kind, "diagnostics")
        for cmd in ("ruff format .", "npm run build", "npm run dev"):
            with self.subTest(cmd=cmd):
                self.assertNotEqual(parse_command(cmd).kind, "diagnostics")


class ParseTest(unittest.TestCase):
    def test_every_format_parses_with_exact_locations(self):
        for name, make, _ in CASES:
            with self.subTest(name=name):
                raw = make()
                lines = raw[:-1].split("\n")
                parsed = diagnostics.parse(lines)
                self.assertIsNotNone(parsed, name)
                _, diags = parsed
                self.assertTrue(diags)
                for d in diags:
                    self.assertTrue(d.line.isdigit())
                    self.assertTrue(d.path)

    def test_real_ruff_counts_match_its_summary(self):
        lines = _fixture("ruff_full.txt").rstrip("\n").split("\n")
        _, diags = diagnostics.parse(lines)
        found = [l for l in lines if l.startswith("Found ")][0]
        self.assertEqual(len(diags), int(re.search(r"\d+", found).group(0)))
        concise = _fixture("ruff_concise.txt").rstrip("\n").split("\n")
        _, cdiags = diagnostics.parse(concise)
        self.assertEqual([(d.path, d.line, d.col, d.code) for d in diags],
                         [(d.path, d.line, d.col, d.code) for d in cdiags])

    def test_mypy_codes_are_split_from_the_message(self):
        _, diags = diagnostics.parse(_fixture("mypy.txt").rstrip("\n").split("\n"))
        self.assertTrue(all(d.code for d in diags))
        self.assertIn("return-value", {d.code for d in diags})

    def test_other_output_is_not_diagnostics(self):
        for raw in ("hello world\nsomething else", "src/a.ts(1,1): error TS1: x\nrandom prose line",
                    "Compiling foo v0.1.0\n"):
            with self.subTest(raw=raw[:20]):
                self.assertIsNone(diagnostics.parse(raw.split("\n")))


class CompressTest(HomeMixin, unittest.TestCase):
    def test_digest_keeps_every_location_code_and_summary(self):
        for name, make, cmd in CASES:
            with self.subTest(name=name):
                raw = make()
                res = self.run_c(raw, cmd, 1)
                if name == "mypy" and not res.applied:
                    # 13 short lines: too small for the net-win gate
                    self.assertRegex(res.reason, r"^(?:net_win|nothing_to_drop)")
                    continue
                self.assertTrue(res.applied, (name, res.reason, res.missing))
                lines = raw[:-1].split("\n")
                types, diags = diagnostics.parse(lines)
                for d in diags:
                    self.assertIn(digest._diag_pos(d), res.text)
                    if d.code:
                        self.assertIn(d.code, res.text)
                for l, t in zip(lines, types):
                    if t == "summary":
                        self.assertIn(l, res.text)
                self.assertLess(res.out_tokens, res.raw_tokens)

    def test_safe_level_drops_only_code_frames(self):
        for name, make, cmd in (CASES[0], CASES[4]):
            with self.subTest(name=name):
                raw = make()
                res = self.run_c(raw, cmd, 1, level="safe")
                self.assertTrue(res.applied, res.reason)
                lines = raw[:-1].split("\n")
                types, _ = diagnostics.parse(lines)
                shown = set(res.text.split("\n"))
                for l, t in zip(lines, types):
                    if t in ("diag", "arrow", "summary"):
                        self.assertIn(l, shown)

    def test_repeats_collapse_onto_one_line(self):
        raw = eslint_stylish(files=1, per=20)
        res = self.run_c(raw, "eslint src", 1)
        collapsed = [l for l in res.text.split("\n") if "no-unused-vars" in l]
        self.assertEqual(len(collapsed), 1)
        self.assertIn("3:8, 4:9, 5:10", collapsed[0])


if __name__ == "__main__":
    unittest.main()
