"""Generic policy v2 candidates and their SessionStart/SubagentStart injection (P1-7).

Three candidates are built from fixed clauses; nothing in them depends on the
task, and none names a model, an effort level or a switch:

  C1  scope: do exactly what was asked, keep the safety floor, one focused
      check, say so when the request is ambiguous or risky;
  C2  C1 plus turn economy (batch reads, targeted ranges, no re-reads,
      bounded command output);
  C3  C2 plus a result-first, terse final reply that expands for security,
      failure or ambiguity.

N1..N3 are the neutral_ctrl texts: plain facts with no instruction, each
length-matched (o200k_base, within 5%) to C1..C3 and delivered through the
same channel with the same marker form, so an arm cannot tell them apart by
the wrapper. Every injected text starts with the marker line
'TOKENME POLICY v<ver> <sha8>' (sha8: the SHA-256 of the body).

Injection is OFF by default. tokenme/hooks/entry.py emits additionalContext
only when TOKENME_POLICY names one of POLICY_IDS. Which candidate (if any)
becomes the default is decided by the fixed rule in
docs/policy-selection-rule.md, never by this module.

Stdlib only; no tiktoken on the hook path. The o200k_base counts below are
pinned by tests/test_policy.py against the real encoder (exact CI leg); a
count is used only while its text hash matches.
"""
from __future__ import annotations

import hashlib
import json
import os

POLICY_VERSION = "2"
ENV = "TOKENME_POLICY"
MAX_TOKENS = 150                 # o200k_base, marker included
MAX_CHARS = 10000                # host additionalContext cap (hostcaps)

CANDIDATES = ("C1", "C2", "C3")
NEUTRALS = ("N1", "N2", "N3")
POLICY_IDS = CANDIDATES + NEUTRALS
NEUTRAL_FOR = {"N1": "C1", "N2": "C2", "N3": "C3"}

# Phrases that must appear in SKILL.md, its references, prompt.COMPILED_CORE
# and every candidate (the drift test in tests/test_policy.py).
INVARIANT_PHRASES = ("validation", "security", "exact", "check")
# Never in a policy text: the policy must not steer model or effort choice.
FORBIDDEN_WORDS = ("model", "effort", "switch to")

# ── fixed clauses ────────────────────────────────────────────────────────────
CLAUSE_SCOPE = (
    "Do exactly what was asked; add no unrequested features, refactors, files or "
    "dependencies. Keep validation, security checks, error handling and exact identifiers. "
    "When done, run one focused check (nearest test, build or command) and stop when it "
    "passes. If the request is ambiguous or risky, say so instead of guessing."
)
CLAUSE_TURNS = (
    "Save turns: batch independent reads, read targeted ranges of large files, never "
    "re-read unchanged files, and bound long command output (match caps, --stat, head)."
)
CLAUSE_SUMMARY = (
    "Final reply: result first, then the check run, in at most two sentences; give exact "
    "errors, warnings and next steps in full for security, failure or ambiguity."
)

_CLAUSES = {
    "C1": (CLAUSE_SCOPE,),
    "C2": (CLAUSE_SCOPE, CLAUSE_TURNS),
    "C3": (CLAUSE_SCOPE, CLAUSE_TURNS, CLAUSE_SUMMARY),
}

# Neutral control: sentences of plain fact; Nk is the first _NEUTRAL_LEN[k].
_NEUTRAL_SENTENCES = (
    "Reference note: water on Earth moves in a continuous cycle.",
    "Sunlight warms oceans, lakes and rivers, and some of the surface water "
    "evaporates into the air.",
    "Plants also release water vapour through their leaves.",
    "As the moist air rises it cools, and the vapour condenses into tiny droplets "
    "that form clouds.",
    "When the droplets grow heavy enough they fall as rain, snow, sleet or hail.",
    "Some of that water runs off into streams and returns to the sea.",
    "Some soaks into the soil and refills underground aquifers, where it can stay "
    "for thousands of years.",
    "Glaciers and ice caps hold most of the fresh water on the planet.",
)
_NEUTRAL_LEN = {"N1": 4, "N2": 6, "N3": 8}


def body(pid: str) -> str:
    """The text of *pid* without its marker line."""
    if pid in _CLAUSES:
        return " ".join(_CLAUSES[pid])
    if pid in _NEUTRAL_LEN:
        return " ".join(_NEUTRAL_SENTENCES[:_NEUTRAL_LEN[pid]])
    raise KeyError(pid)


# NEUTRAL_TEXT[Ck]: the length-matched neutral body for candidate Ck.
NEUTRAL_TEXT = {c: body(n) for n, c in NEUTRAL_FOR.items()}


def sha8(pid: str) -> str:
    return hashlib.sha256(body(pid).encode("utf-8")).hexdigest()[:8]


def marker(pid: str) -> str:
    """'TOKENME POLICY v2 <sha8>': the first line of every injected text."""
    return "TOKENME POLICY v%s %s" % (POLICY_VERSION, sha8(pid))


def text(pid: str) -> str:
    """The injected text: marker line, newline, body."""
    return marker(pid) + "\n" + body(pid)


