"""Uniform adapter: adapt.py <tool> <command> <exit_code> <input_file> -> compressed text on stdout.

Each tool runs through the sandboxed wrappers built during the dissection
(no writes to the real profile). Unsupported shapes return the raw input so
the harness scores them as passthrough.
"""
import os, shlex, subprocess, sys, tempfile, uuid
from pathlib import Path

S = Path(__file__).resolve().parent.parent
W = S / "work"
PY = sys.executable
BASH = r"C:\Program Files\Git\bin\bash.exe"
tool, command, code, path = sys.argv[1], sys.argv[2], int(sys.argv[3]), Path(sys.argv[4])
raw = path.read_bytes()


def out(b):
    sys.stdout.buffer.write(b)
    sys.exit(0)


def unix(p):
    p = str(p).replace("\\", "/")
    return "/" + p[0].lower() + p[2:] if p[1:2] == ":" else p


def rtk_filter(cmd):
    argv = cmd.split()
    head = " ".join(argv[:2])
    if argv[0] == "pytest": return "pytest"
    if head == "cargo test": return "cargo-test"
    if head == "git diff": return "git-diff"
    if head == "git status": return "git-status"
    if argv[0] in ("rg", "grep"): return "grep"
    if argv[0] == "tail" and "log" in cmd: return "log"
    return None  # git log (needs rtk's own format), ls, python, pip json, cat, prose -> rtk passthrough


if tool == "rtk":
    f = rtk_filter(command)
    if not f:
        out(raw)
    p = subprocess.run([BASH, unix(W / "dissect-rtk" / "rtk.sh"), "pipe", "-f", f], input=raw, capture_output=True)
    out(p.stdout if p.returncode == 0 and p.stdout.strip() else raw)

if tool == "squeez-filter":
    if command.startswith("("):
        out(raw)
    script = f'source "{unix(W / "dissect-squeez" / "sqenv.sh")}"; export SQUEEZ_DIR="$(mktemp -d)"; "$SQ" filter {shlex.quote(command)}'
    p = subprocess.run([BASH, "-c", script], input=raw, capture_output=True)
    out(p.stdout if p.stdout.strip() else raw)

if tool == "squeez-wrap":
    if command.startswith("("):
        out(raw)
    shim = Path(tempfile.mkdtemp(prefix="sqshim_"))
    prog = shlex.split(command)[0]
    (shim / prog).write_text('#!/usr/bin/env bash\n/usr/bin/cat "$REPLAY_FILE"\nexit ${REPLAY_EXIT:-0}\n', newline="\n")
    inner = f'PATH="{unix(shim)}:$PATH" REPLAY_FILE="{unix(path)}" REPLAY_EXIT={code} {command}'
    script = (f'source "{unix(W / "dissect-squeez" / "sqenv.sh")}"; chmod +x "{unix(shim)}/{prog}"; '
              f'export SQUEEZ_DIR="$(mktemp -d)"; "$SQ" wrap {shlex.quote(inner)}')
    p = subprocess.run([BASH, "-c", script], capture_output=True)
    out(p.stdout if p.stdout.strip() else raw)

if tool in ("caveman-shrink", "caveman-proxy"):
    if command.startswith("("):
        out(raw)
    tmp = Path(tempfile.gettempdir()) / f"cave_{uuid.uuid4().hex}.out"
    subprocess.run([PY, "-I", str(W / "dissect-caveman" / "caveman_offline.py"), tool.split("-")[1], str(path), "--out", str(tmp)],
                   capture_output=True)
    b = tmp.read_bytes() if tmp.exists() else raw
    tmp.unlink(missing_ok=True)
    out(b)

if tool == "token-optimizer":
    if command.startswith("("):
        out(raw)
    p = subprocess.run([PY, "-I", str(W / "dissect-token-optimizer" / "to_offline.py"), "--repo", str(S / "competitors" / "token-optimizer"),
                        "--sandbox", str(S / "sandbox_home" / "token-optimizer"), "--mode", "hook", "--command", command,
                        "--input", str(path), "--exit-code", str(code), "--session", uuid.uuid4().hex], capture_output=True)
    out(p.stdout if p.stdout.strip() else raw)

if tool == "tokenme-proto":
    env = dict(os.environ, TOKENME_HOME=str(S / "h2h" / "proto_home"))
    p = subprocess.run([PY, str(S / "proto" / "tokenme_compress.py"), "--command", command, "--exit-code", str(code)],
                       input=raw, capture_output=True, env=env)
    out(p.stdout if p.returncode == 0 and p.stdout else raw)

raise SystemExit(f"unknown tool {tool}")
