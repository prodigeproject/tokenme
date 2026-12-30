"""Deterministic context packing and optional compressor contracts.

The default packer is lossless: it selects whole segments and never rewrites
their bytes.  A compressor is an explicit plugin, and its claims are verified,
not trusted (compressor contract v2, P3-1 / TM-17):

* ``original_sha256`` is mandatory and must match the segment text.
* A lossless claim needs proof: the plugin's ``decompress(result)`` must
  reproduce the original bytes, or every non-marker output line must be an
  original line, in order, with ``[tokenme: N ...]`` marker counts adding up
  exactly to the lines not shown.  A structural pass that elides lines
  (N > 0) is only accepted when its ``recovery_handle`` recalls the original
  bytes; markers alone are ``unverified_lossless``.
* A lossy result needs a host-registered ``recall(handle)`` that returns the
  original bytes.  Durable recall belongs in the host (or the Tokenisme
  gateway); TokenMe only checks it.
* Pinned (security / error) segments are never transformed unless the caller
  passes ``allow_pinned_transform=True`` and the result round-trips through
  ``decompress``.
* The saving is measured in tokens of the final text, markers included, and
  must be at least ``max(24, 10% of raw)``.

Any failed check keeps the original segment and records the reason.
"""
from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from typing import Callable, Iterable, Protocol, Union

from . import estimate


@dataclass(frozen=True)
class ContextSegment:
    id: str
    text: str
    kind: str = "text"
    priority: int = 0
    relevance: float = 0.0
    recency: float = 0.0
    error: bool = False
    security: bool = False
    stable: bool = False
    provenance: str = ""


@dataclass(frozen=True)
class CompressionResult:
    text: str
    method: str
    lossless: bool
    reversible: bool = False
    recovery_handle: str | None = None
    # Mandatory since contract v2: an empty value is rejected as missing_hash.
    original_sha256: str = ""
    reason: str = ""


@dataclass(frozen=True)
class PackedContext:
    text: str
    segments: tuple[ContextSegment, ...]
    dropped: tuple[ContextSegment, ...]
    estimated_tokens: int
    budget_tokens: int | None
    basis: str
    compression: tuple[dict, ...] = ()


class Compressor(Protocol):
    """A plugin.  It may also define ``decompress(result) -> str | bytes``;
    that is the only way to prove a lossless claim that rewrites lines."""
    name: str

    def compress(self, segment: ContextSegment) -> CompressionResult:
        ...


RecallFn = Callable[[str], Union[str, bytes, None]]

_COMPRESSORS: dict[str, Compressor] = {}
_RECALL: list[RecallFn] = []

# Net-win gate: saved >= max(_MIN_SAVED_TOKENS, _MIN_SAVED_RATIO * raw).
_MIN_SAVED_TOKENS = 24
_MIN_SAVED_RATIO = 0.10

# Marker lines a compressor may add.  "[tokenme: N ...]" claims N elided
# lines; "[tokenme: recall ...]" is a footer and claims none.
_MARKER_LINE_RE = re.compile(
    r"^[ \t]*\[tokenme: (?:(?P<recall>recall )|(?P<n>\d+) )[^\]]*\][ \t]*$")


def register_compressor(compressor: Compressor) -> None:
    name = str(getattr(compressor, "name", "")).strip()
    if not name:
        raise ValueError("compressor needs a name")
    _COMPRESSORS[name] = compressor


def clear_compressors() -> None:
    _COMPRESSORS.clear()


def register_recall(recall: RecallFn) -> None:
    """Register the host's recall(handle) callback (one at a time)."""
    if not callable(recall):
        raise ValueError("recall must be callable")
    _RECALL[:] = [recall]


def clear_recall() -> None:
    _RECALL.clear()


def _tokens(text: str, model: str | None) -> tuple[int, str]:
    return estimate.count_for_model(text, model=model)


