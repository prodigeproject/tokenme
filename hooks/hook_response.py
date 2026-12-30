"""Response-turn tracking hook (Layers 1 and 2) - v0.1.0-compatible shim.

The implementation lives in tokenme/hooks/entry.py (`entry.py response`),
which the Claude Code plugin and `tokenme print-hooks` call directly. This
file only keeps v0.1.0-style configs that point at hooks/hook_response.py
working until they are replaced: `tokenme doctor` reports such entries as
legacy and prints the exact JSON to delete.

Same contract as entry.py (P0-5): kill switch before any tokenme import,
try/except BaseException around everything, os._exit(0), no stdout. A
non-zero exit on Stop would force a paid continuation turn, so there is none.
"""
from __future__ import annotations

MODE = "response"     # tokenme/hooks/entry.py mode


def _extract(payload: dict) -> tuple[str, int, str]:
    """Returns (text, layer, label)."""
    from tokenme.hooks.entry import extract_response
    return extract_response(payload)


def handle(payload) -> None:
    """Record one Stop / PostToolUse payload (may raise; the entry point swallows)."""
    from tokenme.hooks.entry import handle_response
    handle_response(payload)


def _main() -> None:
    try:
        import os
        import sys
        # kill switch first: no tokenme import, no file access at all
        if os.environ.get("TOKENME_DISABLE", "").strip().lower() in (
                "1", "true", "yes", "on"):
            return
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from tokenme.hooks import entry
        entry.run(MODE)
    except BaseException:   # noqa: BLE001 - a hook must never fail the host
        pass


if __name__ == "__main__":
    _main()
    import os as _os        # builtin module; cannot fail
    _os._exit(0)
