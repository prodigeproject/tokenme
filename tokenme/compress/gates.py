"""Plan accounting, marker grammar and the fail-closed gates (P3-2).

Every gate fails closed: a candidate that does not pass is dropped and the
raw output is shown unchanged.

1. structure/count gate: every non-marker output line is a raw line in raw
   order, and the marker counts add up exactly to the raw lines not shown
   (grep, JSON and diff have their own exact verifiers);
2. anchor gate: the anchors of the kind's must-keep classes are re-extracted
   from raw and must all be present in the output;
3. secret gate: raw that tokenme.redact flags is never compressed and never
   persisted;
4. net-win gate in real tokens, counting every byte we add (markers and the
   recall footer): saved >= max(MIN_SAVED_TOKENS, 10% of raw).

Ported from TokenMe's own clean-room prototype; no third-party code.
Stdlib only, Python 3.8+.
"""
from __future__ import annotations

import re
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from tokenme import estimate, redact
from .patterns import token_anchors
from .result import Candidate

MIN_SAVED_TOKENS = 24
MIN_SAVED_PERCENT = 10

# Marker grammar. Every line we add starts with "[tokenme" (diff hunk
# headers we recount carry it after the second "@@"), so it can be told
# apart from raw lines by the gates and by the idempotence check.
MARKER_TEXT = "[tokenme:"
HAS_MARKER_RE = re.compile(r"\[tokenme(?::| table )")
MARKER_LINE_RE = re.compile(
    r"^[ \t]*\[tokenme: (?:(?P<recall>recall )|(?P<x>×)?(?P<plus>\+)?(?P<n>\d+) )[^\]]*\](?P<rest>.*)$")
# '@@ -A,B +C,D @@ [tokenme: hunk header L5 recounted; 12 unchanged context
# lines elided L6-17; ...] <raw header>' : a valid hunk header for git apply.
DIFF_MARKER_RE = re.compile(
    r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@ \[tokenme: (?P<body>[^\]]*)\](?P<rest>.*)$")
_DIFF_PART_RE = re.compile(
    r"^(?:hunk header L\d+ recounted|(?P<n>\d+) unchanged context lines elided L\d+(?:-\d+)?)$")


def diff_marker_claim(line: str) -> Optional[int]:
    """Raw lines a recounted diff hunk header stands for, or None."""
    m = DIFF_MARKER_RE.match(line.rstrip("\r"))
    if not m:
        return None
    total = 0
    for part in m.group("body").split("; "):
        pm = _DIFF_PART_RE.match(part)
        if not pm:
            return None
        total += int(pm.group("n")) if pm.group("n") else 1
    return total


def marker_claim(line: str) -> Optional[int]:
    """None for a raw line; else how many raw lines the marker stands for
    (0 for the recall footer). '+N more' grep markers return -N."""
    m = MARKER_LINE_RE.match(line)
    if m:
        if m.group("recall"):
            return 0
        n = int(m.group("n"))
        return -n if m.group("plus") else n
    return diff_marker_claim(line)


def is_marker_line(line: str) -> bool:
    return marker_claim(line) is not None


def strip_marker_prefix(line: str) -> Optional[str]:
    """None for pure marker lines; template text for group lines; line otherwise."""
    m = MARKER_LINE_RE.match(line)
    if not m:
        return None if diff_marker_claim(line) is not None else line
    rest = m.group("rest").strip()
    return rest if rest else None


# --------------------------------------------------------------------------
# Plan: per raw line keep / elide / group
# --------------------------------------------------------------------------

