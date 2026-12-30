"""The one hook implementation (P1-2): `entry.py record` and `entry.py response`.

Run as a script by path, so it works from a source checkout, a Claude Code
plugin root (${CLAUDE_PLUGIN_ROOT}/tokenme/hooks/entry.py) and a wheel install
(<site-packages>/tokenme/hooks/entry.py) alike:

    <python> -S <root>/tokenme/hooks/entry.py record     # PostToolUse tools
    <python> -S <root>/tokenme/hooks/entry.py response   # Stop, Write/Edit

  record    one event per payload: tool output (Layer 3, including the
            PostToolUseFailure event), and the same for any payload below.
  response  the same handler; kept as a separate word for existing configs.
  post-tool-use [X.Y.Z]
            opt-in Bash output compression (P3-5), see post_tool_use():
            prints one hookSpecificOutput.updatedToolOutput object when every
            condition holds, else records like `record`. X.Y.Z is the host
            version `print-hooks --compress` was given.
  pre-tool-use [X.Y.Z]
            opt-in (TOKENME_COMPRESS=bash plus TOKENME_COMPRESS_PRE=1): for a
            shell-syntax-free test run or compiler/linter check, prints one
            hookSpecificOutput.updatedInput object that runs the command
            through `entry.py run --` (tokenme/compress/prewrap.py), so its
            output is compressed even when it fails. Never sets a
            permissionDecision: permission rules see the wrapped command.
  run [--merge] -- <argv...>
            the wrapper itself: runs argv, prints stdout compressed, stderr
            unchanged (--merge: stderr into the compressed stdout, for a
            command that ended in 2>&1), and exits with the command's own
            exit code.
  post-tool-batch
            confirms pending rewrites by containment in the model-visible
            tool_result (PostToolBatch); prints nothing.
  session-start / subagent-start
            policy injection (P1-7), OFF unless TOKENME_POLICY names a
            policy (tokenme/policy.py): prints one byte-stable
            hookSpecificOutput.additionalContext object and records it as a
            negative overhead event. On source=resume it prints nothing when
            the transcript tail already holds the same marker after the last
            compaction; compact, startup and clear always inject.
            With TOKENME_CONTINUITY=1, source=compact also restores the
            checkpoint pre-compact wrote (P3-7), in the same object.
  pre-compact
            compaction continuity (P3-7), OFF unless TOKENME_CONTINUITY=1:
            writes a checkpoint v2 of the session (first request, edited and
            read files, failing Bash calls, todos, recall ids) to
            $TOKENME_HOME/state/<sid>.ckpt. Reads transcript_path, never
            writes it; prints nothing.

Both modes route the payload through tokenme.hookio (P1-3): tool output is
Layer 3, Write/Edit/MultiEdit/NotebookEdit content Layer 2, Stop prose
Layer 1. Every event is record-only ('unknown_raw'); none can be 'measured'.
A Stop payload's transcript_path feeds the host-usage ledger (P1-4).

Never breaks or stalls a session (P0-5): the whole body, imports included,
runs inside try/except BaseException and the process always leaves through
os._exit(0), with no stdout except the injections above. stdin is read with a 1 s deadline and an 8 MiB
cap; counts are '~est' heuristics (tiktoken is never loaded). The session is
the payload session_id (sanitized), then CLAUDE_CODE_SESSION_ID.
TOKENME_DISABLE=1 turns every hook into a no-op. Tracking is 100% local.
hooks/hook_record.py and hooks/hook_response.py are thin v0.1.0-compatible
shims over this module.
"""
from __future__ import annotations

MODES = ("record", "response", "session-start", "subagent-start",
         "post-tool-use", "post-tool-batch", "pre-compact", "pre-tool-use")
# Modes that print additionalContext (P1-7); every other mode prints nothing.
INJECT_MODES = ("session-start", "subagent-start")


