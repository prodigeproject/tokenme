"""Quality guard (advisory heuristic lint).

Scans a unified diff (or before/after files) for two classes of risk:

  1. REMOVED PROTECTIVE CODE - validation, error handling, auth, security,
     accessibility, or test patterns that were removed and not replaced.
  2. WEAKENED LOGIC - operator loosening, negation removal, constant-guard
     replacement, or numeric bound changes within the same diff hunk.

Every rule is one entry of the declarative table in quality_rules.py, with a
rule id, category, languages, severity and examples that selfcheck runs.
Accounting is per (file, hunk): a removal is cancelled only by a matching
signal added back in the same hunk, or by the identical line reappearing
elsewhere in the diff next to the same neighbouring line (a moved line). Every reported item carries a rule id,
a severity and the file:line it came from (old-file line numbers for removed
lines). Prose files (Markdown, reStructuredText, plain text, LICENSE, NOTICE,
CHANGELOG...) are not scanned, and comment, docstring and import lines never
trigger a rule (P2-8, TM-05/06/07).

For Python files given as before/after pairs, quality_ast.py also compares
the two syntax trees (removed except/finally/raise/assert, auth and rate-limit
decorators, rewritten guard conditions). When a side does not parse, the
result carries the note 'ast_unavailable' and the line rules still run.

Severity is the maximum finding severity, never a sum (P3-8): auth and
security removals are HIGH; error handling is MEDIUM, or HIGH when the removed
handler or finally block releases a resource or raises; tests and
accessibility are LOW.

LIMITATIONS (stated honestly - this is a heuristic, not a proof):
  - Line patterns everywhere; the AST layer covers Python before/after
    pairs only (a unified diff alone carries too little of the file).
  - Reports suspicious removals only: an ADDED weakening (a new
    verify=False, @csrf_exempt, shell=True or f-string SQL) is not detected.
    Use a security linter (bandit, ruff S rules, semgrep) for those.
  - A human must verify intent. False positives and negatives both happen.
  - Does NOT prove code is safe - flags common risk patterns only.

The guard is advisory: it warns and surfaces evidence, never blocks or
continues a session by itself, and always shows the specific lines so a
human decides.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

from . import quality_ast
from . import quality_rules as qr

SCHEMA = "tokenme.quality/2"
SCHEMA_V1 = "tokenme.quality/1"

# -- language detection ---------------------------------------------------------
_LANG_MAP = {
    r"\.py\b": "python", r"\.js\b": "js", r"\.ts\b": "ts",
    r"\.tsx\b": "ts", r"\.jsx\b": "js", r"\.go\b": "go",
    r"\.rs\b": "rust", r"\.java\b": "java", r"\.rb\b": "ruby",
    r"\.cs\b": "csharp", r"\.html?\b": "html", r"\.css\b": "css",
    r"\.php\b": "php", r"\.kt\b": "kotlin",
}
_EXT_LANG = {
    "py": "python", "pyi": "python", "pyw": "python", "js": "js", "mjs": "js",
    "cjs": "js", "jsx": "js", "ts": "ts", "tsx": "ts", "go": "go", "rs": "rust",
    "java": "java", "rb": "ruby", "erb": "ruby", "cs": "csharp", "html": "html",
    "htm": "html", "css": "css", "scss": "css", "php": "php", "kt": "kotlin",
    "kts": "kotlin", "vue": "vue", "svelte": "svelte", "ex": "elixir",
    "exs": "elixir", "swift": "swift", "c": "c", "h": "c", "cc": "cpp",
    "cpp": "cpp", "cxx": "cpp", "hpp": "cpp", "scala": "scala", "dart": "dart",
}


def _detect_lang(diff_text: str) -> str | None:
    header = diff_text[:800]
    for pat, lang in _LANG_MAP.items():
        if re.search(pat, header, re.IGNORECASE):
            return lang
    return None


def lang_of(path: str | None) -> str | None:
    """Language of a file from its extension; None when unknown."""
    if not path:
        return None
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    if "." not in name:
        return None
    return _EXT_LANG.get(name.rsplit(".", 1)[-1].lower())


# -- file kinds -----------------------------------------------------------------
# Prose files carry no executable safeguards; "if ... not" sentences, version
# numbers and "Permission is hereby granted" must not raise findings (TM-07).
_PROSE_EXT_RE = re.compile(r"\.(md|markdown|mdx|rst|txt|adoc|asciidoc)$", re.IGNORECASE)
_PROSE_NAME_RE = re.compile(
    r"(^|/)(LICEN[CS]E|COPYING|NOTICE|AUTHORS|CONTRIBUTORS|CHANGELOG|CHANGES|HISTORY)"
    r"([.-][\w.-]*)?$", re.IGNORECASE)
# A prose *name* with a source extension is code (history.py, notice.js):
# those files are scanned like any other.
_CODE_EXT_RE = re.compile(
    r"\.(py|pyi|pyw|js|mjs|cjs|jsx|ts|tsx|go|rs|java|rb|cs|php|kt|kts|swift|"
    r"c|h|cc|cpp|cxx|hpp|m|mm|scala|sh|bash|zsh|ps1|psm1|lua|pl|pm|sql|"
    r"html?|css|scss|vue|svelte|ex|exs|erl|dart|r|jl|groovy|tf|ya?ml|json|toml)$",
    re.IGNORECASE)


def is_prose_path(path: str | None) -> bool:
    """True for documentation/licence files the guard does not scan."""
    if not path:
        return False
    p = path.replace("\\", "/")
    if _PROSE_EXT_RE.search(p):
        return True
    return bool(_PROSE_NAME_RE.search(p)) and not _CODE_EXT_RE.search(p)


# -- noise-filter helpers -------------------------------------------------------
# '#[...]' / '#![...]' are Rust attributes, not comments.
_COMMENT_RE = re.compile(
    r"^\s*(#(?!!?\[)|//|/\*|\*(?!/)|--|\*/|<!--|-->|\"\"\"|\'{3})"
)
_IMPORT_RE = re.compile(
    r"^\s*("
    r"import\b|"
    r"from\s+\S+\s+import\b|"
    r"const\s+[\w\s,{}*]+\s*=\s*require\s*\(|"
    r"require\s*\(\s*['\"]|"
    r"using\s+[\w.]+\s*;|"
    r"#\s*include\b|"
    r"@import\b|"
    r"export\s+\{[^}]*\}\s+from\b"
    r")"
)
_TRIPLE_RE = re.compile(r"\"\"\"|'''")


def _is_noise(line: str) -> bool:
    """True for comment-only or import-only lines - must NOT trigger signals."""
    stripped = line.strip()
    if not stripped:
        return True
    if _COMMENT_RE.match(stripped):
        return True
    if _IMPORT_RE.match(stripped):
        return True
    return False


# -- protective-code rules (table: quality_rules.LINE_RULES) --------------------
_LINE_RULES = [(r, re.compile(r["pattern"], re.IGNORECASE)) for r in qr.LINE_RULES]
_RESOURCE_RE = re.compile(qr.RESOURCE_RELEASE, re.IGNORECASE)
_RAISE_RE = re.compile(qr.RAISE_STMT, re.IGNORECASE)


def _applies(rule: dict, lang: str | None) -> bool:
    return lang is None or rule["languages"] is None or lang in rule["languages"]


# Single-line string literals; their text is blanked before line rules run,
# so log.info("auth ok") is not an auth check (TM-07). The quotes stay:
# removed.tests.spec needs it('...' to keep its quote.
_STRING_RE = re.compile(r"""(["'])(?:\\.|(?!\1).)*\1""")


def _code_only(line: str) -> str:
    return _STRING_RE.sub(lambda m: m.group(1) * 2, line)


def _line_rules(line: str, lang: str | None = None) -> list:
    """Line rules matching one (non-noise) line, in table order."""
    if _is_noise(line):
        return []
    code = _code_only(line)
    return [r for r, rx in _LINE_RULES if _applies(r, lang) and rx.search(code)]


def _classify_signal(line: str, lang: str | None = None) -> list:
    """Categories of the line rules matching `line` (unique, table order)."""
    out: list = []
    for r in _line_rules(line, lang):
        if r["category"] not in out:
            out.append(r["category"])
    return out


# -- logic-weakening detection -------------------------------------------------
# (label, removed operator, replacement operator). The replacement must be a
# comparison: a plain '=' or Go ':=' assignment is not '==' (TM-07).
_OP_LOOSENING = [
    ("<= -> <", re.compile(r"<="), re.compile(r"(?<![<>=!])<(?![=<])")),
    (">= -> >", re.compile(r">="), re.compile(r"(?<![<>=!-])>(?![=>])")),
    ("!= -> ==", re.compile(r"!=|<>|~="), re.compile(r"(?<![=!<>:])={2,3}(?!=)")),
    ("=== -> ==", re.compile(r"===|!=="), re.compile(r"(?<![=!])={2}(?!=)")),
]
_NEGATION_RE   = re.compile(r"\bnot\b\s+\w|!\s*\w(?!=)")
_CONST_GUARD   = re.compile(r"\bif\s+(True|False|true|false|1|0)\b\s*[:{(]")
_GUARD_KW      = re.compile(r"\b(if|while|assert|require)\b")
# a standalone number: not a digit inside an identifier (items_v1) (TM-07)
_NUM_IN_COND   = re.compile(r"\b(?:if|while|assert)\b[^:\n{]*?(?<![\w.])(\d+(?:\.\d+)?)(?![\w.])")


_NEGATED_NAME_RE = re.compile(r"(?:\bnot\s+|!\s*)([A-Za-z_][\w.]*)(?!\s*\()")


def _emptiness_rewrite(removed_text: str, added_text: str) -> bool:
    """'not x' / '!x' rewritten as an explicit emptiness test of the same name
    ('x is None', 'x == null', 'len(x) == 0') keeps the guard's direction; it
    is not a dropped negation (TM-07)."""
    for m in _NEGATED_NAME_RE.finditer(removed_text):
        name = re.escape(m.group(1))
        if re.search(r"(?<![\w.])%s\s*(?:is\s+None\b|={2,3}\s*(?:None|null|nil|undefined)\b)"
                     r"|\blen\(\s*%s\s*\)\s*==\s*0\b|(?<![\w.])%s\.length\s*={2,3}\s*0\b"
                     % (name, name, name), added_text):
            return True
    return False


def _weakened_logic_in_hunk(removed: list, added: list) -> list:
    """Logic rules on one hunk. `removed`/`added` are _Line lists with noise
    lines already dropped. Returns (rule_id, message, line) tuples."""
    out: list = []
    if not removed and not added:
        return out
    rem_g = [ln for ln in removed if _GUARD_KW.search(ln.text)]
    add_g = [ln for ln in added if _GUARD_KW.search(ln.text)]
    if not rem_g:
        return out
    at = rem_g[0].old
    add_text = "\n".join(ln.text for ln in added)
    for label, rem_pat, add_pat in _OP_LOOSENING:
        hit = next((ln for ln in rem_g if rem_pat.search(ln.text)), None)
        if hit is not None and any(add_pat.search(ln.text) for ln in add_g):
            out.append(("logic.operator_loosened",
                        "operator loosened in guard (%s)" % label, hit.old))
    neg = next((ln for ln in rem_g if _NEGATION_RE.search(ln.text)), None)
    if (neg is not None and not _NEGATION_RE.search(add_text)
            and not _emptiness_rewrite(neg.text, add_text)):
        out.append(("logic.negation_removed",
                    "guard negation removed (not / ! dropped from condition)", neg.old))
    if _CONST_GUARD.search(add_text):
        out.append(("logic.constant_guard",
                    "guard condition replaced by constant (if True/False/1/0)", at))
    rem_vals = {m.group(1) for ln in rem_g for m in _NUM_IN_COND.finditer(ln.text)}
    add_vals = {m.group(1) for ln in add_g for m in _NUM_IN_COND.finditer(ln.text)}
    if rem_vals and add_vals and rem_vals != add_vals:
        out.append(("logic.numeric_bound",
                    "numeric bound in condition changed: %s -> %s"
                    % (sorted(rem_vals), sorted(add_vals)), at))
    return out


# -- diff parser ---------------------------------------------------------------
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_GIT_HDR_RE = re.compile(r"^diff --git a/(.*?) b/(.*)$")


@dataclass
class _Line:
    kind: str            # '-', '+' or ' '
    old: int | None      # line number in the old file (removed/context)
    new: int | None      # line number in the new file (added/context)
    text: str
    noise: bool = False


@dataclass
class _Hunk:
    path: str | None
    lines: list = field(default_factory=list)


def _header_path(line: str) -> str | None:
    rest = line[3:].strip().split("\t")[0]
    if not rest or rest == "/dev/null":
        return None
    if rest[:2] in ("a/", "b/"):
        rest = rest[2:]
    return rest


def _parse(diff_text: str) -> list:
    """Split a unified diff into hunks with file paths and line numbers.
    Bare '@@' markers (no ranges) and header-less snippets are accepted:
    lines are then numbered from 1."""
    hunks: list = []
    cur: _Hunk | None = None
    path: str | None = None
    old_ln = new_ln = 1
    old_rem = new_rem = -1          # -1: ranges unknown (bare '@@')
    for raw in diff_text.splitlines():
        known_open = old_rem > 0 or new_rem > 0
        m = _GIT_HDR_RE.match(raw)
        if m and not known_open:
            path, cur = m.group(2), None
            old_rem = new_rem = 0
            continue
        if raw.startswith("@@"):
            hm = _HUNK_RE.match(raw)
            if hm:
                old_ln, new_ln = int(hm.group(1)), int(hm.group(3))
                old_rem = int(hm.group(2)) if hm.group(2) is not None else 1
                new_rem = int(hm.group(4)) if hm.group(4) is not None else 1
            else:
                old_rem = new_rem = -1
            cur = _Hunk(path)
            hunks.append(cur)
            continue
        if (raw.startswith("---") or raw.startswith("+++")) and not known_open:
            p = _header_path(raw)
            if p is not None:            # '+++ /dev/null' keeps the '---' path
                path = p
            cur = None
            continue
        if raw.startswith("\\"):
            continue                 # "\ No newline at end of file"
        kind = raw[:1] if raw[:1] in ("-", "+", " ") else (" " if raw == "" else None)
        if kind is None:
            continue                 # index/mode lines and other metadata
        if cur is None:
            cur = _Hunk(path)
            hunks.append(cur)
        text = raw[1:]
        if kind == "-":
            cur.lines.append(_Line("-", old_ln, None, text))
            old_ln += 1
            old_rem -= 1 if old_rem > 0 else 0
        elif kind == "+":
            cur.lines.append(_Line("+", None, new_ln, text))
            new_ln += 1
            new_rem -= 1 if new_rem > 0 else 0
        else:
            cur.lines.append(_Line(" ", old_ln, new_ln, text))
            old_ln += 1
            new_ln += 1
            old_rem -= 1 if old_rem > 0 else 0
            new_rem -= 1 if new_rem > 0 else 0
    return hunks


_STR_OPENER_TAIL_RE = re.compile(r"(=|\(|,|\[|\{|:|\breturn)\s*[rRbBuUfF]{0,2}$")


def _starts_in_string(lines: list) -> bool:
    """Infer whether a hunk side begins inside a triple-quoted string. A hunk's
    context often starts mid-docstring; assuming 'outside' then flips the state
    at the closing quotes and hides the code after it (P2-8 review). The first
    line with an odd number of triple quotes decides: prose before the quotes,
    or a bare quote line after prose (not after a 'def ...:' header), closes."""
    prev = None
    for ln in lines:
        m = _TRIPLE_RE.search(ln.text)
        if m is None or len(_TRIPLE_RE.findall(ln.text)) % 2 == 0:
            if ln.text.strip():
                prev = ln.text.strip()
            continue
        before = ln.text[:m.start()].strip()
        if before:
            return not (_STR_OPENER_TAIL_RE.search(before)
                        or re.fullmatch(r"[rRbBuUfF]{1,2}", before))
        after = ln.text[m.end():].strip()
        if after:
            return False                 # '"""Summary' opens
        return prev is not None and not prev.endswith(":")
    return False


def _mark_noise(hunk: _Hunk) -> None:
    """Flag comment, import and docstring lines. Docstring state is tracked
    separately on the old side (context + removed) and the new side."""
    for side in ("-", "+"):
        in_str = _starts_in_string([ln for ln in hunk.lines if ln.kind in (" ", side)])
        for ln in hunk.lines:
            if ln.kind not in (" ", side):
                continue
            starts_in = in_str
            if len(_TRIPLE_RE.findall(ln.text)) % 2 == 1:
                in_str = not in_str
            if ln.kind == side:
                ln.noise = starts_in or _is_noise(ln.text)


def _norm(text: str) -> str:
    return " ".join(text.split())


def _neighbours(lines: list, i: int, side: str) -> tuple:
    """Normalised nearest non-blank lines above and below lines[i] on one side
    of the hunk (context plus `side`); None at the hunk edge."""
    def walk(rng):
        for j in rng:
            ln = lines[j]
            if ln.kind in (" ", side) and ln.text.strip():
                return _norm(ln.text)
        return None
    return walk(range(i - 1, -1, -1)), walk(range(i + 1, len(lines)))


# -- main scanner --------------------------------------------------------------
def _item(rule: dict, path, line, text, engine="regex", severity=None) -> dict:
    return {"rule_id": rule["rule_id"], "category": rule["category"],
            "severity": severity or rule["severity"], "file": path, "line": line,
            "side": "removed", "text": text, "engine": engine}


def _escalation(removed: list) -> str | None:
    """Why removed error handling in this hunk guards something, or None:
    the hunk's removed lines raise/throw or release a resource."""
    if any(_RAISE_RE.search(ln.text) for ln in removed):
        return "guards_raise"
    if any(_RESOURCE_RE.search(ln.text) for ln in removed):
        return "guards_resource"
    return None


def _scan_hunks(hunks: list) -> tuple:
    """Line and hunk rules over parsed hunks. Returns (items, added_back,
    skipped prose paths)."""
    skipped: list = []
    code_hunks: list = []
    for h in hunks:
        if is_prose_path(h.path):
            if h.path not in skipped:
                skipped.append(h.path)
            continue
        _mark_noise(h)
        code_hunks.append(h)

    # moved-line pool: an identical non-noise line added anywhere in the diff,
    # whose nearest non-blank neighbour (above or below) also matches. A lone
    # '@login_required' re-added above an unrelated view is not a move.
    pool: dict = {}
    for h in code_hunks:
        for i, ln in enumerate(h.lines):
            if ln.kind == "+" and not ln.noise:
                key = _norm(ln.text)
                pool.setdefault(key, []).append(_neighbours(h.lines, i, "+"))

    items: list = []
    back_total: dict = {}
    for h in code_hunks:
        lang = lang_of(h.path)
        removed = [ln for ln in h.lines if ln.kind == "-" and not ln.noise]
        added = [ln for ln in h.lines if ln.kind == "+" and not ln.noise]
        rem_by: dict = {}
        for ln in removed:
            rules = _line_rules(ln.text, lang)
            if not rules:
                continue
            key = _norm(ln.text)
            nb = _neighbours(h.lines, h.lines.index(ln), "-")
            cands = pool.get(key, [])
            hit = next((k for k, c in enumerate(cands)
                        if any(a is not None and a == b for a, b in zip(nb, c))), None)
            if hit is not None:
                del cands[hit]       # moved, not removed
                continue
            seen: list = []
            for r in rules:          # first rule of each category, table order
                if r["category"] not in seen:
                    seen.append(r["category"])
                    rem_by.setdefault(r["category"], []).append((ln, r))
        back_by: dict = {}
        for ln in added:
            for name in _classify_signal(ln.text, lang):
                back_by[name] = back_by.get(name, 0) + 1   # this hunk only
        why = _escalation(removed)
        for name in qr.CATEGORIES:
            rem = rem_by.get(name, [])
            back = back_by.get(name, 0)
            if not rem or len(rem) - back <= 0:
                continue
            back_total[name] = back_total.get(name, 0) + back
            for ln, r in rem:
                sev = r["escalate"] if (why and r.get("escalate")
                                        and not _RAISE_RE.search(ln.text)) else None
                it = _item(r, h.path, ln.old, ln.text.strip()[:160], severity=sev)
                if sev:
                    it["escalated"] = why
                items.append(it)
        for rule_id, message, line in _weakened_logic_in_hunk(removed, added):
            items.append(_item(qr.BY_ID[rule_id], h.path, line, message))
    return items, back_total, skipped


def _merge(items: list, extra: list) -> list:
    """Add AST findings. An AST finding replaces the line-rule findings on the
    same file:line unless one of them is more severe (the AST knows whether
    an assert sits in a test, or a finally releases a lock)."""
    rank = qr.SEVERITY_RANK
    best: dict = {}
    for it in extra:
        key = (it["file"], it["line"])
        if key not in best or rank[it["severity"]] > rank[best[key]]:
            best[key] = it["severity"]
    kept = [it for it in items
            if (it["file"], it["line"]) not in best
            or rank[it["severity"]] > rank[best[(it["file"], it["line"])]]]
    out = kept + list(extra)
    out.sort(key=lambda it: (str(it["file"]), it["line"] or 0))
    return out


def max_severity(items: list) -> str:
    """'clean' without findings, else the highest finding severity."""
    if not items:
        return "clean"
    return max((it["severity"] for it in items), key=lambda s: qr.SEVERITY_RANK[s])


def _result(items: list, back: dict, skipped: list, lang, notes: list,
            engines: list) -> dict:
    findings: dict = {}
    for it in items:
        agg = findings.setdefault(it["category"], {"removed": 0, "added_back": 0,
                                                   "net_removed": 0, "samples": []})
        agg["removed"] += 1
        if len(agg["samples"]) < 5:
            agg["samples"].append(it["text"])
    for name, agg in findings.items():
        agg["added_back"] = back.get(name, 0)
        agg["net_removed"] = agg["removed"] - agg["added_back"]
    return {"schema": SCHEMA, "advisory": True, "ok": not items,
            "findings": findings, "items": items, "risk": max_severity(items),
            "language": lang, "engines": engines, "notes": notes,
            "skipped_files": skipped}


def scan_diff(diff_text: str) -> dict:
    """Scan a unified diff with the line and hunk rules. Returns a dict with
    keys: ok, risk (clean or the highest severity), items (rule_id, category,
    severity, file, line, side, text, engine), findings (per category, the
    schema 1 view), language, engines, notes, skipped_files."""
    items, back, skipped = _scan_hunks(_parse(diff_text))
    return _result(items, back, skipped, _detect_lang(diff_text), [], ["regex"])


def _unified(name: str, before: str, after: str) -> str:
    body = "\n".join(difflib.unified_diff(
        before.splitlines(), after.splitlines(),
        fromfile="a/" + name, tofile="b/" + name, n=3, lineterm=""))
    return "diff --git a/%s b/%s\n%s\n" % (name, name, body) if body else ""


def scan_pairs(pairs: list) -> dict:
    """Scan (path, before, after) file pairs: the line rules on their
    3-line-context diff, plus the AST comparison for Python files. A Python
    file that does not parse adds the note 'ast_unavailable'."""
    diff = ""
    extra: list = []
    notes: list = []
    engines = ["regex"]
    for path, before, after in pairs:
        name = (path or "file").replace("\\", "/")
        diff += _unified(name, before, after)
        if path is None or before == after or is_prose_path(name) \
                or lang_of(name) != "python":
            continue
        found = quality_ast.compare(before, after, name)
        if found is None:
            if "ast_unavailable" not in notes:
                notes.append("ast_unavailable")
            continue
        if "ast" not in engines:
            engines.append("ast")
        extra.extend(found)
    items, back, skipped = _scan_hunks(_parse(diff))
    return _result(_merge(items, extra), back, skipped, _detect_lang(diff),
                   notes, engines)


def scan_before_after(before: str, after: str, path: str | None = None) -> dict:
    """Diff two file versions with difflib (3 lines of context, like git) and
    scan the result. `path` names the file for line reports, language, the
    AST layer (.py) and the prose-file rule; without it the file is treated as
    code of unknown language and only the line rules run."""
    return scan_pairs([(path, before, after)])


# -- output documents -------------------------------------------------------------
def document(result: dict, schema: int = 2) -> dict:
    """The JSON document `tokenme quality --json` prints.

    schema 2 (default, docs/schemas/quality-2.json): a flat findings list with
    rule_id, severity and file:line. schema 1: the v0.x shape (findings per
    category, auth folded into security), kept for one release."""
    if schema == 1:
        findings: dict = {}
        for name, agg in result["findings"].items():
            key = qr.CATEGORY_V1.get(name, name)
            cur = findings.setdefault(key, {"removed": 0, "added_back": 0,
                                            "net_removed": 0, "samples": []})
            for k in ("removed", "added_back", "net_removed"):
                cur[k] += agg[k]
            cur["samples"] = (cur["samples"] + agg["samples"])[:5]
        items = [dict(it, category=qr.CATEGORY_V1.get(it["category"], it["category"]))
                 for it in result["items"]]
        return {"ok": result["ok"], "findings": findings, "items": items,
                "risk": result["risk"], "language": result["language"],
                "skipped_files": result["skipped_files"]}
    counts = {s: 0 for s in qr.SEVERITIES}
    for it in result["items"]:
        counts[it["severity"]] += 1
    return {"schema": SCHEMA, "advisory": True, "ok": result["ok"],
            "risk": result["risk"], "language": result["language"],
            "engines": list(result["engines"]), "notes": list(result["notes"]),
            "skipped_files": list(result["skipped_files"]), "counts": counts,
            "findings": [dict(it) for it in result["items"]]}


# -- rule examples (selfcheck and tests/test_quality_rules.py) ----------------------
_LANG_EXT = {"python": "py", "js": "js", "ts": "ts", "go": "go", "rust": "rs",
             "java": "java", "ruby": "rb", "csharp": "cs", "html": "html",
             "php": "php", "kotlin": "kt", "elixir": "ex", "vue": "vue",
             "svelte": "svelte"}


def _example_path(rule: dict, example) -> tuple:
    if isinstance(example, tuple):
        return example
    langs = rule["languages"]
    path = "src/example" if not langs else "src/example." + _LANG_EXT[langs[0]]
    return path, example


def _hunk_diff(removed: list, added: list) -> str:
    body = "".join("-%s\n" % t for t in removed) + "".join("+%s\n" % t for t in added)
    return ("diff --git a/src/example.py b/src/example.py\n--- a/src/example.py\n"
            "+++ b/src/example.py\n@@ -1,%d +1,%d @@\n%s"
            % (len(removed), len(added), body))


def _example_hits(rule: dict, example) -> bool:
    if rule["engine"] == "regex":
        path, line = _example_path(rule, example)
        return rule in _line_rules(line, lang_of(path))
    if rule["engine"] == "hunk":
        removed, added = example
        items = scan_diff(_hunk_diff(removed, added))["items"]
        return any(it["rule_id"] == rule["rule_id"] for it in items)
    before, after = example
    items = quality_ast.compare(before, after, "src/example.py") or []
    return any(it["rule_id"] == rule["rule_id"] for it in items)


def check_rule_examples() -> list:
    """Failures of the table's own examples: every positive must hit its rule
    and no negative may. Empty when the table is consistent."""
    failures: list = []
    for rule in qr.RULES:
        for ex in rule["positive"]:
            if not _example_hits(rule, ex):
                failures.append("%s missed positive %r" % (rule["rule_id"], ex))
        for ex in rule["negative"]:
            if _example_hits(rule, ex):
                failures.append("%s flagged negative %r" % (rule["rule_id"], ex))
        if not rule["positive"] or not rule["negative"]:
            failures.append("%s lacks positive or negative examples" % rule["rule_id"])
    return failures


def summary_quality_gate(
    summary: str | None,
    *,
    required_markers: list[str] | tuple[str, ...] = (),
    high_stakes: bool = False,
    max_chars: int | None = None,
) -> dict:
    """Check a generated summary before a compact-output policy settles.

    This is intentionally a gate contract, not a semantic judge.  Hosts may
    supply richer tests or an evaluator; TokenMe only verifies non-empty text,
    requested markers, and optional size guidance.  A size warning never
    truncates content automatically.
    """
    text = (summary or "").strip()
    missing = [m for m in required_markers if m and m not in text]
    warnings: list[str] = []
    if not text:
        warnings.append("empty_summary")
    if max_chars is not None and len(text) > max(0, int(max_chars)):
        warnings.append("over_advisory_char_budget")
    if high_stakes and len(text) < 40:
        warnings.append("high_stakes_summary_may_lack_evidence")
    if missing:
        warnings.append("missing_required_markers")
    passed = bool(text) and not missing and not (high_stakes and len(text) < 40)
    return {
        "passed": passed,
        "quality_basis": "heuristic_marker_gate",
        "chars": len(text),
        "missing_markers": missing,
        "warnings": warnings,
    }
