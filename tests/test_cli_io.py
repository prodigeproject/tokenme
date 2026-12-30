"""P0-2: UTF-8-safe I/O, encoding cleanup and the CLI exit-code contract.

Regression ids: TM-09 (BOM/mojibake), TM-10 (Windows piped stdout/stdin),
TM-24 (tracebacks instead of one-line errors), TM-28 (UTF-16/BOM provider logs).
Run: python -m unittest discover -s tests
"""
import contextlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures" / "io"
sys.path.insert(0, str(ROOT))

from tokenme import _io, cli, layer4, provider, quality  # noqa: E402
from _support import without_cache_notice  # noqa: E402

EMOJI = "\U0001F4DD"
_HOME = None


def setUpModule():
    global _HOME
    _HOME = tempfile.mkdtemp(prefix="tokenme-io-")
    os.environ["TOKENME_HOME"] = _HOME


def tearDownModule():
    shutil.rmtree(_HOME, ignore_errors=True)


def _run(*args, stdin=None):
    """Run `python -m tokenme ...` with pipes and no encoding overrides."""
    env = dict(os.environ)
    env.pop("PYTHONIOENCODING", None)
    env.pop("PYTHONUTF8", None)
    env["TOKENME_HOME"] = _HOME
    env["PYTHONPATH"] = str(ROOT)
    return subprocess.run(
        [sys.executable, "-m", "tokenme"] + list(args),
        input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=str(ROOT), env=env, timeout=120)