# ── observation -> one event (P1-3) ─────────────────────────────────────────
def handle(payload, extra_meta=None) -> None:
    """Record one hook payload as at most one event (may raise; run() swallows).

    tokenme.hookio picks the channels per tool. The event is record-only: raw
    stays unknown, so it is never 'measured' (the host does not report the
    pre-truncation size). An unknown shape is stored as kind
    'unrecognized_shape' with key names only. A Stop payload also feeds the
    host-usage ledger from transcript_path; a Codex PostModelRequest payload
    records its token_usage.
    """
    if not isinstance(payload, dict):
        return
    from tokenme import hookio, tracker
    event = payload.get("hook_event_name")
    if event == hookio.MODEL_REQUEST_EVENT:
        _record_model_request(payload)
        return
    obs = hookio.observe(payload)
    if obs is None:
        return
    text = hookio.joined_text(obs)
    meta = dict(obs["extra"])
    if extra_meta:
        meta.update(extra_meta)
    if obs["kind"] == "tool_call" and payload.get("tool_name") == "Bash":
        from tokenme.compress.recall import recall_id_in_command
        rid = recall_id_in_command(_command(payload))
        if rid:                  # recall output re-entering context (P3-6)
            meta["recall_of"] = rid
    if obs["kind"] == "unrecognized_shape":
        kept = 0
        meta.update(chars=0, bytes=0)
    elif obs["kind"] == "response" and obs["layer"] == 1 and not text:
        kept = None                  # a Stop without text: no event
    else:
        from tokenme import _hook
        kept, sizes = _hook.heuristic_count(text)
        meta.update(sizes)
        chans: dict = {}
        for name, t in obs["channels"]:     # chars per channel (MCP: summed)
            chans[name] = chans.get(name, 0) + len(t)
        meta["channels"] = chans
        if obs["kind"] == "tool_call":
            from tokenme import coexist
            foreign = coexist.foreign_transform(payload, text)
            if foreign:          # another product rewrote it: never transform twice
                meta["skipped_foreign_transform"] = foreign
    if kept is not None:
        tracker.record(kind=obs["kind"], kept_tokens=kept, raw_tokens=None,
                       layer=obs["layer"], label=obs["label"][:200], method="~est",
                       metadata=meta, session=tracker.current_session_id(payload))
    if obs.get("transcript_path"):
        ingest_transcript(payload, obs["transcript_path"])


def ingest_transcript(payload: dict, path: str) -> None:
    """Fold new transcript lines into this session's ledger (P1-4).

    Only an existing *.jsonl file is read; TOKENME_NO_LEDGER=1 turns this off.
    """
    import os
    if os.environ.get("TOKENME_NO_LEDGER", "").strip().lower() in (
            "1", "true", "yes", "on"):
        return
    if not path.endswith(".jsonl") or not os.path.isfile(path):
        return
    from tokenme import provider, tracker

    def step(state):
        return provider.ingest_claude_transcript(
            state if state is not None else provider.new_claude_state(), path)

    tracker.update_ledger_state(tracker.current_session_id(payload), step)


def _record_model_request(payload: dict) -> None:
    """Codex PostModelRequest: record token_usage as provider usage (record-only)."""
    from tokenme import provider, tracker
    model = payload.get("model")
    usage = provider.codex_hook_usage(payload.get("token_usage"),
                                      model=model if isinstance(model, str) else None)
    if usage is None:
        return
    tracker.record_provider_usage(usage, label="codex:PostModelRequest",
                                  session=tracker.current_session_id(payload))


# ── opt-in Bash compression (P3-5) ──────────────────────────────────────────
SKIP_FAILURE = "skipped_failure_event"
SKIP_SPILL = "skipped_host_spill"
# An output above the host's inline cap is spilled to a file and shown as a
# short preview. TOKENME_COMPRESS_SPILL=1 lets the hook replace it with a
# digest that fits the cap (the git diff overview, a grep digest ...). Off
# by default: whether that beats preview-plus-Read is not measured yet.
ENV_SPILL = "TOKENME_COMPRESS_SPILL"
SPILL_MAX_CHARS = 2000000


def spill_enabled(environ=None) -> bool:
    import os
    env = os.environ if environ is None else environ
    return str(env.get(ENV_SPILL, "")).strip().lower() in ("1", "true", "yes", "on")


def _command(payload) -> str:
    ti = payload.get("tool_input") if isinstance(payload, dict) else None
    cmd = ti.get("command") if isinstance(ti, dict) else None
    return cmd if isinstance(cmd, str) else ""


