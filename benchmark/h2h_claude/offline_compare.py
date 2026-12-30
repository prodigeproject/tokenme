"""Deterministic tool-output comparison: raw vs TokenMe, RTK, squeez, token-optimizer.

usage: python benchmark/h2h_claude/offline_compare.py --rtk RTK.EXE --squeez SQUEEZ.EXE
           --token-optimizer DIR --index DIR/index.tsv --repos name=path,... [--out FILE]

For each capture command (index.tsv: id<TAB>exit<TAB>command; the id's prefix
before the first '_' names the repo, or a path given with --repos):

* raw    run the command now, in the repo, with bash
* rtk    ask RTK's own Claude Code hook (`rtk hook claude`) how it would rewrite
         the command, then run the rewritten command in the same repo. That is
         exactly what the RTK arm does inside Claude Code. No rewrite: raw.
* squeez the same with squeez's own PreToolUse hook (`squeez hook pre-tool-use`),
         which rewrites a command to `squeez wrap '<command>'`; run in a temp
         HOME / SQUEEZ_DIR
* token-optimizer  its own Bash compressor, bash_compress.compress(command,
         stdout, exit code), called in-process on raw. Its Claude Code hooks are
         not used here: in this harness they wrote the real ~/.claude
         (see REPORT.md, Threats)
* tokenme        tokenme.compress on raw at the default level (digest)
* tokenme-safe   the same at the safe level (exit code known, no host cap)

Facts are extracted from raw by a neutral extractor written for this
comparison. It was written before scoring and is not TokenMe's own digest
facts code. There are two tiers:

* core: what a reader needs to act. Commit short hashes and subjects,
  changed paths, file+line of each match, failing test names and counts,
  file names.
* full: core plus authors, matched line text, file sizes and assertion
  lines.

A fact counts as kept when it appears in the output, compared with the
whitespace collapsed. For a lossy TokenMe result the recall store holds raw
byte-exact. That is reported, but it is **not** counted as kept.

Output: per-item counts only (item index and program, no repo names, no
content).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tokenme import compress as tc  # noqa: E402

BASH = r"C:\Program Files\Git\bin\bash.exe"
WS = re.compile(r"\s+")


def norm(s):
    return WS.sub(" ", s).strip()


def run(cmd, cwd, env=None):
    p = subprocess.run([BASH, "-c", cmd], cwd=cwd, capture_output=True, env=env,
                       timeout=300)
    return p.stdout.decode("utf-8", "replace"), p.returncode


def squeez_rewrite(squeez, cmd, env):
    """The command squeez's own PreToolUse hook would run instead, or None."""
    payload = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                          "tool_input": {"command": cmd}, "session_id": "offline"})
    p = subprocess.run([squeez, "hook", "pre-tool-use"], input=payload.encode(),
                       capture_output=True, timeout=30, env=env)
    try:
        out = json.loads(p.stdout.decode("utf-8", "replace") or "{}")
        return out["hookSpecificOutput"]["updatedInput"]["command"]
    except (ValueError, KeyError, TypeError):
        return None


_TO = None


def token_optimizer(toroot, cmd, raw, rc):
    """token-optimizer's own Bash compressor (bash_compress.compress), called
    in-process: no hooks, no settings writes. Its hook passes the same
    arguments (command, stdout, exit code)."""
    global _TO
    if _TO is None:
        sys.path.insert(0, os.path.join(toroot, "skills", "token-optimizer", "scripts"))
        import bash_compress as _TO  # noqa: N811
    try:
        return _TO.compress(cmd, raw, rc, "")
    except Exception:  # noqa: BLE001 - its hook fails open the same way
        return raw


def rtk_rewrite(rtk, cmd):
    payload = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                          "tool_input": {"command": cmd}})
    p = subprocess.run([rtk, "hook", "claude"], input=payload.encode(), capture_output=True,
                       timeout=30)
    try:
        out = json.loads(p.stdout.decode("utf-8", "replace") or "{}")
        return out["hookSpecificOutput"]["updatedInput"]["command"]
    except (ValueError, KeyError, TypeError):
        return None


