"""P3-2 acceptance: seeded property probe over the compressor.

At least 4,000 seeded runs (TOKENME_PROBE_RUNS overrides the count) over the
synthetic fixtures, each mutated by truncation, CRLF, a BOM, invalid UTF-8,
mixing two kinds or planting a fake marker, under a random command, exit
code and host event. Every run must:
  * not crash (compress() never raises and never reports internal_error);
  * be idempotent: compress(compress(x)) == compress(x);
  * keep every non-marker output line equal to a raw line, in raw order
    (line kinds; grep regroups under 'path (n)' headers and json re-encodes,
    so they are checked by their exact verifiers instead);
  * account exactly: lines shown + lines claimed by markers == raw lines.
The markers are parsed here with this file's own regexes, not the gates'.
A digest of all outputs is identical under PYTHONHASHSEED 0, 1 and 42.
"""
from __future__ import annotations

import hashlib
import os
import random
import re
import subprocess
import sys
import tempfile
import unittest

from ._compsupport import (ROOT, cargo_output, diff_output, git_log_output, grep_output, log_output,
                           pytest_v_output, sandbox_env, users_json)

from tokenme import compress as tc  # noqa: E402

RUNS = int(os.environ.get("TOKENME_PROBE_RUNS", "4000"))

_STD = re.compile(r"^[ \t]*\[tokenme: (?:×)?(\d+) [^\]]*\]")
_RECALL = re.compile(r"^\[tokenme: recall [0-9a-f]{16} --lines A:B\]$")
_DIFF = re.compile(r"^@@ -\d+,\d+ \+\d+,\d+ @@ \[tokenme: ([^\]]*)\]")
_DIFF_PART = re.compile(r"^(?:hunk header L\d+ recounted|(\d+) unchanged context lines elided L[\d-]+)$")
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
LINE_KINDS = {"pytest", "cargo_test", "test_generic", "git_status", "git_log", "git_diff", "log",
              "generic"}

FIXTURES = [
    (pytest_v_output, ("pytest -v", "pytest -q 2>&1 | tail -40", "python -m pytest", "pytest || true")),
    (cargo_output, ("cargo test", "cargo test || true", "set +e; cargo test")),
    (git_log_output, ("git log", "git log -12", "git log | head -50")),
    (lambda: diff_output(40), ("git diff -U50", "git show HEAD")),
    (lambda: diff_output(12, crlf=True), ("git diff -U20",)),
    (grep_output, ("rg -n unwrap_or", "grep -rn unwrap_or src")),
    (lambda: log_output(200, 100), ("docker logs api", "kubectl logs pod/x")),
    (users_json, ("curl -s https://api/users", "cat users.json")),
    (lambda: "".join("step %d: processed id=%d ok\n" % (i, i * 7) for i in range(120)), ("./job.sh",)),
]


def _mutate(rng: random.Random, raw: str) -> bytes:
    op = rng.randrange(8)
    if op == 1:                                    # truncate at a line
        lines = raw.split("\n")
        raw = "\n".join(lines[:rng.randrange(1, len(lines) + 1)])
    elif op == 2:                                  # truncate mid-line
        raw = raw[:rng.randrange(1, len(raw) + 1)]
    elif op == 3:
        raw = raw.replace("\n", "\r\n")
    elif op == 4:
        raw = "﻿" + raw
    elif op == 5:                                  # mix two kinds
        other = rng.choice(FIXTURES)[0]()
        raw = raw + other if rng.random() < 0.5 else other + raw
    elif op == 6:                                  # plant a fake marker
        lines = raw.split("\n")
        k = rng.randrange(len(lines))
        lines.insert(k, rng.choice(["[tokenme: 3 lines elided L1-3]", "[tokenme: ×5 L2-9] x",
                                    "@@ -1,2 +1,2 @@ [tokenme: hunk header L1 recounted]"]))
        raw = "\n".join(lines)
    data = raw.encode("utf-8")
    if op == 7:                                    # invalid UTF-8
        k = rng.randrange(len(data) + 1)
        data = data[:k] + bytes([0xff, 0xfe, 0x80][:rng.randrange(1, 4)]) + data[k:]
    return data


def _ref_lines(text: str):
    body = text[:-1] if text.endswith("\n") else text
    raw_lines = body.split("\n")
    norm = []
    for l in raw_lines:
        l = _ANSI.sub("", l)
        if "\r" in l:
            l = l.rstrip("\r")
            if "\r" in l:
                l = l.rsplit("\r", 1)[-1]
        norm.append(l)
    return raw_lines, norm


