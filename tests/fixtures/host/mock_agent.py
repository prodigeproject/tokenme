"""Offline host emulator for scripts/host_spike/run_spike.py --mock-agent.

NOT a host and NOT evidence: it fires the recorder plugin's hooks with the
payload shapes and caps that docs/host-conformance.md transcribes from the
documentation, so the spike's plumbing (recorder, analysis, comparison) can be
tested without a paid session. Usage mirrors `claude -p PROMPT --plugin-dir D`.
The probe id comes from TOKENME_SPIKE_PROBE. Stdlib only.
"""
import json
import os
import subprocess
import sys

INLINE_CAP, PREVIEW, FAIL_EXCERPT = 30000, 2000, 10000
BASH_KEYS = {"stdout", "stderr", "interrupted", "isImage"}
# probe -> (exit code, stdout)
OUTPUTS = {
    "1.exit0": (0, "ok\n"), "1.exit1": (1, "no\n"),
    "1.or_true": (0, "F\n"), "1.pipe_tail": (0, "F\n"), "1.set_plus_e": (0, "finished\n"),
    "2.subst_on_success": (0, "original-success\n"),
    "2.subst_on_failure": (1, "original-failure\n"),
    "3.batch_tool_response": (0, "batch-probe\n"),
    "4.session_start_in_context": (0, "start\n"), "4.subagent_start_in_context": (0, "sub\n"),
    "4.reinjected_after_compact": (0, "compact\n"),
    "7.inline_cap_chars": (0, "c" * 29500 + "\n"),
    "7.preview_chars": (0, "a" * 40000 + "\n"),
    "7.failure_excerpt_chars": (1, "b" * 40000 + "\n"),
}


def fire(hooks, root, event, payload):
    """Run every handler for *event*; returns the parsed replies."""
    replies = []
    for group in hooks.get(event, []):
        for h in group.get("hooks", []):
            argv = [h["command"]] + [a.replace("${CLAUDE_PLUGIN_ROOT}", root)
                                     for a in h.get("args", [])]
            proc = subprocess.run(argv, input=json.dumps(payload).encode("utf-8"),
                                  stdout=subprocess.PIPE, env=dict(os.environ,
                                                                   CLAUDE_PLUGIN_ROOT=root))
            if proc.stdout.strip():
                replies.append(json.loads(proc.stdout.decode("utf-8")))
    return replies


def main(argv):
    root = argv[argv.index("--plugin-dir") + 1]
    with open(os.path.join(root, "hooks", "hooks.json"), encoding="utf-8") as f:
        hooks = json.load(f)["hooks"]
    probe = os.environ.get("TOKENME_SPIKE_PROBE", "")
    base = {"session_id": "mock-session", "transcript_path": "mock", "cwd": os.getcwd()}
    context = []

    def add_context(replies):
        for r in replies:
            ctx = r.get("hookSpecificOutput", {}).get("additionalContext")
            if isinstance(ctx, str):
                context.append(ctx)

    add_context(fire(hooks, root, "SessionStart", dict(base, hook_event_name="SessionStart",
                                                       source="startup")))
    if probe == "4.subagent_start_in_context":
        add_context(fire(hooks, root, "SubagentStart", dict(
            base, hook_event_name="SubagentStart", agent_id="a1", agent_type="general")))
    if probe == "4.reinjected_after_compact":
        context = []        # compaction drops the conversation...
        add_context(fire(hooks, root, "SessionStart", dict(   # ...and re-fires
            base, hook_event_name="SessionStart", source="compact")))
    code, out = OUTPUTS.get(probe, (0, ""))
    tool_input = {"command": "probe " + probe}
    if code == 0:
        resp = {"stdout": out, "stderr": "", "interrupted": False, "isImage": False}
        replies = fire(hooks, root, "PostToolUse", dict(
            base, hook_event_name="PostToolUse", tool_name="Bash", tool_input=tool_input,
            tool_response=resp, tool_use_id="t1"))
        for r in replies:
            new = r.get("hookSpecificOutput", {}).get("updatedToolOutput")
            if isinstance(new, dict) and set(new) == BASH_KEYS:
                out = new["stdout"]      # matching shape: honoured
        visible = out if len(out) <= INLINE_CAP else (
            "Output saved to /tmp/mock.txt. Preview:\n" + out[:PREVIEW])
    else:
        fire(hooks, root, "PostToolUseFailure", dict(
            base, hook_event_name="PostToolUseFailure", tool_name="Bash",
            tool_input=tool_input, tool_use_id="t1", error="Exit code 1\n" + out,
            is_interrupt=False))       # failure: no substitution
        body = out if len(out) <= FAIL_EXCERPT else (
            out[:FAIL_EXCERPT // 2] + "\n...\n" + out[-FAIL_EXCERPT // 2:])
        visible = "Exit code 1\n" + body
    fire(hooks, root, "PostToolBatch", dict(base, hook_event_name="PostToolBatch", tool_calls=[
        {"tool_name": "Bash", "tool_input": tool_input, "tool_use_id": "t1",
         "tool_response": visible}]))
    sys.stdout.write(json.dumps({"result": visible[:200], "context": context}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
