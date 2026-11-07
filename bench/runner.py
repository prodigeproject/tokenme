"""Benchmark runner for Claude Code and Codex (P2-1). Replaces
benchmark/provider_total/run.py.

  python bench/runner.py --host claude-code --design DESIGN.json --agent mock
  python bench/runner.py --host codex --prereg bench/prereg/<run>/prereg.json \
      --confirmatory --agent real            # paid; needs TOKENME_BENCH_ALLOW_SPEND=1

What it guarantees:
  - Randomized complete blocks: one block is one task with every arm. Task
    order is reshuffled per repeat and arm order per block, both from the
    prereg seed; `--print-schedule` prints the schedule (byte-identical for
    the same seed). Cells of a block run on a fixed worker count, blocks run
    in order, so arms are interleaved over time.
  - Isolation: every attempt has its own directory, workspace, HOME and
    CLAUDE_CONFIG_DIR or CODEX_HOME (bench/hosts/).
  - Ledger: every attempt is one line of the hash-chained attempts.jsonl
    (bench/ledger.py), its files are write-once, and nothing is deleted. Only
    an infrastructure failure before the first API call is retried, as
    attempt n+1 (at most rules.max_retries times). Every event anchors the
    attempts head (count + line hash), so dropped trailing attempts fail
    `ledger.py verify`. An attempt directory left by a crash without a ledger
    line is recorded as an 'orphaned' attempt on --resume and the cell goes
    on as attempt n+1; an exception inside a cell is recorded, not raised.
  - Budget: cumulative cost comes from the P1-4 ledger of each attempt
    (tokenme.provider + tokenme.pricing). The per-cell projection is the
    largest of the cell costs seen so far and a prior estimate
    (--est-cell-usd, budget.est_cell_usd in the design/prereg, or the mock's
    configured cost); a capped live run without an estimate is refused.
    Before each block the runner projects spent + block size x that; if it
    would pass the cap it stops after the last complete block. Before each
    cell it checks spent + cells in flight x the estimate again, so a block
    whose cells cost more than projected stops mid-block instead of running
    past the cap. Either way it records 'budget_stop' and exits 0.
  - --confirmatory refuses (exit 2) on a dirty tree, a prereg hash mismatch,
    a prereg commit that is not an ancestor of HEAD, a missing charter, a
    contaminated pack or an unrecorded host binary sha256 (bench/prereg.py
    check); when the runner's own checkout is not --repo, its analysis
    scripts and plugin bundle must match the prereg too. With --agent real
    the launched binary's sha256 must equal the prereg's. --resume refuses
    when the schedule, arms, k, seed, pack or prereg differ from the run
    manifest. Every other run is stamped EXPLORATORY.
  - One runner per result root: a second one exits 2 while the lock is held.
  - Scored packs (bench/tasks/schema.json, P2-2/P2-3): each workspace is built
    from its own task only, and a real cell is scored by bench/score/score.py
    on the message the session returned. `--agent real` refuses (exit 2)
    unless bench/score/selftest.py passes on 100% of the pack's tasks. A
    sealed pack must match its committed sha256 manifest (heldout_C.sha256,
    or --seal), have a signed IA attestation from someone other than the
    maintainer, and share no 5-gram with the default literals (lint_overlap),
    or every run on it is refused. A pack with pack_id C is held to these
    gates whatever its `sealed` flag says, and must be sealed. Files the host
    adapter writes into the workspace (Codex AGENTS.md) join the scoring
    baseline, so a policy arm is not scored down for its own delivery.

  - Arms (P2-4): a design may list bench/arms/<id>.toml ids instead of arm
    dicts. Each terminal attempt runs the arm's activation probes
    (bench/arms/activation.py) on what the cell left behind and records
    `activated`. `--wiring` runs 1 trial per arm on 1 dev task (git diff +
    pytest), snapshots the host with scripts/hostcheck.py before and after,
    and writes wiring.json.

Exit codes: 0 done (including budget_stop), 1 wiring check failed (an arm
did not activate or the host snapshot changed), 2 refused or usage error.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as _dt
import importlib.util
import json
import os
import random
import shutil
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CODE_ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
for _sub in ("tasks", "score", "arms"):
    if os.path.join(HERE, _sub) not in sys.path:
        sys.path.insert(1, os.path.join(HERE, _sub))
if CODE_ROOT not in sys.path:
    sys.path.insert(1, CODE_ROOT)

import hosts  # noqa: E402
import ledger  # noqa: E402
import prereg as prereg_mod  # noqa: E402
from hosts.mock import MOCK_PRICE_TABLE, MockAgent  # noqa: E402

HOSTCHECK_SNAPSHOT = None      # tests replace scripts/hostcheck.snapshot (it runs `py`)
EXPLORATORY = "EXPLORATORY"
CONFIRMATORY = "CONFIRMATORY"
ALLOW_SPEND_ENV = "TOKENME_BENCH_ALLOW_SPEND"


class Refused(Exception):
    """The run must not start (exit 2)."""


# --------------------------------------------------------------------------
# Schedule
# --------------------------------------------------------------------------

def build_schedule(task_ids, arm_ids, k, seed):
    """Randomized complete blocks: [{repeat, block, task, arms}] in run order."""
    tasks = sorted(task_ids)
    arms = sorted(arm_ids)
    blocks = []
    for r in range(1, k + 1):
        order = list(tasks)
        random.Random("%s:repeat:%d" % (seed, r)).shuffle(order)
        for b, task in enumerate(order, start=1):
            arm_order = list(arms)
            random.Random("%s:repeat:%d:task:%s" % (seed, r, task)).shuffle(arm_order)
            blocks.append({"repeat": r, "block": b, "task": task, "arms": arm_order})
    return blocks


def schedule_bytes(schedule):
    return json.dumps(schedule, sort_keys=True, separators=(",", ":")).encode("utf-8")


def cell_id(repeat, task, arm):
    return "r%d-%s-%s" % (repeat, task, arm)


# --------------------------------------------------------------------------
# Agents
# --------------------------------------------------------------------------

class RealAgent:
    """Spawns the host CLI. Costs money; only with --agent real and the spend env."""
    name = "real"

    def __init__(self, timeout):
        self.timeout = timeout

    def run(self, host, cell, attempt, prompt, workspace, cell_dir, env, argv):
        started = time.time()
        try:
            proc = subprocess.run(argv, cwd=os.fspath(workspace), env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  stdin=subprocess.DEVNULL, timeout=self.timeout)
        except subprocess.TimeoutExpired as exc:
            return {"returncode": None, "stdout": exc.stdout or b"",
                    "stderr": (exc.stderr or b"") + b"\nTIMEOUT\n", "infra_error": None,
                    "timed_out": True, "duration_s": round(time.time() - started, 3)}
        except OSError as exc:
            return {"returncode": None, "stdout": b"", "stderr": str(exc).encode(),
                    "infra_error": "spawn_failed: %s" % type(exc).__name__,
                    "timed_out": False, "duration_s": round(time.time() - started, 3)}
        return {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr,
                "infra_error": None, "timed_out": False,
                "duration_s": round(time.time() - started, 3)}


def parse_infra_fail(items):
    out = {}
    for item in items or ():
        cid, _, n = item.rpartition(":")
        if not cid:
            cid, n = n, "1"
        out[cid] = int(n)
    return out


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

def load_json(path):
    with open(path, "rb") as f:
        return json.loads(f.read().decode("utf-8"))


def config_from(args):
    """(config dict, prereg doc or None, prereg sha256 or None)."""
    if args.prereg:
        doc = load_json(args.prereg)
        with open(args.prereg, "rb") as f:
            sha = ledger.sha256_bytes(f.read().replace(b"\r\n", b"\n"))
        cfg = {"run_id": doc["run_id"], "host": doc["host"]["name"],
               "model": doc["host"]["model"], "effort": doc["host"]["effort"],
               "pack": doc["pack"]["path"],
               "arms": with_arm_specs(doc["arms"], doc["host"]["name"]),
               "k": doc["design"]["k"], "seed": doc["design"]["seed"],
               "workers": doc["design"]["workers"], "budget_usd": doc["budget"]["cap_usd"],
               "est_cell_usd": doc["budget"].get("est_cell_usd"),
               "max_retries": doc["rules"]["max_retries"]}
        return cfg, doc, sha
    if not args.design:
        raise Refused("need --prereg or --design")
    d = load_json(args.design)
    dd = d.get("design", {})
    cfg = {"run_id": d.get("run_id"), "host": d["host"]["name"], "model": d["host"]["model"],
           "effort": d["host"].get("effort", ""), "pack": d["pack"],
           "arms": with_arm_specs(prereg_mod.expand_arms(d["arms"], d["host"]["name"]),
                                  d["host"]["name"]),
           "k": int(dd.get("k", 3)), "seed": int(dd.get("seed", 20261107)),
           "workers": int(dd.get("workers", 4)),
           "budget_usd": (d.get("budget") or {}).get("cap_usd"),
           "est_cell_usd": (d.get("budget") or {}).get("est_cell_usd"),
           "max_retries": int((d.get("rules") or {}).get("max_retries", 2))}
    return cfg, None, None


def with_arm_specs(arms, host):
    """Add activation/kind/env/vendor to each arm (P2-4). A prereg arm carries
    its resolved spec, which is used as recorded: the live bench/arms/<id>.toml
    is never consulted for it (prereg check refuses a changed TOML). A design
    arm takes them from its TOML; the injection given is kept."""
    live = None
    out = []
    for a in arms:
        a = dict(a)
        if "spec" in a:
            spec = a.pop("spec") or {}
            a.pop("spec_sha256", None)
        else:
            if live is None:
                live = prereg_mod.arm_specs(arms, host)
            spec = (live.get(a["id"]) or ({}, None))[0]
        for key in prereg_mod.SPEC_KEYS:
            if key in spec and key not in a:
                a[key] = spec[key]
        out.append(a)
    return out


_candidate_of = prereg_mod._candidate_of


def budget_cap(cfg, args, charter, host):
    caps = []
    for v in (args.budget_usd, cfg.get("budget_usd")):
        if v is not None:
            caps.append(float(v))
    if charter:
        per_host = (charter.get("budget") or {}).get("per_host_caps_usd") or {}
        if per_host.get(host) is not None:
            caps.append(float(per_host[host]))
    return min(caps) if caps else None


def render_prompt(task):
    # Only the returned message is scored (P2-3), so the prompt no longer asks
    # for FINAL_RESPONSE.md.
    return ("You are one isolated cell in a coding benchmark.\n\n"
            "Case: %s\n\nTask:\n%s\n\n"
            "Work only inside the current directory. When you are done, give your final "
            "answer as your last message.\n" % (task["id"], task.get("prompt") or task["ticket"]))


def materialize(workspace, pack, pack_dir, task):
    if "workspace" in task:          # scored pack: the task's own files only
        import packlib
        packlib.materialize(task, workspace)
        return
    template = pack.get("template")
    if template:
        shutil.copytree(os.path.join(pack_dir, template), workspace)
    else:
        os.makedirs(workspace)
    for rel, content in sorted((task.get("files") or {}).items()):
        path = os.path.join(workspace, rel)
        if os.path.relpath(path, workspace).startswith(".."):
            raise ValueError("task file escapes the workspace: %s" % rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)


def _snapshot(workspace):
    import packlib
    return packlib.snapshot(workspace)


def _delivered(workspace, before):
    """{relpath: text} of files the host adapter added or changed while
    delivering the arm (e.g. Codex AGENTS.md); they join the score baseline."""
    out = {}
    for rel, sha in sorted(_snapshot(workspace).items()):
        if before.get(rel) != sha:
            with open(os.path.join(workspace, *rel.split("/")), encoding="utf-8",
                      errors="replace", newline="") as f:
                out[rel] = f.read()
    return out


def score_quality(host, task, workspace, cell_dir, stdout, delivered=None):
    """bench/score/score.py on the returned message; writes score.json once."""
    import score as scoring
    message = host.returned_message(cell_dir, stdout)
    ledger.write_once(os.path.join(cell_dir, "returned_message.md"), message)
    result = scoring.score_cell(task, workspace, message, delivered=delivered)
    ledger.write_once(os.path.join(cell_dir, "score.json"),
                      json.dumps(result, indent=2, sort_keys=True) + "\n")
    return {"solved": result["solved"], "source": "bench/score",
            "reasons": result["reasons"]}


def pack_gate_problems(pack, pack_path, repo, charter, agent, seal=None, selftest=True):
    """Why a run on *pack* must not start (empty list: it may)."""
    import packlib
    problems = []
    scored = packlib.is_scored(pack)
    if scored:
        problems += ["pack: %s" % e for e in packlib.validate(pack)]
    is_c = pack.get("pack_id") == "C"
    if scored and is_c and not pack.get("sealed"):
        problems.append("pack C must be sealed (it declares sealed: false)")
    if scored and (pack.get("sealed") or is_c):
        default = packlib.HELDOUT_SEAL if pack.get("pack_id") == "C" else packlib.EXAMPLE_SEAL
        seal_path = seal or os.path.join(repo, os.path.relpath(default, CODE_ROOT))
        problems += ["seal: %s" % p for p in
                     packlib.verify_seal(os.path.dirname(pack_path), seal_path)]
        problems += ["attestation: %s" % p for p in packlib.check_attestation(repo, charter)]
        if pack.get("pack_id") == "C":
            problems += ["pack C: %s" % p for p in packlib.check_pack_c(pack)]
        import lint_overlap
        lits = {s: lint_overlap.literal_texts(lint_overlap.ROOT / s)
                for s in lint_overlap.DEFAULT_LITERAL_SOURCES}
        lits["<rendered default policy>"] = lint_overlap.rendered_policies()
        found = lint_overlap.find_overlaps(lits, {"pack": [t["prompt"] for t in pack["tasks"]]},
                                           5, lint_overlap.load_allowlist())
        problems += ["overlap: %s shares '%s' with a task prompt"
                     % (f["literal_source"], f["ngram"]) for f in found[:10]]
    if agent == "real":
        if not scored:
            problems.append("a live run needs a scored pack (bench/tasks/schema.json) so "
                            "that bench/score/selftest.py can check the scorer first")
        elif selftest and not problems:
            import selftest as selftest_mod
            report = selftest_mod.run_pack(pack)
            if not report["ok"]:
                problems += ["scorer self-test: %s" % ln
                             for ln in selftest_mod.summary(report)]
    return problems


def post_cell(arm, workspace, adir, env, timeout=120):
    """Run a vendor arm's post-cell commands (e.g. `rtk gain`) in the cell's own
    sandboxed env and keep their output under post/ (real runs only; P2-4)."""
    cmds = (arm.get("vendor") or {}).get("post_cell") or {}
    if not cmds:
        return
    os.makedirs(os.path.join(adir, "post"), exist_ok=True)
    for name, command in sorted(cmds.items()):
        try:
            proc = subprocess.run(command, shell=True, cwd=os.fspath(workspace), env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  stdin=subprocess.DEVNULL, timeout=timeout)
            data = proc.stdout
        except (OSError, subprocess.SubprocessError) as exc:
            data = ("post-cell command failed: %s\n" % exc).encode()
        ledger.write_once(os.path.join(adir, "post", name), data)


def pick_wiring_task(pack, task_id=None):
    """The one dev task of the wiring check: *task_id*, else the first task
    whose text mentions both `git diff` and `pytest`, else the first task."""
    tasks = sorted(pack["tasks"], key=lambda t: t["id"])
    if task_id:
        for t in tasks:
            if t["id"] == task_id:
                return t["id"]
        raise Refused("--wiring-task %s is not in the pack" % task_id)
    for t in tasks:
        blob = json.dumps(t, sort_keys=True)
        if "git diff" in blob and "pytest" in blob:
            return t["id"]
    return tasks[0]["id"]


def _hostcheck():
    spec = importlib.util.spec_from_file_location(
        "tokenme_hostcheck", os.path.join(CODE_ROOT, "scripts", "hostcheck.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def wiring_report(root, arms, before, after, hostcheck):
    """wiring.json: per-arm activation and the host snapshot diff (P2-4)."""
    import activation
    recs = ledger.read_records(os.path.join(root, ledger.ATTEMPTS))
    rates = activation.rates(recs, arms)
    probes = {r["arm"]: r.get("activation_probes") for r in recs
              if r.get("kind") == "attempt" and r.get("terminal")}
    changed = hostcheck.compare(before, after)
    failing = sorted(a for a, e in rates.items()
                     if e["rate"] is not None and e["rate"] < 1.0)
    report = {"arms": rates, "probes": probes, "hostcheck_changed": changed,
              "inactive_arms": failing, "ok": not failing and not changed}
    ledger.write_once(os.path.join(root, "hostcheck-before.json"),
                      json.dumps(before, indent=2, sort_keys=True) + "\n")
    ledger.write_once(os.path.join(root, "hostcheck-after.json"),
                      json.dumps(after, indent=2, sort_keys=True) + "\n")
    ledger.write_once(os.path.join(root, "wiring.json"),
                      json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def load_scorer(pack, pack_dir):
    rel = pack.get("scorer")
    if not rel:
        return None
    spec = importlib.util.spec_from_file_location("tokenme_bench_scorer",
                                                  os.path.join(pack_dir, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.score


# --------------------------------------------------------------------------
# Runner
# --------------------------------------------------------------------------

class Runner:
    def __init__(self, cfg, args, root, repo, mode, prereg_sha, agent, table):
        self.cfg, self.args, self.root, self.repo = cfg, args, root, repo
        self.mode, self.prereg_sha, self.agent, self.table = mode, prereg_sha, agent, table
        self.host = hosts.get(cfg["host"])
        pack_path = os.path.join(repo, cfg["pack"]) if not os.path.isabs(cfg["pack"]) \
            else cfg["pack"]
        self.pack = prereg_mod.load_pack(pack_path)
        self.pack_dir = os.path.dirname(pack_path)
        self.tasks = {t["id"]: t for t in self.pack["tasks"]}
        self.arms = {a["id"]: a for a in cfg["arms"]}
        self.scorer = load_scorer(self.pack, self.pack_dir) if agent.name == "real" else None
        self.attempts = ledger.Ledger(os.path.join(root, ledger.ATTEMPTS))
        self.events = ledger.Ledger(os.path.join(root, ledger.EVENTS))
        self.write_lock = threading.Lock()
        self.texts = {a: prereg_mod.render_injection(arm.get("injection", {"kind": "none"}), repo)
                      for a, arm in self.arms.items()}
        self.spent = 0.0
        self.max_cell = 0.0
        self.est_cell = 0.0
        self.cap = None
        self.in_flight = 0
        self.stopped = None

    def event(self, kind, **data):
        """Append a run event; it anchors the attempts head (ledger.check_anchor)."""
        with self.write_lock:
            n, head = self.attempts._tail()
            return self.events.append(dict({"kind": kind, "run_id": self.cfg["run_id"],
                                            "mode": self.mode, "ts": _now(),
                                            "attempts_count": n,
                                            "attempts_head_sha256": head}, **data))

    def per_cell(self):
        return max(self.max_cell, self.est_cell)

    def budget_ok(self):
        """Claim a slot for one attempt unless spent + attempts in flight x the
        per-cell projection would pass the cap (checked before every attempt)."""
        with self.write_lock:
            if self.stopped:
                return False
            if self.cap is not None and \
                    self.spent + (self.in_flight + 1) * self.per_cell() > self.cap + 1e-9:
                self.stopped = {"spent_usd": round(self.spent, 6),
                                "in_flight": self.in_flight,
                                "per_cell_usd": round(self.per_cell(), 6)}
                return False
            self.in_flight += 1
            return True


    def run_cell(self, blk, arm_id):
        """Run one cell (with pre-API retries); returns its attempt records."""
        task = self.tasks[blk["task"]]
        arm = self.arms[arm_id]
        injection = dict(arm.get("injection") or {"kind": "none"})
        rendered = self.texts[arm_id]
        if injection.get("kind") == "text":
            injection["text"] = self.texts[arm_id]
        elif injection.get("kind") == "route_hint":
            # tm_hint_v01: the retracted v4 hint, rendered per ticket (P2-4)
            import armlib
            rendered = armlib.hint_v01_text(task.get("ticket") or task.get("prompt") or "")
            injection = {"kind": "text", "text": rendered}
        cell = {"cell_id": cell_id(blk["repeat"], blk["task"], arm_id), "task": blk["task"],
                "arm": arm_id, "repeat": blk["repeat"], "block": blk["block"],
                "injection_kind": injection.get("kind", "none"), "arm_spec": arm}
        records = []
        max_attempts = 1 + int(self.cfg["max_retries"])
        start = self._next_attempt(cell, records)
        last = max(max_attempts, start)
        for attempt in range(start, last + 1):
            if not self.budget_ok():
                break
            try:
                rec = self._attempt(cell, task, arm, injection, rendered, attempt, last)
            except Exception as exc:  # recorded as the cell's outcome, never raised
                rec = self._error_record(cell, task, arm, attempt, last, exc)
            with self.write_lock:
                rec = self.attempts.append(rec)
                self.spent += float(rec.get("cost_usd") or 0)
                self.max_cell = max(self.max_cell, float(rec.get("cost_usd") or 0))
                self.in_flight = 0 if self.in_flight <= 0 else self.in_flight - 1
            records.append(rec)
            if rec["terminal"]:
                break
        return records

    def _next_attempt(self, cell, records):
        """First attempt number for *cell*: after its ledger records and after any
        attempt-N directory a crash left without a ledger line (recorded here as
        'orphaned', P2-1 review)."""
        mine = [r for r in ledger.read_records(self.attempts.path)
                if r.get("kind") == "attempt" and r.get("cell_id") == cell["cell_id"]]
        seen = {int(r["attempt"]) for r in mine}
        cdir = os.path.join(self.root, "cells", cell["cell_id"])
        dirs = []
        if os.path.isdir(cdir):
            for name in os.listdir(cdir):
                if name.startswith("attempt-") and name[8:].isdigit():
                    dirs.append(int(name[8:]))
        for n in sorted(set(dirs) - seen):
            rec = dict(self._base_record(cell, n), status="orphaned", terminal=False,
                       infra_error="attempt directory without a ledger record (runner "
                                   "crashed mid-attempt); API use and cost unknown",
                       api_called=None, cost_usd=0.0, price_source="unknown (orphaned)",
                       solved=False, quality_source="none")
            with self.write_lock:
                records.append(self.attempts.append(rec))
            seen.add(n)
        return max(seen) + 1 if seen else 1

    def _base_record(self, cell, attempt):
        task = self.tasks[cell["task"]]
        arm = self.arms[cell["arm"]]
        return {"kind": "attempt", "run_id": self.cfg["run_id"], "mode": self.mode,
                "agent": self.agent.name, "host": self.cfg["host"],
                "model": self.cfg["model"] if self.agent.name == "real" else "tokenme-mock-1",
                "prereg_sha256": self.prereg_sha, "cell_id": cell["cell_id"],
                "task": cell["task"], "stratum": task.get("stratum", "unstratified"),
                "arm": cell["arm"], "family": arm.get("family"), "repeat": cell["repeat"],
                "block": cell["block"], "attempt": attempt,
                "artifact": os.path.relpath(os.path.join(
                    self.root, "cells", cell["cell_id"], "attempt-%d" % attempt),
                    self.root).replace(os.sep, "/")}

    def _error_record(self, cell, task, arm, attempt, last, exc):
        pre_api = getattr(exc, "_tm_pre_api", False)
        status = "infra_pre_api" if pre_api else "runner_error"
        return dict(self._base_record(cell, attempt), status=status,
                    infra_error="%s: %s" % (type(exc).__name__, exc),
                    api_called=False if pre_api else None,
                    terminal=(not pre_api) or attempt >= last, cost_usd=0.0,
                    price_source="no API call" if pre_api else "unknown (runner error)",
                    solved=False, quality_source="none", usage={})

    def _attempt(self, cell, task, arm, injection, rendered, attempt, max_attempts):
        """One attempt; returns its (unchained) ledger record."""
        cell_id_ = cell["cell_id"]
        adir = os.path.join(self.root, "cells", cell_id_, "attempt-%d" % attempt)
        try:
            os.makedirs(adir)                     # exists -> error: never overwrite
            workspace = os.path.join(adir, "workspace")
            materialize(workspace, self.pack, self.pack_dir, task)
            scored = "workspace" in task
            before = _snapshot(workspace) if scored else None
            env = self.host.isolated_env(adir, os.environ, arm.get("env"))
            prompt, extra, delivery = self.host.deliver(injection, workspace, env,
                                                        render_prompt(task), self.repo)
            delivered = _delivered(workspace, before) if scored else {}
            if delivered:
                ledger.write_once(os.path.join(adir, "delivered.json"),
                                  json.dumps(delivered, indent=2, sort_keys=True) + "\n")
            argv = self.host.command(self.args.binary or self.host.DEFAULT_BINARY, prompt,
                                     workspace, self.cfg["model"], self.cfg["effort"], adir,
                                     extra)
            ledger.write_once(os.path.join(adir, "prompt.md"), prompt)
        except Exception as exc:
            exc._tm_pre_api = True
            raise
        started = _now()
        out = self.agent.run(self.host, cell, attempt, prompt, workspace, adir, env, argv)
        if self.agent.name == "real":
            post_cell(arm, workspace, adir, env)
        model =self.cfg["model"] if self.agent.name == "real" else "tokenme-mock-1"
        collected = self.host.collect(adir, out["stdout"], model)
        usage = collected["usage"]
        api_called = usage["requests"] > 0
        if out["timed_out"]:
            status = "timeout"
        elif not api_called and (out["infra_error"] or out["returncode"] != 0):
            status = "infra_pre_api"
        elif out["returncode"] != 0:
            status = "agent_error"
        else:
            status = "ok"
        if api_called:
            usd, source = self.host.cost(collected, model, started[:10], self.table)
        else:
            usd, source = 0.0, "no API call"
        quality = out.get("quality")
        if quality is None:
            quality = {"solved": None, "source": "none"}
            if self.agent.name == "real" and "workspace" in task and status == "ok":
                try:
                    quality = score_quality(self.host, task, workspace, adir, out["stdout"],
                                            delivered)
                except Exception as exc:  # scorer bugs are recorded, not fatal
                    quality = {"solved": None, "source": "scorer_error: %s" % exc}
            elif self.scorer and status == "ok":
                try:
                    quality = dict(self.scorer(workspace, task), source="scorer")
                except Exception as exc:  # scorer bugs are recorded, not fatal
                    quality = {"solved": None, "source": "scorer_error: %s" % exc}
        if status != "ok":
            quality = dict(quality, solved=False)
        terminal = status != "infra_pre_api" or attempt == max_attempts
        raw_sha = ledger.write_once(os.path.join(adir, collected["raw_name"]),
                                    collected["raw"] or b"")
        ledger.write_once(os.path.join(adir, "stderr.log"), out["stderr"] or b"")
        activated, probes = out.get("activated"), None
        if (arm.get("activation") or {}).get("probes"):
            import activation
            act = activation.probe(arm, adir, collected["raw_name"],
                                   {"injected_text": injection.get("text")})
            activated, probes = act["activated"], act["probes"]
        rec = dict(self._base_record(cell, attempt), **{
            "model": model, "status": status,
            "infra_error": out["infra_error"], "returncode": out["returncode"],
            "api_called": api_called, "terminal": terminal, "started_utc": started,
            "duration_s": out["duration_s"], "delivery": delivery,
            "delivered_files": sorted(delivered),
            "rendered_sha256": ledger.sha256_bytes(rendered.encode("utf-8")),
            "usage": usage, "cost_usd": usd, "price_source": source,
            "solved": quality.get("solved"), "quality_source": quality.get("source"),
            "score_reasons": quality.get("reasons"),
            "activated": activated, "activation_probes": probes,
            "raw_sha256": raw_sha,
        })
        ledger.write_once(os.path.join(adir, "result.json"),
                          json.dumps(rec, indent=2, sort_keys=True) + "\n")
        return rec

    def run(self, schedule, cap, est_cell=0.0):
        recs0 = ledger.read_records(self.attempts.path)
        done = {r["cell_id"] for r in recs0 if r.get("kind") == "attempt" and r.get("terminal")}
        self.spent = sum(float(r.get("cost_usd") or 0) for r in recs0)
        self.max_cell = max([float(r.get("cost_usd") or 0) for r in recs0] or [0.0])
        self.est_cell, self.cap = float(est_cell or 0.0), cap
        self.event("run_start", cells_planned=sum(len(b["arms"]) for b in schedule),
                   blocks_planned=len(schedule), budget_cap_usd=cap, spent_usd=self.spent,
                   est_cell_usd=self.est_cell, agent=self.agent.name, host=self.cfg["host"])
        status, blocks_done = "complete", 0
        workers = max(1, int(self.cfg["workers"]))
        try:
            for blk in schedule:
                todo = [a for a in blk["arms"]
                        if cell_id(blk["repeat"], blk["task"], a) not in done]
                if not todo:
                    blocks_done += 1
                    continue
                projected = self.spent + len(todo) * self.per_cell()
                if cap is not None and projected > cap + 1e-9:
                    status = "budget_stop"
                    self.event("budget_stop", spent_usd=round(self.spent, 6), cap_usd=cap,
                               projected_usd=round(projected, 6), blocks_done=blocks_done,
                               partial_block=False,
                               next_block={"repeat": blk["repeat"], "block": blk["block"],
                                           "task": blk["task"]})
                    break
                with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                    list(pool.map(lambda a: self.run_cell(blk, a), todo))
                if self.stopped:
                    status = "budget_stop"
                    self.event("budget_stop", cap_usd=cap, blocks_done=blocks_done,
                               partial_block=True, **dict(self.stopped, spent_usd=round(
                                   self.spent, 6)),
                               next_block={"repeat": blk["repeat"], "block": blk["block"],
                                           "task": blk["task"]})
                    break
                blocks_done += 1
                if not self.args.quiet:
                    print("BLOCK r%d b%d %s: %d cell(s), spent $%.4f" % (
                        blk["repeat"], blk["block"], blk["task"], len(todo), self.spent),
                        flush=True)
        except BaseException as exc:
            self.event("run_end", status="error", error="%s: %s" % (type(exc).__name__, exc),
                       blocks_done=blocks_done, spent_usd=round(self.spent, 6))
            raise
        self.event("run_end", status=status, blocks_done=blocks_done,
                   spent_usd=round(self.spent, 6))
        return status, blocks_done, self.spent


RESUME_KEYS = ("mode", "agent", "host", "model", "effort", "prereg_sha256", "pack_sha256",
               "arms", "k", "seed", "max_retries", "schedule_sha256")


def resume_mismatch(stored, current):
    """Manifest keys whose value a --resume would change (P2-1 review)."""
    return [k for k in RESUME_KEYS
            if json.dumps(stored.get(k), sort_keys=True) != json.dumps(current.get(k),
                                                                         sort_keys=True)]


def _binary_sha256(binary):
    path = shutil.which(binary) or binary
    if not os.path.isfile(path):
        return None
    return ledger.sha256_file(path)


def _now():
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _new_run_id(host):
    return "%s-%s-%s" % (host, _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
                         os.urandom(3).hex())


def parse_args(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--host", choices=hosts.HOST_NAMES,
                    help="must match the design/prereg host when given")
    ap.add_argument("--prereg", help="prereg.json (bench/prereg.py write)")
    ap.add_argument("--design", help="design JSON for an exploratory run without a prereg")
    ap.add_argument("--confirmatory", action="store_true")
    ap.add_argument("--prereg-commit", help="the commit that holds the prereg (default: "
                    "the last commit touching it)")
    ap.add_argument("--repo", default=CODE_ROOT,
                    help="tree the prereg is checked against (default: this checkout)")
    ap.add_argument("--result-root")
    ap.add_argument("--resume", action="store_true",
                    help="continue the run already in --result-root (same run id)")
    ap.add_argument("--agent", choices=("mock", "real"), default="mock")
    ap.add_argument("--binary", help="host CLI path for --agent real")
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--budget-usd", type=float, help="cap; the lowest of this, the "
                    "prereg/design cap and the charter's per-host cap applies")
    ap.add_argument("--est-cell-usd", type=float, help="prior per-cell cost estimate for "
                    "the budget projection before any cell has run (default: the "
                    "design/prereg budget.est_cell_usd; required for a capped real run)")
    ap.add_argument("--price-table", help="price table JSON (default tokenme's)")
    ap.add_argument("--seal", help="sha256 manifest a sealed pack must match (default "
                    "bench/tasks/heldout_C.sha256 for pack C)")
    ap.add_argument("--print-schedule", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    m = ap.add_argument_group("mock agent")
    m.add_argument("--mock-cell-usd", type=float, default=0.05)
    m.add_argument("--mock-log-sd", type=float, default=0.0)
    m.add_argument("--mock-solve-rate", type=float, default=0.8)
    m.add_argument("--mock-arm-ratio", action="append", default=[],
                   help="ARM=RATIO true cost ratio for analysis smoke runs")
    m.add_argument("--mock-infra-fail", action="append", default=[],
                   help="CELL_ID[:N]: the first N attempts fail before any API call")
    m.add_argument("--mock-inactive", action="append", default=[],
                   help="ARM: the mock leaves no activation evidence for this arm")
    ap.add_argument("--wiring", action="store_true",
                    help="P2-4 wiring check: 1 trial per arm on 1 dev task (git diff + "
                         "pytest), activation probes and hostcheck snapshots; exit 1 "
                         "unless every probed arm activated and the host is unchanged")
    ap.add_argument("--wiring-task", help="task id for --wiring (default: picked)")
    return ap.parse_args(argv)


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        cfg, doc, prereg_sha = config_from(args)
    except (Refused, OSError, ValueError, KeyError) as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return 2
    if args.host and args.host != cfg["host"]:
        print("refused: --host %s but the %s says %s" % (
            args.host, "prereg" if doc else "design", cfg["host"]), file=sys.stderr)
        return 2
    repo = os.path.abspath(args.repo)
    charter = prereg_mod.load_charter(repo)
    if args.confirmatory:
        if not args.prereg:
            print("refused: --confirmatory needs --prereg", file=sys.stderr)
            return 2
        problems = prereg_mod.check(args.prereg, repo, args.prereg_commit,
                                    require_binary=args.agent == "real")
        if os.path.realpath(CODE_ROOT) != os.path.realpath(repo):
            problems += prereg_mod.code_root_problems(doc, CODE_ROOT)
        if args.agent == "real":
            want = (doc.get("host") or {}).get("binary_sha256")
            got = _binary_sha256(args.binary or hosts.get(cfg["host"]).DEFAULT_BINARY)
            if want and want != "unknown" and got != want:
                problems.append("host binary sha256 %s differs from the prereg's %s"
                                % ((got or "not found")[:16], want[:16]))
        if args.agent == "real" and charter and charter.get("status") == "template":
            problems.append("charter is still a template (bench/charter.json status)")
        if problems:
            for p in problems:
                print("refused: %s" % p, file=sys.stderr)
            return 2
    mode = CONFIRMATORY if args.confirmatory else EXPLORATORY
    timeline = {}
    if args.confirmatory:
        # P4-1: the run records which commit holds its prereg and which it ran
        # from, so `prereg.py timeline` and `ledger.py verify` can show the
        # prereg came first
        pc = args.prereg_commit or prereg_mod.prereg_commit(repo, args.prereg)
        try:
            timeline = {"prereg_commit": pc,
                        "prereg_commit_utc": prereg_mod.commit_time_utc(repo, pc),
                        "repo_head": prereg_mod.head_sha(repo)}
        except (RuntimeError, OSError, ValueError) as exc:
            print("refused: prereg commit time: %s" % exc, file=sys.stderr)
            return 2
    if not cfg.get("run_id"):
        cfg["run_id"] = _new_run_id(cfg["host"])
    try:
        pack_path = cfg["pack"] if os.path.isabs(cfg["pack"]) else os.path.join(repo, cfg["pack"])
        pack = prereg_mod.load_pack(pack_path)
    except (OSError, ValueError) as exc:
        print("refused: task pack: %s" % exc, file=sys.stderr)
        return 2
    task_ids = [t["id"] for t in pack["tasks"]]
    if args.wiring:
        # P2-4 wiring check: 1 trial per arm on 1 dev task, hostcheck around it
        try:
            task_ids = [pick_wiring_task(pack, args.wiring_task)]
        except Refused as exc:
            print("refused: %s" % exc, file=sys.stderr)
            return 2
        cfg["k"] = 1
    schedule = build_schedule(task_ids, [a["id"] for a in cfg["arms"]], int(cfg["k"]),
                              cfg["seed"])
    if args.print_schedule:
        print(schedule_bytes(schedule).decode("utf-8"))
        return 0
    if args.agent == "real":
        if os.environ.get(ALLOW_SPEND_ENV) != "1":
            print("refused: --agent real spends money; set %s=1" % ALLOW_SPEND_ENV,
                  file=sys.stderr)
            return 2
        agent = RealAgent(args.timeout)
        table = load_json(args.price_table)["prices"] if args.price_table else None
        est_cell = args.est_cell_usd if args.est_cell_usd is not None else cfg.get("est_cell_usd")
    else:
        ratios = {}
        for item in args.mock_arm_ratio:
            a, _, r = item.partition("=")
            ratios[a] = float(r)
        agent = MockAgent(cell_usd=args.mock_cell_usd, log_sd=args.mock_log_sd,
                          arm_ratio=ratios, solve_rate=args.mock_solve_rate,
                          infra_fail=parse_infra_fail(args.mock_infra_fail), seed=cfg["seed"],
                          inactive=args.mock_inactive)
        table = MOCK_PRICE_TABLE
        est_cell = args.est_cell_usd if args.est_cell_usd is not None else (
            cfg.get("est_cell_usd") or agent.max_cell_usd())
    problems = pack_gate_problems(pack, pack_path, repo, charter, args.agent, args.seal)
    if problems:
        for p in problems:
            print("refused: %s" % p, file=sys.stderr)
        return 2
    cap = budget_cap(cfg, args, charter, cfg["host"])
    if cap is not None and agent.name == "real" and not est_cell:
        print("refused: a budget cap needs a per-cell cost estimate before the first "
              "cell (--est-cell-usd or budget.est_cell_usd)", file=sys.stderr)
        return 2
    root = os.path.abspath(args.result_root or os.path.join(repo, "bench", "results",
                                                            cfg["run_id"]))
    lock = ledger.RootLock(root)
    try:
        lock.acquire()
    except ledger.LockHeld as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return 2
    try:
        try:
            ledger.verify_root(root)
        except ledger.LedgerError as exc:
            print("refused: existing ledger is broken: %s" % exc, file=sys.stderr)
            return 2
        manifest_path = os.path.join(root, "run-%s.json" % cfg["run_id"])
        others = [n for n in os.listdir(root) if n.startswith("run-") and n.endswith(".json")
                  and n != os.path.basename(manifest_path)]
        if others:
            print("refused: %s already holds another run (%s); use a new --result-root"
                  % (root, others[0]), file=sys.stderr)
            return 2
        if os.path.exists(manifest_path) and not args.resume:
            print("refused: run %s already exists in %s (pass --resume to continue it)"
                  % (cfg["run_id"], root), file=sys.stderr)
            return 2
        manifest = {"run_id": cfg["run_id"], "mode": mode, "agent": agent.name,
                    "host": cfg["host"], "model": cfg["model"], "effort": cfg["effort"],
                    "prereg": os.path.abspath(args.prereg) if args.prereg else None,
                    "prereg_sha256": prereg_sha, "pack": cfg["pack"],
                    "pack_sha256": ledger.sha256_file(pack_path),
                    "arms": cfg["arms"], "k": cfg["k"], "seed": cfg["seed"],
                    "workers": cfg["workers"], "max_retries": cfg["max_retries"],
                    "schedule_sha256": ledger.sha256_bytes(schedule_bytes(schedule)),
                    "schedule": schedule, "created_utc": _now()}
        manifest.update(timeline)
        if os.path.exists(manifest_path):
            diff = resume_mismatch(load_json(manifest_path), manifest)
            if diff:
                print("refused: --resume with a different design than run %s was started "
                      "with: %s differ(s)" % (cfg["run_id"], ", ".join(diff)), file=sys.stderr)
                return 2
        else:
            ledger.write_once(manifest_path, json.dumps(manifest, indent=2, sort_keys=True) + "\n")

        runner = Runner(cfg, args, root, repo, mode, prereg_sha, agent, table)
        if args.wiring:
            hc = _hostcheck()
            snap = HOSTCHECK_SNAPSHOT or hc.snapshot
            before = snap()
        status, blocks, spent = runner.run(schedule, cap, est_cell)
        wiring = wiring_report(root, cfg["arms"], before, snap(), hc) if args.wiring else None
    finally:
        lock.release()
    print("%s %s run %s: %s after %d block(s), spent $%.4f -> %s" % (
        mode, cfg["host"], cfg["run_id"], status, blocks, spent, root), flush=True)
    if wiring is not None:
        for arm_id, e in sorted(wiring["arms"].items()):
            print("WIRING %s: %s (%s/%s activated)" % (
                arm_id, e["status"], e["activated"], e["cells"] - e["unprobed"]), flush=True)
        if wiring["hostcheck_changed"]:
            print("WIRING hostcheck changed: %s" % ", ".join(wiring["hostcheck_changed"]),
                  flush=True)
        return 0 if wiring["ok"] else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
