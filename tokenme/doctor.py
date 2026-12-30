"""`tokenme doctor`: a read-only check of the install and hook wiring (P1-2).

Read-only by contract: doctor reads settings files, the plugin records and
TOKENME_HOME, and never edits, creates or deletes anything. The single
exception is `--bundle`, which writes one redacted JSON file under
$TOKENME_HOME/support/ (never uploaded; see docs/LOCAL_DATA.md).

Checks (each PASS, INFO, WARN or FAIL; any FAIL makes the command exit 1):
  interpreter      sys.executable, TOKENME_PYTHON and the interpreters named in
                   TokenMe hook commands: a WindowsApps App Execution Alias or a
                   py launcher FAILs; one under a temp dir FAILs for hooks.
  tokenme_home     writable, and not on a cloud-synced path (OneDrive,
                   Dropbox, iCloud, Google Drive): WARN there.
  bpe_cache        whether tiktoken's BPE files are cached (INFO).
  hook_config      every settings file found parses and its "hooks" key is
                   schema-valid; TokenMe entries must be valid.
  legacy_entries   v0.1.0-style entries (hooks/hook_record.py,
                   hooks/hook_response.py or TOKENME_DIR): FAIL, with the exact
                   JSON entries to delete.
  double_registration  the plugin plus settings entries: WARN, both printed.
  plugin_python    the plugin's hooks are no-ops until TOKENME_PYTHON is set.
  plugin_shell     on Windows the plugin's bash hook commands need Git Bash:
                   FAIL when none is found.
  other_optimizers rtk, caveman, ponytail, squeez, token-optimizer (INFO, with
                   their known interaction with TokenMe's counts).
  host_version     Claude Code version (found on disk; the binary is never
                   run) against hostcaps.MIN_HOST_VERSION.
  ledger           size and age of $TOKENME_HOME/sessions and its last event.
Stdlib only, no subprocess, no network.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time

from . import __version__, _io, estimate, hostcaps, tracker

PASS, INFO, WARN, FAIL = "PASS", "INFO", "WARN", "FAIL"
_ORDER = {FAIL: 0, WARN: 1, INFO: 2, PASS: 3}

# a TokenMe hook command: the `tokenme` launcher or module as a whole word
# (tokenme, tokenme.exe/.cmd/.bat/.ps1, -m tokenme), the hook entry
# .../tokenme/hooks/entry.py, or a v0.1.0 shim. Anchored, so an unrelated
# command that merely contains the letters (~/tokenmeter/x.sh, a ~/tokenme/
# folder of the user's own scripts) is never treated, or removed, as TokenMe.
_TOKENME_CMD = re.compile(
    r"(?<![\w.-])tokenme(?:[\\/]+hooks[\\/]+entry\.py"
    r"|(?:\.hooks(?:\.entry)?|\.(?:exe|cmd|bat|ps1))?(?![\w.\\/-]))"
    r"|(?<![\w.-])hook_(?:record|response)\.py|\bTOKENME_DIR\b", re.I)
_LEGACY_CMD = re.compile(r"hooks[\\/]+hook_(?:record|response)\.py|TOKENME_DIR")
_CLOUD_MARKERS = ("onedrive", "dropbox", "icloud", "icloud drive", "iclouddrive",
                  "mobile documents", "google drive", "googledrive", "box sync")
# name -> (detection regex over hook commands / plugin ids, known interaction)
OPTIMIZERS = (
    ("rtk", re.compile(r"(?:^|[\s\"'/\\])rtk(?:\.exe)?(?:[\s\"']|$)|rtk-rewrite|rtk@", re.I),
     "PreToolUse rewrites Bash commands, so TokenMe records rtk's filtered "
     "output and the raw size stays unknown"),
    ("caveman", re.compile(r"caveman", re.I),
     "SessionStart adds style instructions to every session; TokenMe's "
     "Layer 1 counts include their effect, not a separate saving"),
    ("ponytail", re.compile(r"ponytail", re.I),
     "SessionStart adds context to every session; TokenMe's counts include "
     "its effect"),
    ("squeez", re.compile(r"squeez", re.I),
     "wraps commands; TokenMe sees the already-compressed output"),
    ("token-optimizer", re.compile(r"token[-_]optimizer", re.I),
     "rewrites tool output on PostToolUse; TokenMe may record the size after "
     "its rewrite, depending on hook order"),
)
LEDGER_WARN_BYTES = 200 * 1024 * 1024


def _check(cid, status, title, detail="", remediation=None, data=None) -> dict:
    out = {"id": cid, "status": status, "title": title, "detail": detail}
    if remediation:
        out["remediation"] = remediation
    if data is not None:
        out["data"] = data
    return out


def _home_dir() -> str:
    return os.path.expanduser("~")


def _read_json(path):
    """(document, error) for a JSON file; (None, None) when it is absent."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, f"unreadable: {exc.strerror or exc}"
    try:
        text = _io.decode_bytes(raw)[0]
        return json.loads(text) if text.strip() else {}, None
    except ValueError as exc:
        return None, f"invalid JSON: {exc}"


