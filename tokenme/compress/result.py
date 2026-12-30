"""Result and working records of the compressor (P3-2). Stdlib only."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple


@dataclass
class Result:
    """What compress() decided. `text` is what to show: the compressed
    rendering when `applied`, otherwise the raw input unchanged."""
    text: str
    kind: str
    applied: bool
    reason: str
    raw_tokens: int = 0
    out_tokens: int = 0
    method: str = ""
    recall_id: Optional[str] = None
    anchors_kept: int = 0
    anchors_total: int = 0
    lossy: bool = False
    elapsed_ms: float = 0.0
    missing: Tuple[str, ...] = ()
    exit_code: Optional[int] = None      # after host-aware inference
    failure_mode: bool = True            # masked or unknown exit status

    @property
    def saved_tokens(self) -> int:
        return self.raw_tokens - self.out_tokens

    def as_dict(self) -> dict:
        return {"kind": self.kind, "applied": self.applied, "reason": self.reason,
                "raw_tokens": self.raw_tokens, "out_tokens": self.out_tokens,
                "saved_tokens": self.saved_tokens, "method": self.method,
                "recall_id": self.recall_id, "anchors_kept": self.anchors_kept,
                "anchors_total": self.anchors_total, "lossy": self.lossy,
                "elapsed_ms": round(self.elapsed_ms, 3), "missing": list(self.missing)[:10],
                "exit_code": self.exit_code, "failure_mode": self.failure_mode}


@dataclass
class Ctx:
    text: str                 # decoded raw (surrogateescape)
    raw_lines: List[str]      # raw lines, '\r' kept, no '\n'
    lines: List[str]          # normalised lines (ANSI/CR stripped)
    trailing_nl: bool
    cmd: object               # dispatch.CommandInfo
    exit_code: Optional[int]
    failing: bool             # exit != 0, unknown, or masked
    failure_mode: bool = False  # masked or unknown status: elide strict noise only
    counter: object = None    # token counter passed to compress()
    protected: frozenset = frozenset()  # raw line indexes holding a secret: never elide


@dataclass
class Candidate:
    text: str
    lossy: bool
    kind: str
    check: str = "lines"       # 'lines' | 'raw_lines' | 'grep' | 'json' | 'nothing'
    meta: dict = field(default_factory=dict)
