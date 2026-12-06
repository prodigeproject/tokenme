"""Opt-in hook compression policy and its harm proxy (P3-5).

What decides whether the PostToolUse(Bash) hook may substitute output:

* hook_enabled():     TOKENME_COMPRESS=bash (default off).
* offline_gate():     the build flag tokenme/data/offline_gate.json, written
                      by bench/offline/summarize.py --write-flag only when the P3-4 held-out
                      gate passed. While it says passed=false the hook never
                      substitutes, whatever the environment says.
* accept():           the heuristic saving is at least 1.3 x max(24, 10% of
                      raw) tokens and the byte saving at least 15%. The
                      margin covers the '~est' counter's error, so an
                      accepted rewrite is very unlikely to cost o200k tokens.
* kind_enabled():     a kind the harm proxy demoted is skipped until the
                      user restores it in $TOKENME_HOME/config.json.

Harm proxy. A compressed result counts as harmed when, later in the same
session, the agent runs `tokenme recall <its id>`, or re-runs the same
normalised command within the next 3 Bash calls. Per kind, harms / applied
compressions over at least DEMOTE_MIN_EVENTS events above DEMOTE_RATE
demotes the kind: config.json gets "compress_kinds": {"<kind>": "demoted"}
and a notice is queued for `tokenme report` (shown once). Setting the value
to "enabled" restores the kind and restarts its counts. A config.json that
exists but does not parse is never rewritten (that would drop the user's
other settings): the demotion is then kept in compress_state.json only.

State lives in $TOKENME_HOME/compress_state.json under a lock: per-kind
counts, and per session the last 3 Bash calls as sha256 prefixes of the
normalised command (never the command text) plus the recall ids of its
transforms. Stdlib only, Python 3.8+; nothing here imports tiktoken.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from typing import List, Optional

ENV_COMPRESS = "TOKENME_COMPRESS"
HOOK_VALUE = "bash"
DEADLINE_S = 0.2                 # in-process compress budget in the hook
ACCEPT_FACTOR = 1.3
ACCEPT_MIN_TOKENS = 24
ACCEPT_MIN_PCT = 10
ACCEPT_MIN_BYTE_PCT = 15
RERUN_WINDOW = 3                 # Bash calls after a transform
DEMOTE_RATE = 0.20
DEMOTE_MIN_EVENTS = 20
CONFIG_KEY = "compress_kinds"
CONTAINMENT_MIN = 0.95
MAX_SESSIONS = 64
MAX_TRANSFORMS_PER_SESSION = 256
MAX_LINE_HASHES = 400
_GATE_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "data", "offline_gate.json")
_WS = re.compile(r"\s+")


# ── switches ────────────────────────────────────────────────────────────────
def hook_enabled(environ=None) -> bool:
    """TOKENME_COMPRESS=bash turns the hook on; unset follows the gate-driven
    default (P4-3, tokenme/defaults.py: off until the gate passes)."""
    env = os.environ if environ is None else environ
    value = str(env.get(ENV_COMPRESS, "")).strip().lower()
    if not value:
        from .. import defaults
        return defaults.compress_enabled
    return value == HOOK_VALUE


def offline_gate(path: Optional[str] = None) -> dict:
    """The P3-4 build flag; {'passed': False, ...} when missing or unreadable."""
    try:
        with open(path or _GATE_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {"passed": False, "reason": "build flag missing or unreadable"}
    if not isinstance(data, dict):
        return {"passed": False, "reason": "build flag malformed"}
    data["passed"] = data.get("passed") is True
    return data


def offline_gate_passed(path: Optional[str] = None) -> bool:
    return offline_gate(path)["passed"]


def required_saving(raw_tokens: int) -> float:
    return ACCEPT_FACTOR * max(ACCEPT_MIN_TOKENS, raw_tokens * ACCEPT_MIN_PCT / 100.0)


def accept(raw_tokens: int, out_tokens: int, raw_bytes: int, out_bytes: int) -> bool:
    """The hook's own margin on top of compress()'s net-win gate."""
    if raw_tokens <= 0 or raw_bytes <= 0:
        return False
    if raw_tokens - out_tokens < required_saving(raw_tokens):
        return False
    return (raw_bytes - out_bytes) * 100 >= ACCEPT_MIN_BYTE_PCT * raw_bytes


def heuristic_counter(text: str):
    """The calibrated stdlib counter ('~est'); never loads tiktoken."""
    from tokenme import estimate
    return estimate.heuristic_tokens_calibrated(text), "~est"


# ── containment confirmation (PostToolBatch) ────────────────────────────────
def norm_line(line: str) -> str:
    """A line with every whitespace run removed (host reflow-proof)."""
    return _WS.sub("", line)


def _h(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:12]


def line_hashes(compressed: str) -> List[str]:
    """Hashes of the distinct non-empty, non-marker lines of *compressed*.

    Only hashes are stored (never output text). Above MAX_LINE_HASHES an
    evenly spaced, deterministic sample is kept.
    """
    from .gates import is_marker_line
    seen, out = set(), []
    for line in compressed.split("\n"):
        n = norm_line(line)
        if not n or is_marker_line(line.strip()):
            continue
        h = _h(n)
        if h not in seen:
            seen.add(h)
            out.append(h)
    if len(out) > MAX_LINE_HASHES:
        step = len(out) / float(MAX_LINE_HASHES)
        out = [out[int(i * step)] for i in range(MAX_LINE_HASHES)]
    return out


def containment(hashes: List[str], marker: str, visible: str) -> dict:
    """Does *visible* (the model-visible tool_result) hold our rewrite?

    marker: the recall id, or '[tokenme:' for a lossless rewrite. ok when the
    marker is present and at least CONTAINMENT_MIN of the line hashes appear
    among the visible lines after whitespace normalisation.
    """
    vis = visible.replace("\r\n", "\n").replace("\r", "\n")
    have = {_h(norm_line(l)) for l in vis.split("\n") if norm_line(l)}
    hit = sum(1 for h in hashes if h in have)
    share = hit / float(len(hashes)) if hashes else 1.0
    marker_ok = bool(marker) and marker in vis
    return {"ok": marker_ok and share >= CONTAINMENT_MIN, "marker": marker_ok,
            "share": round(share, 4), "lines": len(hashes)}


# ── command normalisation ───────────────────────────────────────────────────
def normalise_command(command) -> str:
    """Whitespace-insensitive form: 'pytest  -q' == 'pytest -q'."""
    return " ".join(str(command or "").split())


def command_key(command) -> str:
    return _h(normalise_command(command))


# ── config (user-editable) ──────────────────────────────────────────────────
def _home(home=None) -> str:
    if home is not None:
        return str(home)
    from tokenme import tracker
    return str(tracker.home())


def _read_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_config(path: str) -> Optional[dict]:
    """config.json as a dict: {} when it is missing, None when it exists but
    is not a JSON object (a typo must not be overwritten)."""
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_json(path: str, data: dict) -> None:
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def kind_settings(home=None) -> dict:
    cfg = _read_json(os.path.join(_home(home), "config.json"))
    val = cfg.get(CONFIG_KEY)
    return {k: v for k, v in val.items() if isinstance(k, str) and isinstance(v, str)} \
        if isinstance(val, dict) else {}


def kind_enabled(kind: str, home=None) -> bool:
    setting = kind_settings(home).get(kind)
    if setting is not None:
        return setting != "demoted"
    # no config entry: a demotion that could not be written to an unreadable
    # config.json is still honoured from the state file
    k = load_state(home)["kinds"].get(kind)
    return not (isinstance(k, dict) and k.get("demoted"))


# ── state ───────────────────────────────────────────────────────────────────
def state_path(home=None) -> str:
    return os.path.join(_home(home), "compress_state.json")


def load_state(home=None) -> dict:
    st = _read_json(state_path(home))
    st.setdefault("version", 1)
    if not isinstance(st.get("kinds"), dict):
        st["kinds"] = {}
    if not isinstance(st.get("sessions"), dict):
        st["sessions"] = {}
    if not isinstance(st.get("notices"), list):
        st["notices"] = []
    return st


def _update(home, fn):
    """Run fn(state) under the state lock and save it; returns fn's result."""
    from tokenme import _lock
    h = _home(home)
    os.makedirs(h, exist_ok=True)
    with _lock.FileLock(os.path.join(h, "compress_state.lock")):
        st = load_state(h)
        out = fn(st)
        _write_json(state_path(h), st)
    return out


