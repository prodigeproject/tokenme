"""Claude Code host adapter for bench/runner.py (P2-1).

Each cell gets its own HOME and CLAUDE_CONFIG_DIR, so no user settings,
plugins, memory or credentials file is read; only ANTHROPIC_API_KEY passes
through. Usage comes from the session transcript the CLI writes under
CLAUDE_CONFIG_DIR/projects/ and is parsed by the P1-4 ledger
(tokenme.provider.parse_claude_transcript_ledger).

Unverified on the pinned CLI (live probes are deferred, see
docs/host-conformance.md): the effort setting (written as `effortLevel` in
the cell's settings.json) and whether `--plugin-dir` hooks fire under -p.
"""
from __future__ import annotations

import glob
import json
import os
import sys

import hosts

NAME = "claude-code"
DEFAULT_BINARY = "claude"
PASSTHROUGH = ("ANTHROPIC_API_KEY",)
RAW_NAME = "transcript.jsonl"


def isolated_env(cell_dir, base_env, extra=None):
    config = os.path.join(os.fspath(cell_dir), "claude-config")
    os.makedirs(config, exist_ok=True)
    return hosts.base_isolated_env(cell_dir, base_env, PASSTHROUGH, dict({
        "CLAUDE_CONFIG_DIR": config,
        # no telemetry, update checks or other non-essential traffic
        "DISABLE_TELEMETRY": "1",
        "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    }, **(extra or {})))


def deliver(injection, workspace, env, prompt, repo_root):
    """Apply an arm's injection; returns (prompt, extra CLI args, delivery label)."""
    kind = injection.get("kind", "none")
    if kind == "none":
        return prompt, [], "none"
    if kind == "policy":
        env["TOKENME_POLICY"] = injection["id"]
        env["TOKENME_PYTHON"] = sys.executable
        return prompt, ["--plugin-dir", os.fspath(repo_root)], "plugin-sessionstart"
    if kind == "plugin_dir":
        return prompt, ["--plugin-dir", injection["path"]], "plugin-dir"
    if kind == "text":
        return prompt + "\n" + injection["text"], [], "prompt-append"
    if kind == "vendor":
        # shipped competitor (P2-4), installed by bench/arms/install.py in the
        # container: a plugin is loaded per cell; an external binary was
        # registered against the cell's HOME by its per-cell steps.
        if injection.get("run_as") == "plugin":
            root = env.get("TOKENME_BENCH_VENDOR_ROOT") or os.environ.get(
                "TOKENME_BENCH_VENDOR_ROOT") or "/opt/vendor"
            return prompt, ["--plugin-dir", os.path.join(root, injection["name"])], \
                "vendor-plugin"
        return prompt, [], "vendor-binary"
    raise ValueError("unknown injection kind %r" % kind)


def command(binary, prompt, workspace, model, effort, cell_dir, extra_args=()):
    config = os.path.join(os.fspath(cell_dir), "claude-config")
    if effort:
        with open(os.path.join(config, "settings.json"), "w", encoding="utf-8") as f:
            json.dump({"effortLevel": effort}, f)
    return [binary, "-p", prompt, "--output-format", "stream-json", "--verbose",
            "--model", model,
            # disposable per-cell workspace; bounded by the runner timeout
            "--permission-mode", "bypassPermissions"] + list(extra_args)


def _transcripts(cell_dir):
    root = os.path.join(os.fspath(cell_dir), "claude-config", "projects")
    found = [p for p in glob.glob(os.path.join(root, "*", "*.jsonl"))]
    return sorted(found, key=lambda p: (os.path.getmtime(p), p))


def tool_calls(raw: bytes) -> int:
    seen = set()
    for line in raw.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        msg = rec.get("message") if isinstance(rec, dict) else None
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        for block in msg.get("content") or ():
            if isinstance(block, dict) and block.get("type") == "tool_use":
                seen.add((msg.get("id"), block.get("id")))
    return len(seen)


def collect(cell_dir, stdout, model):
    """The P1-4 ledger of the cell's session transcript."""
    from tokenme import provider
    paths = _transcripts(cell_dir)
    raw = b""
    subs = []
    if paths:
        main = paths[-1]
        with open(main, "rb") as f:
            raw = f.read()
        for p in provider.subagent_paths(main):
            with open(p, "rb") as f:
                subs.append((os.path.basename(p), f.read()))
    ledger = provider.parse_claude_transcript_ledger(raw, subagent_files=subs)
    return {"ledger": ledger, "raw_name": RAW_NAME, "raw": raw,
            "usage": {
                "input_tokens": ledger.get("input_tokens", 0),
                "cached_input_tokens": ledger.get("cached_input_tokens", 0),
                "cache_write_input_tokens": ledger.get("cache_write_input_tokens", 0),
                "fresh_input_tokens": ledger.get("fresh_input_tokens", 0),
                "output_tokens": ledger.get("output_tokens", 0),
                "requests": ledger.get("messages", 0),
                "tool_calls": tool_calls(raw) + sum(tool_calls(d) for _, d in subs),
                "basis": ledger["ledger"]["basis"],
            }}


def _assistant_text(rec):
    msg = rec.get("message") if isinstance(rec, dict) else None
    if not isinstance(msg, dict) or msg.get("role") != "assistant":
        return None
    parts = [b.get("text", "") for b in msg.get("content") or ()
             if isinstance(b, dict) and b.get("type") == "text"]
    return "\n".join(p for p in parts if p) or None


def returned_message(cell_dir, stdout):
    """The message the session returned (P2-3): the stream-json `result`, else
    the last assistant text in the main transcript. Never FINAL_RESPONSE.md."""
    last = None
    for line in (stdout or b"").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("type") == "result" and \
                isinstance(rec.get("result"), str):
            last = rec["result"]
    if last is not None:
        return last
    paths = _transcripts(cell_dir)
    if not paths:
        return ""
    text = ""
    with open(paths[-1], "rb") as f:
        for line in f:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and not rec.get("isSidechain"):
                text = _assistant_text(rec) or text
    return text


def cost(collected, model, date, table):
    from tokenme import pricing
    usd, sources, unknown = pricing.ledger_cost(collected["ledger"], date, table)
    return usd, "; ".join(sources) + ("; unknown: " + ",".join(unknown) if unknown else "")


def mock_output(cell_dir, session_id, model, input_tokens, output_tokens, tool_calls_n,
                ts="2026-11-07T00:00:00.000Z"):
    """Write the transcript a session with this usage would leave (MockAgent)."""
    d = os.path.join(os.fspath(cell_dir), "claude-config", "projects", "mock-workspace")
    os.makedirs(d, exist_ok=True)
    content = [{"type": "tool_use", "id": "toolu_%d" % i, "name": "Bash", "input": {}}
               for i in range(tool_calls_n)] + [{"type": "text", "text": "done"}]
    rec = {"type": "assistant", "uuid": "mock-1", "timestamp": ts, "sessionId": session_id,
           "isSidechain": False, "requestId": "req_mock_1",
           "message": {"id": "msg_mock_1", "type": "message", "role": "assistant",
                       "model": model, "content": content,
                       "usage": {"input_tokens": input_tokens,
                                 "cache_creation_input_tokens": 0,
                                 "cache_read_input_tokens": 0,
                                 "output_tokens": output_tokens,
                                 "cache_creation": {"ephemeral_5m_input_tokens": 0,
                                                    "ephemeral_1h_input_tokens": 0}}}}
    with open(os.path.join(d, session_id + ".jsonl"), "w", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")
    return b'{"type":"result","subtype":"success"}\n'


def binary_info(binary):
    return hosts.binary_info(binary)