class Plan:
    """Per-raw-line plan: keep / elide / group. Rendering derives every marker
    count from the plan, and accounting proves each raw line is used once."""

    def __init__(self, n: int):
        self.n = n
        self.ops: List[Tuple[int, int, str, object]] = []
        self._seq = 0

    def _add(self, pos: int, kind: str, payload: object) -> None:
        self.ops.append((pos, self._seq, kind, payload))
        self._seq += 1

    def keep(self, i: int) -> None:
        self._add(i, "keep", i)

    def elide(self, idxs: Sequence[int], label: str, indent: str = "", at_end: bool = False) -> None:
        idxs = sorted(idxs)
        if idxs:
            self._add(idxs[-1] if at_end else idxs[0], "elide", (tuple(idxs), label, indent))

    def group(self, idxs: Sequence[int], template: str) -> None:
        idxs = sorted(idxs)
        if idxs:
            self._add(idxs[0], "group", (tuple(idxs), template))

    def accounting_ok(self) -> bool:
        seen = [0] * self.n
        for _, _, kind, payload in self.ops:
            idxs = (payload,) if kind == "keep" else payload[0]  # type: ignore[index]
            for i in idxs:  # type: ignore[union-attr]
                if i < 0 or i >= self.n:
                    return False
                seen[i] += 1
        return all(s == 1 for s in seen)

    def lossy(self) -> bool:
        return any(k != "keep" for _, _, k, _ in self.ops)

    def render(self, lines: Sequence[str]) -> List[str]:
        out: List[str] = []
        for _, _, kind, payload in sorted(self.ops, key=lambda o: (o[0], o[1])):
            if kind == "keep":
                out.append(lines[payload])  # type: ignore[index]
            elif kind == "elide":
                idxs, label, indent = payload  # type: ignore[misc]
                out.append(indent + elide_marker(idxs, label))
            else:
                idxs, template = payload  # type: ignore[misc]
                out.append("[tokenme: ×%d %s] %s" % (len(idxs), range_text(idxs)[0], template))
        return out


def range_text(idxs: Sequence[int]) -> Tuple[str, bool]:
    a, b = idxs[0] + 1, idxs[-1] + 1
    contiguous = (b - a + 1) == len(idxs)
    return ("L%d" % a if a == b else "L%d-%d" % (a, b)), contiguous


def elide_marker(idxs: Sequence[int], label: str) -> str:
    rng, contiguous = range_text(idxs)
    if contiguous:
        return "[tokenme: %d %s elided %s]" % (len(idxs), label, rng)
    return "[tokenme: %d %s elided within %s]" % (len(idxs), label, rng)


def footer(rid: str) -> str:
    """Recall footer: reads as the command that restores the raw lines."""
    return "[tokenme: recall %s --lines A:B]" % rid


def runs(idxs: Sequence[int]) -> List[List[int]]:
    out: List[List[int]] = []
    for i in sorted(idxs):
        if out and out[-1][-1] == i - 1:
            out[-1].append(i)
        else:
            out.append([i])
    return out


def worth_eliding(lines: Sequence[str], idxs: Sequence[int], label: str, indent: str = "") -> bool:
    """A marker must cost clearly less than what it replaces (cheap estimate;
    the real-token net-win gate still runs on the whole output)."""
    content = "\n".join(lines[i] for i in idxs)
    marker = indent + elide_marker(sorted(idxs), label)
    return estimate.heuristic_tokens(content) >= 1.5 * estimate.heuristic_tokens(marker)


def plan_from_labels(lines: Sequence[str], labels: Sequence[Optional[str]], min_run: int = 2,
                     max_markers: int = 6, protected=frozenset()) -> Plan:
    """labels[i] is None (keep) or an elision label. Contiguous runs of one
    label become one marker; a label with too many runs is elided with one
    non-contiguous marker; runs too short to pay for a marker are kept.
    Lines in *protected* (they hold a secret, gate 3) are always kept."""
    if protected:
        labels = [None if i in protected else lab for i, lab in enumerate(labels)]
    n = len(lines)
    plan = Plan(n)
    by_label: Dict[str, List[int]] = {}
    for i, lab in enumerate(labels):
        if lab is None:
            plan.keep(i)
        else:
            by_label.setdefault(lab, []).append(i)
    for lab, idxs in by_label.items():
        rs = runs(idxs)
        long_runs = [r for r in rs if len(r) >= min_run and worth_eliding(lines, r, lab)]
        if len(long_runs) > max_markers and worth_eliding(lines, idxs, lab):
            plan.elide(idxs, lab)
            continue
        for r in rs:
            if len(r) >= min_run and worth_eliding(lines, r, lab):
                plan.elide(r, lab)
            else:
                for i in r:
                    plan.keep(i)
    return plan