def _sha256(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _original_hash(text: str) -> str:
    return _sha256(text)


def _structure_claimed(original: str, out: str) -> int | None:
    """How many lines the markers claim to elide, when every non-marker output
    line is an original line, in original order, and the marker counts add up
    exactly to the original lines not shown; otherwise None."""
    ref = original.split("\n")
    if any(_MARKER_LINE_RE.match(line) for line in ref):
        return None  # raw that already looks like markers is ambiguous
    j = shown = claimed = 0
    for line in out.split("\n"):
        m = _MARKER_LINE_RE.match(line)
        if m:
            if not m.group("recall"):
                claimed += int(m.group("n"))
            continue
        while j < len(ref) and ref[j] != line:
            j += 1
        if j >= len(ref):
            return None
        j += 1
        shown += 1
    return claimed if shown + claimed == len(ref) else None


def _roundtrip_verified(plugin, result: CompressionResult, expected: str) -> bool:
    try:
        restored = plugin.decompress(result)
    except Exception:
        return False
    if not isinstance(restored, (str, bytes)):
        return False
    return _sha256(restored) == expected


def _recall_verified(recall: RecallFn | None, handle: str, expected: str) -> bool:
    if recall is None:
        return False
    try:
        data = recall(handle)
    except Exception:
        return False
    if not isinstance(data, (str, bytes)):
        return False
    return _sha256(data) == expected


def _safe_transform(
    segment: ContextSegment,
    *,
    compressor: str | Compressor | None,
    allow_lossy: bool,
    allow_pinned_transform: bool = False,
    recall: RecallFn | None = None,
    model: str | None = None,
) -> tuple[ContextSegment, dict]:
    """Apply one plugin with fail-closed validation (contract v2)."""
    if compressor is None:
        return segment, {"method": "identity", "accepted": True, "lossless": True}
    plugin = _COMPRESSORS.get(compressor) if isinstance(compressor, str) else compressor
    if plugin is None:
        return segment, {"method": "identity", "accepted": False, "reason": "unknown_compressor"}
    original = segment.text
    try:
        result = plugin.compress(segment)
    except Exception as exc:  # plugin errors never remove original context
        return segment, {"method": getattr(plugin, "name", "plugin"), "accepted": False,
                         "reason": f"plugin_error:{type(exc).__name__}"}
    if not isinstance(result, CompressionResult) or not isinstance(result.text, str):
        return segment, {"method": getattr(plugin, "name", "plugin"), "accepted": False,
                         "reason": "invalid_result"}

    def reject(reason: str) -> tuple[ContextSegment, dict]:
        return segment, {"method": result.method, "accepted": False, "reason": reason}

    expected_hash = _original_hash(original)
    if not result.original_sha256:
        return reject("missing_hash")
    if result.original_sha256 != expected_hash:
        return reject("hash_mismatch")
    if not result.text:
        return reject("empty_result")
    host_recall = recall if recall is not None else (_RECALL[0] if _RECALL else None)
    if result.lossless:
        if callable(getattr(plugin, "decompress", None)):
            verified = "roundtrip" if _roundtrip_verified(plugin, result, expected_hash) else ""
        else:
            claimed = _structure_claimed(original, result.text)
            if claimed == 0:
                verified = "structure"
            elif claimed and result.recovery_handle and _recall_verified(
                    host_recall, result.recovery_handle, expected_hash):
                # elided lines are not in the text, so markers alone prove
                # nothing: only a verified recall makes them recoverable
                verified = "structure+recall"
            else:
                verified = ""
        if not verified:
            return reject("unverified_lossless")
    else:
        if not allow_lossy:
            return reject("lossy_disabled")
        if not result.reversible or not result.recovery_handle:
            return reject("lossy_requires_reversible_recovery")
        if not _recall_verified(host_recall, result.recovery_handle, expected_hash):
            return reject("unverified_recovery")
        verified = "recall"
    if (segment.security or segment.error) and not (
            allow_pinned_transform and verified == "roundtrip"):
        # A structural pass can still elide lines, so only a byte-exact
        # round trip may touch safety context, and only when opted in.
        return reject("pinned")
    raw_tokens, _ = _tokens(original, model)
    out_tokens, _ = _tokens(result.text, model)
    need = max(_MIN_SAVED_TOKENS, int(math.ceil(_MIN_SAVED_RATIO * raw_tokens)))
    if raw_tokens - out_tokens < need:
        return segment, {"method": result.method, "accepted": False, "reason": "net_win",
                         "raw_tokens": raw_tokens, "out_tokens": out_tokens}
    transformed = ContextSegment(
        id=segment.id,
        text=result.text,
        kind=segment.kind,
        priority=segment.priority,
        relevance=segment.relevance,
        recency=segment.recency,
        error=segment.error,
        security=segment.security,
        stable=segment.stable,
        provenance=segment.provenance,
    )
    return transformed, {
        "method": result.method,
        "accepted": True,
        "lossless": result.lossless,
        "verified": verified,
        "reversible": result.reversible,
        "recovery_handle": result.recovery_handle,
        "original_sha256": expected_hash,
        "raw_tokens": raw_tokens,
        "out_tokens": out_tokens,
    }


def pack_segments(
    segments: Iterable[ContextSegment],
    *,
    budget_tokens: int | None = None,
    model: str | None = None,
    compressor: str | Compressor | None = None,
    allow_lossy: bool = False,
    separator: str = "\n\n",
    allow_pinned_transform: bool = False,
    recall: RecallFn | None = None,
) -> PackedContext:
    """Select whole segments within a token budget; emit them in input order.

    Security/error segments are pinned: always kept, ranked first.  The rest
    are ranked by priority, relevance, recency and input index, and admitted
    while the budget (separators included) permits; ``budget_tokens=0``
    admits only pinned segments.  ``estimated_tokens`` is the count of the
    final joined text.  If pinned segments alone exceed the budget they stay,
    and only then is ``budget_exceeded_by_pinned_context`` added to basis;
    silently deleting safety context is never allowed.
    """
    original = list(segments)
    budget = None if budget_tokens is None else max(0, int(budget_tokens))

    def pinned(seg: ContextSegment) -> bool:
        return bool(seg.security or seg.error)

    order = sorted(range(len(original)), key=lambda i: (
        0 if pinned(original[i]) else 1,
        -int(original[i].priority),
        -float(original[i].relevance),
        -float(original[i].recency),
        i,
    ))
    sep_tokens = _tokens(separator, model)[0] if separator and len(original) > 1 else 0
    chosen: dict[int, ContextSegment] = {}
    admitted_rank: list[int] = []  # admission order, for budget trimming
    meta: dict[int, dict] = {}
    total = 0
    for i in order:
        segment = original[i]
        candidate, info = _safe_transform(
            segment, compressor=compressor, allow_lossy=allow_lossy,
            allow_pinned_transform=allow_pinned_transform, recall=recall, model=model)
        n, method = _tokens(candidate.text, model)
        cost = n + (sep_tokens if chosen else 0)
        # budget 0 admits only pinned segments, even a zero-cost one (TM-16)
        if budget is not None and not pinned(segment) and (budget == 0 or total + cost > budget):
            meta[i] = {**info, "id": segment.id, "accepted": False, "reason": "budget"}
            continue
        chosen[i] = candidate
        admitted_rank.append(i)
        total += cost
        meta[i] = {**info, "id": segment.id, "tokens": n, "token_method": method}

    def render() -> tuple[str, int, str]:
        text = separator.join(chosen[i].text for i in sorted(chosen))
        if not text:
            return text, 0, _tokens(" ", model)[1]
        n, method = _tokens(text, model)
        return text, n, method

    text, estimated, method = render()
    # Sub-word merges across a separator can make the joined count differ from
    # the sum; trim the lowest-ranked non-pinned segments until it fits.
    while budget is not None and estimated > budget:
        removable = [i for i in admitted_rank if not pinned(original[i])]
        if not removable:
            break
        i = removable[-1]
        admitted_rank.remove(i)
        del chosen[i]
        meta[i] = {**meta[i], "accepted": False, "reason": "budget"}
        text, estimated, method = render()

    basis = "inferred" if estimate.is_estimate(method) else "tokenizer"
    if budget is not None and estimated > budget:
        basis += ";budget_exceeded_by_pinned_context"
    return PackedContext(
        text=text,
        segments=tuple(chosen[i] for i in sorted(chosen)),
        dropped=tuple(original[i] for i in range(len(original)) if i not in chosen),
        estimated_tokens=estimated,
        budget_tokens=budget_tokens,
        basis=basis,
        compression=tuple(meta[i] for i in range(len(original))),
    )


class FunctionCompressor:
    """Small convenience adapter for hosts that prefer a function.

    Pass ``decompress`` to make lossless claims that rewrite lines verifiable.
    """

    def __init__(self, name: str, function: Callable[[ContextSegment], CompressionResult],
                 decompress: Callable[[CompressionResult], str | bytes] | None = None):
        self.name = name
        self._function = function
        if decompress is not None:
            self.decompress = decompress

    def compress(self, segment: ContextSegment) -> CompressionResult:
        return self._function(segment)