def _skip_reason(payload, host_version) -> str | None:
    """None when the hook may try to compress *payload*, else the reason."""
    from tokenme import hostcaps
    from tokenme.compress import policy_state
    event = payload.get("hook_event_name")
    if event == hostcaps.FAILURE_EVENT:
        return SKIP_FAILURE
    if event != hostcaps.SUCCESS_EVENT:
        return "skipped_event"
    if payload.get("tool_name") != "Bash":
        return "skipped_tool"
    resp = payload.get("tool_response")
    if not isinstance(resp, dict) or not hostcaps.BASH_RESPONSE_KEYS <= set(resp):
        return "skipped_shape"
    if resp.get("interrupted") is not False or resp.get("isImage") is not False:
        return "skipped_interrupted_or_image"
    out = resp.get("stdout")
    if not isinstance(out, str) or not out.strip():
        return "skipped_empty"
    if len(out) > hostcaps.INLINE_CAP_CHARS and not (
            spill_enabled() and len(out) <= SPILL_MAX_CHARS):
        return SKIP_SPILL
    if hostcaps.version_ok(host_version) is not True:
        return "skipped_host_version"
    if not policy_state.offline_gate_passed():
        return "skipped_gate_not_passed"
    return None


def _compress_with_deadline(stdout: str, command: str, deadline: float):
    """compress() on a daemon thread; None when it misses *deadline* seconds
    or raises (an abandoned thread dies with the process: os._exit)."""
    import threading
    from tokenme import compress as tc, hostcaps
    from tokenme.compress import policy_state
    box: dict = {}

    def work() -> None:
        try:
            box["res"] = tc.compress(stdout, command, host_event=hostcaps.SUCCESS_EVENT,
                                     host_cap_chars=hostcaps.INLINE_CAP_CHARS,
                                     token_counter=policy_state.heuristic_counter)
        except BaseException:   # noqa: BLE001 - fail open: raw stays
            pass

    t = threading.Thread(target=work, name="tokenme-compress", daemon=True)
    t.start()
    t.join(deadline)
    return None if t.is_alive() else box.get("res")


def _marker_tokens(text: str) -> int:
    """Tokens of the marker and footer lines a rewrite added (P3-6)."""
    from tokenme.compress import gates, policy_state
    lines = [l for l in text.split("\n") if gates.is_marker_line(l.strip())]
    return policy_state.heuristic_counter("\n".join(lines))[0] if lines else 0


def pre_tool_use(payload, host_version=None, environ=None, python=None,
                 entry=None) -> bytes:
    """The PreToolUse rewrite to the wrapper (prewrap.py), or b'' (no change).

    Only for Bash, with the compress hook and TOKENME_COMPRESS_PRE on, the
    host at or above MIN_HOST_VERSION, the P3-4 gate passed and a wrappable
    command. Every other tool_input field is kept (updatedInput replaces the
    whole object). No permissionDecision is ever returned.
    """
    import os
    import sys
    from tokenme import hostcaps
    from tokenme.compress import policy_state, prewrap
    if not isinstance(payload, dict) or payload.get("tool_name") != "Bash":
        return b""
    if not (policy_state.hook_enabled(environ) and prewrap.enabled(environ)):
        return b""
    if hostcaps.version_ok(host_version) is not True or not policy_state.offline_gate_passed():
        return b""
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict) or tool_input.get("run_in_background"):
        return b""
    new = prewrap.rewrite(str(tool_input.get("command") or ""),
                          python or sys.executable,
                          entry or os.path.abspath(__file__))
    if new is None:
        return b""
    import json
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "updatedInput": dict(tool_input, command=new)}}).encode("utf-8")


