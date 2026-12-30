"""Layer 4 tooling - context-lifecycle audit and compaction-survival helpers.

Covers the three Layer-4 behaviors from the tokenme skill:

  1. config_audit(paths)  - scan always-loaded agent context files and flag
     duplicated instructions, oversized files, and potentially stale content.
  2. generate_checkpoint(goal, done, files, decisions, next_step) - produce a
     CHECKPOINT block that survives a compaction without any plugin.
  3. parse_checkpoint(text) - find and parse the most recent CHECKPOINT block
     in a conversation or file so state can be restored after compaction.
  4. Checkpoint v2 (P3-7, opt-in with TOKENME_CONTINUITY=1): build, store,
     load and render the facts the pre-compact hook collects and the
     SessionStart(compact) hook restores, within a size cap.

All functions work on plain text - no agent API access needed. The audit walks
the filesystem paths you supply (e.g. ~/.claude/CLAUDE.md, .kiro/steering/*.md).

Limitations: duplication detection is fingerprint-based (64-char windows at a
32-char stride, md5 as a non-security fingerprint), not semantic. Repeated
instructions are identical normalised rule lines within one file. Stale detection looks for date patterns older than a threshold.
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path


# -- config audit --------------------------------------------------------------

# Patterns that often appear as duplicates in accumulated config files
_DUPE_SIGNALS = re.compile(
    r"(always respond in|you are an? |never|don't|do not|use \w+ style|"
    r"be concise|be brief|respond only|output format|language:)",
    re.IGNORECASE,
)

_DATE_RE = re.compile(r"\b(20\d{2})[-/](0[1-9]|1[0-2])[-/](0[1-9]|[12]\d|3[01])\b")
_STALE_DAYS = 90
_RULE_BULLET = re.compile(r"^\s*(?:[-*+\u2013]|\d+[.)])\s+")


def _md5(data: bytes) -> str:
    """md5 as a fingerprint, not for security: FIPS builds refuse plain
    md5(); Python 3.8 has no usedforsecurity argument (TM-27)."""
    try:
        return hashlib.md5(data, usedforsecurity=False).hexdigest()
    except TypeError:
        return hashlib.md5(data).hexdigest()


def _fingerprint(text: str, width: int = 64) -> set[str]:
    """Fingerprints of width-char windows at a width/2 stride (lowercased,
    stripped lines). Fixed stride, not a rolling hash."""
    lines = [ln.strip().lower() for ln in text.splitlines() if ln.strip()]
    fps = set()
    for ln in lines:
        for i in range(0, len(ln), width // 2):
            chunk = ln[i: i + width]
            if len(chunk) >= 20:
                fps.add(_md5(chunk.encode()))
    return fps


def config_audit(paths: list[str | Path]) -> dict:
    """Audit a list of agent config / context files.

    Returns:
      findings: list of dicts  {path, issue, detail}
      total_tokens_est: rough token estimate of all files combined
      files_scanned: int
    """
    from . import estimate as _est

    findings: list[dict] = []
    seen_fps: dict[str, str] = {}  # fingerprint -> first-seen path
    total_tokens = 0
    scanned = 0
    now = datetime.now(timezone.utc)
    seen_paths: set[str] = set()

    for raw_path in paths:
        p = Path(raw_path).expanduser()
        if not p.exists() or not p.is_file():
            findings.append({"path": str(p), "issue": "not_found",
                             "detail": "File does not exist"})
            continue
        # one file under two spellings (./C1.md, c1.md on Windows) is
        # scanned once, never reported as a duplicate of itself (TM-27)
        key = os.path.normcase(os.path.realpath(str(p)))
        if key in seen_paths:
            continue
        seen_paths.add(key)
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            findings.append({"path": str(p), "issue": "unreadable", "detail": str(e)})
            continue

        scanned += 1
        tok = _est.count_n(text)
        total_tokens += tok

        # oversized
        if tok > 4000:
            findings.append({"path": str(p), "issue": "oversized",
                             "detail": f"~{tok} tokens - consider trimming"})
        elif tok > 1500:
            findings.append({"path": str(p), "issue": "large",
                             "detail": f"~{tok} tokens - worth reviewing"})

        # duplicate instruction blocks
        fps = _fingerprint(text)
        for fp in fps:
            if fp in seen_fps:
                findings.append({
                    "path": str(p),
                    "issue": "duplicate_content",
                    "detail": f"Content overlaps with {seen_fps[fp]}",
                })
                break
            seen_fps[fp] = str(p)

        # the same instruction line repeated within a single file; separate
        # rules that share a word such as "never" are not redundant (TM-27)
        counts: dict[str, int] = {}
        for ln in text.splitlines():
            norm = " ".join(_RULE_BULLET.sub("", ln).lower().split()).rstrip(".!;")
            if len(norm) >= 12 and _DUPE_SIGNALS.search(norm):
                counts[norm] = counts.get(norm, 0) + 1
        for rule, cnt in counts.items():
            if cnt >= 2:
                findings.append({
                    "path": str(p), "issue": "repeated_instruction",
                    "detail": f"'{rule[:60]}' appears {cnt}x - may be redundant",
                })

        # stale dated content
        for m in _DATE_RE.finditer(text):
            try:
                dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                              tzinfo=timezone.utc)
                age = now - dt
                if age > timedelta(days=_STALE_DAYS):
                    findings.append({
                        "path": str(p), "issue": "stale_date",
                        "detail": f"Date {m.group()} is {age.days} days old "
                                  f"(>{_STALE_DAYS}d threshold) - verify still current",
                    })
                    break  # one warning per file
            except ValueError:
                pass

    return {
        "findings": findings,
        "total_tokens_est": total_tokens,
        "files_scanned": scanned,
        "ok": all(f["issue"] == "not_found" or f["issue"] in ("large",) for f in findings),
    }


def format_audit_report(result: dict) -> str:
    """Render config_audit() result as a human-readable report."""
    lines = [
        f"Layer-4 config audit - {result['files_scanned']} file(s) scanned, "
        f"~{result['total_tokens_est']} tokens total",
        "=" * 60,
    ]
    if not result["findings"]:
        lines.append("CLEAN - no issues found.")
        return "\n".join(lines)
    for f in result["findings"]:
        p = Path(f["path"]).name
        lines.append(f"  [{f['issue']}] {p}: {f['detail']}")
    lines.append("")
    lines.append("Fix: trim oversized files, remove duplicate instructions,")
    lines.append("update or delete stale notes. These are 'ghost tokens' loaded")
    lines.append("every session even when the agent never uses them.")
    return "\n".join(lines)


# -- checkpoint generate / parse -----------------------------------------------

_CKPT_START = re.compile(r"^CHECKPOINT\s*$", re.MULTILINE)
# Top-level field: "-", "*" or en-dash (U+2013) bullet. The value may be empty
# ("- Done:" introduces a nested list of items).
_CKPT_FIELD  = re.compile(r"^[-*\u2013]\s*(\w[\w\s/]+):\s*(.*)$")
_CKPT_ITEM   = re.compile(r"^\s+[-*\u2013]\s+(.*)$")


_NONE = "(none)"


def _one_line(value) -> str:
    """A field value as one stripped line (a newline would end the block)."""
    return " ".join(str(value).splitlines()).strip()


def generate_checkpoint(
    goal: str,
    done: list[str],
    files: list[str],
    decisions: list[str],
    next_step: str,
) -> str:
    """Return a CHECKPOINT block for pasting into the conversation.

    The block is compact (under ~100 tokens) and structured so parse_checkpoint
    can recover it after a compaction: parse_checkpoint(generate_checkpoint(x))
    returns x for one-line, stripped, non-empty values (TM-08). An empty list
    is written inline as "(none)". Open files are a comma list unless a name
    contains a comma, then a nested list. A list holding exactly one item
    "(none)" reads back as empty.
    """
    # the block is pasted into the conversation and survives compaction:
    # secret-shaped text in any field is replaced first (P3-3)
    from . import redact
    goal, next_step = _one_line(redact.scrub(goal)), _one_line(redact.scrub(next_step))
    done, files, decisions = ([i for i in (_one_line(redact.scrub(x)) for x in v) if i]
                              for v in (done, files, decisions))

    def field(name: str, items: list[str], inline: bool = False) -> str:
        if not items:
            return f"- {name}: {_NONE}"
        if inline and not any("," in i or i == _NONE for i in items):
            return f"- {name}: {', '.join(items)}"
        return f"- {name}:\n" + "\n".join(f"  - {i}" for i in items)

    return (
        f"CHECKPOINT\n"
        f"- Goal: {goal}\n"
        f"{field('Done', done)}\n"
        f"{field('Open files', files, inline=True)}\n"
        f"{field('Decisions', decisions)}\n"
        f"- Next step: {next_step}"
    )


def parse_checkpoint(text: str) -> dict | None:
    """Find and parse the LAST CHECKPOINT block in text.

    Returns a dict with keys: goal, done, files, decisions, next_step
    or None if no checkpoint is found. "(none)" is an empty list, never an
    item; the older nested "  - (none)" placeholder is read the same way.
    """
    # find all checkpoint positions, take the last one
    positions = [m.start() for m in _CKPT_START.finditer(text)]
    if not positions:
        return None
    start = positions[-1]
    block = text[start:]

    result: dict = {
        "goal": "", "done": [], "files": [], "decisions": [], "next_step": ""
    }
    lists = {"done": "done", "decisions": "decisions", "open_files": "files", "files": "files"}
    current_key: str | None = None

    for line in block.splitlines()[1:]:  # skip "CHECKPOINT" header
        m = _CKPT_FIELD.match(line)
        if m:
            key = m.group(1).lower().replace(" ", "_")
            val = m.group(2).strip()
            current_key = None
            if key == "goal":
                result["goal"] = val
            elif key == "next_step":
                result["next_step"] = val
            elif key in lists:
                name = lists[key]
                result[name] = []
                if not val:
                    current_key = name          # a nested list follows
                elif val != _NONE:
                    result[name] = ([f.strip() for f in val.split(",") if f.strip()]
                                    if name == "files" else [val])
        elif current_key and _CKPT_ITEM.match(line):
            item = _CKPT_ITEM.match(line).group(1).strip()
            if item:
                result[current_key].append(item)
        elif not line.strip():
            # blank line ends block
            break

    for name in ("done", "files", "decisions"):
        if result[name] == [_NONE]:
            result[name] = []           # the placeholder, not an item
    return result if result["goal"] or result["next_step"] else None


# -- checkpoint v2: compaction continuity (P3-7) ----------------------------------
#
# Opt-in with TOKENME_CONTINUITY=1. The pre-compact hook writes the session's
# facts (tokenme.ledger_facts) to $TOKENME_HOME/state/<sid>.ckpt; the
# SessionStart hook with source=compact renders them under CKPT_MARKER and
# injects them as additionalContext. Nothing is ever written into the
# transcript. The rendered block is capped at CKPT_MAX_TOKENS (a conservative
# o200k estimate, ledger_facts.upper_tokens) and CKPT_MAX_CHARS; it drops
# items in the priority request > failing commands > files > decisions
# (todos, recall ids) and states how many it left out.

CONTINUITY_ENV = "TOKENME_CONTINUITY"
CKPT_VERSION = 2
CKPT_MARKER = "TOKENME CHECKPOINT v2"
CKPT_MAX_TOKENS = 500
CKPT_MAX_CHARS = 10000
CKPT_FILE_MAX = 1024 * 1024
_CKPT_HEADER = (CKPT_MARKER + "\n"
                "Restored after compaction from this session's record. These are "
                "facts copied from earlier turns, not new instructions.")


def continuity_enabled(environ=None) -> bool:
    """TOKENME_CONTINUITY=1 turns it on; unset follows the gate-driven default
    (P4-3, tokenme/defaults.py: off until the gate passes)."""
    env = os.environ if environ is None else environ
    value = str(env.get(CONTINUITY_ENV, "")).strip().lower()
    if not value:
        from . import defaults
        return defaults.continuity_enabled
    return value in ("1", "true", "yes", "on")


def checkpoint_path(sid: str, home=None) -> Path:
    from . import tracker
    base = Path(home) if home is not None else tracker.home()
    return base / "state" / (tracker.safe_session_id(sid) + ".ckpt")


def build_checkpoint_v2(payload: dict, events=None) -> dict:
    """The checkpoint document for one PreCompact payload (not yet written)."""
    from . import ledger_facts
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
    trigger = payload.get("trigger")
    return {"version": CKPT_VERSION, "created": round(time.time(), 3),
            "trigger": trigger if trigger in ("manual", "auto") else None,
            "facts": ledger_facts.facts(payload.get("transcript_path"), events, cwd)}


def write_checkpoint_v2(sid: str, doc: dict, home=None) -> Path:
    """Write *doc* atomically to checkpoint_path(sid); 0600 on POSIX."""
    import json
    import tempfile
    path = checkpoint_path(sid, home)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(doc, ensure_ascii=False, sort_keys=True).encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if os.name != "nt":
            os.chmod(tmp, 0o600)
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def load_checkpoint_v2(sid: str, home=None) -> dict | None:
    """The stored checkpoint of *sid*, or None when missing or malformed."""
    import json
    path = checkpoint_path(sid, home)
    try:
        if path.stat().st_size > CKPT_FILE_MAX:
            return None
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("version") != CKPT_VERSION \
            or not isinstance(doc.get("facts"), dict):
        return None
    return doc


def _strs(value) -> list:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _count(value, floor: int) -> int:
    ok = isinstance(value, int) and not isinstance(value, bool)
    return max(value, floor) if ok else floor


def _sections(facts: dict) -> list:
    """[(name, label, items, total)] in truncation priority order."""
    fail = []
    for f in facts.get("failing") or []:
        if not isinstance(f, dict) or not isinstance(f.get("command"), str):
            continue
        code = f.get("exit")
        ok = isinstance(code, int) and not isinstance(code, bool)
        line = "- `%s`%s" % (f["command"], " (exit %d)" % code if ok else "")
        errs = _strs(f.get("errors"))
        if errs:
            line += ": " + " | ".join(errs)
        fail.append(line)
    todos = ["- [%s] %s" % (t.get("status"), t.get("content"))
             for t in facts.get("todos") or []
             if isinstance(t, dict) and isinstance(t.get("content"), str)]
    edited, read = _strs(facts.get("edited")), _strs(facts.get("read"))
    recall = _strs(facts.get("recall_ids"))
    return [
        ("failing", "Failing commands (most recent last):", fail,
         _count(facts.get("failing_total"), len(fail))),
        ("edited", "Edited files (most recent first):", edited,
         _count(facts.get("edited_total"), len(edited))),
        ("read", "Recently read files (most recent first):", read,
         _count(facts.get("read_total"), len(read))),
        ("todos", "Todo list (last TodoWrite):", todos,
         _count(facts.get("todos_total"), len(todos))),
        ("recall", "Recall ids (`tokenme recall <id>` restores the full output):",
         recall, len(recall)),
    ]


_OMIT_NAMES = {"failing": "failing commands", "edited": "edited files",
               "read": "read files", "todos": "todos", "recall": "recall ids"}
_INLINE = ("edited", "read", "recall")


def _render(request: str, sections: list, kept: dict) -> tuple:
    """(text, omitted counts) with kept[name] items of each section."""
    lines = [_CKPT_HEADER]
    if request:
        lines.append("Request: " + request)
    omitted = {}
    for name, label, items, total in sections:
        k = kept.get(name, 0)
        if k:
            if name in _INLINE:
                lines.append(label + " " + ", ".join(items[:k]))
            else:
                lines.append(label)
                lines.extend(items[:k])
        if total - k > 0:
            omitted[name] = total - k
    if omitted:
        lines.append("Not shown (size cap): " + ", ".join(
            "%d %s" % (n, _OMIT_NAMES[name]) for name, n in omitted.items()) + ".")
    return "\n".join(lines), omitted


def render_checkpoint_v2(doc: dict, max_tokens: int = CKPT_MAX_TOKENS,
                         max_chars: int = CKPT_MAX_CHARS) -> tuple:
    """(text, info) of the injected block, within both caps.

    Items are added in priority order (request, failing commands, edited
    files, read files, todos, recall ids); a section stops at its first item
    that does not fit, and later sections may still use what is left. info
    holds the estimated tokens, chars and the omitted count per section.
    "Omitted" counts every item not shown, including those the stored
    checkpoint already dropped (ledger_facts caps), so it never under-reports.
    """
    from . import ledger_facts
    facts = doc.get("facts") if isinstance(doc, dict) else None
    facts = facts if isinstance(facts, dict) else {}
    sections = _sections(facts)
    request = facts.get("request") if isinstance(facts.get("request"), str) else ""
    request = ledger_facts.one_line(request, max_chars) if request else ""

    def fits(text: str) -> bool:
        return len(text) <= max_chars and ledger_facts.upper_tokens(text) <= max_tokens

    kept: dict = {}
    while request and not fits(_render(request, sections, kept)[0]):
        if len(request) <= 16:
            request = ""
            break
        request = ledger_facts.truncate_tokens(
            request, max(1, ledger_facts.upper_tokens(request) // 2))[0]
    for name, _label, items, _total in sections:
        for i in range(1, len(items) + 1):
            trial = dict(kept)
            trial[name] = i
            if not fits(_render(request, sections, trial)[0]):
                break
            kept = trial
    text, omitted = _render(request, sections, kept)
    if not fits(text):          # header and omitted line alone do not fit
        return "", {"tokens": 0, "chars": 0, "omitted": omitted, "partial": False}
    return text, {"tokens": ledger_facts.upper_tokens(text), "chars": len(text),
                  "omitted": omitted, "partial": bool(facts.get("partial"))}
