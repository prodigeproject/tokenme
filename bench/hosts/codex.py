"""Codex CLI host adapter for bench/runner.py (P2-1).

Each cell gets its own HOME and CODEX_HOME, and the CLI runs with
--ignore-user-config; only OPENAI_API_KEY / CODEX_API_KEY pass through.
Usage is the `codex exec --json` stdout, parsed by the P1-4 ledger
(tokenme.provider.parse_codex_jsonl_ledger).

A policy arm is delivered as an AGENTS.md block in the workspace
(tokenme.policy.agents_md_block), because whether Codex SessionStart
additionalContext reaches the model is unverified (P1-7 deferred).
"""
from __future__ import annotations

import json
import os

import hosts

NAME = "codex"
DEFAULT_BINARY = "codex"
PASSTHROUGH = ("OPENAI_API_KEY", "CODEX_API_KEY")
RAW_NAME = "usage.jsonl"


def isolated_env(cell_dir, base_env, extra=None):
    codex_home = os.path.join(os.fspath(cell_dir), "codex-home")
    os.makedirs(codex_home, exist_ok=True)
    return hosts.base_isolated_env(cell_dir, base_env, PASSTHROUGH,
                                   dict({"CODEX_HOME": codex_home}, **(extra or {})))


def deliver(injection, workspace, env, prompt, repo_root):
    kind = injection.get("kind", "none")
    if kind == "none":
        return prompt, [], "none"
    if kind == "policy":
        from tokenme import policy
        with open(os.path.join(os.fspath(workspace), "AGENTS.md"), "a", encoding="utf-8") as f:
            f.write(policy.agents_md_block(injection["id"]) + "\n")
        return prompt, [], "agents-md"
    if kind == "text":
        return prompt + "\n" + injection["text"], [], "prompt-append"
    if kind == "vendor":
        return prompt, [], "vendor-binary"
    raise ValueError("unknown injection kind %r for codex" % kind)


def command(binary, prompt, workspace, model, effort, cell_dir, extra_args=()):
    final = os.path.join(os.fspath(cell_dir), "CODEX_FINAL.md")
    cmd = [binary, "exec", "--ephemeral", "--json", "--ignore-user-config",
           # disposable per-cell workspace; bounded by the runner timeout
           "--dangerously-bypass-approvals-and-sandbox",
           "--skip-git-repo-check", "--model", model]
    if effort:
        cmd += ["-c", 'model_reasoning_effort="%s"' % effort]
    return cmd + ["--cd", os.fspath(workspace), "--output-last-message", final] + \
        list(extra_args) + [prompt]


def tool_calls(raw: bytes) -> int:
    n = 0
    for line in raw.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        item = ev.get("item") if isinstance(ev, dict) else None
        if ev.get("type") == "item.completed" and isinstance(item, dict) and \
                item.get("type") in ("command_execution", "mcp_tool_call"):
            n += 1
    return n


def collect(cell_dir, stdout, model):
    from tokenme import provider
    raw = stdout or b""
    ledger = provider.parse_codex_jsonl_ledger(raw, model=model)
    return {"ledger": ledger, "raw_name": RAW_NAME, "raw": raw,
            "usage": {
                "input_tokens": ledger.get("input_tokens", 0),
                "cached_input_tokens": ledger.get("cached_input_tokens", 0),
                "cache_write_input_tokens": ledger.get("cache_write_input_tokens", 0),
                "fresh_input_tokens": ledger.get("fresh_input_tokens", 0),
                "output_tokens": ledger.get("output_tokens", 0),
                "requests": ledger.get("turns", 0),
                "tool_calls": tool_calls(raw),
                "basis": ledger["ledger"]["basis"],
            }}


def returned_message(cell_dir, stdout):
    """The message the session returned (P2-3): --output-last-message, else the
    last agent_message item in the JSONL. Never FINAL_RESPONSE.md."""
    final = os.path.join(os.fspath(cell_dir), "CODEX_FINAL.md")
    if os.path.isfile(final):
        with open(final, encoding="utf-8", errors="replace") as f:
            return f.read()
    text = ""
    for line in (stdout or b"").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        item = ev.get("item") if isinstance(ev, dict) else None
        if ev.get("type") == "item.completed" and isinstance(item, dict) and \
                item.get("type") == "agent_message" and isinstance(item.get("text"), str):
            text = item["text"]
    return text


def cost(collected, model, date, table):
    from tokenme import pricing
    return pricing.cost(collected["ledger"], model, date, table)


def mock_output(cell_dir, session_id, model, input_tokens, output_tokens, tool_calls_n,
                ts=None):
    lines = [{"type": "thread.started", "thread_id": session_id}]
    for i in range(tool_calls_n):
        lines.append({"type": "item.completed",
                      "item": {"id": "item_%d" % i, "type": "command_execution",
                               "command": "true", "exit_code": 0}})
    lines.append({"type": "turn.completed",
                  "usage": {"input_tokens": input_tokens, "cached_input_tokens": 0,
                            "cache_write_input_tokens": 0, "output_tokens": output_tokens,
                            "reasoning_output_tokens": 0}})
    return "".join(json.dumps(x) + "\n" for x in lines).encode("utf-8")


def binary_info(binary):
    return hosts.binary_info(binary)