def post_tool_use(payload, host_version=None, environ=None) -> bytes:
    """Compress one Bash success result; returns the stdout bytes (b'' = none).

    Only with TOKENME_COMPRESS=bash, on PostToolUse for Bash on Claude Code
    at or above MIN_HOST_VERSION, not interrupted and not an image, stdout
    at most INLINE_CAP_CHARS (else 'skipped_host_spill'), the P3-4 build
    flag passed, the kind not demoted, compress() done within DEADLINE_S
    and the hook's own margin (policy_state.accept) met. Anything else is
    recorded like `record`, with the skip reason, and prints nothing. The
    failure event is never rewritten ('skipped_failure_event'). A rewrite
    is recorded as 'transform_pending'; post_tool_batch() resolves it.
    """
    from tokenme import hostcaps, tracker
    from tokenme.compress import policy_state
    if not isinstance(payload, dict):
        return b""
    if not policy_state.hook_enabled(environ):
        handle(payload)
        return b""
    sid = tracker.current_session_id(payload)
    command = _command(payload)
    reason = _skip_reason(payload, host_version)
    res = None
    if reason is None:
        from tokenme import coexist
        resp = payload["tool_response"]
        if coexist.foreign_transform(payload, resp["stdout"]):
            reason = "skipped_foreign_transform"
        else:
            res = _compress_with_deadline(resp["stdout"], command, policy_state.DEADLINE_S)
            if res is None:
                reason = "skipped_deadline"
            elif not res.applied:
                reason = "skipped_passthrough"
            elif not policy_state.kind_enabled(policy_state.base_kind(res.kind)):
                reason = "skipped_kind_demoted"
            elif not policy_state.accept(
                    res.raw_tokens, res.out_tokens,
                    len(resp["stdout"].encode("utf-8", "surrogateescape")),
                    len(res.text.encode("utf-8", "surrogateescape"))):
                reason = "skipped_margin"
    new = None
    if reason is None:
        new = hostcaps.build_updated_tool_output(payload["tool_response"], res.text)
        if new is None:
            reason = "skipped_shape"
    if reason is not None:
        handle(payload, {"compress_skip": reason})
        if payload.get("tool_name") == "Bash":
            _observe(sid, command, None)
        return b""
    import json
    out = json.dumps({"hookSpecificOutput": {"hookEventName": hostcaps.SUCCESS_EVENT,
                                             "updatedToolOutput": new}}).encode("utf-8")
    try:
        _record_pending(payload, sid, command, payload["tool_response"], res)
    except Exception:       # noqa: BLE001
        # nothing could ever confirm or recall-track this rewrite: keep raw
        return b""
    return out


def _record_pending(payload, sid, command, resp, res) -> None:
    import os
    from tokenme import tracker
    from tokenme.compress import policy_state
    tid = os.urandom(8).hex()
    m = tracker.transform_measure(resp["stdout"], res.text,
                                  counter=policy_state.heuristic_counter)
    err = resp.get("stderr") if isinstance(resp.get("stderr"), str) else ""
    err_tok = policy_state.heuristic_counter(err)[0] if err else 0
    tuid = payload.get("tool_use_id")
    tracker.record(
        kind="tool_call", layer=3, label="Bash", method="~est",
        status=tracker.TRANSFORM_PENDING, session=sid,
        metadata={"transform_id": tid,
                  "tool_use_id": tuid[:128] if isinstance(tuid, str) else None,
                  "compress_kind": res.kind, "lossy": res.lossy,
                  "recall_id": res.recall_id,
                  "raw_tokens": m["raw"] + err_tok, "kept_tokens": m["kept"] + err_tok,
                  "counterfactual": m["counterfactual"],
                  "marker_tokens": _marker_tokens(res.text),
                  "marker": res.recall_id or "[tokenme:",
                  "line_hashes": policy_state.line_hashes(res.text),
                  "chars": len(resp["stdout"]), "kept_chars": len(res.text),
                  "elapsed_ms": round(res.elapsed_ms, 3),
                  "observed_by": "hook:PostToolUse"})
    _observe(sid, command, {"id": tid, "kind": policy_state.base_kind(res.kind),
                            "recall_id": res.recall_id})


def _observe(sid, command, transform) -> None:
    from tokenme.compress import policy_state
    try:
        policy_state.observe_bash(sid, command, transform)
    except Exception:       # noqa: BLE001 - the harm proxy is best effort
        pass


