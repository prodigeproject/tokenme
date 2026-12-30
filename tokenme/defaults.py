"""Gate-driven defaults for the optimizer features (P4-3).

Every optimizer feature is off by default until a pre-registered
confirmatory report passes its gate. The gates live in
bench/results/c1/gates.json (P4-2); `python bench/report.py --sync`
writes them into tokenme/_defaults_generated.py, which this module reads,
and tests/test_defaults_match_gates.py fails when the two disagree. With no
gates.json every feature is off.

  policy      SessionStart/SubagentStart policy injection (P1-7). When its
              gate passed, an unset TOKENME_POLICY means the passing
              candidate; TOKENME_POLICY=off still turns it off.
  compress    Bash output compression (P3-5). Also needs the P3-4 offline
              gate and a pinned host version, so it is only ever added to
              print-hooks output, never to the plugin hooks.json.
  continuity  PreCompact checkpoint and restore (P3-7).

An explicit environment value always wins over a default. Router v4 task
modes (tokenme/_experimental.py) are retracted and have no gate.
"""
from __future__ import annotations

from . import _defaults_generated as _g

FEATURES = ("policy", "compress", "continuity")
OFF_VALUES = ("0", "off", "false", "no", "none")


def _passed(feature: str) -> bool:
    return (_g.GATES.get(feature) or {}).get("passed") is True


policy_enabled = _passed("policy")
compress_enabled = _passed("compress")
continuity_enabled = _passed("continuity")
policy_candidate = (_g.GATES.get("policy") or {}).get("candidate") if policy_enabled else None
SOURCE = _g.SOURCE
PREREG_SHA256 = dict(_g.PREREG_SHA256)


def enabled(feature: str) -> bool:
    """The shipped default of *feature* (False for unknown names)."""
    return {"policy": policy_enabled, "compress": compress_enabled,
            "continuity": continuity_enabled}.get(feature, False)


def is_off(value) -> bool:
    """True when an environment value explicitly turns a feature off."""
    return str(value).strip().lower() in OFF_VALUES


# ── plugin hooks.json ────────────────────────────────────────────────────────
# The plugin's hooks.json is rendered from these defaults (bench/report.py
# --sync writes it; tests/test_defaults_match_gates.py compares). Record-only
# entries always ship; the policy entries are guarded by TOKENME_POLICY until
# the policy gate passes; continuity adds PreCompact only after its gate.
_PLUGIN_PY = '[ -n "$TOKENME_PYTHON" ] && '
_PLUGIN_RUN = '"$TOKENME_PYTHON" -S "${CLAUDE_PLUGIN_ROOT}/tokenme/hooks/entry.py" '
TOOL_MATCHER = "Bash|Read|Grep|Glob|WebFetch|mcp__.*"


def _handler(mode: str, guard: str = "", sync: bool = False) -> dict:
    h = {"type": "command",
         "command": _PLUGIN_PY + guard + _PLUGIN_RUN + mode + " || true",
         "timeout": 5}
    if not sync:
        h["async"] = True
    return h


def plugin_hooks(policy=None, continuity=None) -> dict:
    """The plugin hooks.json document for the given (default: shipped) flags."""
    policy = policy_enabled if policy is None else policy
    continuity = continuity_enabled if continuity is None else continuity
    guard = "" if policy else '[ -n "$TOKENME_POLICY" ] && '
    # SessionStart(compact) also restores the checkpoint; entry.py prints
    # nothing there unless a policy or continuity is on
    start_guard = "" if (policy or continuity) else guard
    hooks = {
        "PostToolUse": [
            {"matcher": TOOL_MATCHER, "hooks": [_handler("record")]},
            {"matcher": "Write|Edit|MultiEdit|NotebookEdit", "hooks": [_handler("response")]},
        ],
        "SessionStart": [
            {"matcher": "startup|resume|clear|compact",
             "hooks": [_handler("session-start", start_guard, sync=True)]},
        ],
        "SubagentStart": [
            {"hooks": [_handler("subagent-start", guard, sync=True)]},
        ],
    }
    if continuity:
        hooks["PreCompact"] = [{"matcher": "manual|auto",
                                "hooks": [_handler("pre-compact", sync=True)]}]
    hooks["Stop"] = [{"hooks": [_handler("response")]}]
    return {"hooks": hooks}