def _main(argv, stdin_text=None):
    """In-process cli.main with captured stdout/stderr."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


class TestReadInput(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tokenme-io-read-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, data):
        p = os.path.join(self.tmp, "in.txt")
        with open(p, "wb") as f:
            f.write(data)
        return p

    def test_utf8_plain(self):
        text, enc, bad = _io.read_input(self._write(("a " + EMOJI).encode("utf-8")))
        self.assertEqual((text, enc, bad), ("a " + EMOJI, "utf-8", False))

    def test_utf8_bom_stripped(self):
        text, enc, bad = _io.read_input(self._write(b"\xef\xbb\xbfhi"))
        self.assertEqual((text, enc, bad), ("hi", "utf-8", False))

    def test_utf16_le_and_be(self):
        for bom, codec in ((b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
            p = self._write(bom + ("x\r\n" + EMOJI).encode(codec))
            text, enc, bad = _io.read_input(p)
            self.assertEqual((text, enc, bad), ("x\n" + EMOJI, codec, False))

    def test_invalid_bytes_replaced_not_raised(self):
        text, enc, bad = _io.read_input(self._write(b"ok \xff\xfd end"))
        self.assertTrue(bad)
        self.assertIn("\ufffd", text)
        self.assertEqual(enc, "utf-8")

    def test_crlf_normalised(self):
        text, _, _ = _io.read_input(self._write(b"a\r\nb\rc\n"))
        self.assertEqual(text, "a\nb\nc\n")

    def test_missing_file_raises_oserror(self):
        with self.assertRaises(OSError):
            _io.read_input(os.path.join(self.tmp, "missing.txt"))

    def test_configure_stdio_tolerates_non_textio(self):
        with contextlib.redirect_stdout(io.StringIO()):
            _io.configure_stdio()  # must not raise


class TestTM10PipedUnicode(unittest.TestCase):
    """TM-10: piped stdout must not crash on non-cp1252 text; stdin is UTF-8."""

    def test_tm10_quality_emoji_diff_piped_stdout(self):
        r = _run("quality", "--diff", str(FIX / "emoji.diff"))
        stderr = r.stderr.decode("utf-8", "replace")
        self.assertEqual(r.returncode, 1, stderr)
        self.assertNotIn("UnicodeEncodeError", stderr)
        self.assertNotIn("Traceback", stderr)
        self.assertIn(EMOJI.encode("utf-8"), r.stdout)
        self.assertIn(b"[validation]", r.stdout)

    def test_tm10_stdin_emoji_roundtrips_into_json(self):
        data = (FIX / "emoji.diff").read_bytes()
        r = _run("quality", "--diff", "-", "--json", stdin=data)
        self.assertEqual(r.returncode, 1, r.stderr.decode("utf-8", "replace"))
        # byte-identical: the emoji's UTF-8 bytes appear unescaped in the JSON
        self.assertIn(EMOJI.encode("utf-8"), r.stdout)
        result = json.loads(r.stdout.decode("utf-8"))
        texts = [f["text"] for f in result["findings"] if f["category"] == "validation"]
        self.assertTrue(any(EMOJI in s for s in texts), texts)

    def test_tm10_count_stdin_utf8(self):
        r = _run("count", "-", stdin=("caf\u00e9 " + EMOJI).encode("utf-8"))
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        self.assertEqual(without_cache_notice(r.stderr), b"")


class TestTM24ExitCodes(unittest.TestCase):
    """TM-24: one-line errors and a documented exit-code contract."""

    def test_tm24_missing_file_exit2_one_line(self):
        r = _run("count", "does-not-exist.txt")
        stderr = r.stderr.decode("utf-8", "replace")
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("Traceback", stderr)
        lines = stderr.splitlines()
        self.assertEqual(len(lines), 1, stderr)
        self.assertTrue(lines[0].startswith("tokenme: error: "), lines[0])
        self.assertIn("does-not-exist.txt", lines[0])

    def test_tm24_usage_error_exit2_one_line(self):
        rc = None
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            try:
                cli.main(["count"])
            except SystemExit as exc:
                rc = exc.code
        self.assertEqual(rc, 2)
        lines = err.getvalue().splitlines()
        self.assertEqual(len(lines), 1, err.getvalue())
        self.assertTrue(lines[0].startswith("tokenme: error: "))

    def test_tm24_invalid_value_exit2(self):
        rc, _, err = _main(["provider-usage", str(FIX / "emoji.diff"),
                            "--format", "codex-jsonl"])
        self.assertEqual(rc, 0)  # parses (0 turns), only warns
        self.assertIn("no turns parsed", err)
        with mock.patch.object(cli.provider, "parse_codex_jsonl",
                               side_effect=ValueError("bad value")):
            rc, _, err = _main(["provider-usage", str(FIX / "codex_usage_utf8.jsonl")])
        self.assertEqual(rc, 2)
        self.assertEqual(err.strip(), "tokenme: error: bad value")

    def test_tm24_quality_without_inputs_exit2(self):
        rc, _, err = _main(["quality"])
        self.assertEqual(rc, 2)
        self.assertTrue(err.startswith("tokenme: error: "))

    def test_tm24_internal_error_exit3_no_traceback(self):
        with mock.patch.object(cli.estimate, "count",
                               side_effect=RuntimeError("boom")):
            rc, _, err = _main(["count", str(FIX / "emoji.diff")])
        self.assertEqual(rc, 3)
        self.assertNotIn("Traceback", err)
        self.assertEqual(len(err.splitlines()), 1, err)
        self.assertIn("internal error: RuntimeError: boom", err)

    def test_tm24_internal_error_debug_shows_traceback(self):
        for argv in (["--debug", "count", str(FIX / "emoji.diff")],
                     ["count", str(FIX / "emoji.diff"), "--debug"]):
            with mock.patch.object(cli.estimate, "count",
                                   side_effect=RuntimeError("boom")):
                rc, _, err = _main(argv)
            self.assertEqual(rc, 3, argv)
            self.assertIn("Traceback", err)

    def test_tm24_ok_and_risk_codes(self):
        rc, out, _ = _main(["count", str(FIX / "codex_usage_utf8.jsonl")])
        self.assertEqual(rc, 0)
        self.assertIn("tokens", out)
        rc, _, _ = _main(["quality", "--diff", str(FIX / "emoji.diff")])
        self.assertEqual(rc, 1)


class TestTM28ProviderEncodings(unittest.TestCase):
    """TM-28: UTF-16LE and BOM-prefixed Codex logs parse like UTF-8."""

    def _parse(self, name):
        text, _, _ = _io.read_input(str(FIX / name))
        return provider.parse_codex_jsonl(text)

    def test_tm28_utf16le_matches_utf8(self):
        ref = self._parse("codex_usage_utf8.jsonl")
        self.assertEqual(ref["turns"], 2)
        self.assertEqual(ref["total_tokens"], 1610)
        for name in ("codex_usage_utf16le.jsonl", "codex_usage_utf8_bom.jsonl"):
            self.assertEqual(self._parse(name), ref, name)

    def test_tm28_cli_json_identical(self):
        a = _run("provider-usage", str(FIX / "codex_usage_utf8.jsonl"), "--json")
        b = _run("provider-usage", str(FIX / "codex_usage_utf16le.jsonl"), "--json")
        self.assertEqual(a.returncode, 0, a.stderr)
        self.assertEqual(b.returncode, 0, b.stderr)
        self.assertEqual(json.loads(a.stdout.decode("utf-8")),
                         json.loads(b.stdout.decode("utf-8")))
        self.assertEqual(b.stderr, b"")

    def test_tm28_bytes_input_and_per_line_bom(self):
        raw = (FIX / "codex_usage_utf16le.jsonl").read_bytes()
        self.assertEqual(provider.parse_codex_jsonl_ledger(raw)["turns"], 2)
        line = '\ufeff{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}'
        usage = provider.parse_codex_jsonl(line)
        self.assertEqual((usage["turns"], usage["malformed_lines"]), (1, 0))

    def test_tm28_zero_turns_warns(self):
        usage = self._parse("not_codex.jsonl")
        self.assertEqual(usage["turns"], 0)
        self.assertTrue(any("no turns parsed" in w
                            for w in usage["ledger"]["warnings"]))
        r = _run("provider-usage", str(FIX / "not_codex.jsonl"))
        self.assertEqual(r.returncode, 0)
        self.assertIn(b"no turns parsed", r.stderr)

    def test_tm28_empty_input_no_warning(self):
        self.assertEqual(provider.parse_codex_jsonl("")["ledger"]["warnings"], [])
        self.assertEqual(provider.parse_codex_jsonl("\n\n")["ledger"]["warnings"], [])


# mojibake markers: UTF-8 bytes of common punctuation re-read as cp1252
_MOJIBAKE = ("\u00e2\u20ac", "\u00e2\u2020", "\u00e2\u201d", "\u00c3\u2014",
             "\u00c3\u00a9", "\u00ef\u00bb\u00bf")


def lint_source(paths):
    """Return [(path, problem)] for BOMs, invalid UTF-8 or mojibake."""
    problems = []
    for p in paths:
        data = p.read_bytes()
        if data.startswith(b"\xef\xbb\xbf"):
            problems.append((p, "BOM"))
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            problems.append((p, "invalid utf-8"))
            continue
        for marker in _MOJIBAKE:
            if marker in text:
                problems.append((p, "mojibake %r" % marker))
    return problems


class TestTM09Encoding(unittest.TestCase):
    """TM-09: no BOM/mojibake in sources; en-dash checkpoint bullets parse."""

    def test_tm09_lint_source_clean(self):
        paths = sorted((ROOT / "tokenme").glob("*.py"))
        paths += sorted((ROOT / "tests").glob("*.py"))
        self.assertTrue(paths)
        self.assertEqual(lint_source(paths), [])

    def test_tm09_lint_source_detects_problems(self):
        tmp = tempfile.mkdtemp(prefix="tokenme-lint-")
        try:
            bad = pathlib.Path(tmp) / "bad.py"
            bad.write_bytes(b"\xef\xbb\xbf# \xc3\xa2\xe2\x82\xac\xe2\x80\x9d\n")
            kinds = [k for _, k in lint_source([bad])]
            self.assertIn("BOM", kinds)
            self.assertTrue(any(k.startswith("mojibake") for k in kinds))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_tm09_quality_and_layer4_are_ascii(self):
        for name in ("quality.py", "layer4.py"):
            data = (ROOT / "tokenme" / name).read_bytes()
            self.assertTrue(all(b < 128 for b in data), name)

    def test_tm09_en_dash_checkpoint(self):
        block = ("CHECKPOINT\n\u2013 Goal: ship P0\n\u2013 Done:\n  \u2013 fix io\n"
                 "\u2013 Open files: a.py, b.py\n\u2013 Next step: run tests")
        parsed = layer4.parse_checkpoint(block)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["goal"], "ship P0")
        self.assertEqual(parsed["next_step"], "run tests")
        self.assertEqual(parsed["done"], ["fix io"])
        self.assertEqual(parsed["files"], ["a.py", "b.py"])

    def test_tm09_star_bullets_and_empty_values(self):
        block = "CHECKPOINT\n* Goal: g\n* Decisions:\n  * use utf-8\n* Next step: n"
        parsed = layer4.parse_checkpoint(block)
        self.assertEqual(parsed["decisions"], ["use utf-8"])
        self.assertEqual(parsed["next_step"], "n")

    def test_tm09_generate_parse_roundtrip_lists(self):
        ckpt = layer4.generate_checkpoint(
            goal="G", done=["a", "b"], files=["x.py"], decisions=[], next_step="N")
        parsed = layer4.parse_checkpoint(ckpt)
        self.assertEqual(parsed["done"], ["a", "b"])
        self.assertEqual(parsed["decisions"], [])  # "(none)" placeholder dropped

    def test_tm09_findings_use_ascii_arrow(self):
        diff = "@@\n-    if retries < 10:\n+    if retries < 100:\n"
        r = quality.scan_diff(diff)
        text = json.dumps(r, ensure_ascii=False)
        if "numeric bound" in text:
            self.assertIn("->", text)
        self.assertNotIn("\u00e2", text)


if __name__ == "__main__":
    unittest.main()