def _kind(st: dict, kind: str) -> dict:
    k = st["kinds"].get(kind)
    if not isinstance(k, dict):
        k = st["kinds"][kind] = {"events": 0, "harms": 0, "demoted": False}
    return k


def _sync_restores(st: dict, settings: dict) -> None:
    """A kind the user set back to 'enabled' starts counting from zero."""
    for name, k in st["kinds"].items():
        if k.get("demoted") and settings.get(name) == "enabled":
            k.update(events=0, harms=0, demoted=False)


def base_kind(kind: str) -> str:
    """The kind harm, demotion and the kind switches are keyed on: a digest
    result ('digest:pytest') counts against its kind ('pytest'), so a harmful
    digest demotes the kind at both levels."""
    return kind[len("digest:"):] if kind.startswith("digest:") else kind


def harm_rate(kind: str, home=None) -> Optional[float]:
    k = load_state(home)["kinds"].get(kind) or {}
    ev = int(k.get("events") or 0)
    return (int(k.get("harms") or 0) / float(ev)) if ev else None


def _maybe_demote(st: dict, kind: str, home: str) -> bool:
    k = _kind(st, kind)
    ev, harms = int(k["events"]), int(k["harms"])
    if k.get("demoted") or ev < DEMOTE_MIN_EVENTS or harms <= DEMOTE_RATE * ev:
        return False
    k["demoted"] = True
    cfg_path = os.path.join(home, "config.json")
    cfg = _read_config(cfg_path)
    why = ("compression of kind %r was auto-demoted: harm rate %.0f%% over %d events "
           "(recall or re-run after a compressed result). " % (kind, 100.0 * harms / ev, ev))
    if cfg is None:
        st["notices"].append(
            why + "%s does not parse, so it was left untouched and the demotion is kept "
            "in compress_state.json. Fix the file, then set %s.%s to \"enabled\" in it "
            "to restore the kind." % (cfg_path, CONFIG_KEY, kind))
        return True
    kinds = cfg.get(CONFIG_KEY) if isinstance(cfg.get(CONFIG_KEY), dict) else {}
    kinds[kind] = "demoted"
    cfg[CONFIG_KEY] = kinds
    _write_json(cfg_path, cfg)
    st["notices"].append(
        why + "Set %s.%s to \"enabled\" in %s to restore it." % (CONFIG_KEY, kind, cfg_path))
    return True