def nothing(kind: str) -> Candidate:
    """Format validated, but no line is worth dropping."""
    return Candidate("", False, kind, "nothing")


def candidate_from_plan(ctx, plan: Plan, kind: str, use_raw: bool = False) -> Candidate:
    if not plan.accounting_ok():
        raise RuntimeError("plan accounting failed")
    if not plan.lossy():
        return nothing(kind)
    out = plan.render(ctx.raw_lines if use_raw else ctx.lines)
    return Candidate("\n".join(out), True, kind, "raw_lines" if use_raw else "lines")


def restrict_labels(labels: Sequence[Optional[str]], allowed: Sequence[str],
                    protect_tail: int = 0) -> List[Optional[str]]:
    """Failure mode: keep every line whose label is not strict noise, and the
    last *protect_tail* lines whatever their label."""
    n = len(labels)
    out = [lab if lab in allowed else None for lab in labels]
    for i in range(max(0, n - protect_tail), n):
        out[i] = None
    return out


# --------------------------------------------------------------------------
# Gate 1: structure / exact counts
# --------------------------------------------------------------------------

def structure_gate(ref_lines: Sequence[str], out_text: str) -> Optional[str]:
    """Every non-marker output line is a ref line, in order; marker counts add up."""
    j = 0
    claimed = 0
    verbatim = 0
    nref = len(ref_lines)
    for ol in out_text.split("\n"):
        c = marker_claim(ol)
        if c is not None:
            if c < 0:
                return "unexpected +N marker"
            claimed += c
            continue
        while j < nref and ref_lines[j] != ol:
            j += 1
        if j >= nref:
            return "output line not found in raw order: %r" % ol[:60]
        j += 1
        verbatim += 1
    if verbatim + claimed != nref:
        return "count mismatch: %d shown + %d claimed != %d raw" % (verbatim, claimed, nref)
    return None


# --------------------------------------------------------------------------
# Gate 2: anchors
# --------------------------------------------------------------------------

LINE_CLASSES = frozenset({"error_line", "summary_line", "header_line", "subject_line",
                          "changed_path", "status_line", "grep_file_count", "stat_line"})


def anchor_gate(want: Dict[str, List[str]], out_text: str) -> Tuple[int, int, List[str]]:
    """(kept, total, missing) of the anchors *want* (extracted from raw)."""
    out_lines = out_text.split("\n")
    line_set = set(l for l in out_lines if not is_marker_line(l))
    token_text = [t for t in (strip_marker_prefix(l) for l in out_lines) if t is not None]
    acc: Dict[str, List[str]] = {}
    for l in token_text:
        token_anchors(l, ("fileline", "pyframe", "hexid"), acc)
    have = {k: set(v) for k, v in acc.items()}
    blob = "\n".join(token_text)
    total = kept = 0
    missing: List[str] = []
    for cls, vals in want.items():
        for v in vals:
            total += 1
            if cls in LINE_CLASSES:
                ok = v in line_set
            elif cls in ("fileline", "pyframe", "hexid"):
                ok = v in have.get(cls, set())
            else:  # identifiers (failing test ids): bounded occurrence in output
                ok = re.search(r"(?<![\w.])" + re.escape(v) + r"(?![\w])", blob) is not None
            if ok:
                kept += 1
            else:
                missing.append("%s:%s" % (cls, v[:80]))
    return kept, total, missing


# --------------------------------------------------------------------------
# Gate 3: secrets
# --------------------------------------------------------------------------

def secret_gate(text: str) -> Optional[str]:
    """The first secret class tokenme.redact finds in *text*, or None."""
    return redact.first_kind(text)


