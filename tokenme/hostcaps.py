"""Host contract constants (P1-1): every assumption TokenMe makes about the
host lives here, with the probe that backs it.

Status of these values (see docs/host-conformance.md): DOCS-DERIVED, NOT
OBSERVED. They come from the Claude Code and Codex documentation fetched on
2026-11-06 and are pinned to the Claude Code build found on the development
machine (2.1.123, read from its install directory; the binary was not run).
No live host session has confirmed them yet. scripts/host_spike/run_spike.py
re-probes them against a real host and fails when a result differs from the
committed fixture under tests/fixtures/host/.

Stdlib only; nothing here touches the disk or the network.
"""
from __future__ import annotations

import re

HOST_CLAUDE = "claude-code"
HOST_CODEX = "codex"

# Version the fixtures are pinned to; doctor WARNs below it (unverified there).
MIN_HOST_VERSION = "2.1.123"
FIXTURE_HOST_VERSION = {HOST_CLAUDE: "2.1.123", HOST_CODEX: "unpinned"}

# Probe 1: a non-zero exit fires this event instead of PostToolUse.
SUCCESS_EVENT = "PostToolUse"
FAILURE_EVENT = "PostToolUseFailure"
# Exit 1 of these counts as a valid (non-failure) Bash result (docs).
BENIGN_EXIT1_PROGRAMS = frozenset({"grep", "rg", "egrep", "fgrep", "find",
                                   "diff", "test", "[", "git diff", "git grep"})

# Probe 2: updatedToolOutput is honoured on PostToolUse only; the failure
# event documents additionalContext but no output substitution.
SUBSTITUTION_ON_SUCCESS = True
SUBSTITUTION_ON_FAILURE = False
# Codex PostToolUse cannot substitute output (only decision=block feedback).
CODEX_SUBSTITUTION = False

# Probe 3: PostToolBatch exposes the model-visible tool_result content, so a
# transform is confirmed by containment of our text, not by hashing.
BATCH_EVENT = "PostToolBatch"
BATCH_CONFIRM_BY = "containment"

# Probe 7: output caps (characters).
INLINE_CAP_CHARS = 30000         # valid result inline; beyond: file + preview
PREVIEW_CHARS = 2000             # preview shown with the saved-file path
FAILURE_EXCERPT_CHARS = 10000    # failure: head-and-tail excerpt, no file
READBACK_MAX_CHARS = 150000      # BASH_MAX_OUTPUT_LENGTH hard ceiling
ADDITIONAL_CONTEXT_CAP_CHARS = 10000

# The Bash tool_response object; updatedToolOutput must match it exactly or
# the host silently ignores it.
BASH_RESPONSE_KEYS = frozenset({"stdout", "stderr", "interrupted", "isImage"})

# Claude Code hook events named in the docs (for config validation).
CLAUDE_EVENTS = frozenset({
    "SessionStart", "Setup", "UserPromptSubmit", "UserPromptExpansion",
    "PreToolUse", "PermissionRequest", "PermissionDenied", "PostToolUse",
    "PostToolUseFailure", "PostToolBatch", "Notification", "MessageDisplay",
    "SubagentStart", "SubagentStop", "TaskCreated", "TaskCompleted", "Stop",
    "StopFailure", "TeammateIdle", "InstructionsLoaded", "ConfigChange",
    "CwdChanged", "DirectoryAdded", "FileChanged", "WorktreeCreate",
    "WorktreeRemove", "PreCompact", "PostCompact", "PreModelSwitch",
    "PostModelSwitch", "Elicitation", "ElicitationResult", "SessionEnd",
})
CODEX_EVENTS = frozenset({
    "PreToolUse", "PermissionRequest", "PostToolUse", "PreCompact",
    "PostCompact", "UserPromptSubmit", "SubagentStop", "Stop",
    "PreModelRequest", "PostModelRequest", "Interrupt", "SessionStart",
    "SubagentStart", "SessionEnd",
})
HANDLER_TYPES = frozenset({"command", "http", "mcp_tool", "prompt", "agent"})
HANDLER_KEYS = frozenset({"type", "command", "args", "timeout", "async",
                          "asyncRewake", "shell", "onFailure", "if",
                          "statusMessage", "once", "url", "headers", "server",
                          "tool", "input", "prompt", "model"})


def build_updated_tool_output(tool_response, new_stdout: str):
    """updatedToolOutput for a Bash result with stdout replaced, or None.

    Fail closed: anything that is not a dict carrying every Bash key gets
    None (no substitution), because a mismatched shape is silently ignored
    by the host. The result has exactly the key set of *tool_response*.
    """
    if not isinstance(tool_response, dict) or not isinstance(new_stdout, str):
        return None
    if not BASH_RESPONSE_KEYS <= set(tool_response):
        return None
    out = dict(tool_response)
    out["stdout"] = new_stdout
    return out


def substitution_allowed(event_name: str, host: str = HOST_CLAUDE) -> bool:
    """True when *host* honours updatedToolOutput on *event_name*."""
    if host == HOST_CODEX:
        return CODEX_SUBSTITUTION
    if event_name == SUCCESS_EVENT:
        return SUBSTITUTION_ON_SUCCESS
    if event_name == FAILURE_EVENT:
        return SUBSTITUTION_ON_FAILURE
    return False


_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def parse_version(text):
    """'2.1.123 (Claude Code)' -> (2, 1, 123); None when there is none."""
    m = _VERSION.search(str(text or ""))
    return tuple(int(g) for g in m.groups()) if m else None


def version_ok(found, minimum: str = MIN_HOST_VERSION):
    """True/False against *minimum*, None when *found* has no version."""
    f, m = parse_version(found), parse_version(minimum)
    if f is None or m is None:
        return None
    return f >= m