# ── neutral facts ───────────────────────────────────────────────────────────
def facts(cmd, raw):
    argv = cmd.split()
    prog = argv[0]
    core, full = [], []
    lines = raw.splitlines()
    if prog == "git" and argv[1] == "log":
        cur = None
        for i, l in enumerate(lines):
            m = re.match(r"^commit ([0-9a-f]{40})", l)
            if m:
                cur = m.group(1)
                core.append(cur[:7])
                continue
            m = re.match(r"^Author: (.+?) <", l)
            if m:
                full.append(m.group(1))
                continue
            if cur and l.startswith("    ") and l.strip():
                core.append(norm(l)[:50])
                cur = None
            m = re.match(r"^ (\S.*?)\s+\|\s+(\d+|Bin)", l)
            if m and "--stat" in cmd:
                core.append(m.group(1).strip().split("/")[-1])
    elif prog == "git" and argv[1] == "diff":
        for l in lines:
            m = re.match(r"^diff --git a/(\S+)", l)
            if m:
                core.append(m.group(1))
            elif (l.startswith("+") or l.startswith("-")) and not l.startswith(("+++", "---")):
                t = norm(l[1:])
                if len(t) > 3:
                    full.append(t[:60])
    elif prog == "git" and argv[1] == "status":
        for l in lines:
            m = re.match(r"^\s+(?:modified|new file|deleted|renamed):\s+(\S+)", l)
            if m:
                core.append(m.group(1))
            elif re.match(r"^\t\S", l):
                core.append(l.strip())
    elif prog in ("rg", "grep"):
        for l in lines:
            m = re.match(r"^([^:\s][^:]*):(\d+):(.*)$", l)
            if m:
                core.append(("@", m.group(1), m.group(2)))
                t = norm(m.group(3))[:40]
                if len(t) > 3:
                    full.append(t)
    elif prog == "ls":
        for l in lines:
            m = re.match(r"^[-dl][rwxsStT-]{9}\S*\s+\d+\s+\S+\s+\S+\s+(\d+)\s+\S+\s+\S+\s+\S+\s+(.+)$", l)
            if m and m.group(2) not in (".", ".."):
                name = m.group(2).split(" -> ")[0]
                core.append(name)
                full.append(("size", name, m.group(1)))
    elif prog == "pytest":
        for l in lines:
            m = re.match(r"^FAILED (\S+?)(?:\s|$)", l) or re.match(r"^(\S+::\S+) FAILED", l)
            if m:
                core.append(m.group(1).split("::")[-1])
            if l.startswith("E "):
                full.append(norm(l[2:])[:60])
        m = re.search(r"(\d+) failed", raw)
        if m:
            core.append(("count", m.group(0)))
        m = re.search(r"(\d+) passed", raw)
        if m:
            core.append(("count", m.group(0)))
    elif prog == "cargo":
        for l in lines:
            m = re.match(r"^test (\S+) \.\.\. FAILED", l)
            if m:
                core.append(m.group(1).split("::")[-1])
            m = re.search(r"panicked at ([^:\s]+:\d+)", l)
            if m:
                full.append(m.group(1))
        for m in re.finditer(r"(\d+) (passed|failed);", raw):
            core.append(("count", m.group(0).rstrip(";")))
    core = list(dict.fromkeys(core))
    full = core + list(dict.fromkeys(full))
    return core, full


def kept(fact, out_n):
    if isinstance(fact, tuple):
        if fact[0] == "@":
            _, path, ln = fact
            i = out_n.find(path)
            if i < 0:
                base = path.split("/")[-1]
                i = out_n.find(base)
            return i >= 0 and re.search(r"(?<!\d)%s(?!\d)" % ln, out_n[i:]) is not None
        if fact[0] == "size":
            i = out_n.find(fact[1])
            return i >= 0 and fact[2] in out_n
        if fact[0] == "count":
            return norm(fact[1]) in out_n
    return norm(fact) in out_n


def score_out(core, full, out):
    on = norm(out)
    kc = sum(kept(f, on) for f in core)
    kf = sum(kept(f, on) for f in full)
    return kc, kf


ARMS = ("tokenme", "tokenme-safe", "rtk", "squeez", "token-optimizer")