SECRET_GATE_ENV = "TOKENME_SECRET_GATE"   # 'whole': refuse any output with a secret
SECRET_MAX_LINE_FRACTION = 4               # protect at most 1/4 of the lines
SECRET_REFUSE_CLASSES = frozenset({"pem"})  # a key block spans lines: refuse it whole


class SecretProtection:
    """Per-line secret handling for one output (gate 3).

    * lines: raw line indexes that hold (part of) a secret-shaped span;
    * secrets: the span strings, every one of which the output must show;
    * masked_text, masked_bytes: raw with each protected line replaced by a
      placeholder, scanned clean. Only this is ever written to the recall store, so `tokenme recall`
      restores every elided line byte-exact and never returns a secret.
    """

    def __init__(self, lines, secrets, masked_text):
        self.lines = frozenset(lines)
        self.secrets = tuple(secrets)
        self.masked_text = masked_text
        self.masked_bytes = masked_text.encode("utf-8", "surrogateescape")

    def shown_in(self, body: str) -> bool:
        return all(s in body for s in self.secrets)


def _line_spans(raw_lines: Sequence[str]):
    """(index, line, start offset in the joined text) for each raw line."""
    pos = 0
    for i, l in enumerate(raw_lines):
        yield i, l, pos
        pos += len(l) + 1


def placeholder(i: int) -> str:
    return "[tokenme: L%d not stored, it holds a secret-shaped string]" % (i + 1)


def secret_protection(text: str, raw_lines: Sequence[str]):
    """None (no secret), False (refuse the whole output) or SecretProtection."""
    import os
    hits = redact.find(text)
    if not hits:
        return None
    if os.environ.get(SECRET_GATE_ENV, "").strip().lower() == "whole":
        return False
    if any(cls in SECRET_REFUSE_CLASSES for cls, _, _ in hits):
        return False
    starts = [pos for _, _, pos in _line_spans(raw_lines)]
    protected, secrets = set(), []
    k = 0
    for _, a, b in hits:          # find() sorts hits by start: one forward scan
        while k + 1 < len(starts) and starts[k + 1] <= a:
            k += 1
        j = k
        while j + 1 < len(starts) and starts[j + 1] <= max(a, b - 1):
            j += 1
        protected.update(range(k, j + 1))
        secrets.append(text[a:b])
    if len(protected) * SECRET_MAX_LINE_FRACTION > len(raw_lines):
        return False
    masked = [placeholder(i) if i in protected else l for i, l in enumerate(raw_lines)]
    mtext = "\n".join(masked) + ("\n" if text.endswith("\n") else "")
    if redact.find(mtext):
        return False
    return SecretProtection(protected, secrets, mtext)


# --------------------------------------------------------------------------
# Gate 4: net win in tokens
# --------------------------------------------------------------------------

def _token_safe(text: str) -> str:
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def count_tokens(text: str, force_heuristic: bool = False,
                 counter: Optional[Callable] = None) -> Tuple[int, str]:
    """(tokens, method): o200k_base when its BPE is cached locally (never a
    download, TM-32), else the calibrated '~est' heuristic. *counter* is a
    caller-supplied function text -> int or (int, method)."""
    safe = _token_safe(text)
    if counter is not None and not force_heuristic:
        got = counter(safe)
        if isinstance(got, tuple):
            return int(got[0]), str(got[1])
        return int(got), "custom"
    return estimate.count_with_encoding(safe, "o200k_base", force_heuristic=force_heuristic)


def count_pair(a: str, b: str, counter: Optional[Callable] = None) -> Tuple[int, int, str]:
    na, ma = count_tokens(a, counter=counter)
    nb, mb = count_tokens(b, counter=counter)
    if ma != mb:  # never compare tokens from two different counters
        na, ma = count_tokens(a, force_heuristic=True)
        nb, mb = count_tokens(b, force_heuristic=True)
    return na, nb, ma


def required_saving(raw_tokens: int) -> int:
    return max(MIN_SAVED_TOKENS, -(-raw_tokens * MIN_SAVED_PERCENT // 100))