# ── settings discovery ──────────────────────────────────────────────────────
def settings_files(project=None, extra=()):
    """[(host, scope, path)] of hook settings files to inspect."""
    home = _home_dir()
    proj = os.path.abspath(project or os.getcwd())
    out = [
        (hostcaps.HOST_CLAUDE, "user", os.path.join(home, ".claude", "settings.json")),
        (hostcaps.HOST_CLAUDE, "project", os.path.join(proj, ".claude", "settings.json")),
        (hostcaps.HOST_CLAUDE, "local", os.path.join(proj, ".claude", "settings.local.json")),
        (hostcaps.HOST_CODEX, "user", os.path.join(home, ".codex", "hooks.json")),
        (hostcaps.HOST_CODEX, "project", os.path.join(proj, ".codex", "hooks.json")),
    ]
    for p in extra:
        out.append((hostcaps.HOST_CLAUDE, "extra", os.path.abspath(p)))
    seen, uniq = set(), []
    for host, scope, p in out:
        key = os.path.normcase(os.path.abspath(p))
        if key not in seen:
            seen.add(key)
            uniq.append((host, scope, p))
    return uniq


def validate_hooks(hooks, host=hostcaps.HOST_CLAUDE):
    """Schema errors [(event, group index or None, message)] of a "hooks" map."""
    errs = []
    if not isinstance(hooks, dict):
        return [(None, None, '"hooks" is not an object')]
    events = hostcaps.CLAUDE_EVENTS if host == hostcaps.HOST_CLAUDE else hostcaps.CODEX_EVENTS
    for event, groups in hooks.items():
        if event not in events:
            errs.append((event, None, f"unknown event {event!r}"))
        if not isinstance(groups, list):
            errs.append((event, None, "event value is not an array"))
            continue
        for gi, group in enumerate(groups):
            if not isinstance(group, dict):
                errs.append((event, gi, "group is not an object"))
                continue
            for key in group:
                if key not in ("matcher", "hooks"):
                    errs.append((event, gi, f"unknown group key {key!r}"))
            if "matcher" in group and not isinstance(group["matcher"], str):
                errs.append((event, gi, "matcher is not a string"))
            handlers = group.get("hooks")
            if not isinstance(handlers, list):
                errs.append((event, gi, '"hooks" is missing or not an array'))
                continue
            for h in handlers:
                if not isinstance(h, dict):
                    errs.append((event, gi, "handler is not an object"))
                    continue
                for key in h:
                    if key not in hostcaps.HANDLER_KEYS:
                        errs.append((event, gi, f"unknown handler key {key!r}"))
                if h.get("type") not in hostcaps.HANDLER_TYPES:
                    errs.append((event, gi, f"handler type {h.get('type')!r}"))
                if h.get("type") == "command" and not isinstance(h.get("command"), str):
                    errs.append((event, gi, "command handler without a command string"))
                t = h.get("timeout")
                if t is not None and (isinstance(t, bool) or not isinstance(t, (int, float))
                                      or t < 0):
                    errs.append((event, gi, "timeout is not a non-negative number"))
                if "async" in h and not isinstance(h["async"], bool):
                    errs.append((event, gi, "async is not a boolean"))
                if "shell" in h and h["shell"] not in ("bash", "powershell"):
                    errs.append((event, gi, "shell is not bash or powershell"))
    return errs