def summarize(rows, max_raw_tok=200000):
    """Per program and overall: saved %, core/full fact recall %, fact-safe saved %
    (saving counted only on items whose core facts all survive), lossy items."""
    rows = [r for r in rows if "arms" in r and r["raw_tok"] < max_raw_tok]

    def agg(rs):
        raw = sum(r["raw_tok"] for r in rs)
        fc = sum(r["facts_core"] for r in rs)
        ff = sum(r["facts_full"] for r in rs)
        out = {"items": len(rs), "raw_tok": raw}
        for a in ARMS:
            o = sum(r["arms"][a]["out_tok"] for r in rs)
            kc = sum(r["arms"][a]["core_kept"] for r in rs)
            kf = sum(r["arms"][a]["full_kept"] for r in rs)
            safe = sum(r["raw_tok"] - r["arms"][a]["out_tok"] for r in rs
                       if r["arms"][a]["core_kept"] == r["facts_core"])
            out[a] = {"saved_pct": round(100.0 * (raw - o) / raw, 1) if raw else 0.0,
                      "core_recall_pct": round(100.0 * kc / fc, 1) if fc else 100.0,
                      "full_recall_pct": round(100.0 * kf / ff, 1) if ff else 100.0,
                      "fact_safe_saved_pct": round(100.0 * safe / raw, 1) if raw else 0.0,
                      "lossy_items": sum(r["arms"][a]["core_kept"] < r["facts_core"] for r in rs)}
        return out

    progs = sorted({r["program"] for r in rows})
    return {"max_raw_tok": max_raw_tok,
            "by_program": {p: agg([r for r in rows if r["program"] == p]) for p in progs},
            "all": agg(rows), "under_20k_tokens": agg([r for r in rows if r["raw_tok"] < 20000])}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--rtk")
    ap.add_argument("--index")
    ap.add_argument("--repos", help="prefix=path,...")
    ap.add_argument("--squeez", help="squeez binary (its PreToolUse rewrite is run)")
    ap.add_argument("--token-optimizer", dest="token_optimizer",
                    help="token-optimizer checkout (its bash_compress.compress is called)")
    ap.add_argument("--out")
    ap.add_argument("--resummarize", help="only recompute the summary of an existing --out file")
    a = ap.parse_args(argv)
    if a.resummarize:
        d = json.load(open(a.resummarize, encoding="utf-8"))
        d["summary"] = summarize(d["rows"])
        d["summary"]["excluded_over_cap"] = sum(1 for r in d["rows"] if "arms" in r
                                                and r["raw_tok"] >= d["summary"]["max_raw_tok"])
        with open(a.resummarize, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(d, indent=1) + "\n")
        return
    repos = dict(kv.split("=", 1) for kv in a.repos.split(","))
    home = tempfile.mkdtemp(prefix="tm-offcmp-")
    sqhome = os.path.join(home, "sqhome")
    os.makedirs(os.path.join(sqhome, ".claude", "squeez"), exist_ok=True)
    sq_env = dict(os.environ, HOME=sqhome, USERPROFILE=sqhome,
                  SQUEEZ_DIR=os.path.join(sqhome, ".claude", "squeez"),
                  SQUEEZ_BIN=(a.squeez or "").replace("\\", "/"),
                  PATH=os.path.dirname(a.squeez or ".") + os.pathsep + os.environ["PATH"])
    for k in ("HOME", "USERPROFILE"):
        os.environ[k] = os.path.join(home, "tohome")   # token-optimizer imports read these
    env = dict(os.environ, RTK_DB_PATH=os.path.join(home, "rtk.db"),
               PATH=os.path.dirname(a.rtk) + os.pathsep + os.environ["PATH"])
    rows = []
    for n, line in enumerate(open(a.index, encoding="utf-8")):
        iid, _code, cmd = line.rstrip("\n").split("\t", 2)
        prefix = next((p for p in sorted(repos, key=len, reverse=True) if iid.startswith(p)), None)
        if prefix is None:
            continue
        cwd = repos[prefix]
        import time
        t0 = time.time()
        raw, rc = run(cmd, cwd)
        print("item_%02d %s raw_chars=%d" % (n, cmd.split()[0], len(raw)), file=sys.stderr, flush=True)
        if not raw.strip():
            continue
        rw = rtk_rewrite(a.rtk, cmd)
        rtk_out, rtk_rc = run(rw, cwd, env) if rw else (raw, rc)
        sw = squeez_rewrite(a.squeez, cmd, sq_env) if a.squeez else None
        sq_out, _ = run(sw.replace("\\", "/"), cwd, sq_env) if sw else (raw, rc)
        to_out = token_optimizer(a.token_optimizer, cmd, raw, rc) if a.token_optimizer else raw
        core, full = facts(cmd, raw)
        raw_tok = tc.count_tokens(raw)[0]
        row = {"item": "item_%02d" % n, "program": " ".join(cmd.split()[:2]) if cmd.startswith(
            ("git", "cargo")) else cmd.split()[0], "exit": rc, "raw_tok": raw_tok,
            "facts_core": len(core), "facts_full": len(full), "arms": {}}
        outs = {"raw": (raw, False), "rtk": (rtk_out, False), "squeez": (sq_out, False),
                "token-optimizer": (to_out, False)}
        for lvl, name in ((None, "tokenme"), ("safe", "tokenme-safe")):
            r = tc.compress(raw, cmd, rc, home=home, level=lvl)
            outs[name] = (r.text if r.applied else raw, bool(r.applied and r.lossy))
        for name, (out, recallable) in outs.items():
            ot = tc.count_tokens(out)[0]
            kc, kf = score_out(core, full, out)
            row["arms"][name] = {"out_tok": ot, "saved_pct": round(100.0 * (raw_tok - ot) / raw_tok, 2)
                                 if raw_tok else 0.0, "core_kept": kc, "full_kept": kf,
                                 "recall_store": recallable}
        print("   done in %.1fs" % (time.time() - t0), file=sys.stderr, flush=True)
        row["squeez_rewritten"] = bool(sw)
        row["rtk_rewritten"] = bool(rw)
        row["rtk_rc_changed"] = bool(rw) and rtk_rc != rc
        rows.append(row)
    text = json.dumps({"status": "exploratory; one machine; neutral facts written for this run",
                       "rows": rows}, indent=1)
    if a.out:
        open(a.out, "w", encoding="utf-8", newline="\n").write(text + "\n")
    else:
        print(text)


if __name__ == "__main__":
    main()
