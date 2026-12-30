"""Shared test helpers (P0-1): hermetic subprocess runs and regression tags.

run_cli() and run_hook() always spawn sys.executable (never a bare `python`,
`python3` or `py`, which can resolve to another interpreter on the host) with
a scrubbed environment: TOKENME_HOME, HOME, USERPROFILE, APPDATA and
LOCALAPPDATA all point into a per-test temp dir, and session/kill-switch
variables are removed.

@regression("TM-xx") marks a test as the regression test for an audit
finding. scripts/regression_proof.py runs every tagged test against a
v0.1.0 tree and requires it to fail there with AssertionError.
"""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
HOOKS = ROOT / "hooks"

# Variables that change TokenMe's behaviour or leak the developer's session.
SCRUB = ("TOKENME_HOME", "TOKENME_SESSION", "TOKENME_DISABLE", "TOKENME_DEBUG",
         "TOKENME_PYTHON", "TOKENME_DIR", "CLAUDE_CODE_SESSION_ID",
         "CLAUDE_SESSION_ID", "TERM_SESSION_ID", "PYTHONSTARTUP",
         "PYTHONINSPECT", "PYTHONHOME", "TOKENME_POLICY", "TOKENME_CONTINUITY",
         "TOKENME_COMPRESS")
# Where home-ish lookups land; each one gets its own subdir of the sandbox.
HOME_VARS = ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA")

_TM_ID = re.compile(r"TM-\d{2,3}")
REGRESSION_ATTR = "__tm_regression__"


def sandbox_env(base, extra=None):
    """A copy of os.environ with every home variable inside `base`.

    `base` is created if needed. Returns the env dict; TOKENME_HOME is
    `<base>/tokenme-home`, the others `<base>/<VAR lowercased>`.
    """
    base = pathlib.Path(base)
    env = {k: v for k, v in os.environ.items() if k not in SCRUB}
    for var in HOME_VARS:
        d = base / var.lower()
        d.mkdir(parents=True, exist_ok=True)
        env[var] = str(d)
    home = base / "tokenme-home"
    home.mkdir(parents=True, exist_ok=True)
    env["TOKENME_HOME"] = str(home)
    env["PYTHONPATH"] = str(ROOT)
    # CI network-deny job: keep its sitecustomize in force for children.
    netdeny = os.environ.get("TOKENME_NETDENY_DIR")
    if netdeny:
        env["PYTHONPATH"] = netdeny + os.pathsep + str(ROOT)
    if extra:
        env.update(extra)
    return env


def run_cli(args, base, stdin=None, env=None, timeout=120, cwd=None):
    """Run `<sys.executable> -m tokenme *args` in a sandbox rooted at `base`.

    stdin is bytes or str (str is encoded as UTF-8). cwd defaults to the
    repository root. Returns CompletedProcess with bytes stdout/stderr.
    """
    if isinstance(stdin, str):
        stdin = stdin.encode("utf-8")
    return subprocess.run([sys.executable, "-m", "tokenme"] + list(args),
                          input=stdin, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, cwd=str(cwd or ROOT),
                          env=sandbox_env(base, env), timeout=timeout)


def run_hook(script, payload, base, env=None, timeout=60):
    """Run hooks/<script> under sys.executable with `payload` on stdin."""
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    return subprocess.run([sys.executable, str(HOOKS / script)],
                          input=payload, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, cwd=str(ROOT),
                          env=sandbox_env(base, env), timeout=timeout)


def is_wsl_launcher(path):
    """True for the Windows bash.exe stubs that start WSL, not a POSIX shell.

    C:\\Windows\\System32\\bash.exe and the WindowsApps alias print a UTF-16
    'install a distribution' banner and exit 1 when no distro is set up.
    """
    if os.name != "nt" or not path:
        return False
    p = os.path.normcase(os.path.abspath(path))
    return (os.sep + "windowsapps" + os.sep in p
            or p.endswith(os.path.normcase(os.path.join("system32", "bash.exe"))))


def find_bash():
    """A usable bash (Git Bash on Windows), or None. Skips WSL launchers."""
    found = shutil.which("bash")
    if found and not is_wsl_launcher(found):
        return found
    if os.name == "nt":
        for env_var in ("ProgramFiles", "ProgramW6432", "LOCALAPPDATA"):
            root = os.environ.get(env_var)
            if not root:
                continue
            for rel in (("Git", "bin", "bash.exe"),
                        ("Programs", "Git", "bin", "bash.exe")):
                cand = os.path.join(root, *rel)
                if os.path.isfile(cand):
                    return cand
    return None


def regression(tm_id):
    """Tag a test method as the regression test for audit finding `tm_id`."""
    if not isinstance(tm_id, str) or not _TM_ID.fullmatch(tm_id):
        raise ValueError("regression() needs an id like 'TM-14', got %r" % (tm_id,))

    def deco(func):
        setattr(func, REGRESSION_ATTR, tm_id)
        return func
    return deco


def regression_id(test):
    """The TM id a unittest.TestCase instance is tagged with, or None."""
    name = getattr(test, "_testMethodName", None)
    meth = getattr(test, name, None) if name else None
    return getattr(meth, REGRESSION_ATTR, None)


_CACHE_NOTICE = re.compile(rb"tokenme: tiktoken is installed but the \S+ BPE file is not "
                           rb"cached;[^\n]*\n?")


def without_cache_notice(stderr: bytes) -> bytes:
    """stderr minus the documented one-line uncached-BPE notice (TM-32). It
    depends on the machine's tiktoken cache, not on the code under test."""
    return _CACHE_NOTICE.sub(b"", stderr.replace(b"\r\n", b"\n"))
