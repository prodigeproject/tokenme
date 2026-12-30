"""Fail-closed tool-output compressor (P3-2).

compress(raw, command, exit_code=None, *, host_event=None,
         host_cap_chars=None, token_counter=None) -> Result

Input: the output of ONE shell command, the command line and, if known, its
exit code. Output: a Result whose `text` is either a compressed rendering
(`applied`) or the raw input unchanged. Raw is the default; compression has
to earn its place, and compress() never raises.

* Dispatch is on the parsed argv (dispatch.py). Each kind validates the
  format of the WHOLE input before it acts; any mismatch is a passthrough.
* Never compressed: stderr (stream='stderr'), file reads, listings, prose,
  pipe filters, ad-hoc evals and binary output. Passed through untouched:
  commands that start with `rtk ` or `squeez `, and input that already
  carries a TokenMe marker ('[tokenme:') or a foreign tool's header.
* Exit inference (dispatch.infer_exit): host_event 'PostToolUse' without a
  masking pipeline means exit 0. A masked or unknown status is failure
  mode: failure blocks stay atomic and verbatim, only strict-noise pass
  lines are elided, and the tail of the output is kept.
* Gates (gates.py), all fail closed -> raw: structure/count, anchors,
  secrets, net win in real tokens counting every byte added.
* Lossy output is recoverable byte-exactly with `tokenme recall <id>` from
  the content-addressed store (recall.py); a secret-shaped string (as
  tokenme.redact detects it) is never stored.
* Kept lines are display-normalised for line kinds (patterns.norm_line):
  ANSI escapes and CR overwrites are dropped, so CRLF output comes back
  with LF endings. git_diff keeps raw lines, CRs included, so the result
  still applies. The exact bytes are only in the recall store.

Kinds: pytest, cargo_test, test_generic, git_status, git_log, git_diff, grep
and json run by default; log and generic are opt-in (kinds.enabled()).

Clean-room: written for TokenMe from its own prototype
(bench/_cleanroom/proto); see PROVENANCE.md. Stdlib only, Python 3.8+.
"""
from __future__ import annotations

import time
from typing import Callable, Iterable, Optional, Sequence, Tuple

from . import digest as _digest, gates, kinds as _kinds, recall
from .dispatch import (PASSTHROUGH_KINDS, CommandInfo, foreign_command, infer_exit,
                       parse_command)
from .gates import count_tokens, is_marker_line, marker_claim
from .kinds.jsondoc import decode_output as decode_json_output
from .patterns import norm_line
from .result import Candidate, Ctx, Result

__all__ = ["compress", "compress_bytes", "Result", "CommandInfo", "parse_command",
           "count_tokens", "is_marker_line", "marker_claim", "decode_json_output",
           "recall", "MAX_INPUT_BYTES"]

MAX_INPUT_BYTES = 16 * 1024 * 1024


def _decode(raw) -> Tuple[bytes, str]:
    if isinstance(raw, bytes):
        return raw, raw.decode("utf-8", "surrogateescape")
    return raw.encode("utf-8", "surrogateescape"), raw


def _foreign_output(text: str) -> Optional[str]:
    from tokenme import coexist
    try:
        return coexist.foreign_output(text)
    except Exception:
        return "output:unreadable"


def compress(raw, command: str = "", exit_code: Optional[int] = None, *,
             host_event: Optional[str] = None, host_cap_chars: Optional[int] = None,
             token_counter: Optional[Callable] = None, stream: str = "stdout",
             kinds: Optional[Iterable[str]] = None, kind: Optional[str] = None,
             persist: bool = True, home=None, level: Optional[str] = None) -> Result:
    """Compress one command output. Never raises; on any doubt returns raw.

    At the digest level the safe rendering is computed too, and the shorter
    of the two applied results is returned (a digest never costs more than
    the safe level). See _compress_level for the parameters.
    """
    kw = dict(host_event=host_event, host_cap_chars=host_cap_chars,
              token_counter=token_counter, stream=stream, kinds=kinds, kind=kind,
              persist=persist, home=home, scan={})   # both levels share one secret scan
    if _digest.level(level) != "digest":
        return _compress_level(raw, command, exit_code, level="safe", **kw)
    d = _compress_level(raw, command, exit_code, level="digest",
                        digest_explicit=_digest.explicit(level), **kw)
    if not d.applied or not d.kind.startswith("digest:"):
        return d
    s = _compress_level(raw, command, exit_code, level="safe", **kw)
    if s.applied and s.method == d.method and s.out_tokens <= d.out_tokens:
        return s
    return d