def _entries(hooks):
    """[(event, group_index, group, command)] for every command handler."""
    out = []
    if not isinstance(hooks, dict):
        return out
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            continue
        for gi, group in enumerate(groups):
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                continue
            for h in group["hooks"]:
                if isinstance(h, dict) and isinstance(h.get("command"), str):
                    cmd = h["command"]
                    if isinstance(h.get("args"), list):
                        cmd = " ".join([cmd] + [str(a) for a in h["args"]])
                    out.append((event, gi, group, cmd))
    return out


def _plugin_ids(doc):
    """tokenme@... ids that a settings or plugin-record document enables."""
    ids = []
    if not isinstance(doc, dict):
        return ids
    enabled = doc.get("enabledPlugins")
    if isinstance(enabled, dict):
        ids += [k for k, v in enabled.items() if v is True and isinstance(k, str)]
    return ids


def _walk_keys(node):
    if isinstance(node, dict):
        for k, v in node.items():
            yield k
            yield from _walk_keys(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk_keys(v)


def gather(project=None, extra=(), plugin_root=None):
    """Everything the checks need, read once (no writes)."""
    files = []
    for host, scope, path in settings_files(project, extra):
        doc, err = _read_json(path)
        if doc is None and err is None:
            continue
        files.append({"host": host, "scope": scope, "path": path,
                      "doc": doc, "error": err})
    plugins = []
    for f in files:
        for pid in _plugin_ids(f["doc"]):
            plugins.append({"id": pid, "source": f["path"]})
    rec_path = os.path.join(_home_dir(), ".claude", "plugins", "installed_plugins.json")
    rec, _ = _read_json(rec_path)
    installed = sorted({k for k in _walk_keys(rec) if isinstance(k, str) and "@" in k})
    if plugin_root:
        manifest, err = _read_json(os.path.join(plugin_root, ".claude-plugin", "plugin.json"))
        name = manifest.get("name") if isinstance(manifest, dict) else None
        plugins.append({"id": f"{name or '?'}@inline", "source": os.path.abspath(plugin_root),
                        "error": err if err or name else "no .claude-plugin/plugin.json"})
    return {"files": files, "plugins": plugins, "installed": installed}


def _tokenme_plugin(ctx):
    return [p for p in ctx["plugins"]
            if p["id"].split("@")[0].lower() == "tokenme" and not p.get("error")]


# ── checks ───────────────────────────────────────────────────────────────────
def _under(path, root):
    p = os.path.normcase(os.path.abspath(path))
    r = os.path.normcase(os.path.abspath(root)).rstrip("\\/")
    return p == r or p.startswith(r + os.sep)


def _interp_problem(path, for_hooks):
    """(status, reason) for one interpreter path, or None when it is fine."""
    parts = [s.lower() for s in re.split(r"[\\/]+", path)]
    if "windowsapps" in parts:
        return FAIL, ("App Execution Alias (WindowsApps): resolves per user and "
                      "may open the Store instead of running Python")
    if parts and parts[-1] in ("py", "py.exe", "pyw", "pyw.exe"):
        return FAIL, "the py launcher picks a version per machine"
    if not os.path.isabs(path):
        return WARN, "not an absolute path; resolves through PATH per shell"
    if _under(path, tempfile.gettempdir()):
        return (FAIL if for_hooks else WARN), "under the temp dir, which gets cleaned"
    if for_hooks and not os.path.isfile(path):
        return FAIL, "does not exist"
    return None


def _first_word(cmd):
    m = re.match(r"\s*(?:&\s*)?(?:'([^']*)'|\"([^\"]*)\"|(\S+))", cmd)
    if not m:
        return ""
    return next(g for g in m.groups() if g is not None)


def check_interpreter(ctx, environ):
    rows, worst = [], PASS
    cands = [("sys.executable", sys.executable, False)]
    tp = environ.get("TOKENME_PYTHON")
    if tp:
        cands.append(("TOKENME_PYTHON", tp, True))
    for f in ctx["files"]:
        hooks = f["doc"].get("hooks") if isinstance(f["doc"], dict) else None
        for event, gi, _, cmd in _entries(hooks):
            if not _TOKENME_CMD.search(cmd) or "$TOKENME_PYTHON" in cmd:
                continue
            word = _first_word(cmd)
            if word.startswith("[") or word.lower() in ("powershell", "pwsh", "bash", "sh"):
                continue
            cands.append((f"{f['path']} {event}[{gi}]", word, True))
    seen = set()
    for label, path, for_hooks in cands:
        if (label.split(" ")[0], path) in seen:
            continue
        seen.add((label.split(" ")[0], path))
        prob = _interp_problem(path, for_hooks)
        if prob:
            rows.append({"where": label, "path": path, "status": prob[0], "reason": prob[1]})
            if _ORDER[prob[0]] < _ORDER[worst]:
                worst = prob[0]
    if worst == PASS:
        return _check("interpreter", PASS, "interpreter",
                      f"{sys.executable} (Python {sys.version.split()[0]})")
    detail = "; ".join(f"{r['where']}: {r['path']}: {r['reason']}" for r in rows)
    title = ("interpreter: App Execution Alias" if any(
        "App Execution Alias" in r["reason"] for r in rows) else "interpreter")
    return _check("interpreter", worst, title, detail,
                  remediation="install Python from python.org (or use a venv) and "
                              "set TOKENME_PYTHON / `tokenme print-hooks --python` "
                              "to that absolute interpreter path",
                  data=rows)


def check_home():
    home = str(tracker.home())
    parts = [s.lower() for s in re.split(r"[\\/]+", home)]
    probe = home
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    writable = bool(probe) and os.access(probe, os.W_OK)
    if not writable:
        return _check("tokenme_home", FAIL, "TOKENME_HOME not writable",
                      f"{home} (nearest existing: {probe})",
                      remediation="set TOKENME_HOME to a writable local folder")
    cloud = [m for m in _CLOUD_MARKERS if any(p.startswith(m) for p in parts)]
    if cloud:
        return _check("tokenme_home", WARN, "TOKENME_HOME on a cloud-synced path",
                      f"{home} (looks like {cloud[0]}): sync clients lock and "
                      f"duplicate files that hooks append to",
                      remediation="set TOKENME_HOME to a local, unsynced folder, "
                                  "e.g. %LOCALAPPDATA%\\tokenme or ~/.local/share/tokenme")
    status = "exists" if os.path.isdir(home) else "created on first event"
    return _check("tokenme_home", PASS, "TOKENME_HOME", f"{home} ({status})")


def check_bpe():
    have_tiktoken = any(os.path.isdir(os.path.join(p, "tiktoken"))
                        for p in sys.path if isinstance(p, str) and p)
    cached = {}
    for enc in ("cl100k_base", "o200k_base"):
        path = estimate._bpe_cache_path(enc)
        cached[enc] = bool(path and os.path.isfile(path)
                           and estimate._bpe_cache_ok(path, enc))
    if not have_tiktoken:
        return _check("bpe_cache", INFO, "tokenizer",
                      "tiktoken not installed: counts are '~est' heuristics",
                      data=cached)
    if all(cached.values()):
        return _check("bpe_cache", PASS, "tokenizer", "tiktoken BPE files cached",
                      data=cached)
    missing = ", ".join(k for k, v in cached.items() if not v)
    return _check("bpe_cache", INFO, "tokenizer",
                  f"BPE not cached ({missing}): counts fall back to '~est'; "
                  f"TokenMe never downloads it",
                  remediation="pre-fetch once yourself (docs/LOCAL_DATA.md)", data=cached)


def check_hook_config(ctx):
    found, bad_tm, other = [], [], []
    for f in ctx["files"]:
        if f["error"]:
            bad_tm.append(f"{f['path']}: {f['error']}")
            continue
        doc = f["doc"] if isinstance(f["doc"], dict) else {}
        hooks = doc.get("hooks")
        if hooks is None:
            continue
        errs = validate_hooks(hooks, f["host"])
        tm_groups = {(e, gi) for e, gi, _, c in _entries(hooks) if _TOKENME_CMD.search(c)}
        if tm_groups:
            found.append(f["path"])
        for event, gi, msg in errs:
            line = f"{f['path']}: {event}[{gi}]: {msg}" if gi is not None \
                else f"{f['path']}: {msg}"
            (bad_tm if (event, gi) in tm_groups or gi is None and not event
             else other).append(line)
    data = {"files": [f["path"] for f in ctx["files"]], "tokenme_entries_in": found,
            "schema_errors": len(bad_tm) + len(other)}
    if bad_tm:
        return _check("hook_config", FAIL, "hook config invalid", "; ".join(bad_tm),
                      remediation="fix the JSON or regenerate the entries with "
                                  "`tokenme print-hooks`", data=data)
    if other:
        return _check("hook_config", WARN, "hook config: schema warnings outside TokenMe",
                      "; ".join(other[:10]), data=data)
    if found or _tokenme_plugin(ctx):
        where = ", ".join(found + [p["id"] for p in _tokenme_plugin(ctx)])
        return _check("hook_config", PASS, "hook config", f"TokenMe hooks in {where}",
                      data=data)
    return _check("hook_config", WARN, "no TokenMe hooks registered",
                  "no settings entry and no enabled tokenme plugin found",
                  remediation="install the plugin (`claude plugin install "
                              "tokenme@tokenme`) or merge `tokenme print-hooks` "
                              "output into settings.json", data=data)


def _tm_entries(ctx):
    out = []
    for f in ctx["files"]:
        doc = f["doc"] if isinstance(f["doc"], dict) else {}
        for event, gi, group, cmd in _entries(doc.get("hooks")):
            if _TOKENME_CMD.search(cmd):
                out.append({"file": f["path"], "event": event, "index": gi,
                            "entry": group, "command": cmd,
                            "legacy": bool(_LEGACY_CMD.search(cmd))})
    return out


def _remove_list(entries):
    seen, out = set(), []
    for e in entries:
        key = (e["file"], e["event"], e["index"])
        if key not in seen:
            seen.add(key)
            out.append({"file": e["file"], "event": e["event"], "index": e["index"],
                        "entry": e["entry"]})
    return out


def check_legacy(ctx):
    legacy = [e for e in _tm_entries(ctx) if e["legacy"]]
    if not legacy:
        return _check("legacy_entries", PASS, "no legacy v0.1.0 hook entries")
    rm = _remove_list(legacy)
    return _check("legacy_entries", FAIL, "legacy v0.1.0 hook entries",
                  f"{len(rm)} entr{'y' if len(rm) == 1 else 'ies'} run hooks/hook_*.py "
                  f"or depend on TOKENME_DIR (an undocumented checkout)",
                  remediation={"action": "delete these entries from the named files",
                               "remove": rm}, data={"count": len(rm)})


def check_double(ctx):
    plugin = _tokenme_plugin(ctx)
    entries = _tm_entries(ctx)
    if plugin and entries:
        rm = _remove_list(entries)
        return _check("double_registration", WARN, "double registration",
                      f"the tokenme plugin ({', '.join(p['id'] for p in plugin)}) and "
                      f"{len(rm)} settings entr{'y' if len(rm) == 1 else 'ies'} both "
                      f"record every event (doubled events and latency)",
                      remediation={"action": "keep the plugin; delete these settings "
                                             "entries", "plugin": plugin, "remove": rm})
    by_event = {}
    for e in entries:
        by_event.setdefault((e["file"], e["event"]), []).append(e)
    dup = [v for v in by_event.values() if len(v) > 1 and len({x["index"] for x in v}) > 1
           and len({x["entry"].get("matcher") for x in v}) < len(v)]
    if dup:
        rm = _remove_list([x for v in dup for x in v[1:]])
        return _check("double_registration", WARN, "double registration",
                      "the same TokenMe hook is registered more than once",
                      remediation={"action": "delete the duplicates", "remove": rm})
    return _check("double_registration", PASS, "single registration")


def unhook(doc, disable_plugin=False):
    """(*doc* without TokenMe hook handlers, handlers removed, plugins disabled).

    The rollback step of docs/ROLLBACK.md (P4-3): every command handler that
    runs TokenMe (entry.py, the v0.1.0 shims, a `tokenme` command) is dropped,
    then empty groups and events. With *disable_plugin*, enabledPlugins
    tokenme@* entries are set to false. Other hooks and keys are kept as is.
    Pure: never reads or writes a file."""
    # a parsed JSON document: a JSON round trip is a deep copy
    out = json.loads(json.dumps(doc)) if isinstance(doc, dict) else {}
    removed = disabled = 0
    hooks = out.get("hooks")
    if isinstance(hooks, dict):
        for event in list(hooks):
            groups = hooks[event]
            if not isinstance(groups, list):
                continue
            kept_groups = []
            for group in groups:
                if isinstance(group, dict) and isinstance(group.get("hooks"), list):
                    kept = []
                    for h in group["hooks"]:
                        cmd = h.get("command") if isinstance(h, dict) else None
                        if isinstance(cmd, str) and isinstance(h.get("args"), list):
                            cmd = " ".join([cmd] + [str(a) for a in h["args"]])
                        if isinstance(cmd, str) and _TOKENME_CMD.search(cmd):
                            removed += 1
                        else:
                            kept.append(h)
                    if not kept:
                        continue
                    group = dict(group, hooks=kept)
                kept_groups.append(group)
            if kept_groups:
                hooks[event] = kept_groups
            else:
                del hooks[event]
        if not hooks:
            del out["hooks"]
    enabled = out.get("enabledPlugins")
    if disable_plugin and isinstance(enabled, dict):
        for pid, on in list(enabled.items()):
            if isinstance(pid, str) and pid.split("@")[0].lower() == "tokenme" and on is True:
                enabled[pid] = False
                disabled += 1
    return out, removed, disabled


def active_entries(doc):
    """TokenMe hook handlers in a settings *doc*, plus enabled tokenme plugins."""
    hooks = doc.get("hooks") if isinstance(doc, dict) else None
    n = sum(1 for _, _, _, cmd in _entries(hooks) if _TOKENME_CMD.search(cmd))
    return n + sum(1 for pid in _plugin_ids(doc) if pid.split("@")[0].lower() == "tokenme")


def check_plugin_python(ctx, environ):
    if not _tokenme_plugin(ctx):
        return _check("plugin_python", PASS, "plugin interpreter", "plugin not enabled")
    if environ.get("TOKENME_PYTHON"):
        return _check("plugin_python", PASS, "plugin interpreter",
                      "TOKENME_PYTHON is set")
    return _check("plugin_python", WARN, "plugin hooks are no-ops",
                  "the plugin's hooks run only when TOKENME_PYTHON names an "
                  "interpreter, and it is not set in this environment",
                  remediation="set TOKENME_PYTHON to an absolute interpreter path "
                              "in the environment Claude Code starts from")


def _find_bash(environ):
    """Path of a usable bash on Windows, or None.

    Claude Code runs hook commands with Git Bash (CLAUDE_CODE_GIT_BASH_PATH,
    else bash on PATH or a standard Git install). System32's bash.exe is the
    WSL launcher, not Git Bash, and does not count.
    """
    named = environ.get("CLAUDE_CODE_GIT_BASH_PATH")
    if named:
        return named if os.path.isfile(named) else None
    for d in (environ.get("PATH") or "").split(os.pathsep):
        found = os.path.join(d.strip('"'), "bash.exe") if d else ""
        if found and os.path.isfile(found) \
                and "system32" not in found.lower().replace("/", "\\"):
            return found
    for var, rel in (("ProgramFiles", ("Git", "bin", "bash.exe")),
                     ("ProgramW6432", ("Git", "bin", "bash.exe")),
                     ("ProgramFiles(x86)", ("Git", "bin", "bash.exe")),
                     ("LOCALAPPDATA", ("Programs", "Git", "bin", "bash.exe"))):
        base = environ.get(var)
        if base and os.path.isfile(os.path.join(base, *rel)):
            return os.path.join(base, *rel)
    return None


def check_plugin_shell(ctx, environ, platform=None):
    """The plugin's hook commands are bash; on Windows without Git Bash every
    hook call is a shell error (the PowerShell fallback cannot parse them)."""
    platform = sys.platform if platform is None else platform
    if not _tokenme_plugin(ctx):
        return _check("plugin_shell", PASS, "plugin hook shell", "plugin not enabled")
    if platform != "win32":
        return _check("plugin_shell", PASS, "plugin hook shell", "bash (POSIX host)")
    bash = _find_bash(environ)
    if bash:
        return _check("plugin_shell", PASS, "plugin hook shell", bash)
    return _check("plugin_shell", FAIL, "plugin hooks need Git Bash",
                  "the plugin's hook commands are bash; no Git Bash was found "
                  "(CLAUDE_CODE_GIT_BASH_PATH, PATH or a standard Git install), "
                  "so every hook call fails under the PowerShell fallback",
                  remediation="install Git for Windows (or set "
                              "CLAUDE_CODE_GIT_BASH_PATH), or disable the plugin and "
                              "use `tokenme print-hooks` entries instead")


def check_optimizers(ctx):
    texts = []
    for f in ctx["files"]:
        hooks = f["doc"].get("hooks") if isinstance(f["doc"], dict) else None
        texts += [c for _, _, _, c in _entries(hooks) if not _TOKENME_CMD.search(c)]
    texts += [p["id"] for p in ctx["plugins"]] + list(ctx["installed"])
    hits = [{"name": name, "interaction": note} for name, rx, note in OPTIMIZERS
            if any(rx.search(t) for t in texts)]
    if not hits:
        return _check("other_optimizers", PASS, "no other optimizers found")
    return _check("other_optimizers", INFO, "other optimizers present",
                  "; ".join(f"{h['name']}: {h['interaction']}" for h in hits), data=hits)


def _version_on_disk():
    """(version, where) of an installed Claude Code, read from disk only."""
    home = _home_dir()
    found = []
    vdir = os.path.join(home, ".local", "share", "claude", "versions")
    try:
        for name in os.listdir(vdir):
            if hostcaps.parse_version(name):
                found.append((hostcaps.parse_version(name), name, vdir))
    except OSError:
        pass
    pkgs = [os.path.join(home, ".claude", "local", "node_modules", "@anthropic-ai",
                         "claude-code", "package.json")]
    appdata = os.environ.get("APPDATA")
    if appdata:
        pkgs.append(os.path.join(appdata, "npm", "node_modules", "@anthropic-ai",
                                 "claude-code", "package.json"))
    for p in pkgs:
        doc, _ = _read_json(p)
        if isinstance(doc, dict) and hostcaps.parse_version(doc.get("version")):
            found.append((hostcaps.parse_version(doc["version"]), doc["version"], p))
    if not found:
        return None, None
    best = max(found)
    return best[1], best[2]


def check_host_version(host_version=None):
    where = "--host-version"
    if not host_version:
        host_version, where = _version_on_disk()
    if not host_version:
        return _check("host_version", INFO, "host version",
                      "no Claude Code install found on disk (pass --host-version)")
    ok = hostcaps.version_ok(host_version)
    detail = (f"Claude Code {host_version} ({where}); contract pinned to "
              f"{hostcaps.MIN_HOST_VERSION}, docs-derived (docs/host-conformance.md)")
    if ok is False:
        return _check("host_version", WARN, "host older than the pinned contract", detail,
                      remediation="update Claude Code; hook shapes below "
                                  f"{hostcaps.MIN_HOST_VERSION} are unverified")
    return _check("host_version", PASS, "host version", detail,
                  data={"version": host_version, "min": hostcaps.MIN_HOST_VERSION})


def check_ledger(now=None):
    now = time.time() if now is None else now
    d = os.path.join(str(tracker.home()), "sessions")
    total = files = 0
    oldest = newest = None
    try:
        names = os.listdir(d)
    except OSError:
        return _check("ledger", INFO, "ledger", "no events recorded yet")
    for name in names:
        if not name.endswith(".jsonl"):
            continue
        try:
            st = os.stat(os.path.join(d, name))
        except OSError:
            continue
        files += 1
        total += st.st_size
        oldest = st.st_mtime if oldest is None else min(oldest, st.st_mtime)
        newest = st.st_mtime if newest is None else max(newest, st.st_mtime)
    if not files:
        return _check("ledger", INFO, "ledger", "no events recorded yet")
    data = {"files": files, "bytes": total,
            "oldest_days": round((now - oldest) / 86400, 1),
            "last_event_days": round((now - newest) / 86400, 2)}
    detail = (f"{files} session file(s), {total:,} bytes; oldest "
              f"{data['oldest_days']} d, last event {data['last_event_days']} d ago")
    if total > LEDGER_WARN_BYTES:
        return _check("ledger", WARN, "ledger is large", detail,
                      remediation="`tokenme purge --older-than DAYS`", data=data)
    return _check("ledger", PASS, "ledger", detail, data=data)


def run(settings=(), plugin_root=None, host_version=None, project=None,
        environ=None) -> dict:
    """All checks as a report dict; reads only."""
    environ = os.environ if environ is None else environ
    ctx = gather(project, settings, plugin_root)
    checks = [
        check_interpreter(ctx, environ),
        check_home(),
        check_bpe(),
        check_hook_config(ctx),
        check_legacy(ctx),
        check_double(ctx),
        check_plugin_python(ctx, environ),
        check_plugin_shell(ctx, environ),
        check_optimizers(ctx),
        check_host_version(host_version),
        check_ledger(),
    ]
    counts = {s: sum(1 for c in checks if c["status"] == s) for s in (PASS, INFO, WARN, FAIL)}
    return {"tool": "tokenme doctor", "tokenme_version": __version__,
            "python": sys.version.split()[0], "platform": sys.platform,
            "checks": checks, "counts": counts, "fail": counts[FAIL] > 0}


def format_report(report) -> str:
    lines = [f"tokenme doctor (tokenme {report['tokenme_version']}, "
             f"Python {report['python']}, {report['platform']})"]
    for c in report["checks"]:
        lines.append(f"[{c['status']:<4}] {c['title']}" + (f": {c['detail']}"
                                                         if c["detail"] else ""))
        rem = c.get("remediation")
        if isinstance(rem, str):
            lines.append(f"       fix: {rem}")
        elif isinstance(rem, dict):
            lines.append(f"       fix: {rem.get('action', '')}")
            for p in rem.get("plugin", []):
                lines.append(f"         plugin: {p['id']} ({p['source']})")
            for r in rem.get("remove", []):
                lines.append(f"         {r['file']}: hooks.{r['event']}[{r['index']}]")
                lines.append("           " + json.dumps(r["entry"], ensure_ascii=False))
    n = report["counts"]
    lines.append(f"{n[FAIL]} fail, {n[WARN]} warn, {n[INFO]} info, {n[PASS]} pass")
    lines.append("doctor is read-only: nothing was changed.")
    return "\n".join(lines)


# ── support bundle ───────────────────────────────────────────────────────────
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_KEYS = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{8,}|sk-ant-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{16,}"
                   r"|github_pat_[A-Za-z0-9_]{16,}|AKIA[0-9A-Z]{16}|xox[abpr]-[A-Za-z0-9-]{8,}"
                   r"|AIza[0-9A-Za-z_-]{20,})")


