"""Offline stand-in for `claude -p ... --plugin-dir D --output-format json`.

NOT a host: it runs the plugin's PostToolUse hook commands for one Bash call
the way the docs describe a shell-form hook (bash -c, CLAUDE_PLUGIN_ROOT in
the environment, payload on stdin), then prints {"session_id": ...}. Used by
scripts/live_smoke_claude.py --mock-agent in tests; bash comes from
TOKENME_MOCK_BASH. Stdlib only.
"""
import json
import os
import re
import subprocess
import sys
import uuid


def main(argv):
    root = argv[argv.index("--plugin-dir") + 1]
    with open(os.path.join(root, "hooks", "hooks.json"), encoding="utf-8") as f:
        hooks = json.load(f)["hooks"]
    sid = str(uuid.uuid4())
    payload = {"session_id": sid, "hook_event_name": "PostToolUse", "tool_name": "Bash",
               "tool_input": {"command": "echo tokenme-smoke"},
               "tool_response": {"stdout": "tokenme-smoke\n", "stderr": "",
                                 "interrupted": False, "isImage": False}}
    env = dict(os.environ, CLAUDE_PLUGIN_ROOT=root.replace("\\", "/"))
    for group in hooks.get("PostToolUse", []):
        if not re.fullmatch(group.get("matcher", ".*"), "Bash"):
            continue
        for h in group["hooks"]:
            subprocess.run([os.environ["TOKENME_MOCK_BASH"], "-c", h["command"]],
                           input=json.dumps(payload).encode("utf-8"), env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    sys.stdout.write(json.dumps({"type": "result", "session_id": sid, "result": "ok"}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
