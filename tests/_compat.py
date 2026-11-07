"""API shims so @regression tests can run against a v0.1.0 tree (P0-1).

scripts/regression_proof.py copies HEAD's tests/ next to the v0.1.0
`tokenme` package and runs every @regression("TM-xx") test there. A test that
calls a function v0.1.0 did not have yet would die with AttributeError and
count as "not proven". Where v0.1.0 had the same behaviour under another
name, call it through this module instead, so the test reaches its
assertion and fails (or passes) on behaviour.

Only map an API when v0.1.0 had an equivalent. Never emulate a fix here: a
shim that does the new behaviour on the old tree makes the regression test
vacuous, and the job reports it.
"""
from __future__ import annotations

import os

from tokenme import tracker

_SESSION_KEYS = ("TOKENME_SESSION", "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID",
                 "TERM_SESSION_ID")


def has(module, name):
    """True when `module` (on the tree under test) defines `name`."""
    return hasattr(module, name)


def safe_session_id(value):
    """tracker.safe_session_id, or v0.1.0's inline env-id sanitisation.

    v0.1.0 had no function: current_session_id() stripped characters from
    TOKENME_SESSION. That is the path every id took, so it is the equivalent.
    """
    fn = getattr(tracker, "safe_session_id", None)
    if fn is not None:
        return fn(value)
    saved = {k: os.environ.get(k) for k in _SESSION_KEYS}
    try:
        for k in _SESSION_KEYS:
            os.environ.pop(k, None)
        if value:
            os.environ["TOKENME_SESSION"] = str(value)
        return tracker.current_session_id()
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
