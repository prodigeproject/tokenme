#!/usr/bin/env python3
"""Build the frozen token-calibration corpus (P1-5) in tests/fixtures/tokcal/.

    python benchmark/calibration/build_corpus.py [--seed N]

Writes fit.jsonl and heldout.jsonl, one sample per line:
    {"id", "kind", "group", "source", "text"}
kind is one of prose, code, log, json. Samples are 200-1400 character chunks
cut at line boundaries.

The split is by group (a file, a synthetic generator, or every artifact of
one benchmark case), so no group contributes to both sets, and duplicate
chunks are dropped: held-out is 30 samples per class, fit up to 50 per class. Every
source is this repository's own text or a generator in this file. Nothing
comes from a third-party tool's source, prompts or messages: the benchmark
arms that imitated other tools (caveman, ponytail, rtk) are skipped, and any
chunk naming one of them is dropped. Absolute paths, e-mails and key shapes
are redacted with benchmark/redact.py, and a chunk that still trips its leak
check is dropped.

The corpus is frozen: rebuilding changes it only if the repository's text
changed. calibrate.py reads it; tests read the committed copy. Dev tool only,
not imported by the runtime package.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "tests" / "fixtures" / "tokcal"
sys.path.insert(0, str(ROOT / "benchmark"))
import redact  # noqa: E402  (sibling dev tool, stdlib only)

KINDS = ("prose", "code", "log", "json")
HELDOUT_PER_KIND = 30
FIT_PER_KIND = 50
MIN_CHARS, MAX_CHARS = 200, 1400
PER_SOURCE = 4          # chunks kept per source, spread over the file
BANNED = ("rtk", "caveman", "ponytail", "token-optimizer", "token_optimizer")
SKIP_ARMS = ("caveman", "ponytail", "rtk")


def rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()


def group_of(sid: str) -> str:
    """Split unit. Benchmark run artifacts of one case (every arm and run
    family) form one group, so near-identical prompts and logs of a case can
    never land in both fit and held-out."""
    parts = sid.split("/")
    if sid.startswith("tests/fixtures/codex/"):
        return "case:" + parts[-1].rsplit(".", 1)[0].split("__")[-1]
    if "/runs" in sid and len(parts) > 2:
        parent = [x for x in parts[:-1] if x != "workspace"][-1]
        return "case:" + parent
    return sid


def files(*globs, exclude=()):
    out = []
    for g in globs:
        for p in sorted(ROOT.glob(g)):
            r = rel(p)
            if not p.is_file() or any(x in r for x in exclude):
                continue
            if any(f"/{a}/" in f"/{r}" for a in SKIP_ARMS):
                continue
            out.append(p)
    return out


def read(p: Path) -> str:
    raw = p.read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    return raw.decode("utf-8", errors="replace").lstrip("﻿")


def chunks(text: str, rng: random.Random):
    """Line-boundary chunks of MIN..MAX chars; over-long lines are cut."""
    lines = []
    for line in text.replace("\r\n", "\n").split("\n"):
        while len(line) > MAX_CHARS:
            lines.append(line[:MAX_CHARS - 200])
            line = line[MAX_CHARS - 200:]
        lines.append(line)
    out, cur, target = [], [], rng.randint(MIN_CHARS, MAX_CHARS)
    size = 0
    for line in lines:
        if size + len(line) + 1 > MAX_CHARS and cur:
            out.append("\n".join(cur))
            cur, size, target = [], 0, rng.randint(MIN_CHARS, MAX_CHARS)
        cur.append(line)
        size += len(line) + 1
        if size >= target:
            out.append("\n".join(cur))
            cur, size, target = [], 0, rng.randint(MIN_CHARS, MAX_CHARS)
    if cur:
        out.append("\n".join(cur))
    return [c.strip("\n") for c in out if len(c.strip()) >= MIN_CHARS]


def prose_ok(c: str) -> bool:
    lines = [ln for ln in c.split("\n") if ln.strip()]
    if "```" in c or not lines:
        return False
    table = sum(1 for ln in lines if ln.lstrip().startswith("|"))
    return table / len(lines) < 0.3


def clean(c: str):
    c = redact.Redactor().text(c)
    if redact.scan_text(c):
        return None
    low = c.lower()
    if any(b in low for b in BANNED):
        return None
    return c


# --- synthetic logs (written for this corpus) ------------------------------

def _ts(rng, i):
    return "2026-%02d-%02dT%02d:%02d:%02d.%03dZ" % (
        rng.randint(1, 12), rng.randint(1, 28), rng.randint(0, 23),
        (i // 60) % 60, i % 60, rng.randint(0, 999))


WORDS = ("cache", "session", "ledger", "invoice", "worker", "router", "parser",
         "upload", "billing", "queue", "socket", "config", "report", "schema")


def gen_service(rng):
    lv = ("INFO", "INFO", "INFO", "DEBUG", "WARN", "ERROR")
    out = []
    for i in range(rng.randint(30, 60)):
        w = rng.choice(WORDS)
        out.append("%s %-5s [%s-%d] %s.%s: %s id=%d took=%dms" % (
            _ts(rng, i), rng.choice(lv), rng.choice(WORDS), rng.randint(1, 8), w,
            rng.choice(WORDS), rng.choice(("started", "completed request",
                                            "retrying after timeout", "flushed",
                                            "rejected payload: missing field")),
            rng.randint(1000, 99999), rng.randint(1, 4000)))
    return "\n".join(out)


def gen_pytest(rng):
    out = ["============================= test session starts =============================",
           "platform linux -- Python 3.%d.%d, pytest-8.%d.0, pluggy-1.5.0" % (
               rng.randint(8, 13), rng.randint(0, 9), rng.randint(0, 3)),
           "rootdir: /work/app", "collected %d items" % rng.randint(20, 200), ""]
    for _ in range(rng.randint(10, 25)):
        mod, fn = rng.choice(WORDS), rng.choice(WORDS)
        res = rng.choice(("PASSED", "PASSED", "PASSED", "FAILED", "SKIPPED"))
        out.append("tests/test_%s.py::test_%s_%s %s [%3d%%]" % (
            mod, fn, rng.choice(WORDS), res, rng.randint(1, 100)))
    out += ["", "=================================== FAILURES ===================================",
            "____________________ test_%s_total ____________________" % rng.choice(WORDS),
            "", "    def test_total():", "        result = compute(%d, %d)" % (
                rng.randint(1, 99), rng.randint(1, 99)),
            ">       assert result == %d" % rng.randint(100, 999),
            "E       assert %d == %d" % (rng.randint(100, 999), rng.randint(100, 999)),
            "", "tests/test_%s.py:%d: AssertionError" % (rng.choice(WORDS), rng.randint(5, 300)),
            "=========================== short test summary info ============================",
            "FAILED tests/test_%s.py::test_total - assert %d == %d" % (
                rng.choice(WORDS), rng.randint(1, 9), rng.randint(1, 9)),
            "==================== 1 failed, %d passed in %.2fs ====================" % (
                rng.randint(10, 300), rng.random() * 20)]
    return "\n".join(out)


def gen_cargo(rng):
    out = ["   Compiling %s v0.%d.%d (/work/%s)" % (w, rng.randint(0, 9), rng.randint(0, 20), w)
           for w in rng.sample(WORDS, 5)]
    out.append("    Finished test [unoptimized + debuginfo] target(s) in %.2fs" % (rng.random() * 40))
    out.append("     Running unittests src/lib.rs (target/debug/deps/app-%016x)" % rng.getrandbits(64))
    n = rng.randint(10, 30)
    out.append("running %d tests" % n)
    for _ in range(n):
        out.append("test %s::tests::%s_%s ... %s" % (
            rng.choice(WORDS), rng.choice(WORDS), rng.choice(WORDS),
            rng.choice(("ok", "ok", "ok", "FAILED", "ignored"))))
    out.append("test result: FAILED. %d passed; 1 failed; 0 ignored; 0 measured; "
               "0 filtered out; finished in %.2fs" % (n - 1, rng.random()))
    return "\n".join(out)


def gen_npm(rng):
    out = ["> app@1.%d.0 build" % rng.randint(0, 9), "> tsc -p tsconfig.json && vite build", ""]
    for _ in range(rng.randint(4, 10)):
        out.append("src/%s/%s.ts(%d,%d): error TS%d: Property '%s' does not exist on type '%s'." % (
            rng.choice(WORDS), rng.choice(WORDS), rng.randint(1, 400), rng.randint(1, 80),
            rng.randint(2000, 2999), rng.choice(WORDS), rng.choice(WORDS).title()))
    out.append("")
    out += ["npm WARN deprecated %s@%d.%d.%d: use %s instead" % (
        rng.choice(WORDS), rng.randint(0, 9), rng.randint(0, 9), rng.randint(0, 9),
        rng.choice(WORDS)) for _ in range(rng.randint(2, 6))]
    out += ["npm ERR! code ELIFECYCLE", "npm ERR! errno 2",
            "npm ERR! app@1.0.0 build: `tsc -p tsconfig.json && vite build`",
            "npm ERR! Exit status 2"]
    return "\n".join(out)


def gen_traceback(rng):
    out = ["Traceback (most recent call last):"]
    for _ in range(rng.randint(3, 9)):
        out.append('  File "/work/app/%s/%s.py", line %d, in %s' % (
            rng.choice(WORDS), rng.choice(WORDS), rng.randint(1, 900), rng.choice(WORDS)))
        out.append("    %s = self.%s(%s, timeout=%d)" % (
            rng.choice(WORDS), rng.choice(WORDS), rng.choice(WORDS), rng.randint(1, 60)))
    out.append("%s: %s %r not found in %s" % (
        rng.choice(("KeyError", "ValueError", "FileNotFoundError", "TypeError")),
        rng.choice(WORDS), rng.choice(WORDS), rng.choice(WORDS)))
    return "\n".join(out)


def gen_listing(rng):
    out = ["total %d" % rng.randint(10, 900)]
    for _ in range(rng.randint(15, 40)):
        out.append("%s 1 dev staff %8d %s %2d %02d:%02d %s.%s" % (
            rng.choice(("-rw-r--r--", "drwxr-xr-x", "-rwxr-xr-x")), rng.randint(0, 900000),
            rng.choice(("Jan", "Mar", "Jun", "Oct", "Nov")), rng.randint(1, 28),
            rng.randint(0, 23), rng.randint(0, 59), rng.choice(WORDS),
            rng.choice(("py", "json", "md", "txt", "lock", "ts"))))
    return "\n".join(out)


def gen_gitstatus(rng):
    out = ["On branch feature/%s-%s" % (rng.choice(WORDS), rng.choice(WORDS)),
           "Your branch is ahead of 'origin/main' by %d commits." % rng.randint(1, 9),
           "", "Changes not staged for commit:",
           '  (use "git add <file>..." to update what will be committed)']
    for _ in range(rng.randint(3, 12)):
        out.append("\tmodified:   src/%s/%s.py" % (rng.choice(WORDS), rng.choice(WORDS)))
    out += ["", "Untracked files:"]
    out += ["\t%s/%s_%d.json" % (rng.choice(WORDS), rng.choice(WORDS), rng.randint(1, 99))
            for _ in range(rng.randint(2, 8))]
    return "\n".join(out)


def gen_build(rng):
    out = []
    for i in range(rng.randint(20, 40)):
        out.append("#%d [%d/%d] %s %s" % (
            rng.randint(1, 30), i + 1, 40, rng.choice(("RUN", "COPY", "CACHED", "DONE")),
            rng.choice(("pip install --no-cache-dir -r requirements.txt",
                        "apt-get update && apt-get install -y curl",
                        "COPY . /app", "%.1fs" % (rng.random() * 30),
                        "sha256:%064x" % rng.getrandbits(256)))))
    return "\n".join(out)


SYNTH = {"service": gen_service, "pytest": gen_pytest, "cargo": gen_cargo,
         "npm": gen_npm, "traceback": gen_traceback, "listing": gen_listing,
         "gitstatus": gen_gitstatus, "build": gen_build}


def git(*args):
    try:
        p = subprocess.run(["git", *args], cwd=str(ROOT), capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError):
        return ""
    return p.stdout


def sources():
    """{kind: [(source_id, text)]}."""
    out = {k: [] for k in KINDS}
    for p in files("README.md", "CHANGELOG.md", "CLAIMS.md", "docs/*.md",
                   "skills/**/*.md", "benchmark/*.md", "benchmark/**/*.md",
                   "benchmark/bench_inputs/verbose_prose.txt",
                   exclude=("tests/fixtures",)):
        out["prose"].append((rel(p), read(p)))
    for p in files("tokenme/*.py", "tokenme/hooks/*.py", "scripts/*.py",
                   "benchmark/*.py", "benchmark/**/*.py", "tests/*.py",
                   "bin/tokenme", "bin/tokenme.ps1", "hooks/*.py",
                   exclude=("_cleanroom", "workspace", "tokcal", "mechanism_template")):
        out["code"].append((rel(p), read(p)))
    for i, sha in enumerate(git("log", "--format=%H", "-n", "12").split()):
        out["code"].append(("git:show:%d" % i, git("show", "--format=", sha)))
    for p in files("benchmark/**/stderr.log", "benchmark/audit_10_case/runner.out.log",
                   "benchmark/bench_inputs/cargo_test_output.txt"):
        out["log"].append((rel(p), read(p)))
    out["log"].append(("git:log-stat", git("log", "--stat", "-n", "25")))
    for name, gen in SYNTH.items():
        r = random.Random("synth:" + name)
        out["log"].append(("synth:" + name, "\n".join(gen(r) for _ in range(6))))
    for p in files("tests/fixtures/payloads/*.json", "tests/fixtures/transcripts/*.jsonl",
                   "tests/fixtures/codex/*.jsonl", "tests/fixtures/host/**/*.json",
                   "tokenme/data/*.json", "benchmark/history/*.json",
                   "benchmark/evidence/*.json", "bench/*.json",
                   "benchmark/provider_total/**/usage.jsonl",
                   "benchmark/provider_total/*.json"):
        out["json"].append((rel(p), read(p)))
    return out


def build(seed: int):
    rng = random.Random(seed)
    fit, held = [], []
    seen = set()    # chunk hashes, so no text appears twice in the corpus
    for kind, srcs in sources().items():
        pool = []   # (source, [chunks])
        groups = {}
        for sid, text in srcs:
            r = random.Random("%d:%s" % (seed, sid))
            cs = [c for c in chunks(text, r) if kind != "prose" or prose_ok(c)]
            groups.setdefault(group_of(sid), []).extend(
                (sid, c) for c in (clean(c) for c in cs) if c)
        for g, cs in sorted(groups.items()):
            uniq = {}
            for sid, c in cs:
                key = hashlib.sha256(c.encode("utf-8")).hexdigest()
                if key not in seen:
                    uniq.setdefault(key, (sid, c))
            cs = list(uniq.values())
            seen.update(uniq)
            if len(cs) > PER_SOURCE:
                step = len(cs) / PER_SOURCE
                cs = [cs[int(i * step)] for i in range(PER_SOURCE)]
            if cs:
                pool.append((g, cs))
        rng.shuffle(pool)
        h, f = [], []
        for g, cs in pool:
            target = h if len(h) < HELDOUT_PER_KIND else f
            target.extend((g, sid, c) for sid, c in cs)
        if len(h) < HELDOUT_PER_KIND:
            raise SystemExit("not enough %s samples for held-out: %d" % (kind, len(h)))
        h = h[:HELDOUT_PER_KIND]
        if len(f) > FIT_PER_KIND:
            f = rng.sample(f, FIT_PER_KIND)
        for dest, rows, tag in ((held, h, "h"), (fit, f, "f")):
            for i, (g, sid, c) in enumerate(rows):
                dest.append({"id": "%s-%s-%03d" % (kind, tag, i), "kind": kind,
                             "group": g, "source": sid, "text": c})
    hs = {(r["kind"], r["group"]) for r in held}
    assert not hs & {(r["kind"], r["group"]) for r in fit}, "fit and held-out share a group"
    return fit, held


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--seed", type=int, default=20261106)
    args = ap.parse_args(argv)
    fit, held = build(args.seed)
    OUT.mkdir(parents=True, exist_ok=True)
    for name, rows in (("fit.jsonl", fit), ("heldout.jsonl", held)):
        with open(OUT / name, "w", encoding="utf-8", newline="\n") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    digest = hashlib.sha256()
    for name in ("fit.jsonl", "heldout.jsonl"):
        digest.update((OUT / name).read_bytes())
    print("fit %d, held-out %d, sha256 %s" % (len(fit), len(held), digest.hexdigest()[:16]))


if __name__ == "__main__":
    main()