def redact(text, home=None):
    """Remove the home path, user name, e-mails and key shapes from *text*."""
    home = home or _home_dir()
    out = str(text)
    variants = {home, home.replace("\\", "/"), home.replace("/", "\\"),
                home.replace("\\", "\\\\")}
    for v in sorted((v for v in variants if v and len(v) > 3), key=len, reverse=True):
        out = re.sub(re.escape(v), "~", out, flags=re.I)
    user = os.path.basename(home.rstrip("\\/"))
    if len(user) >= 3:
        out = re.sub(r"(?<![A-Za-z0-9])" + re.escape(user) + r"(?![A-Za-z0-9])",
                     "<user>", out, flags=re.I)
    out = _EMAIL.sub("<email>", out)
    out = _KEYS.sub("<key>", out)
    from . import redact as _redact    # the shared detector (P3-3)
    return _redact.scrub(out)


def bundle(report) -> dict:
    """The redacted support bundle: check results, versions and counts only.

    Hook entry bodies and remediation JSON are reduced to counts, so no
    command text or settings content leaves the machine in the bundle.
    """
    checks = []
    for c in report["checks"]:
        row = {"id": c["id"], "status": c["status"], "title": c["title"],
               "detail": redact(c["detail"])}
        rem = c.get("remediation")
        if isinstance(rem, dict):
            row["entries_to_remove"] = len(rem.get("remove", []))
        data = c.get("data")
        if isinstance(data, dict):
            row["data"] = {k: v for k, v in data.items()
                           if isinstance(v, (int, float, bool)) or v is None}
        checks.append(row)
    return {"tool": "tokenme doctor --bundle", "bundle_format": 1,
            "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "tokenme_version": report["tokenme_version"], "python": report["python"],
            "platform": report["platform"], "min_host_version": hostcaps.MIN_HOST_VERSION,
            "counts": report["counts"], "checks": checks}


def write_bundle(report) -> str:
    """Write the redacted bundle to $TOKENME_HOME/support/; returns its path."""
    d = os.path.join(str(tracker.home()), "support")
    os.makedirs(d, exist_ok=True)
    name = "doctor-%s-%d.json" % (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()),
                                  os.getpid())
    path = os.path.join(d, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(bundle(report), f, ensure_ascii=False, indent=2)
        f.write("\n")
    return path