def post_tool_batch(payload) -> list:
    """Resolve the pending rewrites a PostToolBatch payload names.

    Each pending event whose tool_use_id appears gets one resolution event:
    'measured' (raw = the host-capped counterfactual, kept = the rewrite)
    when the model-visible tool_result holds the marker and at least 95% of
    the rewrite's lines after whitespace normalisation, else
    'transform_unconfirmed', which never counts. Returns those events.
    """
    from tokenme import hookio, tracker
    from tokenme.compress import policy_state
    if not isinstance(payload, dict):
        return []
    visible = hookio.batch_visible(payload)
    if not visible:
        return []
    sid = tracker.current_session_id(payload)
    pending, resolved = {}, set()
    for e in tracker.load_session(sid):
        md = e.get("metadata") if isinstance(e.get("metadata"), dict) else {}
        tid = md.get("transform_id")
        if not isinstance(tid, str):
            continue
        if e.get("measurement_status") == tracker.TRANSFORM_PENDING:
            pending[tid] = md
        else:
            resolved.add(tid)
    out = []
    for tid, md in pending.items():
        if tid in resolved or md.get("tool_use_id") not in visible:
            continue
        hashes = md.get("line_hashes") if isinstance(md.get("line_hashes"), list) else []
        c = policy_state.containment([h for h in hashes if isinstance(h, str)],
                                     str(md.get("marker") or ""), visible[md["tool_use_id"]])
        meta = {"transform_id": tid, "compress_kind": md.get("compress_kind"),
                "counterfactual": md.get("counterfactual"),
                "marker_tokens": md.get("marker_tokens", 0),
                "containment": c["share"], "marker_found": c["marker"],
                "confirmed_by": "containment", "observed_by": "hook:PostToolBatch"}
        if c["ok"]:
            ev = tracker.record(kind="tool_call", layer=3, label="Bash", method="~est",
                                raw_tokens=int(md.get("raw_tokens") or 0),
                                kept_tokens=int(md.get("kept_tokens") or 0),
                                metadata=meta, session=sid)
        else:
            ev = tracker.record(kind="tool_call", layer=3, label="Bash", method="~est",
                                status=tracker.TRANSFORM_UNCONFIRMED, metadata=meta,
                                session=sid)
        out.append(ev)
    return out


# ── v0.1.0-compatible helpers (the legacy shims import these) ───────────────
def extract_output(payload: dict) -> str:
    """All model-visible tool output text of a payload ('' when none)."""
    from tokenme import hookio
    obs = hookio.observe(payload)
    return hookio.joined_text(obs) if obs and obs["kind"] == "tool_call" else ""


def extract_response(payload: dict) -> tuple[str, int, str]:
    """Returns (text, layer, label) for a Stop or Write/Edit payload."""
    from tokenme import hookio
    obs = hookio.observe(payload)
    if not obs or obs["kind"] != "response":
        tool = payload.get("tool_name") if isinstance(payload, dict) else None
        if tool in hookio.WRITE_TOOLS:
            return "", 2, f"write:{tool}"
        return "", 1, "response"
    return hookio.joined_text(obs), obs["layer"], obs["label"]


handle_record = handle      # `entry.py record`
handle_response = handle    # `entry.py response`


HANDLERS = {"record": handle_record, "response": handle_response}


# ── policy injection (P1-7) ─────────────────────────────────────────────────
def inject(mode: str, pid, payload, environ=None) -> bytes:
    """The stdout bytes for one SessionStart/SubagentStart call (b'' = none)."""
    return injection(mode, pid, payload, environ)[0]


