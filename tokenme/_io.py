"""Encoding-safe console and input I/O for the CLI.

Windows defaults are hostile to UTF-8 text: a piped stdout uses the ANSI code
page (cp1252) with errors='strict', so one emoji in a finding crashes the run,
and stdin is decoded as cp1252, which garbles UTF-8 diffs. PowerShell 5.1 '>'
also writes UTF-16LE with a BOM. These helpers make every entry point behave
the same on every platform:

  configure_stdio()   stdout/stderr -> utf-8, errors='replace' (never raises)
  read_input(path)    bytes from a file or '-' (stdin), BOM-sniffed decode
"""
from __future__ import annotations

import sys
TYPE_CHECKING = False   # importing typing costs ~10 ms on the hook path (P0-5)
if TYPE_CHECKING:       # annotations only (from __future__ import annotations)
    from typing import Tuple

# (BOM, codec) checked in order; UTF-8 BOM first, then UTF-16 LE/BE.
_BOMS = (
    (b"\xef\xbb\xbf", "utf-8"),
    (b"\xff\xfe", "utf-16-le"),
    (b"\xfe\xff", "utf-16-be"),
)


def configure_stdio() -> None:
    """Reconfigure stdout and stderr to UTF-8 with replacement.

    Streams that are not TextIOWrapper (test doubles, StringIO) are left as
    they are. Failure is silent: a console we cannot reconfigure still works
    for ASCII output.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError, AttributeError):
            pass


def decode_bytes(data: bytes) -> Tuple[str, str, bool]:
    """Decode raw input bytes. Returns (text, encoding, had_replacements).

    A UTF-8 or UTF-16 BOM selects the codec and is stripped; otherwise the
    bytes are decoded as UTF-8. Undecodable bytes become U+FFFD and set
    had_replacements instead of raising.
    """
    codec = "utf-8"
    for bom, name in _BOMS:
        if data.startswith(bom):
            codec = name
            data = data[len(bom):]
            break
    try:
        return data.decode(codec), codec, False
    except UnicodeDecodeError:
        return data.decode(codec, errors="replace"), codec, True


def read_input(path: str) -> Tuple[str, str, bool]:
    """Read a file path, or '-' for stdin, as text.

    Returns (text, encoding, had_replacements). Newlines are normalised to
    '\\n' (the universal-newlines behaviour of the old text-mode reader).
    Raises OSError for missing or unreadable files so the CLI can report a
    one-line input error.
    """
    if path == "-":
        buf = getattr(sys.stdin, "buffer", None)
        if buf is None:
            # already-decoded text stream (e.g. a StringIO in tests)
            return _newlines(sys.stdin.read()), "text", False
        text, codec, replaced = decode_bytes(buf.read())
    else:
        with open(path, "rb") as f:
            text, codec, replaced = decode_bytes(f.read())
    return _newlines(text), codec, replaced


def _newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")
