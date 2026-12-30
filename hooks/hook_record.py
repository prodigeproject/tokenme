"""Tool-output tracking hook (Layer 3) - v0.1.0-compatible shim.

The implementation lives in tokenme/hooks/entry.py (`entry.py record`), which
the Claude Code plugin and `tokenme print-hooks` call directly. This file only
keeps v0.1.0-style configs that point at hooks/hook_record.py working until
they are replaced: `tokenme doctor` reports such entries as legacy and prints
the exact JSON to delete.

Same contract as entry.py (P0-5): kill switch before any tokenme import,
try/except BaseException around everything, os._exit(0), no stdout.
"""
from __future__ import annotations

MODE = "record"     # tokenme/hooks/entry.py mode


def _extract_output(payload: dict) -> str:
    from tokenme.hooks.entry import extract_output
    return extract_output(payload)


def handle(payload) -> None:
    """Record one PostToolUse payload (may raise; the entry point swallows)."""
    from tokenme.hooks.entry import handle_record
    handle_record(payload)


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
