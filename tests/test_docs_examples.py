"""Every fenced `tokenme ...` example in the docs runs (P0-7, TM-24).

Each command found in a fenced block of README.md, docs/*.md, examples/*.md
or skills/**/*.md runs as [sys.executable, "-m", "tokenme", ...] in a copy of
tests/fixtures/docs/, with TOKENME_HOME and HOME sandboxed. It must exit 0,
or 1 for `quality` (risk found, docs/exit-codes.md), or the code named by a
trailing `# exit N` comment; and it must never print a traceback.

Piped examples (`git diff | tokenme quality --diff -`) get
tests/fixtures/docs/change.diff on stdin after `git diff`, and stdin.txt
after anything else. Backslash continuations are joined; `# ...` comments,
`|| ...`, `&& ...` and `; ...` tails are dropped.
"""
from __future__ import annotations

import glob
import os
import re
import shlex
import shutil
import tempfile
import unittest

from _support import ROOT, run_cli

FIXTURES = ROOT / "tests" / "fixtures" / "docs"
DOC_GLOBS = ("README.md", "docs/*.md", "examples/*.md", "skills/**/*.md")
NON_SHELL = {"text", "json", "jsonl", "yaml", "yml", "toml", "html", "diff", "csv",
             "python", "py"}
FENCE = re.compile(r"^\s{0,3}(```|~~~)\s*([\w+-]*)")
_START = re.compile(r"^(?:python3?\s+-m\s+)?tokenme\s+(?P<args>.*)$")
_EXIT_NOTE = re.compile(r"#\s*exits?\s+(?P<code>[0-3])\b")
# exit codes a command may document by itself (docs/exit-codes.md)
_DOCUMENTED = {"quality": {0, 1}, "doctor": {0, 1}}


def doc_files():
    out = []
    for pat in DOC_GLOBS:
        out.extend(sorted(glob.glob(str(ROOT / pat), recursive=True)))
    return out


def _split_unquoted(line, seps):
    """Split `line` on any of `seps` outside quotes; returns the pieces."""
    pieces, cur, quote, i = [], [], None, 0
    while i < len(line):
        ch = line[i]
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            cur.append(ch)
            i += 1
            continue
        hit = next((s for s in seps if line.startswith(s, i)), None)
        if hit:
            pieces.append(("".join(cur), hit))
            cur = []
            i += len(hit)
            continue
        cur.append(ch)
        i += 1
    pieces.append(("".join(cur), None))
    return pieces


def fenced_commands(path):
    """Yield (line_no, args, stdin_name, allowed_codes) for one doc file."""
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    in_fence, lang, buf, start = False, "", "", 0
    for no, raw in enumerate(lines, 1):
        m = FENCE.match(raw)
        if m:
            in_fence, lang = (not in_fence), m.group(2).lower()
            buf = ""
            continue
        if not in_fence or lang in NON_SHELL:
            continue
        if buf:
            line = buf + " " + raw.strip()
        else:
            line, start = raw.strip(), no
        if line.endswith("\\") or line.endswith("`"):
            buf = line[:-1].rstrip()
            continue
        buf = ""
        note = _EXIT_NOTE.search(line)
        # cut at the first top-level ||, && or ; and drop a trailing comment
        head = _split_unquoted(line, ("||", "&&", ";"))[0][0]
        head = _split_unquoted(head, (" #",))[0][0].strip()
        stages = [p for p, _ in _split_unquoted(head, ("|",))]
        for idx, stage in enumerate(stages):
            sm = _START.match(stage.strip())
            if not sm:
                continue
            stdin = None
            if idx > 0:
                stdin = ("change.diff" if stages[idx - 1].strip().startswith("git diff")
                         else "stdin.txt")
            args = shlex.split(sm.group("args"))
            allowed = {0} | _DOCUMENTED.get(args[0] if args else "", set())
            if note:
                allowed.add(int(note.group("code")))
            yield start, args, stdin, allowed


class DocsExamplesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_tm24_examples_found(self):
        found = [(p, a) for p in doc_files() for _, a, _, _ in fenced_commands(p)]
        names = {a[0] for _, a in found if a}
        # the README's own examples must be among them
        for cmd in ("count", "route", "provider-usage", "compare", "quality", "print-hooks"):
            self.assertIn(cmd, names)
        self.assertGreaterEqual(len(found), 15)

    def test_tm24_every_fenced_example_runs(self):
        for path in doc_files():
            rel = os.path.relpath(path, str(ROOT))
            for line_no, args, stdin_name, allowed in fenced_commands(path):
                with self.subTest(doc="%s:%d" % (rel, line_no), args=args):
                    work = os.path.join(self.base, "w%d" % line_no)
                    if os.path.isdir(work):
                        shutil.rmtree(work)
                    shutil.copytree(str(FIXTURES), work)
                    stdin = None
                    if stdin_name:
                        with open(os.path.join(work, stdin_name), "rb") as fh:
                            stdin = fh.read()
                    proc = run_cli(args, os.path.join(self.base, "sb%d" % line_no),
                                   stdin=stdin, cwd=work)
                    out = (proc.stdout + proc.stderr).decode("utf-8", "replace")
                    self.assertNotIn("Traceback", out)
                    self.assertIn(proc.returncode, allowed,
                                  "exit %d, output:\n%s" % (proc.returncode, out[-2000:]))


if __name__ == "__main__":
    unittest.main()
