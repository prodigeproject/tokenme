"""Claude Code head-to-head runner: baseline, TokenMe (safe, digest), RTK, ponytail, caveman.

usage: python benchmark/h2h_claude/run.py --vendor DIR --out DIR [--k 3] [--jobs 4]
                                          [--arms a,b] [--tasks t1,t2] [--model sonnet]

Each cell = one fresh workspace + one `claude -p` session with:
  --setting-sources ""   no user/project settings, so no user plugins or hooks
  --strict-mcp-config    no MCP servers
  --settings <file>      the arm's own hooks only
  --no-session-persistence, --permission-mode bypassPermissions
Every arm's mechanism is the shipped one where possible (see PROTOCOL.md).
The answer key is moved out of the workspace before the session starts.
Usage comes from the `claude -p --output-format json` result (provider-reported).
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import tasks as T  # noqa: E402
import tasks_bulky as TB  # noqa: E402

try:                       # round 4: sealed pack, see PROTOCOL.md
    import tasks_r4 as TR4  # noqa: E402
    R4_TASKS = TR4.TASKS
except ImportError:        # pragma: no cover - before the pack was written
    R4_TASKS = []

ALL_TASKS = T.TASKS + TB.TASKS + R4_TASKS
# Round 2: "tokenme" runs the product default level (digest). Round 1 arms
# ("tokenme_digest") stay accepted so its cells can still be rescored.
ARMS = ("baseline", "tokenme", "rtk", "squeez", "ponytail", "caveman")


def _sbx_home(sandbox):
    """A per-cell home for hook processes that would otherwise write under the
    real ~/.claude (squeez state, token-optimizer's settings.json writes)."""
    h = os.path.join(sandbox, "home")
    os.makedirs(os.path.join(h, ".claude", "squeez"), exist_ok=True)
    return h
PY = os.path.join(ROOT, ".venv", "Scripts", "python.exe")
CLAUDE = shutil.which("claude")


def _settings_hooks(hooks: dict) -> dict:
    return {"hooks": hooks, "disableAllHooks": False}


def arm_setup(arm, vendor, sandbox):
    """(extra claude args, settings dict, extra env) for one arm."""
    env, args = {}, []
    settings = {"hooks": {}}
    if arm in ("tokenme", "tokenme_digest", "tokenme_pre", "tokenme_r4"):
        tm = os.path.join(vendor, "tokenme_bench")
        pre = ["--compress-pre"] if arm in ("tokenme_pre", "tokenme_r4") else []
        out = subprocess.run([PY, "-m", "tokenme", "print-hooks", "--compress"] + pre + [
                              "--host-version", vendor_claude_version(),
                              "--hooks-dir", os.path.join(tm, "tokenme", "hooks"),
                              "--shell", "powershell"],
                             cwd=tm, capture_output=True, text=True, check=True)
        settings = json.loads(out.stdout)
        env.update({"TOKENME_HOME": os.path.join(sandbox, "tmhome"), "TOKENME_COMPRESS": "bash"})
        if arm == "tokenme_digest":
            env["TOKENME_COMPRESS_LEVEL"] = "digest"
        if arm in ("tokenme_pre", "tokenme_r4"):
            # round 3: the PreToolUse wrapper also compresses failing output
            env["TOKENME_COMPRESS_PRE"] = "1"
        if arm == "tokenme_r4":
            # round 4: also replace an output over the inline cap with a
            # digest that fits (opt-in TOKENME_COMPRESS_SPILL)
            env["TOKENME_COMPRESS_SPILL"] = "1"
    elif arm == "rtk":
        rtk = os.path.join(vendor, "bin", "rtk.exe")
        settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": "'%s' hook claude" % rtk.replace("\\", "/")}]}]}}
        env.update({"RTK_DB_PATH": os.path.join(sandbox, "rtk.db"),
                    "PATH": os.path.join(vendor, "bin") + os.pathsep + os.environ["PATH"]})
    elif arm == "squeez":
        h = _sbx_home(sandbox)
        # skip squeez's once-a-day network update check inside the sandbox
        with open(os.path.join(h, ".claude", "squeez", ".update-check-ts"), "w") as fh:
            fh.write(str(int(time.time())))
        hooks = os.path.join(vendor, "squeez", "hooks").replace("\\", "/")
        hp = h.replace("\\", "/")

        def cmd(script):
            return "HOME='%s' USERPROFILE='%s' bash '%s/%s'" % (hp, hp, hooks, script)
        settings = {"hooks": {
            "PreToolUse": [{"matcher": "Bash|Read|Grep|Glob|Agent|Task",
                            "hooks": [{"type": "command", "command": cmd("pretooluse.sh")}]}],
            "SessionStart": [{"hooks": [{"type": "command", "command": cmd("session-start.sh")}]}],
            "PostToolUse": [{"hooks": [{"type": "command", "command": cmd("posttooluse.sh")}]}]}}
        sq = os.path.join(vendor, "sqbin")
        env.update({"SQUEEZ_BIN": os.path.join(sq, "squeez.exe").replace("\\", "/"),
                    "SQUEEZ_DIR": os.path.join(h, ".claude", "squeez"),
                    "PATH": sq + os.pathsep + os.environ["PATH"]})
    elif arm == "token_optimizer":
        # Not used in round 2: its SessionStart health step wrote the real
        # ~/.claude/settings.json despite the per-cell HOME/CLAUDE_CONFIG_DIR
        # below (REPORT.md, Threats). Kept only so round-2 smoke cells rescore.
        raise RuntimeError("token_optimizer agentic arm disabled: it escapes the sandbox")
        # plugin copy whose hook commands export a sandbox HOME/CLAUDE_CONFIG_DIR
        # first (prepare_vendor.py); its logic is unchanged
        env["H2H_SBX_HOME"] = _sbx_home(sandbox).replace("\\", "/")
        args += ["--plugin-dir", os.path.join(vendor, "token-optimizer")]
    elif arm == "ponytail":
        args += ["--plugin-dir", os.path.join(vendor, "ponytail")]
    elif arm == "caveman":
        skill = os.path.join(vendor, "caveman", "SKILL.md").replace("\\", "/")
        # caveman's plugin injects its SKILL.md at SessionStart; same mechanism here
        settings = {"hooks": {"SessionStart": [{"hooks": [
            {"type": "command", "command": "cat '%s'" % skill}]}]}}
    return args, settings, env


_CV = None


def vendor_claude_version():
    global _CV
    if _CV is None:
        _CV = subprocess.run([CLAUDE, "--version"], capture_output=True, text=True).stdout.split()[0]
    return _CV


def run_cell(arm, task, rep, vendor, out_dir, model, timeout):
    cell = os.path.join(out_dir, arm, task["id"], "r%d" % rep)
    if os.path.exists(os.path.join(cell, "score.json")):
        return json.load(open(os.path.join(cell, "score.json"), encoding="utf-8"))
    os.makedirs(cell, exist_ok=True)
    sandbox = tempfile.mkdtemp(prefix="h2h-%s-%s-" % (arm, task["id"]))
    ws = os.path.join(sandbox, "ws")
    os.makedirs(ws)
    task["build"](ws)
    key_src = os.path.join(ws, ".answer_key")
    key = open(key_src, encoding="utf-8").read() if os.path.exists(key_src) else None
    if key is not None:
        os.remove(key_src)
    args, settings, env = arm_setup(arm, vendor, sandbox)
    sfile = os.path.join(sandbox, "settings.json")
    json.dump(settings, open(sfile, "w", encoding="utf-8"))
    for d in ("xdg", "appdata_cfg"):
        os.makedirs(os.path.join(sandbox, d), exist_ok=True)
    penv = dict(os.environ, **env)
    penv["XDG_CONFIG_HOME"] = os.path.join(sandbox, "xdg")
    cmd = [CLAUDE, "-p", task["prompt"], "--output-format", "stream-json", "--verbose", "--include-hook-events", "--model", model,
           "--setting-sources", "", "--strict-mcp-config", "--settings", sfile,
           "--no-session-persistence", "--permission-mode", "bypassPermissions",
           "--max-turns", "30"] + args
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=ws, env=penv, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        stdout, stderr, rc = p.stdout, p.stderr, p.returncode
    except subprocess.TimeoutExpired as e:
        stdout, stderr, rc = (e.stdout or ""), "TIMEOUT", -1
    wall = time.time() - t0
    open(os.path.join(cell, "stdout.json"), "w", encoding="utf-8").write(stdout or "")
    open(os.path.join(cell, "stderr.log"), "w", encoding="utf-8").write(stderr or "")
    res, events = {}, []
    for line in (stdout or "").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        events.append(ev)
        if ev.get("type") == "result":
            res = ev
    seen = _tool_results(events)
    answer = res.get("result") or ""
    if key is not None:
        open(key_src, "w", encoding="utf-8").write(key)
    try:
        chk = task["check"](ws, answer)
    except Exception as e:  # noqa: BLE001
        chk = {"pass": False, "check_error": repr(e)}
    u = res.get("usage") or {}
    extra = {}
    if arm == "rtk":
        g = subprocess.run([os.path.join(vendor, "bin", "rtk.exe"), "gain"], env=penv,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        extra["rtk_gain"] = (g.stdout or g.stderr)[-1500:]
    if arm.startswith("tokenme"):
        extra["tokenme_events"] = _tokenme_events(os.path.join(sandbox, "tmhome"))
    row = {"arm": arm, "task": task["id"], "family": task["family"], "rep": rep, "rc": rc,
           "is_error": res.get("is_error"), "num_turns": res.get("num_turns"),
           "cost_usd": res.get("total_cost_usd"), "wall_s": round(wall, 1),
           "input": u.get("input_tokens", 0), "cache_create": u.get("cache_creation_input_tokens", 0),
           "cache_read": u.get("cache_read_input_tokens", 0), "output": u.get("output_tokens", 0),
           "answer_chars": len(answer), "check": chk, "tool_results": seen,
           "hook_events": _hook_counts(events), **extra}
    row["total_tokens"] = row["input"] + row["cache_create"] + row["cache_read"] + row["output"]
    open(os.path.join(cell, "answer.md"), "w", encoding="utf-8").write(answer)
    json.dump(row, open(os.path.join(cell, "score.json"), "w", encoding="utf-8"), indent=1)
    for f in ("slug.py", "rates.py"):
        if os.path.exists(os.path.join(ws, f)):
            shutil.copy(os.path.join(ws, f), os.path.join(cell, "final_" + f))
    if os.path.isdir(os.path.join(sandbox, "tmhome")):
        shutil.copytree(os.path.join(sandbox, "tmhome"), os.path.join(cell, "tmhome"),
                        dirs_exist_ok=True)
    shutil.rmtree(sandbox, ignore_errors=True)
    return row


def _tool_results(events):
    """What the model actually saw from tools: count and chars of tool_result blocks,
    plus the Bash commands it ran."""
    n = chars = 0
    cmds = []
    for ev in events:
        msg = ev.get("message") or {}
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for b in content:
            if b.get("type") == "tool_result":
                c = b.get("content")
                text = c if isinstance(c, str) else "".join(
                    x.get("text", "") for x in (c or []) if isinstance(x, dict))
                n += 1
                chars += len(text)
            elif b.get("type") == "tool_use" and b.get("name") == "Bash":
                cmds.append(str((b.get("input") or {}).get("command", ""))[:200])
    return {"n": n, "chars": chars, "bash": cmds}


def _hook_counts(events):
    c = {}
    for ev in events:
        if ev.get("type") == "system" and str(ev.get("subtype", "")).startswith("hook"):
            k = "%s:%s" % (ev.get("subtype"), ev.get("hook_event") or ev.get("hook_name") or "")
            c[k] = c.get(k, 0) + 1
    return c


def _tokenme_events(home):
    """Count compress decisions the TokenMe hook recorded (rewrites vs skips)."""
    counts = {}
    for dp, _, fs in os.walk(home):
        for f in fs:
            if not f.endswith(".jsonl"):
                continue
            for line in open(os.path.join(dp, f), encoding="utf-8", errors="replace"):
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                md = ev.get("metadata") or {}
                k = md.get("compress_skip") or md.get("compress") or (
                    "transform:" + str(md.get("compress_kind")) if ev.get("kind") == "transform"
                    else ev.get("kind"))
                if isinstance(k, str):
                    counts[k] = counts.get(k, 0) + 1
    return counts


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--vendor", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--tasks", default="")
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--timeout", type=int, default=900)
    a = ap.parse_args(argv)
    arms = a.arms.split(",")
    tasks = [t for t in ALL_TASKS if not a.tasks or t["id"] in a.tasks.split(",")]
    # interleave arms within each task/rep so drift hits every arm alike
    jobs = [(arm, t, r) for r in range(a.k) for t in tasks for arm in arms]
    rows = []
    with cf.ThreadPoolExecutor(a.jobs) as ex:
        futs = {ex.submit(run_cell, arm, t, r, a.vendor, a.out, a.model, a.timeout): (arm, t["id"], r)
                for arm, t, r in jobs}
        for f in cf.as_completed(futs):
            arm, tid, r = futs[f]
            try:
                row = f.result()
            except Exception as e:  # noqa: BLE001
                row = {"arm": arm, "task": tid, "rep": r, "error": repr(e)}
            rows.append(row)
            print("%-15s %-12s r%d pass=%s tok=%s cost=%s" % (
                arm, tid, r, (row.get("check") or {}).get("pass"), row.get("total_tokens"),
                row.get("cost_usd")), flush=True)
    json.dump(rows, open(os.path.join(a.out, "rows.json"), "w", encoding="utf-8"), indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