# o200k_base counts of text(pid), keyed by pid: (sha256 of text, tokens).
# tests/test_policy.py prints the new values when a clause changes.
O200K = {
    "C1": ("764c08510cfea420acdfd0f2ed8d8c9e3a3eb5a47f8e06f0ef8f4ea1ebc10e6d", 78),
    "C2": ("c554aa668b2dadcd2c113ba43cc5143cbe8cff86a0b2b41cf09a8547f418f94c", 111),
    "C3": ("ac183a7617d9e0091b5ed7a98c23026402b72bc1a82e3e999f7c32f442b13d97", 145),
    "N1": ("a259e5116826d8e99fb2b33ad5d423900863488e032118d14620642fea37bb72", 78),
    "N2": ("18e36ac0f9f960f861dc3340ae6196ed4d417aa6e56c89dfeb7d38698e184718", 110),
    "N3": ("a6efb0e400644892a7470e50ab1fa83f708e23e44069979d0cc12ed08fa120ec", 148),
}


def token_count(pid: str):
    """(tokens, method) for text(pid): the pinned o200k count, else '~est'."""
    t = text(pid)
    pinned = O200K.get(pid)
    if pinned and pinned[0] == hashlib.sha256(t.encode("utf-8")).hexdigest():
        return pinned[1], "tiktoken:o200k_base"
    from . import estimate
    estimate.quiet_notice()
    return estimate.count(t, force_heuristic=True)[0], "~est"


_OFF = ("", "0", "off", "false", "no", "none")


def selected(environ=None):
    """The policy id TOKENME_POLICY names, or None.

    Case-insensitive; an unknown value is off, never an error (hooks must not
    fail the host). Unset means the gate-driven default (P4-3,
    tokenme/defaults.py): off until a confirmatory report passes the policy
    gate, then the passing candidate. 0/off/false/no/none is always off.
    """
    env = os.environ if environ is None else environ
    value = str(env.get(ENV, "")).strip().upper()
    if not value:
        from . import defaults
        return defaults.policy_candidate if defaults.policy_enabled else None
    if value.lower() in _OFF:
        return None
    return value if value in POLICY_IDS else None


# ── hook output ──────────────────────────────────────────────────────────────
HOOK_EVENTS = {"session-start": "SessionStart", "subagent-start": "SubagentStart"}


def hook_output(pid: str, mode: str) -> bytes:
    """The hook's stdout for *mode*: a byte-stable hookSpecificOutput object.

    It depends only on the policy and the event: no source, payload, time or
    path goes in, so the bytes (and the prompt-cache prefix) stay identical
    across startup, resume, clear and compact.
    """
    doc = {"hookSpecificOutput": {"hookEventName": HOOK_EVENTS[mode],
                                  "additionalContext": text(pid)}}
    return json.dumps(doc, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True).encode("ascii")


TAIL_BYTES = 1024 * 1024
_COMPACT_BOUNDARY = b"compact_boundary"


def _injected_context(entry: dict):
    """The text of a host-injected context entry, or None for anything else.

    Only the host's own attachment entry counts (Claude Code writes
    {"type": "attachment", "attachment": {"type": "hook_additional_context",
    "content": [...]}}). User text and tool results that merely quote the
    marker are not an injection (THREAT_MODEL.md).
    """
    if entry.get("type") != "attachment":
        return None
    att = entry.get("attachment")
    if isinstance(att, dict):
        if "additional_context" not in str(att.get("type", "")):
            return None
        content = att.get("content")
    else:
        content = entry.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(c for c in content if isinstance(c, str))
    return None


def marker_in_transcript(path, mark: str, tail: int = TAIL_BYTES) -> bool:
    """True if a host-injected context entry carrying *mark* is in the last
    *tail* bytes of *path* after the last compaction boundary, i.e. still in
    the resumed conversation.

    Lines are parsed as JSON: the boundary must be a system entry with
    subtype compact_boundary, and the marker must sit in an injected-context
    attachment (see _injected_context), not in user text or tool output.
    Anything unreadable is False (the caller then injects again).
    """
    if not isinstance(path, str) or not path.endswith(".jsonl"):
        return False
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - tail))
            data = f.read(tail)
    except (OSError, ValueError):
        return False
    bmark = mark.encode("ascii")
    found = False
    lines = data.split(b"\n")
    if size > tail:
        lines = lines[1:]           # the first line is cut by the tail
    for line in lines:
        if bmark not in line and _COMPACT_BOUNDARY not in line:
            continue
        try:
            entry = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("type") == "system" and entry.get("subtype") == "compact_boundary":
            found = False
            continue
        ctx = _injected_context(entry)
        if ctx is not None and mark in ctx:
            found = True
    return found


def agents_md_block(pid: str) -> str:
    """An AGENTS.md block for hosts whose SessionStart context does not reach
    the conversation (opt-in fallback; `tokenme print-agents-md` only prints it).
    """
    return ("<!-- tokenme policy begin: printed by `tokenme print-agents-md`; "
            "remove this block to turn it off -->\n%s\n<!-- tokenme policy end -->"
            % text(pid))