def observe_bash(session: str, command, transform: Optional[dict] = None,
                 home=None, now: Optional[float] = None) -> List[dict]:
    """Record one Bash call for the harm proxy; returns the harms it found.

    transform: {'id', 'kind', 'recall_id'} when this call's output was
    compressed. A harm is counted once per transform.
    """
    h = _home(home)
    settings = kind_settings(h)
    now = time.time() if now is None else now

    def step(st):
        _sync_restores(st, settings)
        sess = st["sessions"].get(session)
        if not isinstance(sess, dict):
            sess = st["sessions"][session] = {"recent": [], "transforms": {}}
        sess["ts"] = now
        recent, tfs = sess.setdefault("recent", []), sess.setdefault("transforms", {})
        harms: List[dict] = []

        def harm(tid: str, how: str) -> None:
            t = tfs.get(tid)
            if not t or t.get("harmed"):
                return
            t["harmed"] = how
            k = _kind(st, t["kind"])
            k["harms"] = int(k["harms"]) + 1
            demoted = _maybe_demote(st, t["kind"], h)
            harms.append({"transform_id": tid, "kind": t["kind"], "how": how,
                          "demoted": demoted})

        from .recall import recall_id_in_command
        rid = recall_id_in_command(command)
        key = command_key(command)
        if rid:
            for tid, t in tfs.items():
                if t.get("recall_id") == rid:
                    harm(tid, "recall")
        else:
            for entry in reversed(recent[-RERUN_WINDOW:]):
                if entry.get("tid") and entry.get("cmd") == key:
                    harm(entry["tid"], "rerun")
                    break
        tid = None
        if transform:
            tid = str(transform["id"])
            tfs[tid] = {"kind": str(transform["kind"]),
                        "recall_id": transform.get("recall_id"), "harmed": False}
            if len(tfs) > MAX_TRANSFORMS_PER_SESSION:
                for old in list(tfs)[:len(tfs) - MAX_TRANSFORMS_PER_SESSION]:
                    del tfs[old]
            k = _kind(st, str(transform["kind"]))
            k["events"] = int(k["events"]) + 1
            _maybe_demote(st, str(transform["kind"]), h)
        recent.append({"cmd": key, "tid": tid})
        del recent[:-RERUN_WINDOW]
        if len(st["sessions"]) > MAX_SESSIONS:
            old = sorted(st["sessions"], key=lambda s: st["sessions"][s].get("ts", 0))
            for s in old[:len(st["sessions"]) - MAX_SESSIONS]:
                del st["sessions"][s]
        return harms

    return _update(h, step)


def pop_notices(home=None) -> List[str]:
    """Demotion notices not shown yet (each is returned once)."""
    if not os.path.isfile(state_path(home)):
        return []

    def step(st):
        out, st["notices"] = list(st["notices"]), []
        return [n for n in out if isinstance(n, str)]

    return _update(home, step)
