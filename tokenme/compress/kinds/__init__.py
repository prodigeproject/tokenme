"""Compressor kinds (P3-2). Each kind is isolated and can be disabled.

A kind exposes compress(ctx) -> Candidate | None (None: the input is not
this format, so it is passed through), anchors(lines, cmd) -> {class:
[values]} computed from raw only, and, when its output is not a plain
subset of raw lines, verify(ctx, candidate) -> error | None.

DEFAULT kinds run unless disabled; OPT_IN kinds (log, generic) run only when
enabled, through compress(..., kinds=...) or TOKENME_COMPRESS_KINDS.
"""
from __future__ import annotations

import os
from typing import FrozenSet, Iterable, Optional

from . import (cargo_test, diagnostics, git_diff, git_log, git_status, grep, jsondoc, lines, pytest,
               test_generic)


class _Kind:
    def __init__(self, name, compress, anchors, verify=None, ref="lines"):
        self.name = name
        self.compress = compress
        self.anchors = anchors
        self.verify = verify
        self.ref = ref          # which lines anchors are taken from: 'lines' or 'raw_lines'


KINDS = {
    "pytest": _Kind("pytest", pytest.compress, pytest.anchors),
    "cargo_test": _Kind("cargo_test", cargo_test.compress, cargo_test.anchors),
    "test_generic": _Kind("test_generic", test_generic.compress, test_generic.anchors),
    "diagnostics": _Kind("diagnostics", diagnostics.compress, diagnostics.anchors),
    "git_status": _Kind("git_status", git_status.compress, git_status.anchors),
    "git_log": _Kind("git_log", git_log.compress, git_log.anchors),
    "git_diff": _Kind("git_diff", git_diff.compress, git_diff.anchors, git_diff.verify, "raw_lines"),
    "grep": _Kind("grep", grep.compress, grep.anchors, grep.verify),
    "json": _Kind("json", jsondoc.compress, jsondoc.anchors, jsondoc.verify),
    "log": _Kind("log", lines.compress_log, lines.anchors),
    "generic": _Kind("generic", lines.compress_generic, lines.anchors),
}
DEFAULT: FrozenSet[str] = frozenset({"pytest", "cargo_test", "test_generic", "diagnostics",
                                     "git_status", "git_log", "git_diff", "grep", "json"})
OPT_IN: FrozenSet[str] = frozenset({"log", "generic"})
ENV = "TOKENME_COMPRESS_KINDS"


def enabled(kinds: Optional[Iterable[str]] = None) -> FrozenSet[str]:
    """The kinds that may run.

    *kinds* (or TOKENME_COMPRESS_KINDS, comma-separated) edits the default
    set: 'log' or '+log' enables a kind, '-json' disables one, 'all' enables
    every kind, 'none' disables every kind. Unknown names are ignored.
    """
    if kinds is None:
        raw = os.environ.get(ENV, "")
        kinds = [k for k in raw.split(",")]
    out = set(DEFAULT)
    for k in kinds:
        k = str(k).strip().lower()
        if not k:
            continue
        if k == "all":
            out = set(KINDS)
        elif k == "none":
            out = set()
        elif k.startswith("-"):
            out.discard(k[1:])
        else:
            name = k[1:] if k.startswith("+") else k
            if name in KINDS:
                out.add(name)
    return frozenset(out)