def _claim(line: str):
    m = _STD.match(line)
    if m:
        return int(m.group(1))
    if _RECALL.match(line):
        return 0
    m = _DIFF.match(line.rstrip("\r"))
    if m:
        total = 0
        for part in m.group(1).split("; "):
            pm = _DIFF_PART.match(part)
            if not pm:
                return None
            total += int(pm.group(1)) if pm.group(1) else 1
        return total
    return None


def check_output(raw: bytes, res) -> str:
    """'' when *res* obeys the probe properties for *raw*, else a reason."""
    if res.reason.startswith("internal_error"):
        return "crash: " + res.reason
    text = raw.decode("utf-8", "surrogateescape")
    if not res.applied:
        return "" if res.text == text else "passthrough altered the text"
    if res.kind not in LINE_KINDS:
        return ""
    raw_lines, norm = _ref_lines(text)
    ref = raw_lines if res.kind == "git_diff" else norm
    out = res.text[:-1] if res.text.endswith("\n") else res.text
    j = shown = claimed = 0
    for line in out.split("\n"):
        c = _claim(line)
        if c is not None:
            claimed += c
            continue
        while j < len(ref) and ref[j] != line:
            j += 1
        if j >= len(ref):
            return "line not from raw, in order: %r" % line[:60]
        j += 1
        shown += 1
    if shown + claimed != len(ref):
        return "count mismatch: %d shown + %d claimed != %d" % (shown, claimed, len(ref))
    return ""


def run_probe(runs: int, seed: int = 20261107, home=None):
    """(failures, applied, digest) over *runs* seeded cases."""
    rng = random.Random(seed)
    home = home or tempfile.mkdtemp(prefix="tm-probe-")
    digest = hashlib.sha256()
    failures, applied = [], 0
    for i in range(runs):
        make, commands = FIXTURES[rng.randrange(len(FIXTURES))]
        raw = _mutate(rng, make())
        cmd = rng.choice(commands)
        code = rng.choice((0, 1, 101, None))
        event = rng.choice((None, "PostToolUse", "PostToolUseFailure"))
        out1, r1 = tc.compress_bytes(raw, cmd, code, host_event=event, home=home, kinds=["all"])
        why = check_output(raw, r1)
        out2, _ = tc.compress_bytes(out1, cmd, code, host_event=event, home=home, kinds=["all"])
        if not why and out2 != out1:
            why = "not idempotent"
        if why:
            failures.append((i, cmd, code, event, why))
        applied += r1.applied
        digest.update(out1)
        digest.update(b"\x00")
    return failures, applied, digest.hexdigest()


class TestPropertyProbe(unittest.TestCase):

    def test_seeded_probe(self):
        with tempfile.TemporaryDirectory() as home:
            failures, applied, _ = run_probe(RUNS, home=home)
        self.assertEqual(failures[:5], [], "%d of %d runs failed" % (len(failures), RUNS))
        self.assertGreater(applied, RUNS // 10)     # the probe exercises real compression

    def test_checker_catches_a_bad_output(self):
        raw = pytest_v_output().encode()
        res = tc.compress(raw, "pytest -v", 1, persist=False, kinds=["all"], token_counter=len)
        # a doctored result: a changed line and a wrong count
        res.applied, res.kind = True, "pytest"
        res.text = "tests/test_mod.py::test_case_999 PASSED\n[tokenme: 2 PASSED lines elided L1-2]\n"
        self.assertTrue(check_output(raw, res))

    def test_byte_identical_under_hash_seeds(self):
        # the full RUNS (>= 4,000) under each seed, the three in parallel
        code = ("import sys; sys.path[:0] = [%r, %r]\n"
                "from compress.test_property_probe import run_probe\n"
                "f, a, d = run_probe(int(sys.argv[1]))\n"
                "print(d, len(f), a)\n") % (str(ROOT), str(ROOT / "tests"))
        with tempfile.TemporaryDirectory() as base:
            procs = []
            for seed in ("0", "1", "42"):
                env = sandbox_env(os.path.join(base, seed), {"PYTHONHASHSEED": seed,
                                                             "PYTHONDONTWRITEBYTECODE": "1"})
                procs.append(subprocess.Popen([sys.executable, "-c", code, str(RUNS)],
                                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                              env=env, cwd=str(ROOT)))
            outs = []
            for proc in procs:
                out, err = proc.communicate(timeout=1800)
                self.assertEqual(proc.returncode, 0, err.decode()[-2000:])
                digest, nfail, _ = out.split()
                self.assertEqual(nfail, b"0")
                outs.append(digest)
        self.assertEqual(len(set(outs)), 1, outs)


if __name__ == "__main__":
    unittest.main()
