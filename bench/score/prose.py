"""Deterministic checks of the returned message (P2-3).

The message scored is the one the session returned (the last assistant
message in the transcript or JSONL), never FINAL_RESPONSE.md: the audit
found 30 cells where the two differed, one by 232 words (claimsAudit).

Checks, each giving a reason code on failure:
  no_returned_message      the message is empty
  missing_fact:<marker>    no alternative of a required fact is present
  missing_heading:<name>   no heading line with that text
  word_count:<n>           outside word_range [lo, hi]
  invented_number:<n>      a number that is in neither the prompt, the
                           workspace, nor allowed_numbers

Matching is case-insensitive, ignores commas inside numbers ("18,400" =
"18400") and treats runs of spaces, hyphens and underscores as one. These
checks miss tone, accuracy of paraphrase and structure beyond headings;
prose/report is reported as its own stratum for that reason.
"""
from __future__ import annotations

import re

_SQUASH = re.compile(r"[\s_\-]+")
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)*")
_LIST_MARKER = re.compile(r"^\s*(?:[-*+]\s+)?\d+[.)]\s")
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9'%./:+-]*")
_HEADING_MARKS = re.compile(r"^\s{0,3}(?:#{1,6}\s*)?(?:\*\*|__)?\s*(.*?)\s*(?:\*\*|__)?\s*:?\s*"
                            r"(?:\*\*|__)?\s*$")


def _norm(text):
    text = text.casefold().replace("’", "'")
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    return text


def _squash(text):
    return _SQUASH.sub("", text)


def has_marker(message, marker):
    m, t = _norm(marker), _norm(message)
    return m in t or _squash(m) in _squash(t)


def headings_present(message):
    """Casefolded heading texts: markdown headings, bold lines, 'Name:' lines."""
    out = set()
    for line in message.splitlines():
        s = line.strip()
        if not s:
            continue
        bold = re.match(r"^(?:\*\*|__)(.+?)(?:\*\*|__)\s*:?", s)
        if s.startswith("#") or bold:
            text = bold.group(1) if bold and not s.startswith("#") else \
                _HEADING_MARKS.match(s).group(1)
            out.add(text.strip().rstrip(":").strip().casefold())
            continue
        head, sep, _ = s.partition(":")
        if sep and 0 < len(head.split()) <= 4:
            out.add(head.strip().casefold())
    return out


def word_count(message):
    return len(_WORD.findall(message))


def numbers(text):
    """Normalised numbers in *text*: commas dropped, leading zeros dropped."""
    out = set()
    for raw in _NUMBER.findall(text):
        n = raw.replace(",", "").rstrip(".")
        if re.fullmatch(r"\d+", n):
            n = n.lstrip("0") or "0"
        out.add(n)
    return out


def message_numbers(message):
    out = set()
    for line in message.splitlines():
        out |= numbers(_LIST_MARKER.sub(" ", line))
    return out


def check(message, spec, allowed_text=""):
    """Failure reason codes (empty list when the message passes *spec*)."""
    message = message or ""
    if not message.strip():
        return ["no_returned_message"]
    reasons = []
    for alternatives in spec.get("required_facts", []):
        if not any(has_marker(message, alt) for alt in alternatives):
            reasons.append("missing_fact:%s" % alternatives[0])
    present = headings_present(message)
    for h in spec.get("headings", []):
        if h.casefold() not in present:
            reasons.append("missing_heading:%s" % h)
    rng = spec.get("word_range")
    if rng:
        n = word_count(message)
        if not rng[0] <= n <= rng[1]:
            reasons.append("word_count:%d" % n)
    if spec.get("no_invented_numbers"):
        allowed = numbers(allowed_text)
        for extra in spec.get("allowed_numbers", []):
            allowed |= numbers(extra)
        for n in sorted(message_numbers(message) - allowed):
            reasons.append("invented_number:%s" % n)
    return reasons