def _compress_level(raw, command: str = "", exit_code: Optional[int] = None, *,
                    host_event: Optional[str] = None, host_cap_chars: Optional[int] = None,
                    token_counter: Optional[Callable] = None, stream: str = "stdout",
                    kinds: Optional[Iterable[str]] = None, kind: Optional[str] = None,
                    persist: bool = True, home=None, level: str = "safe",
                    digest_explicit: bool = True, scan: Optional[dict] = None) -> Result:
    """Compress one command output. Never raises; on any doubt returns raw.

    raw is str or bytes (invalid UTF-8 survives via surrogateescape).
    host_cap_chars: the host's inline output cap; a result longer than it
    would be cut by the host, so it is not applied. token_counter: text ->
    int or (int, method) for the net-win gate (default: o200k when cached,
    else the calibrated '~est'). kinds edits the enabled kind set
    (kinds.enabled()); kind forces one (tests). persist=False never writes
    the recall store (lossy candidates then stay raw). home overrides
    TOKENME_HOME for the recall store. level is 'safe' (default) or
    'digest' (digest.py); unset means TOKENME_COMPRESS_LEVEL, else digest.
    scan: a dict shared by the calls compress() makes for the SAME raw; it
    carries the secret scan, the slowest gate on a large output.
    """
    t0 = time.perf_counter()
    raw_bytes, text = _decode(raw)
    state = {"exit": exit_code, "failure_mode": True}

    def passthrough(reason: str, k: str = "", missing: Sequence[str] = (), kept: int = 0,
                    total: int = 0) -> Result:
        return Result(text, k or "passthrough", False, reason, anchors_kept=kept, anchors_total=total,
                      elapsed_ms=(time.perf_counter() - t0) * 1000, missing=tuple(missing),
                      exit_code=state["exit"], failure_mode=state["failure_mode"])

    try:
        if stream != "stdout":
            return passthrough("stream:%s" % stream)
        if not text.strip():
            return passthrough("empty")
        if len(raw_bytes) > MAX_INPUT_BYTES:
            return passthrough("too_large")
        if gates.HAS_MARKER_RE.search(text):
            return passthrough("already_compressed")
        foreign = foreign_command(command or "") or _foreign_output(text)
        if foreign:
            return passthrough("foreign:%s" % foreign)
        if "\x00" in text:
            return passthrough("binary")
        cmd = parse_command(command)
        code, failure_mode, _how = infer_exit(cmd, exit_code, host_event)
        state["exit"], state["failure_mode"] = code, failure_mode
        k = kind or cmd.kind
        use_digest = (_digest.level(level) == "digest"
                      and _digest.applies(k, cmd, digest_explicit, len(text)))
        if not use_digest:
            if k in PASSTHROUGH_KINDS or k not in _kinds.KINDS:
                return passthrough("kind:%s" % k, k)
            if kind is None and k not in _kinds.enabled(kinds):
                return passthrough("kind_disabled:%s" % k, k)
        trailing_nl = text.endswith("\n")
        body = text[:-1] if trailing_nl else text
        raw_lines = body.split("\n")
        # Gate 3 (first: it is the cheapest refusal). A line that holds a
        # secret-shaped string is never elided and never persisted: the
        # output must show every such string, and the recall store gets raw
        # with those lines replaced (gates.secret_protection). A private key
        # block, or too many such lines, refuses the whole output.
        scan = {} if scan is None else scan
        if "protect" not in scan:
            scan["protect"] = gates.secret_protection(text, raw_lines)
        protect = scan["protect"]
        if protect is False:
            return passthrough("secret", k)
        lines = [norm_line(l) for l in raw_lines]
        failing = failure_mode or (code is not None and code != 0)
        ctx = Ctx(text, raw_lines, lines, trailing_nl, cmd, code, failing, failure_mode,
                  token_counter, frozenset(protect.lines) if protect else frozenset())
        _finish = _finisher(text, raw_bytes, trailing_nl, host_cap_chars, token_counter, persist,
                            home, passthrough, state, t0, protect)
        if use_digest:
            dtext, dmissing = _digest.digest(k, ctx)
            if dtext is not None and not dmissing:
                res = _finish(dtext, True, k, 0, 0)
                if res.applied:
                    res.kind = "digest:" + k
                    return res
                if k not in _kinds.KINDS or k in PASSTHROUGH_KINDS:
                    return res
            elif k not in _kinds.KINDS or k in PASSTHROUGH_KINDS:
                return passthrough("digest_gate" if dmissing else "format_mismatch:%s" % k, k,
                                   dmissing)
            # The digest failed its own gates: fall back to the safe level.
            if kind is None and k not in _kinds.enabled(kinds):
                return passthrough("kind_disabled:%s" % k, k)
        spec = _kinds.KINDS[k]
        cand = spec.compress(ctx)
        if cand is None:
            return passthrough("format_mismatch:%s" % k, k)
        if cand.check == "nothing":
            return passthrough("nothing_to_drop:%s" % k, k)
        k = cand.kind
        spec = _kinds.KINDS.get(k, spec)
        # Gate 1: structure / exact counts.
        if spec.verify is not None:
            err = spec.verify(ctx, cand)
        else:
            err = gates.structure_gate(raw_lines if cand.check == "raw_lines" else lines, cand.text)
        if err:
            return passthrough("structure_gate:%s" % err, k)
        # Gate 2: anchors (must-keep classes re-extracted from raw).
        ref = raw_lines if spec.ref == "raw_lines" else lines
        kept, total, missing = gates.anchor_gate(spec.anchors(ref, cmd), cand.text)
        if missing:
            return passthrough("anchor_gate", k, missing, kept, total)
        return _finish(cand.text, cand.lossy, k, kept, total)
    except Exception as exc:  # fail closed: never lose output
        return passthrough("internal_error:%s" % exc.__class__.__name__)


