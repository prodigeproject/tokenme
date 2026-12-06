"""Shared plumbing for the hooks/ scripts (stdlib only, no tiktoken).

A hook must never break or stall a host session (TM-02, P0-5):
  - stdin is read on a daemon thread with a deadline and a size cap, so a
    host that leaves stdin open cannot hang the hook;
  - counts are heuristic only (estimate.count(force_heuristic=True)), so the
    tiktoken BPE is never loaded on the hot path (TM-26);
  - TOKENME_DISABLE=1 is a global kill switch, checked by the scripts before
    they import anything from tokenme.

The scripts wrap everything in try/except BaseException and leave through
os._exit(0); this module only raises ordinary exceptions.
"""
from __future__ import annotations

import json
import os
import threading

STDIN_DEADLINE = 1.0             # seconds to wait for the whole payload
STDIN_CAP = 8 * 1024 * 1024      # bytes; a larger payload is ignored
_CHUNK = 65536
_TRUTHY = ("1", "true", "yes", "on")


def disabled(environ=None) -> bool:
    """True when the TOKENME_DISABLE kill switch is set."""
    env = os.environ if environ is None else environ
    return str(env.get("TOKENME_DISABLE", "")).strip().lower() in _TRUTHY


def read_stdin(deadline: float = STDIN_DEADLINE, cap: int = STDIN_CAP):
    """Read fd 0 to EOF within *deadline* seconds. Returns bytes or None.

    None means: stdin still open at the deadline, larger than *cap*, or not
    readable. The reader is a daemon thread, so an abandoned read never keeps
    the process alive (the scripts also end with os._exit).
    """
    box: dict = {}
    done = threading.Event()

    def reader() -> None:
        chunks, total = [], 0
        try:
            while True:
                b = os.read(0, _CHUNK)
                if not b:
                    break
                total += len(b)
                if total > cap:
                    return          # oversized: leave box empty
                chunks.append(b)
            box["data"] = b"".join(chunks)
        except BaseException:   # noqa: BLE001 - a broken stdin is "no payload"
            pass
        finally:
            done.set()

    threading.Thread(target=reader, name="tokenme-stdin", daemon=True).start()
    if not done.wait(deadline):
        return None
    return box.get("data")


def parse_payload(data) -> dict | None:
    """Decode (BOM-sniffed, UTF-8 by default) and parse a JSON object payload."""
    if not data or not data.strip():
        return None
    from ._io import decode_bytes
    text = decode_bytes(data)[0] if isinstance(data, bytes) else data
    payload = json.loads(text)
    return payload if isinstance(payload, dict) else None


def read_payload(deadline: float = STDIN_DEADLINE, cap: int = STDIN_CAP):
    """read_stdin + parse_payload; None for anything that is not a JSON object."""
    return parse_payload(read_stdin(deadline, cap))


def heuristic_count(text: str):
    """(tokens, metadata) for *text*: '~est' tokens plus chars and bytes."""
    from . import estimate
    estimate.quiet_notice()     # hooks never print (P0-5)
    tokens = estimate.count(text, force_heuristic=True)[0]
    meta = {"chars": len(text),
            "bytes": len(text.encode("utf-8", "surrogatepass"))}
    return tokens, meta
