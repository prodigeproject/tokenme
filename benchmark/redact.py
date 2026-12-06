#!/usr/bin/env python3
"""Redact benchmark run artifacts before they are published (P0-8).

Raw run directories hold the Codex event stream (`usage.jsonl`) and the
runner's side files. They contain absolute paths of the machine that ran
them (user names, temp roots), the full output of every command the agent
ran inside the workspace, and could contain e-mail addresses or credentials
that a command printed. This tool writes a redacted copy; it never edits the
input in place.

  python benchmark/redact.py --out OUT_DIR PATH [PATH ...]
      Copy every text artifact under each PATH (a run directory or a file)
      to OUT_DIR/<basename of PATH>/..., redacted. `workspace/` copies are
      skipped. JSON and JSONL are rewritten structurally (every string value
      is scrubbed); other text files are scrubbed line by line.

  python benchmark/redact.py --check PATH [PATH ...]
      Scan files for leaks and exit 1 if any are found. This is the gate a
      directory must pass before it is published.

What is removed:

  - absolute paths: Windows drive paths, UNC paths (`\\\\server\\share\\...`),
    URL-encoded drive or profile paths (`C%3A%5C...`, `%2FUsers%2F...`),
    `~/...` home paths, `/home/...`, `/Users/...`, `/root`, `/tmp`,
    `/mnt/...`, git-bash `/c/Users/...`. A path inside a run
    workspace keeps its workspace-relative tail (`<workspace>/work.py`); a
    path under a user profile becomes `<abs>`; a system path keeps only its
    file name (`<abs>/powershell.exe`);
  - e-mail addresses (`<email>`);
  - key and token shapes: `sk-...`, `AKIA...`/`ASIA...`, `ghp_...` and the
    other GitHub token prefixes, `github_pat_...`, Slack `xox?-...`, Google
    `AIza...`, PEM private keys, `Bearer ...` (`<secret>`);
  - workspace content: `aggregated_output` of command_execution items is
    replaced by `<redacted workspace content: N chars, M lines>` (recompute.py
    still reads N), and MCP tool arguments/results by `<redacted mcp payload>`.
    `--keep-output` keeps command output (scrubbed) instead;
  - any literal given with `--scrub TEXT` (whole-word, case-insensitive),
    for example the local account name.

Token usage, event types, item ids, exit codes, commands and agent messages
are kept (scrubbed), so the redacted copy recomputes to the same totals.

Hash-chained ledgers (bench/ledger.py `attempts.jsonl`/`events.jsonl`, P4-4):
the input chain must verify, or the file is refused. When redaction changes
a line, the chain is rebuilt (`seq`, `prev_sha256`, `line_sha256`) and the
events' `attempts_head_sha256` anchors are mapped to the new attempts
hashes, so `bench/ledger.py verify` passes on the copy. The original-to-new
hash map is kept in `Redactor.ledgers` (bench/replicate.py publishes it as
REDACTION.json); a ledger that needs no redaction is copied byte for byte.

Exit codes: 0 ok, 1 leaks found (--check), 2 usage error. Python 3.8+,
stdlib only; does not import tokenme.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import sys

TEXT_EXTS = (".jsonl", ".json", ".md", ".txt", ".log", ".csv")
SKIP_DIRS = ("workspace", ".pytest_cache", "__pycache__")

_SEP = r"(?:\\\\|\\|/)"
_PATH_TAIL = r"[^\s\"'<>|`,;(){}\[\]]*"
WIN_PATH = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:" + _SEP + _PATH_TAIL)
POSIX_PATH = re.compile(
    r"(?<![\w.~-])/(?:home|Users|root|tmp|private|mnt|var/folders|[A-Za-z]/(?:Users|home))"
    r"(?=/|\b)" + _PATH_TAIL)
# \\server\share\... (decoded text; a JSON-escaped copy is matched after decoding)
UNC_PATH = re.compile(r"(?<![\\\w])\\\\[A-Za-z0-9][\w.$-]*\\[\w.$-]+" + _PATH_TAIL)
# C%3A%5CUsers%5C..., %2Fhome%2F... in URLs and query strings
ENC_PATH = re.compile(r"(?i)(?:(?<![A-Za-z0-9])[A-Za-z]%3A(?:%5C|%2F)|%2F(?:Users|home)%2F)"
                      r"[^\s\"'<>|`,;(){}\[\]]*")
# ~/... and ~\... (the user's home, whatever it is called)
TILDE_PATH = re.compile(r"(?<![\w~])~[\\/](?=[\w.$-])" + _PATH_TAIL)
EMAIL = re.compile(r"(?<![\w.%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*"
                   r"\.[A-Za-z]{2,}\b")
SECRETS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?<![A-Za-z0-9])sk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{20,}"),
)
# Where a run's workspace starts: the in-tree `.../workspace/` copy or the
# runner's temp root `tokenme-provider-total-XXXX/<arm>/<task>/`.
WORKSPACE_MARKERS = (
    re.compile(r"(?i)^.*?" + _SEP + r"workspace(?:" + _SEP + r"|$)"),
    re.compile(r"(?i)^.*?" + _SEP + r"tokenme-provider-total-[^\\/]+" + _SEP
               + r"[^\\/]+" + _SEP + r"[^\\/]+(?:" + _SEP + r"|$)"),
)
PROFILE = re.compile(r"(?i)(?:^[A-Za-z]:" + _SEP + r"+|^/(?:[A-Za-z]/)?)(?:Users|home|root)\b"
                     r"|^/(?:tmp|private|mnt|var/folders)\b")
OUTPUT_MARK = re.compile(r"^<redacted workspace content: \d+ chars")
MCP_MARK = "<redacted mcp payload>"

# --check: what may never appear in a published file.
LEAKS = (
    ("drive_users_path", re.compile(r"[A-Za-z]:" + _SEP + r"+Users" + _SEP, re.I)),
    ("drive_path", re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:(?:\\\\|\\|/)(?=[A-Za-z0-9_$.~-])")),
    ("home_path", re.compile(r"/home/")),
    ("unc_path", UNC_PATH),
    ("encoded_path", ENC_PATH),
    ("tilde_path", TILDE_PATH),
    ("mac_users_path", re.compile(r"(?<![\w.-])/Users/")),
    ("email", EMAIL),
    ("key_sk", re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{16,}")),
    ("key_akia", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("key_ghp", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("key_asia", re.compile(r"\bASIA[0-9A-Z]{16}\b")),
    ("key_slack", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("key_google", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("key_github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
)


LEDGER_NAMES = ("attempts.jsonl", "events.jsonl")
GENESIS = "0" * 64
CHAIN_KEYS = ("seq", "prev_sha256", "line_sha256")


def _line_hash(rec):
    """bench/ledger.py line_hash: sha256 of the canonical JSON without line_sha256."""
    data = json.dumps({k: v for k, v in rec.items() if k != "line_sha256"}, sort_keys=True,
                      ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def is_ledger(name, text):
    """True for a bench/ledger.py hash-chained attempts.jsonl or events.jsonl."""
    if os.path.basename(name) not in LEDGER_NAMES:
        return False
    for line in text.splitlines():
        if line.strip():
            try:
                rec = json.loads(line)
            except ValueError:
                return False
            return isinstance(rec, dict) and all(k in rec for k in CHAIN_KEYS)
    return False


class Redactor:
    def __init__(self, keep_output=False, scrub=()):
        self.keep_output = keep_output
        self.scrub = [re.compile(r"(?i)(?<![A-Za-z0-9])" + re.escape(s) + r"(?![A-Za-z0-9])")
                      for s in scrub if s]
        self.counts = {}
        self.ledgers = {}       # rel path -> re-chain record (see ledger())
        self._heads = {}        # dir -> {original attempts line_sha256: new}

    def _count(self, name, n=1):
        if n:
            self.counts[name] = self.counts.get(name, 0) + n

    def _path(self, m):
        path = m.group(0)
        self._count("path")
        for marker in WORKSPACE_MARKERS:
            hit = marker.match(path)
            if hit:
                tail = path[hit.end():].replace("\\\\", "/").replace("\\", "/").strip("/")
                return "<workspace>/" + tail if tail else "<workspace>"
        if PROFILE.match(path):
            return "<abs>"
        name = re.split(r"\\\\|\\|/", path.rstrip("\\/"))[-1]
        return "<abs>/" + name if name and ":" not in name else "<abs>"

    def text(self, s):
        for rx in SECRETS:
            s, n = rx.subn("<secret>", s)
            self._count("secret", n)
        s = UNC_PATH.sub(self._path, s)
        s = WIN_PATH.sub(self._path, s)
        s = POSIX_PATH.sub(self._path, s)
        s, n = ENC_PATH.subn("<abs>", s)
        self._count("path", n)
        s, n = TILDE_PATH.subn("<abs>", s)
        self._count("path", n)
        s, n = EMAIL.subn("<email>", s)
        self._count("email", n)
        for rx in self.scrub:
            s, n = rx.subn("<user>", s)
            self._count("scrub", n)
        return s

    def value(self, v, key=None):
        if isinstance(v, str):
            return self.text(v)
        if isinstance(v, list):
            return [self.value(x) for x in v]
        if isinstance(v, dict):
            return {self.text(k) if isinstance(k, str) else k: self.value(x, k)
                    for k, x in v.items()}
        return v

    def event(self, ev):
        item = ev.get("item") if isinstance(ev, dict) else None
        if isinstance(item, dict) and not self.keep_output:
            out = item.get("aggregated_output")
            if (item.get("type") == "command_execution" and isinstance(out, str)
                    and not OUTPUT_MARK.match(out)):
                item = dict(item)
                item["aggregated_output"] = "<redacted workspace content: %d chars, %d lines>" % (
                    len(out), out.count("\n") + (1 if out and not out.endswith("\n") else 0))
                self._count("workspace_content")
            if item.get("type") == "mcp_tool_call":
                item = dict(item)
                for k in ("arguments", "result"):
                    if item.get(k) not in (None, MCP_MARK):
                        item[k] = MCP_MARK
                        self._count("workspace_content")
            ev = dict(ev)
            ev["item"] = item
        return self.value(ev)

    def jsonl(self, text):
        out = []
        for line in text.splitlines():
            if not line.strip():
                out.append(line)
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                out.append(self.text(line))
                continue
            out.append(json.dumps(self.event(ev), ensure_ascii=False, separators=(", ", ": ")))
        return "\n".join(out) + ("\n" if text.endswith("\n") else "")

    def ledger(self, rel, text):
        """Redact one hash-chained ledger file; re-chain it when a line changed.

        Raises ValueError when the input chain is already broken: re-chaining
        a tampered ledger would launder it. Redact a directory's
        attempts.jsonl before its events.jsonl (the anchors are remapped)."""
        recs = [json.loads(line) for line in text.splitlines() if line.strip()]
        prev_old = prev_new = GENESIS
        heads = self._heads.get(os.path.dirname(rel), {})
        out, pairs, changed = [], [], []
        for i, rec in enumerate(recs, 1):
            if rec.get("prev_sha256") != prev_old or rec.get("line_sha256") != _line_hash(rec):
                raise ValueError("%s line %d: the ledger chain is broken; refusing to "
                                 "re-chain it" % (rel, i))
            orig = {k: v for k, v in rec.items() if k not in CHAIN_KEYS}
            body = self.value(orig)
            if body.get("attempts_head_sha256") in heads:
                body["attempts_head_sha256"] = heads[body["attempts_head_sha256"]]
            if body != orig:
                changed.append(rec["seq"])
            body["seq"], body["prev_sha256"] = rec["seq"], prev_new
            body["line_sha256"] = _line_hash(body)
            pairs.append((rec["line_sha256"], body["line_sha256"]))
            out.append(body)
            prev_old, prev_new = rec["line_sha256"], body["line_sha256"]
        if os.path.basename(rel) == "attempts.jsonl":
            self._heads[os.path.dirname(rel)] = dict(pairs)
        if prev_old == prev_new:
            return text                 # nothing redacted: byte for byte
        self._count("rechained_ledger")
        self.ledgers[rel.replace(os.sep, "/")] = {
            "lines": len(recs), "redacted_seqs": changed,
            "original_head_sha256": prev_old, "head_sha256": prev_new,
            "line_map": [[r["seq"], old, new] for r, (old, new) in zip(out, pairs)
                         if old != new]}
        return "".join(json.dumps(r, sort_keys=True, ensure_ascii=False,
                                  separators=(",", ":")) + "\n" for r in out)

    def file_text(self, name, text):
        if name.endswith(".jsonl"):
            return self.jsonl(text)
        if name.endswith(".json"):
            try:
                data = json.loads(text)
            except ValueError:
                return "\n".join(self.text(x) for x in text.split("\n"))
            return json.dumps(self.value(data), ensure_ascii=False, indent=2) + "\n"
        return "\n".join(self.text(x) for x in text.split("\n"))


def iter_files(path, include=()):
    """(file, path relative to the parent of `path`) for every text artifact.

    `include` limits a directory walk to file names matching these globs.
    """
    path = os.path.abspath(path)
    base = os.path.dirname(path)
    if os.path.isfile(path):
        yield path, os.path.basename(path)
        return
    for dirpath, dirnames, filenames in os.walk(path):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            if include and not any(fnmatch.fnmatch(name, g) for g in include):
                continue
            if name.lower().endswith(TEXT_EXTS):
                full = os.path.join(dirpath, name)
                yield full, os.path.relpath(full, base)


def redact_paths(paths, out_dir, keep_output=False, scrub=(), include=()):
    red = Redactor(keep_output=keep_output, scrub=scrub)
    out_dir = os.path.abspath(out_dir)
    files = 0
    for p in paths:
        if os.path.commonpath([os.path.abspath(p), out_dir]) == os.path.abspath(p):
            raise ValueError("--out must not be inside the input %s" % p)
        for full, rel in iter_files(p, include):
            with open(full, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            dest = os.path.join(out_dir, red.text(rel))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            # iter_files sorts names, so a directory's attempts.jsonl is
            # re-chained before its events.jsonl remaps the head anchors
            new = (red.ledger(rel, text) if is_ledger(full, text)
                   else red.file_text(full.lower(), text))
            with open(dest, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(new)
            files += 1
    return files, red.counts


# JSON escapes look like paths in raw text (a backslash-n after `as d:` is a
# newline, not a path), so drive_path, unc_path and tilde_path are only matched on
# decoded strings; the other patterns are also matched on the raw text.
DECODED_ONLY = ("drive_path", "unc_path", "tilde_path")
RAW_ONLY_SAFE = tuple(x for x in LEAKS if x[0] not in DECODED_ONLY)


def _strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, list):
        for x in v:
            for s in _strings(x):
                yield s
    elif isinstance(v, dict):
        for k, x in v.items():
            if isinstance(k, str):
                yield k
            for s in _strings(x):
                yield s


def scan_text(text, patterns=LEAKS):
    found = []
    for name, rx in patterns:
        for m in rx.finditer(text):
            found.append((name, m.group(0)[:40]))
    return found


def scan_line(line, structured):
    """Leaks in one line; JSON lines are also scanned value by value."""
    if structured:
        try:
            data = json.loads(line)
        except ValueError:
            data = None
        if data is not None:
            found = scan_text(line, RAW_ONLY_SAFE)
            for s in _strings(data):
                found += [f for f in scan_text(s) if f[0] in DECODED_ONLY]
            return found
    return scan_text(line)


def check_paths(paths, include=()):
    leaks = []
    for p in paths:
        for full, rel in iter_files(p, include):
            with open(full, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            rel = rel.replace(os.sep, "/")
            if full.lower().endswith(".json"):
                lines = [text]  # one document; report line 1
            else:
                lines = text.splitlines()
            structured = full.lower().endswith((".json", ".jsonl"))
            for no, line in enumerate(lines, 1):
                for name, sample in scan_line(line, structured):
                    leaks.append((rel, no, name, sample))
    return leaks


def main(argv=None):
    ap = argparse.ArgumentParser(description="redact benchmark run artifacts")
    ap.add_argument("paths", nargs="+", help="run directories or files")
    ap.add_argument("--out", help="write the redacted copy here")
    ap.add_argument("--check", action="store_true", help="scan for leaks; exit 1 if any")
    ap.add_argument("--keep-output", action="store_true",
                    help="keep command output (scrubbed) instead of replacing it")
    ap.add_argument("--scrub", action="append", default=[], metavar="TEXT",
                    help="also replace this literal (whole word), e.g. the account name")
    ap.add_argument("--include", action="append", default=[], metavar="GLOB",
                    help="only files whose name matches (e.g. usage.jsonl); repeatable")
    args = ap.parse_args(argv)
    if bool(args.out) == bool(args.check):
        ap.error("give exactly one of --out or --check")
    for p in args.paths:
        if not os.path.exists(p):
            ap.error("%s does not exist" % p)
    if args.check:
        leaks = check_paths(args.paths, args.include)
        for rel, no, name, _sample in leaks[:200]:
            # the sample itself is not echoed: it is the thing being kept private
            sys.stdout.write("LEAK %s:%d %s\n" % (rel, no, name))
        sys.stdout.write("%d leak(s)\n" % len(leaks))
        return 1 if leaks else 0
    try:
        files, counts = redact_paths(args.paths, args.out, args.keep_output, args.scrub,
                                     args.include)
    except ValueError as exc:
        ap.error(str(exc))
    sys.stdout.write("%d file(s) redacted into %s; replaced %s\n" % (
        files, args.out, ", ".join("%s %d" % kv for kv in sorted(counts.items())) or "nothing"))
    leaks = check_paths([args.out])
    if leaks:
        for rel, no, name, _sample in leaks[:200]:
            sys.stdout.write("LEAK %s:%d %s\n" % (rel, no, name))
        sys.stdout.write("%d leak(s) remain after redaction\n" % len(leaks))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