def injection(mode: str, pid, payload, environ=None):
    """(stdout bytes, policy injected?, (checkpoint text, info) or None).

    Only a SessionStart resume checks the transcript: the subagent payload's
    transcript_path is the parent's, which always holds the marker. Without
    a checkpoint the bytes are policy.hook_output() exactly (byte-stable).
    With TOKENME_CONTINUITY=1 and source=compact, the stored checkpoint is
    appended after the policy text; both share the host's 10,000-char cap.
    """
    from tokenme import policy
    if not isinstance(payload, dict):
        payload = {}
    use_policy = pid is not None and not (
        mode == "session-start" and payload.get("source") == "resume"
        and policy.marker_in_transcript(payload.get("transcript_path"),
                                        policy.marker(pid)))
    ckpt = None
    if mode == "session-start" and payload.get("source") == "compact":
        reserve = len(policy.text(pid)) + 2 if use_policy else 0
        ckpt = restore_checkpoint(payload, reserve, environ)
    if ckpt is None:
        return (policy.hook_output(pid, mode) if use_policy else b""), use_policy, None
    import json
    ctx = (policy.text(pid) + "\n\n" + ckpt[0]) if use_policy else ckpt[0]
    doc = {"hookSpecificOutput": {"hookEventName": policy.HOOK_EVENTS[mode],
                                  "additionalContext": ctx}}
    out = json.dumps(doc, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=True).encode("ascii")
    return out, use_policy, ckpt


def restore_checkpoint(payload: dict, reserve: int = 0, environ=None):
    """(text, info) of this session's checkpoint for a compact SessionStart,
    or None (continuity off, no checkpoint, or nothing fits)."""
    from tokenme import hostcaps, layer4, tracker
    if not layer4.continuity_enabled(environ):
        return None
    doc = layer4.load_checkpoint_v2(tracker.current_session_id(payload))
    if doc is None:
        return None
    text, info = layer4.render_checkpoint_v2(
        doc, max_chars=min(layer4.CKPT_MAX_CHARS,
                           hostcaps.ADDITIONAL_CONTEXT_CAP_CHARS - reserve))
    return (text, info) if text else None


def record_injection(mode: str, pid, payload, use_policy: bool = True,
                     ckpt=None) -> None:
    """One overhead event per injected text: raw 0, kept = the injected
    tokens, so the delta is negative (a cost, never a saving)."""
    from tokenme import policy, tracker
    if not isinstance(payload, dict):
        payload = {}
    source = payload.get("source") if mode == "session-start" else None
    source = source if isinstance(source, str) else ""
    sid = tracker.current_session_id(payload)
    if use_policy and pid is not None:
        tokens, method = policy.token_count(pid)
        tracker.record(kind="policy_injection", raw_tokens=0, kept_tokens=tokens,
                       layer=4, metric="context_lifecycle_delta", method=method,
                       label=("policy:%s:%s:%s" % (pid, mode, source))[:200],
                       metadata={"policy": pid, "marker": policy.marker(pid),
                                 "event": policy.HOOK_EVENTS[mode],
                                 "source": source[:32],
                                 "chars": len(policy.text(pid))},
                       session=sid)
    if ckpt is not None:
        from tokenme import layer4
        text, info = ckpt
        tracker.record(kind="checkpoint_injection", raw_tokens=0,
                       kept_tokens=info["tokens"], layer=4,
                       metric="context_lifecycle_delta", method="~est",
                       label="checkpoint:v2:%s" % source[:32],
                       metadata={"marker": layer4.CKPT_MARKER,
                                 "event": policy.HOOK_EVENTS[mode],
                                 "source": source[:32], "chars": len(text),
                                 "omitted": info["omitted"],
                                 "partial": info.get("partial", False)},
                       session=sid)


def pre_compact(payload, environ=None):
    """Write this session's checkpoint v2 (P3-7); returns its path or None.

    Off unless TOKENME_CONTINUITY=1. transcript_path is only read.
    """
    from tokenme import layer4, tracker
    if not isinstance(payload, dict) or not layer4.continuity_enabled(environ):
        return None
    sid = tracker.current_session_id(payload)
    try:
        events = tracker.load_session(sid)
    except Exception:       # noqa: BLE001 - recall ids are optional
        events = []
    return layer4.write_checkpoint_v2(sid, layer4.build_checkpoint_v2(payload, events))


def _write_stdout(data: bytes) -> None:
    import os
    view = memoryview(data)
    while view:
        view = view[os.write(1, view):]


def _run_inject(mode: str) -> None:
    from tokenme import _hook, layer4, policy
    pid = policy.selected()
    if pid is None and not (mode == "session-start" and layer4.continuity_enabled()):
        return                  # default off: no stdin read, no output
    try:
        payload = _hook.read_payload()
    except Exception:       # noqa: BLE001 - malformed payload: inject anyway
        payload = None
    out, use_policy, ckpt = injection(mode, pid, payload)
    if not out:
        return
    _write_stdout(out)
    try:
        record_injection(mode, pid, payload, use_policy, ckpt)
    except Exception:       # noqa: BLE001 - the context is already out
        pass


