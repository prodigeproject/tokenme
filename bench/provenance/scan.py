#!/usr/bin/env python3
"""Clean-room provenance scan for the compressor (P3-2).

Reports every span of SPAN_TOKENS (12) or more consecutive code tokens that a
TokenMe source file shares with a local snapshot of another product
(token-optimizer, the rtk engine and proxy, squeez, caveman). The snapshots
are never downloaded by this script and never committed: the owner checks
them out locally at pinned commits and records the pins in
<snapshots>/SNAPSHOTS.json:

  {"rtk": {"commit": "<sha>", "licence": "BUSL-1.1", "paths": ["engine", "proxy"]}, ...}

A snapshot directory without a pin is refused unless --allow-unpinned.

Tokens are identifiers, numbers and single punctuation characters, so
whitespace, line breaks and comments' layout do not hide a copy. A shared
span is allowed only when its token text appears in allowlist.txt (reviewed
trivial spans, e.g. a standard ANSI-escape regex); every allowlist entry
carries a reason.

usage: python bench/provenance/scan.py --snapshots DIR [--target PATH ...]
           [--json FILE] [--allow-unpinned]
Exit 0: no unallowed span. 1: unallowed spans found. 2: usage error.
Stdlib only; no network.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SPAN_TOKENS = 12
TEXT_EXT = {".py", ".rs", ".go", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".sh", ".md", ".txt",
            ".toml", ".json", ".yaml", ".yml"}
DEFAULT_TARGETS = ("tokenme/compress", "tokenme/redact.py", "tokenme/cmdline.py",
                   "tokenme/coexist.py")
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+|[^\sA-Za-z0-9_]")
_SKIP_DIRS = {".git", "node_modules", "target", "__pycache__", ".venv", "venv", "dist", "build",
              "gocache", "gomodcache", "vendor"}


def tokenize(text: str):
    """(tokens, lines): code tokens and the 1-based line of each."""
    toks, lines = [], []
    line = 1
    pos = 0
    for m in _TOKEN_RE.finditer(text):
        line += text.count("\n", pos, m.start())
        pos = m.start()
        toks.append(m.group(0))
        lines.append(line)
    return toks, lines


def _key(toks) -> bytes:
    return hashlib.blake2b("\x1f".join(toks).encode("utf-8", "surrogatepass"), digest_size=8).digest()


def iter_files(path: str):
    if os.path.isfile(path):
        yield path
        return
    for dirpath, dirnames, filenames in os.walk(path):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for name in sorted(filenames):
            if os.path.splitext(name)[1].lower() in TEXT_EXT:
                yield os.path.join(dirpath, name)


def _read(path: str) -> str:
    with open(path, "rb") as fh:
        return fh.read().decode("utf-8", "replace")


def snapshot_shingles(roots, n: int = SPAN_TOKENS):
    """{shingle key: 'snapshot/relpath'} over every text file of *roots*."""
    seen = {}
    for name, root in roots:
        for path in iter_files(root):
            toks, _ = tokenize(_read(path))
            rel = name + "/" + os.path.relpath(path, root).replace(os.sep, "/")
            for i in range(len(toks) - n + 1):
                seen.setdefault(_key(toks[i:i + n]), rel)
    return seen


def load_allowlist(path: str):
    """[normalised token text] of the reviewed trivial spans."""
    out = []
    if not os.path.isfile(path):
        return out
    with open(path, encoding="utf-8") as fh:
        rows = fh.read().splitlines()
    for raw in rows:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        text = line.split("\t#", 1)[0].strip()
        out.append(" ".join(tokenize(text)[0]))
    return out


def scan(targets, seen, allow, n: int = SPAN_TOKENS):
    """[{file, line_start, line_end, tokens, source, text, allowed}] shared spans."""
    spans = []
    for target in targets:
        for path in iter_files(target):
            toks, lines = tokenize(_read(path))
            hit = [False] * len(toks)
            src = {}
            for i in range(len(toks) - n + 1):
                k = _key(toks[i:i + n])
                if k in seen:
                    for j in range(i, i + n):
                        hit[j] = True
                    src.setdefault(i, seen[k])
            i = 0
            while i < len(toks):
                if not hit[i]:
                    i += 1
                    continue
                j = i
                while j < len(toks) and hit[j]:
                    j += 1
                text = " ".join(toks[i:j])
                origin = next((src[k] for k in range(i, j) if k in src), "")
                spans.append({"file": os.path.relpath(path, ROOT).replace(os.sep, "/"),
                              "line_start": lines[i], "line_end": lines[j - 1],
                              "tokens": j - i, "source": origin, "text": text[:300],
                              "allowed": any(text in a for a in allow)})
                i = j
    return spans


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="clean-room shared-span scan")
    ap.add_argument("--snapshots", required=True, help="directory of pinned local snapshots")
    ap.add_argument("--target", action="append", help="file or directory to check (repeatable)")
    ap.add_argument("--allowlist", default=os.path.join(HERE, "allowlist.txt"))
    ap.add_argument("--json", metavar="FILE")
    ap.add_argument("--allow-unpinned", action="store_true")
    ap.add_argument("--min-tokens", type=int, default=SPAN_TOKENS)
    args = ap.parse_args(argv)
    if not os.path.isdir(args.snapshots):
        sys.stderr.write("scan: no snapshot directory %s\n" % args.snapshots)
        return 2
    pins = {}
    pin_file = os.path.join(args.snapshots, "SNAPSHOTS.json")
    if os.path.isfile(pin_file):
        with open(pin_file, encoding="utf-8") as fh:
            pins = json.load(fh)
    roots = []
    for name in sorted(os.listdir(args.snapshots)):
        path = os.path.join(args.snapshots, name)
        if not os.path.isdir(path):
            continue
        if name not in pins and not args.allow_unpinned:
            sys.stderr.write("scan: snapshot %r has no pin in SNAPSHOTS.json\n" % name)
            return 2
        roots.append((name, path))
    if not roots:
        sys.stderr.write("scan: no snapshots under %s\n" % args.snapshots)
        return 2
    targets = [t if os.path.isabs(t) else os.path.join(ROOT, t)
               for t in (args.target or DEFAULT_TARGETS)]
    seen = snapshot_shingles(roots, args.min_tokens)
    spans = scan(targets, seen, load_allowlist(args.allowlist), args.min_tokens)
    bad = [s for s in spans if not s["allowed"]]
    report = {"snapshots": {n: pins.get(n, "UNPINNED") for n, _ in roots},
              "min_tokens": args.min_tokens, "spans": spans, "unallowed": len(bad)}
    if args.json:
        with open(args.json, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(report, fh, indent=1)
            fh.write("\n")
    for s in bad:
        sys.stdout.write("%s:%d-%d %d tokens shared with %s: %s\n" % (
            s["file"], s["line_start"], s["line_end"], s["tokens"], s["source"], s["text"][:120]))
    sys.stdout.write("scan: %d shared span(s) of %d+ tokens, %d outside the allowlist\n"
                     % (len(spans), args.min_tokens, len(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