def _finisher(text, raw_bytes, trailing_nl, host_cap_chars, token_counter, persist, home,
              passthrough, state, t0, protect=None):
    """The shared tail of compress(): secret visibility, recall footer, host
    cap, net win (gate 4) and the recall store, for a safe candidate or a
    digest. With *protect* the store gets the masked raw, never raw."""
    store_bytes = protect.masked_bytes if protect else raw_bytes
    clean_text = protect.masked_text if protect else text   # what gate 3 scanned clean

    def finish(body: str, lossy: bool, k: str, kept: int, total: int) -> Result:
        if protect and not protect.shown_in(body):
            return passthrough("secret_not_shown", k, (), kept, total)
        out = body
        rid = None
        if lossy:
            rid, _ = recall.handle_for(store_bytes)
            out = out + "\n" + gates.footer(rid)
        if trailing_nl:
            out += "\n"
        if host_cap_chars is not None and len(out) > host_cap_chars:
            return passthrough("host_cap:%d>%d" % (len(out), host_cap_chars), k, (), kept, total)
        # Gate 4: net win in real tokens, everything we add included.
        raw_tok, out_tok, method = gates.count_pair(text, out, token_counter)
        need = gates.required_saving(raw_tok)
        if raw_tok - out_tok < need:
            r = passthrough("net_win:%d<%d" % (raw_tok - out_tok, need), k, (), kept, total)
            r.raw_tokens, r.out_tokens, r.method = raw_tok, raw_tok, method
            return r
        if lossy:
            if not persist:
                return passthrough("no_persist", k, (), kept, total)
            stored, why = recall.store(store_bytes, home, clean_text=clean_text)
            if stored is None:
                return passthrough(why, k, (), kept, total)
        return Result(out, k, True, "ok", raw_tok, out_tok, method, rid, kept, total, lossy,
                      (time.perf_counter() - t0) * 1000, (), state["exit"], state["failure_mode"])
    return finish


def compress_bytes(raw: bytes, command: str = "", exit_code: Optional[int] = None,
                   **kw) -> Tuple[bytes, Result]:
    """The exact bytes to emit (the raw bytes on passthrough) and the Result."""
    res = compress(raw, command, exit_code, **kw)
    if not res.applied:
        return raw if isinstance(raw, bytes) else raw.encode("utf-8", "surrogateescape"), res
    return res.text.encode("utf-8", "surrogateescape"), res
