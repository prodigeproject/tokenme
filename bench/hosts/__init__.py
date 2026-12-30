"""Host adapters for bench/runner.py (P2-1): claude_code, codex and the mock agent.

A host module exposes:
  NAME, DEFAULT_BINARY
  isolated_env(cell_dir, base_env, extra)  per-cell HOME and config dir
  command(binary, prompt, workspace, model, effort, cell_dir, delivery)
  deliver(arm_injection, workspace, env, prompt) -> (prompt, delivery)
  collect(cell_dir, stdout, model) -> {"ledger", "usage", "raw_name", "raw"}
  binary_info(binary) -> {"path", "sha256", "version"}
  mock_output(...)    the bytes this host would leave behind (for MockAgent)

Only the mock agent runs in tests. A real backend spawns the host CLI and
costs money; bench/runner.py refuses to do that unless --agent real is given.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess

# Variables a host process needs to start at all; everything else in the
# runner's environment is dropped (no user config, no session ids leak).
KEEP_ENV = ("PATH", "PATHEXT", "SYSTEMROOT", "SystemRoot", "WINDIR", "COMSPEC", "TEMP",
            "TMP", "TMPDIR", "LANG", "LC_ALL", "TZ", "SHELL", "TERM",
            "PROGRAMFILES", "ProgramFiles", "PROGRAMDATA", "ProgramData",
            "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS")


def base_isolated_env(cell_dir, base_env, passthrough=(), extra=None):
    """A minimal env whose HOME-like variables all live under *cell_dir*."""
    env = {k: v for k, v in base_env.items() if k in KEEP_ENV}
    for k in passthrough:
        if k in base_env:
            env[k] = base_env[k]
    home = os.path.join(os.fspath(cell_dir), "home")
    for sub in ("", "AppData/Roaming", "AppData/Local", ".config"):
        os.makedirs(os.path.join(home, sub), exist_ok=True)
    env.update({
        "HOME": home, "USERPROFILE": home,
        "APPDATA": os.path.join(home, "AppData", "Roaming"),
        "LOCALAPPDATA": os.path.join(home, "AppData", "Local"),
        "XDG_CONFIG_HOME": os.path.join(home, ".config"),
        "TOKENME_HOME": os.path.join(os.fspath(cell_dir), "tokenme-home"),
        "NO_COLOR": "1",
    })
    if extra:
        env.update(extra)
    return env


def binary_info(binary, version_args=("--version",)):
    """Path, sha256 and `--version` output of a host CLI (no API call)."""
    path = shutil.which(binary) or binary
    if not os.path.isfile(path):
        return {"path": binary, "sha256": None, "version": None, "error": "not found"}
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    try:
        out = subprocess.run([path] + list(version_args), stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             timeout=30)
        version = out.stdout.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        version = None
        return {"path": path, "sha256": h.hexdigest(), "version": version,
                "error": type(exc).__name__}
    return {"path": path, "sha256": h.hexdigest(), "version": version}


def get(name):
    if name == "claude-code":
        from hosts import claude_code
        return claude_code
    if name == "codex":
        from hosts import codex
        return codex
    raise ValueError("unknown host %r (claude-code or codex)" % name)


HOST_NAMES = ("claude-code", "codex")
