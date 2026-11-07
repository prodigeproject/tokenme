"""Claims lint for TokenMe docs (P0-7).

Every percentage and token total in the public docs must point at evidence:

  <!-- evidence: <json path>#<key> class=<class> -->

  - <json path> is relative to the repository root and must be valid JSON;
  - <key> is a dotted path into it (``claims.C02.recomputed``) and must exist;
  - <class> is one of confirmatory, offline, recomputed-historic, exploratory.

The unit is a block: lines separated by a blank line. A block that contains a
number needs at least one valid anchor. A block whose anchors include
`exploratory` or `recomputed-historic` must also say "exploratory" or
"in-sample" in its own text. A table is one block and shares the anchors and
text of its caption, the block just before it.

Numbers checked (fenced code, HTML comments and URLs are skipped):
  - percentages: ``15.81%``, ``-0.01 %``;
  - grouped totals: ``784,541`` (any number with thousands separators);
  - token counts: ``226 tokens``, ``13.5K input tokens``.

Confirmatory anchors (P4-3): a `class=confirmatory` anchor must point into
a JSON file whose top-level `prereg_sha256` is a 64-hex sha256 (a report.json
from a pre-registered run). In README.md, a block with a cost or token number
(it mentions cost, USD, $, spend, saving or tokens) needs such an anchor:
README cost and token statements come from the confirmatory run only, through
the block `bench/report.py --sync` generates.

docs/claims_allowlist.txt exempts host limits and constants (``10,000
characters``). One entry per line: a literal substring, or ``re:<regex>``;
``#`` starts a comment. Matching text is removed before the number scan.

Usage:
  python scripts/claims_lint.py [--root DIR] [--allowlist F] [--json] [FILE ...]

With no FILE the default set is scanned: README.md, BENCHMARK_RESULTS.md,
docs/*.md and benchmark/**/*REPORT*.md, minus files git ignores (an ignored
report is not part of the public tree). Exit codes: 0 clean, 1 findings,
2 usage error. Python 3.8+, stdlib only.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLASSES = ("confirmatory", "offline", "recomputed-historic", "exploratory")
QUALIFIED = ("exploratory", "recomputed-historic")
DEFAULT_GLOBS = ("README.md", "BENCHMARK_RESULTS.md", "docs/*.md",
                 "benchmark/**/*REPORT*.md")
DEFAULT_ALLOWLIST = "docs/claims_allowlist.txt"
# Files whose cost and token statements must be confirmatory (P4-3).
CONFIRMATORY_ONLY = ("README.md",)
COST_OR_TOKENS = re.compile(
    r"\$|\b(?:costs?|cheaper|USD|spend|spent|savings?|saved|saves|tokens?)\b", re.I)
SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")

ANCHOR = re.compile(r"<!--\s*evidence:\s*(?P<body>.*?)\s*-->", re.S)
ANCHOR_BODY = re.compile(r"^(?P<path>[^#\s]+)#(?P<key>[^\s]+)\s+class=(?P<cls>[\w-]+)$")
COMMENT = re.compile(r"<!--.*?-->", re.S)
INLINE_CODE = re.compile(r"`[^`\n]+`")
URL = re.compile(r"https?://[^\s\"'<>)\]]+")
FENCE = re.compile(r"^\s{0,3}(```|~~~)")
_SIGN = "[+\\-−]?"
NUMBER_PATTERNS = (
    ("percentage", re.compile(r"(?<![\w.])" + _SIGN + r"\d+(?:\.\d+)?\s?%")),
    ("token total", re.compile(r"(?<![\w.,])\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\d,])")),
    ("token count", re.compile(
        r"(?<![\w.,])\d+(?:\.\d+)?\s?[kKmM]?\s+(?:[A-Za-z0-9-]+\s+){0,2}tokens?\b")),
)


def _git_visible(root):
    """Paths (posix, relative) git would publish, or None without git."""
    try:
        out = subprocess.run(
            ["git", "ls-files", "-co", "--exclude-standard"], cwd=root,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return set(out.stdout.decode("utf-8", "replace").splitlines())


def default_files(root):
    visible = _git_visible(root)
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in (".git", ".venv", "venv", "__pycache__", "node_modules")
                       and not d.startswith("runs")]
        for name in filenames:
            rel = os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/")
            for pat in DEFAULT_GLOBS:
                if "**" in pat:
                    head, tail = pat.split("/**/", 1)
                    hit = rel.startswith(head + "/") and fnmatch.fnmatch(name, tail)
                else:
                    hit = fnmatch.fnmatch(rel, pat) and rel.count("/") == pat.count("/")
                if hit:
                    break
            else:
                continue
            if visible is not None and rel not in visible:
                continue
            found.append(rel)
    return sorted(found)


def load_allowlist(path):
    entries = []
    if not path or not os.path.isfile(path):
        return entries
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if line.startswith("re:"):
                entries.append(re.compile(line[3:]))
            else:
                entries.append(re.compile(re.escape(line)))
    return entries


def blocks(text):
    """Yield (first_line_no, block_text) for blank-line separated blocks."""
    cur, start, in_fence = [], 0, False
    for no, line in enumerate(text.splitlines(), 1):
        if FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if not line.strip():
            if cur:
                yield start, "\n".join(cur)
            cur = []
            continue
        if not cur:
            start = no
        cur.append(line)
    if cur:
        yield start, "\n".join(cur)


def is_table(block):
    lines = [ln for ln in block.splitlines() if not COMMENT.fullmatch(ln.strip())]
    return bool(lines) and all(ln.lstrip().startswith("|") for ln in lines)


def _key_exists(data, key):
    node = data
    for part in key.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            return False
    return True


class Linter:
    def __init__(self, root, allowlist):
        self.root = root
        self.allowlist = allowlist
        self._json = {}

    def _load(self, rel):
        if rel not in self._json:
            path = os.path.join(self.root, rel)
            try:
                with open(path, encoding="utf-8") as fh:
                    self._json[rel] = json.load(fh)
            except (OSError, ValueError) as exc:
                self._json[rel] = exc
        return self._json[rel]

    @staticmethod
    def _confirmatory_only(rel):
        name = rel.replace(os.sep, "/")
        return any(name == f or name.endswith("/" + f) for f in CONFIRMATORY_ONLY)

    def numbers(self, block):
        text = URL.sub(" ", COMMENT.sub(" ", block))
        for rx in self.allowlist:
            text = rx.sub(" ", text)
        hits = []
        for kind, rx in NUMBER_PATTERNS:
            for m in rx.finditer(text):
                hits.append((kind, m.group(0).strip()))
        return hits

    def check_anchor(self, body):
        """Return (class or None, error or None)."""
        m = ANCHOR_BODY.match(body.strip())
        if not m:
            return None, "malformed anchor %r (want '<json path>#<key> class=<class>')" % body
        cls = m.group("cls")
        if cls not in CLASSES:
            return None, "unknown class %r (allowed: %s)" % (cls, ", ".join(CLASSES))
        data = self._load(m.group("path"))
        if isinstance(data, Exception):
            return None, "evidence file %s: %s" % (m.group("path"), data)
        if not _key_exists(data, m.group("key")):
            return None, "key %r not found in %s" % (m.group("key"), m.group("path"))
        if cls == "confirmatory" and not (
                isinstance(data, dict)
                and SHA256_HEX.match(str(data.get("prereg_sha256") or ""))):
            return None, ("confirmatory evidence %s has no prereg_sha256 (only a "
                          "pre-registered report.json is confirmatory)" % m.group("path"))
        return cls, None

    def lint_text(self, rel, text):
        findings = []
        prev_classes, prev_text = [], ""
        for line_no, block in blocks(text):
            classes, errors = [], []
            # an anchor quoted in inline code is documentation, not an anchor
            for am in ANCHOR.finditer(INLINE_CODE.sub(" ", block)):
                cls, err = self.check_anchor(am.group("body"))
                if err:
                    errors.append(err)
                else:
                    classes.append(cls)
            for err in errors:
                findings.append({"file": rel, "line": line_no, "problem": err})
            own_classes, own_text = list(classes), block
            context = block
            if is_table(block):
                # A table cannot carry prose, so its caption (the block just
                # before it) holds the anchor and the qualifier.
                classes = classes + prev_classes
                context = prev_text + "\n" + block
            prev_classes, prev_text = own_classes, own_text
            nums = self.numbers(block)
            if nums and not classes:
                shown = ", ".join(sorted({n for _, n in nums})[:6])
                findings.append({"file": rel, "line": line_no,
                                 "problem": "unanchored number(s): %s" % shown})
            elif (nums and self._confirmatory_only(rel) and "confirmatory" not in classes
                  and COST_OR_TOKENS.search(COMMENT.sub(" ", context))):
                shown = ", ".join(sorted({n for _, n in nums})[:6])
                findings.append({"file": rel, "line": line_no,
                                 "problem": "cost or token statement without a "
                                            "confirmatory, pre-registered anchor: %s "
                                            "(README numbers come from bench/report.py "
                                            "--sync)" % shown})
            if any(c in QUALIFIED for c in classes):
                low = COMMENT.sub(" ", context).lower()
                if "exploratory" not in low and "in-sample" not in low:
                    findings.append({
                        "file": rel, "line": line_no,
                        "problem": "exploratory/recomputed-historic evidence without "
                                   "'exploratory' or 'in-sample' in the paragraph"})
        return findings

    def lint_file(self, rel):
        path = rel if os.path.isabs(rel) else os.path.join(self.root, rel)
        with open(path, encoding="utf-8") as fh:
            return self.lint_text(rel, fh.read())


def main(argv=None):
    ap = argparse.ArgumentParser(description="check that doc numbers carry evidence anchors")
    ap.add_argument("files", nargs="*")
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--allowlist")
    ap.add_argument("--json", action="store_true")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    root = os.path.abspath(args.root)
    allow = args.allowlist or os.path.join(root, DEFAULT_ALLOWLIST)
    if args.allowlist and not os.path.isfile(args.allowlist):
        print("claims_lint: allowlist not found: %s" % args.allowlist, file=sys.stderr)
        return 2
    linter = Linter(root, load_allowlist(allow))
    files = args.files or default_files(root)
    findings = []
    for rel in files:
        try:
            findings.extend(linter.lint_file(rel))
        except (OSError, UnicodeDecodeError) as exc:
            print("claims_lint: %s: %s" % (rel, exc), file=sys.stderr)
            return 2
    if args.json:
        print(json.dumps({"files": files, "findings": findings}, indent=2))
    else:
        for f in findings:
            print("%s:%d: %s" % (f["file"], f["line"], f["problem"]))
        print("claims_lint: %d file(s), %d finding(s)" % (len(files), len(findings)))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