def run(mode, root=None, host_version=None) -> None:
    """Read one payload from stdin and handle it; never raises.

    *root* (the folder holding the tokenme package) is appended to sys.path,
    because the hooks run with -S and need no site-packages. It goes last:
    in a wheel install root is site-packages, and a stray top-level module
    there (a pathlib or typing backport) must not shadow the stdlib (TM-25).
    """
    try:
        import os
        import sys
        # kill switch first: no tokenme import, no file access at all
        if os.environ.get("TOKENME_DISABLE", "").strip().lower() in (
                "1", "true", "yes", "on"):
            return
        if mode not in MODES:
            return
        if root and root not in sys.path:
            sys.path.append(root)
        if mode in INJECT_MODES:
            _run_inject(mode)
            return
        if mode == "pre-compact":
            from tokenme import layer4
            if not layer4.continuity_enabled():
                return          # default off: no stdin read, no file access
        from tokenme import _hook
        payload = _hook.read_payload()
        if payload is None:
            return
        if mode == "pre-tool-use":
            out = pre_tool_use(payload, host_version)
            if out:
                _write_stdout(out)
            return
        if mode == "post-tool-use":
            out = post_tool_use(payload, host_version)
            if out:
                _write_stdout(out)
            return
        if mode == "post-tool-batch":
            post_tool_batch(payload)
            return
        if mode == "pre-compact":
            pre_compact(payload)
            return
        HANDLERS[mode](payload)
        if (payload.get("tool_name") == "Bash"
                and payload.get("hook_event_name") == "PostToolUseFailure"):
            from tokenme.compress import policy_state
            if policy_state.hook_enabled():     # a failing re-run is a harm too
                from tokenme import tracker
                _observe(tracker.current_session_id(payload), _command(payload), None)
    except BaseException:   # noqa: BLE001 - a hook must never fail the host
        pass


def _run_wrapper(root) -> int:
    """`entry.py run -- argv...`: the PreToolUse wrapper. Unlike the hook
    modes it must return the command's exit code, and it runs the command
    even when TokenMe itself cannot be imported."""
    import subprocess
    import sys
    argv = sys.argv[2:]
    merge = argv[:1] == ["--merge"]
    if merge:
        argv = argv[1:]
    if argv[:1] == ["--"]:
        argv = argv[1:]
    if not argv:
        return 2
    try:
        if root and root not in sys.path:
            sys.path.append(root)
        from tokenme.compress import prewrap
    except BaseException:   # noqa: BLE001 - still run the command, raw
        import shutil
        try:
            return subprocess.call([shutil.which(argv[0]) or argv[0]] + argv[1:])
        except OSError:
            return 127
    return prewrap.run(argv, merge=merge)


def _main() -> None:
    try:
        import os
        import sys
        if len(sys.argv) > 1 and sys.argv[1] == "run":
            root = os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))))
            if sys.path and os.path.abspath(sys.path[0] or ".") ==                     os.path.dirname(os.path.abspath(__file__)):
                sys.path.pop(0)
            try:
                code = _run_wrapper(root)
            except BaseException:   # noqa: BLE001
                code = 1
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(code if isinstance(code, int) and 0 <= code < 256 else 1)
        mode = sys.argv[1] if len(sys.argv) > 1 else ""
        host_version = sys.argv[2] if len(sys.argv) > 2 else None
        # <root>/tokenme/hooks/entry.py -> <root>
        root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
        # sys.path[0] is this folder; drop it so nothing here shadows stdlib
        if sys.path and os.path.abspath(sys.path[0] or ".") == \
                os.path.dirname(os.path.abspath(__file__)):
            sys.path.pop(0)
    except BaseException:   # noqa: BLE001
        return
    run(mode, root, host_version)


if __name__ == "__main__":
    _main()
    import os as _os        # builtin module; cannot fail
    _os._exit(0)
