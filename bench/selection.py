"""Dev candidate selection, decision-log check and freeze (P3-9).

The CLI is bench/select.py (a shim: a module named `select` on sys.path
would shadow the stdlib one, so the code lives here as `selection`).

  python bench/select.py design --host claude-code --model M --out DIR
  python bench/select.py design --host codex --model M --out DIR --candidates C1,C3
      write the EXPLORATORY dev design for one host: pack D, 20 tasks
      (the pilot's seeded stratified pick) x k=2. Claude Code arms:
      cc_normal, cc_neutral, cc_C1, cc_C2, cc_C3, plus cc_compress only when
      the P3-4 offline gate passed AND the P2-6 replay decision says
      "schedule". Codex arms: cx_normal, cx_neutral and 2 candidates
      (--candidates, or the 2 lowest Claude Code ratios via --cc-report).
      Run it with bench/runner.py --design ... (--agent real is paid).
  python bench/select.py combine ROOT [ROOT...] --out bench/results/dev/report.json
      analyze each verified host root (bench/analyze.py) into one dev report.
  python bench/select.py REPORT.json [--json] [--out selection.json]
      apply the selection rule below and print the advanced candidates.
  python bench/select.py log-entry REPORT.json [--results bench/results/dev]
      print the bench/DECISIONS.md entry (runs, candidates, rejections and
      the machine-readable lines check-log reads) to append to the log.
  python bench/select.py check-log bench/DECISIONS.md [--results bench/results/dev]
      exit 0 only if the log's rule hash is the current one, every dev
      result root (and so every attempt) is logged with its count and chain
      head, and the logged advanced lists equal select's output.
  python bench/select.py freeze REPORT.json --prereg bench/prereg/PREREG-C1.draft.md
      write the rendered-text and threshold hashes of the advanced
      candidates into the PREREG draft's freeze block.
  python bench/select.py verify-freeze --prereg PATH [--tag v0.5.0-rc1]
      recompute those hashes; with --tag, also require the tag to exist and
      every pinned source file to be identical at the tag.

The rule (fixed before any dev run; docs/policy-selection-rule.md v2):
a candidate advances if (1) its activation is not below the 99% KPI,
(2) its dev geometric-mean cost ratio against its length-matched neutral
arm (against the control when it has no neutral, i.e. cc_compress) is at
most 0.97, and (3) its ITT solve rate is at most 5 pp below the control's.
The per-host policy winner is the advancing policy candidate with the
lowest geometric-mean cost ratio against the control; within 0.01 of the
lowest, the shorter text wins (C1, then C2, then C3). Claude Code advances
at most 3 (the winner, cc_compress, and winner+compress when both
advanced), Codex at most 1 (its winner). If no policy candidate advances on
a host, the policy with the lowest ratio against neutral is named as the
null-expected check for the confirmatory run; it is not "advanced".

Everything here is EXPLORATORY: dev pack D is contaminated, and no number
it produces may be published as a claim. Multiplicity is handled later by
Holm inside each P4-2 decision family.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CODE_ROOT = os.path.dirname(HERE)
for _p in (HERE, os.path.join(HERE, "pilot"), CODE_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import analyze  # noqa: E402
import ledger  # noqa: E402
import pilot  # noqa: E402

SCHEMA_REPORT = "tokenme-dev-report/1"
SCHEMA_SELECTION = "tokenme-dev-selection/1"
LABEL = "EXPLORATORY (dev pack D, in-sample): no public claim"
PREFIX = {"claude-code": "cc", "codex": "cx"}
HOSTS = tuple(PREFIX)

# The rule. Any change here changes rule_sha256(), which check-log compares
# with the hash recorded in bench/DECISIONS.md, and which the freeze pins.
RULE = {
    "version": 2,
    "pack": pilot.DEV_PACK,
    "task_pick": "bench/pilot/pilot.py pick_tasks, seed %d" % pilot.SEED,
    "n_tasks": 20,
    "k": 2,
    "population": "itt",
    "neutral": "N2",
    "activation": "not below the 99% TokenMe KPI (analyze below_kpi)",
    "ratio_max": 0.97,
    "ratio_vs": "length-matched neutral arm; the control when the arm has none",
    "solve_drop_max_pp": 5.0,
    "winner": "lowest geometric-mean cost ratio vs the control among advancing policy "
              "candidates; within 0.01 of the lowest, C1 before C2 before C3",
    "tie_band": 0.01,
    "max_advanced": {"claude-code": 3, "codex": 1},
    "codex_candidates": 2,
    "null_check": "if no policy candidate advances, the lowest ratio vs neutral",
}
EPS = 1e-9


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def sha256_obj(obj) -> str:
    return hashlib.sha256(canonical(obj)).hexdigest()


def rule_sha256():
    """The hash of RULE as it is now (checks never trust an import-time copy)."""
    return sha256_obj(RULE)


RULE_SHA256 = rule_sha256()


class SelectError(ValueError):
    pass


# --------------------------------------------------------------------------
# Arm naming
# --------------------------------------------------------------------------

_ARM = re.compile(r"^(cc|cx)_(C[1-9]|compress|normal|neutral)$")


def classify(arm_id):
    """('policy', 'C2') / ('compress', None) / ('control'|'neutral', None) / (None, None)."""
    m = _ARM.match(arm_id or "")
    if not m:
        return None, None
    tail = m.group(2)
    if tail.startswith("C"):
        return "policy", tail
    if tail == "compress":
        return "compress", None
    return ("control" if tail == "normal" else "neutral"), None


def _policy_order(pid):
    from tokenme import policy
    return policy.CANDIDATES.index(pid) if pid in policy.CANDIDATES else 99


# --------------------------------------------------------------------------
# Design
# --------------------------------------------------------------------------

def compress_eligible(repo=CODE_ROOT):
    """(bool, reason): P3-4 offline gate passed and the P2-6 decision says schedule."""
    try:
        with open(os.path.join(repo, "tokenme", "data", "offline_gate.json"),
                  encoding="utf-8") as f:
            gate = json.load(f)
    except (OSError, ValueError):
        gate = {}
    if gate.get("passed") is not True:
        return False, "P3-4 offline gate not passed"
    try:
        with open(os.path.join(repo, "bench", "REPLAY_CEILING.json"), encoding="utf-8") as f:
            dec = (json.load(f).get("decision") or {}).get("cc_compress") or ""
    except (OSError, ValueError):
        dec = ""
    if not str(dec).startswith("schedule"):
        return False, "P2-6 replay ceiling decision is %r, not 'schedule'" % (dec or "missing")
    return True, "P3-4 passed and P2-6 says schedule"


def build_arms(host, candidates, neutral=RULE["neutral"], compress=False):
    """Design arm dicts for *host*: control, neutral, candidates (and cc_compress)."""
    import arms_path  # noqa: F401  (bench/arms on sys.path)
    import armlib
    from tokenme import policy
    arms, problems = armlib.load_all()
    for need in ("normal", "neutral_ctrl", "tm_c1", "tm_c2", "tm_c3"):
        if need not in arms:
            raise SelectError("bench/arms/%s.toml missing or invalid: %s"
                              % (need, "; ".join(problems.get(need + ".toml", []))))
    p = PREFIX[host]
    if neutral not in policy.NEUTRAL_FOR:
        raise SelectError("neutral must be one of %s" % ", ".join(policy.NEUTRALS))
    out = []
    a = armlib.resolve(arms["normal"], host)
    a["id"] = p + "_normal"
    out.append(a)
    a = armlib.resolve(arms["neutral_ctrl"], host, policy.NEUTRAL_FOR[neutral])
    a["id"] = p + "_neutral"
    out.append(a)
    for c in candidates:
        if c not in policy.CANDIDATES:
            raise SelectError("unknown candidate %r" % c)
        a = armlib.resolve(arms["tm_" + c.lower()], host)
        a["id"] = "%s_%s" % (p, c)
        a["neutral"] = p + "_neutral"
        out.append(a)
    if compress:
        if host != "claude-code":
            raise SelectError("cc_compress runs on Claude Code only")
        out.append({"id": "cc_compress", "family": "decision", "kind": "tokenme",
                    "injection": {"kind": "none"}, "env": {"TOKENME_COMPRESS": "bash"},
                    "activation": {"probes": [], "threshold": armlib.THRESHOLDS["tokenme"]}})
    return out


def best_from_report(report, n):
    """The *n* Claude Code policy candidates with the lowest ratio vs neutral."""
    rep = host_reports(report).get("claude-code")
    if rep is None:
        raise SelectError("no claude-code report to pick the Codex candidates from")
    att = {r["arm"]: r for r in rep["itt"]["families"]["attribution"]}
    ranked = []
    for arm in rep["arms"]:
        kind, pid = classify(arm["id"])
        if kind == "policy" and att.get(arm["id"], {}).get("ratio") is not None:
            ranked.append((att[arm["id"]]["ratio"], _policy_order(pid), pid))
    ranked.sort()
    if len(ranked) < n:
        raise SelectError("the claude-code report has %d policy ratio(s); %d needed"
                          % (len(ranked), n))
    return sorted((r[2] for r in ranked[:n]), key=_policy_order)


def write_design(host, model, out_dir, candidates=None, effort="", repo=CODE_ROOT,
                 compress=None, neutral=RULE["neutral"]):
    from tokenme import policy
    if host == "claude-code":
        candidates = list(candidates or policy.CANDIDATES)
        if compress is None:
            compress = compress_eligible(repo)[0]
    else:
        if not candidates or len(candidates) != RULE["codex_candidates"]:
            raise SelectError("codex needs exactly %d candidates (--candidates or --cc-report)"
                              % RULE["codex_candidates"])
        compress = False
    with open(os.path.join(repo, RULE["pack"]), encoding="utf-8") as f:
        pack = json.load(f)
    ids = pilot.pick_tasks(pack, n=RULE["n_tasks"], seed=pilot.SEED)
    os.makedirs(out_dir, exist_ok=True)
    sub = pilot.subset_pack(pack, ids)
    sub["description"] = ("P3-9 dev subset of %s (%d tasks, the pilot's seeded stratified "
                          "pick). Contaminated dev tasks: EXPLORATORY only."
                          % (pack.get("suite"), len(ids)))
    pack_path = os.path.join(out_dir, "dev20.json")
    with open(pack_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(sub, f, indent=1, sort_keys=True)
        f.write("\n")
    design = {"run_id": "dev-%s" % PREFIX[host], "mode": "exploratory",
              "host": {"name": host, "model": model, "effort": effort},
              "pack": os.path.abspath(pack_path),
              "arms": build_arms(host, candidates, neutral, compress),
              "design": {"k": RULE["k"], "seed": pilot.SEED, "workers": 4},
              "selection_rule_sha256": rule_sha256()}
    path = os.path.join(out_dir, "dev-%s.design.json" % host)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(design, f, indent=2, sort_keys=True)
        f.write("\n")
    return path, ids, [a["id"] for a in design["arms"]]


# --------------------------------------------------------------------------
# Roots and the combined report
# --------------------------------------------------------------------------

def find_roots(results):
    """Result roots (dirs holding attempts.jsonl) at *results* or one level below."""
    if os.path.isfile(os.path.join(results, ledger.ATTEMPTS)):
        return [results]
    return sorted(os.path.dirname(p) for p in
                  glob.glob(os.path.join(results, "*", ledger.ATTEMPTS)))


def root_head(root):
    """{attempts, attempts_head_sha256, run_id, host} of a verified root."""
    ledger.verify_root(root)
    n, head = ledger.head(os.path.join(root, ledger.ATTEMPTS))
    man = {}
    for path in sorted(glob.glob(os.path.join(root, "run-*.json")))[:1]:
        with open(path, encoding="utf-8") as f:
            man = json.load(f)
    return {"attempts": n, "attempts_head_sha256": head, "run_id": man.get("run_id"),
            "host": man.get("host"), "mode": man.get("mode")}


def combine(roots, B=None, seed=None, base=None):
    hosts, sources = {}, {}
    for root in roots:
        rep = analyze.analyze(root, B=B, seed=seed)
        h = rep["host"]
        if h in hosts:
            raise SelectError("two result roots for host %s" % h)
        if str(rep["mode"]).lower() != "exploratory":
            raise SelectError("%s is %s; dev selection uses EXPLORATORY runs only"
                              % (root, rep["mode"]))
        hosts[h] = rep
        src = root_head(root)
        src["root"] = os.path.relpath(root, base).replace(os.sep, "/") if base else root
        sources[h] = src
    return {"schema": SCHEMA_REPORT, "label": LABEL, "rule_sha256": rule_sha256(),
            "hosts": hosts, "sources": sources}


def host_reports(report):
    if report.get("schema") == SCHEMA_REPORT:
        return dict(report["hosts"])
    if report.get("generator") == "bench/analyze.py":
        return {report["host"]: report}
    raise SelectError("not a dev report (schema %r)" % report.get("schema"))


# --------------------------------------------------------------------------
# The rule
# --------------------------------------------------------------------------

def _n_tasks(rep):
    tasks = set()
    for r in rep["itt"]["families"]["decision"] + rep["itt"]["families"]["attribution"]:
        tasks.add(r.get("n_tasks"))
    return max(t for t in tasks if t is not None) if tasks - {None} else 0


def evaluate_host(rep):
    """Every decision arm of one host with its verdict, the winner and the advanced list."""
    host = rep["host"]
    if str(rep.get("mode")).lower() != "exploratory":
        raise SelectError("%s report is %s; dev selection uses EXPLORATORY runs only"
                          % (host, rep.get("mode")))
    if rep.get("run_status") != "complete":
        raise SelectError("%s dev run is %s; the rule needs every planned cell"
                          % (host, rep.get("run_status")))
    itt = rep["itt"]
    totals = {t["arm"]: t for t in itt["totals"]}
    control = [a["id"] for a in rep["arms"] if a["family"] == "control"]
    if len(control) != 1:
        raise SelectError("%s: need exactly one control arm, found %r" % (host, control))
    control = control[0]
    dec = {r["arm"]: r for r in itt["families"]["decision"]}
    att = {r["arm"]: r for r in itt["families"]["attribution"]}
    design_issues = []
    if rep.get("k") != RULE["k"]:
        design_issues.append("k is %s, the rule fixes %d" % (rep.get("k"), RULE["k"]))
    if _n_tasks(rep) != RULE["n_tasks"]:
        design_issues.append("%d paired tasks, the rule fixes %d"
                             % (_n_tasks(rep), RULE["n_tasks"]))
    below = set(rep.get("below_kpi") or [])
    base_rate = totals[control]["solve_rate"]
    cands = []
    for arm in rep["arms"]:
        if arm["family"] != "decision":
            continue
        kind, pid = classify(arm["id"])
        vs = arm.get("neutral") or control
        row = att.get(arm["id"]) if arm.get("neutral") else dec.get(arm["id"])
        ratio = (row or {}).get("ratio")
        rate = totals.get(arm["id"], {}).get("solve_rate")
        drop = None if rate is None or base_rate is None else 100.0 * (base_rate - rate)
        reasons = list(design_issues)
        if kind not in ("policy", "compress"):
            reasons.append("not a P3-9 candidate arm name")
        if kind == "compress" and host != "claude-code":
            reasons.append("compression is Claude Code only")
        if arm["id"] in below:
            reasons.append("activation below the 99% KPI")
        if ratio is None:
            reasons.append("no paired cost ratio vs %s" % vs)
        elif ratio > RULE["ratio_max"] + EPS:
            reasons.append("cost ratio %.4f vs %s > %.2f" % (ratio, vs, RULE["ratio_max"]))
        if drop is None:
            reasons.append("no solve rate")
        elif drop > RULE["solve_drop_max_pp"] + EPS:
            reasons.append("solve rate %.1f pp below %s (> %.0f pp)"
                           % (drop, control, RULE["solve_drop_max_pp"]))
        cands.append({"arm": arm["id"], "kind": kind, "policy": pid, "vs": vs,
                      "ratio_vs": ratio,
                      "ratio_vs_control": (dec.get(arm["id"]) or {}).get("ratio"),
                      "solve_rate": rate, "control_solve_rate": base_rate,
                      "solve_drop_pp": drop, "advances": not reasons, "reasons": reasons})
    pol = [c for c in cands if c["kind"] == "policy" and c["advances"]
           and c["ratio_vs_control"] is not None]
    winner = None
    if pol:
        low = min(c["ratio_vs_control"] for c in pol)
        band = [c for c in pol if c["ratio_vs_control"] <= low + RULE["tie_band"] + EPS]
        winner = min(band, key=lambda c: _policy_order(c["policy"]))["arm"]
    for c in cands:
        if c["kind"] == "policy" and c["advances"] and c["arm"] != winner:
            c["reasons"].append("advanced but not the %s policy winner (%s)" % (host, winner))
    comp = next((c["arm"] for c in cands if c["kind"] == "compress" and c["advances"]), None)
    advanced = [winner] if winner else []
    if host == "claude-code":
        if comp:
            advanced.append(comp)
        if winner and comp:
            advanced.append("%s+compress" % winner)
    advanced = advanced[:RULE["max_advanced"][host]]
    null_check = None
    if winner is None:
        ranked = sorted((c for c in cands if c["kind"] == "policy" and c["ratio_vs"] is not None),
                        key=lambda c: (c["ratio_vs"], _policy_order(c["policy"])))
        null_check = ranked[0]["arm"] if ranked else None
    return {"host": host, "run_id": rep.get("run_id"), "control": control,
            "candidates": cands, "policy_winner": winner, "compress": comp,
            "advanced": advanced, "null_check": null_check}


def select(report):
    hosts = {h: evaluate_host(r) for h, r in sorted(host_reports(report).items())}
    return {"schema": SCHEMA_SELECTION, "label": LABEL, "rule": RULE,
            "rule_sha256": rule_sha256(), "report_sha256": sha256_obj(report),
            "hosts": hosts, "advanced": {h: v["advanced"] for h, v in hosts.items()}}


def render_text(sel):
    lines = ["%s" % sel["label"], "rule sha256 %s" % sel["rule_sha256"]]
    for h, v in sorted(sel["hosts"].items()):
        lines.append("")
        lines.append("%s (run %s, control %s)" % (h, v["run_id"], v["control"]))
        for c in v["candidates"]:
            lines.append("  %-14s ratio vs %s %s, vs control %s, solve drop %s pp: %s" % (
                c["arm"], c["vs"], _f(c["ratio_vs"]), _f(c["ratio_vs_control"]),
                _f(c["solve_drop_pp"], "%.1f"),
                "ADVANCES" if c["advances"] and c["arm"] in v["advanced"]
                else "rejected (%s)" % "; ".join(c["reasons"])))
        lines.append("  advanced: %s" % (", ".join(v["advanced"]) or "none"))
        if v["null_check"]:
            lines.append("  null-expected check in P4-2: %s" % v["null_check"])
    return "\n".join(lines) + "\n"


def _f(v, fmt="%.4f"):
    return "n/a" if v is None else fmt % v


# --------------------------------------------------------------------------
# bench/DECISIONS.md check
# --------------------------------------------------------------------------

_LOG_RULE = re.compile(r"<!--\s*select:rule\s+sha256=([0-9a-f]{64})\s*-->")
_LOG_RUN = re.compile(r"<!--\s*select:run\s+(.*?)\s*-->")
_LOG_ADV = re.compile(r"<!--\s*select:advanced\s+host=(\S+)\s+ids=(\S+)\s*-->")


def _kv(text):
    return dict(p.split("=", 1) for p in text.split() if "=" in p)


def parse_log(text):
    rules = _LOG_RULE.findall(text)
    runs = [_kv(m) for m in _LOG_RUN.findall(text)]
    adv = {}
    for host, ids in _LOG_ADV.findall(text):
        adv[host] = ids if ids == "pending" else ([] if ids == "none" else ids.split(","))
    return {"rule": rules, "runs": runs, "advanced": adv}


def log_entry(report, results, title=None):
    """A bench/DECISIONS.md entry for *report*: every run, candidate and rejection.

    The HTML comments are what check_log() reads; for a host or root logged
    more than once, the last line counts.
    """
    sel = select(report)
    lines = ["## %s" % (title or "Dev selection %s" % sel["report_sha256"][:12]), "",
             "Label: %s. Rule sha256 `%s`; report sha256 `%s`."
             % (LABEL, rule_sha256(), sel["report_sha256"]), "",
             "| host | run | root | attempts | chain head |", "|---|---|---|---:|---|"]
    machine = []
    for h, src in sorted((report.get("sources") or {}).items()):
        root = os.path.join(results, src["root"])
        cur = root_head(root)
        lines.append("| %s | %s | `%s` | %d | `%s` |" % (
            h, cur["run_id"], src["root"], cur["attempts"], cur["attempts_head_sha256"][:16]))
        machine.append("<!-- select:run host=%s run_id=%s root=%s attempts=%d head=%s -->" % (
            h, cur["run_id"], src["root"], cur["attempts"], cur["attempts_head_sha256"]))
    lines += ["", "| host | candidate | ratio vs | ratio | vs control | solve drop (pp) | "
              "verdict |", "|---|---|---|---:|---:|---:|---|"]
    for h, v in sorted(sel["hosts"].items()):
        for c in v["candidates"]:
            verdict = ("advanced" if c["arm"] in v["advanced"]
                       else "rejected: " + "; ".join(c["reasons"]))
            lines.append("| %s | %s | %s | %s | %s | %s | %s |" % (
                h, c["arm"], c["vs"], _f(c["ratio_vs"]), _f(c["ratio_vs_control"]),
                _f(c["solve_drop_pp"], "%.1f"), verdict))
        machine.append("<!-- select:advanced host=%s ids=%s -->"
                       % (h, ",".join(v["advanced"]) or "none"))
    lines.append("")
    for h, v in sorted(sel["hosts"].items()):
        lines.append("- %s advanced: %s%s" % (
            h, ", ".join(v["advanced"]) or "none",
            "; null-expected check in P4-2: %s" % v["null_check"] if v["null_check"] else ""))
    return "\n".join(lines + [""] + machine) + "\n"


def check_log(log_path, results, report_path=None):
    """Problems (list of str) between bench/DECISIONS.md and the dev results."""
    with open(log_path, encoding="utf-8") as f:
        log = parse_log(f.read())
    problems = []
    if log["rule"] != [rule_sha256()]:
        problems.append("select:rule in %s is %s; the current rule hash is %s"
                        % (log_path, log["rule"] or "missing", rule_sha256()))
    logged = {r.get("root"): r for r in log["runs"]}
    roots = find_roots(results) if os.path.isdir(results) else []
    seen = set()
    for root in roots:
        rel = os.path.relpath(root, results).replace(os.sep, "/")
        seen.add(rel)
        try:
            src = root_head(root)
        except ledger.LedgerError as exc:
            problems.append("%s: ledger broken (%s)" % (rel, exc))
            continue
        entry = logged.get(rel)
        if entry is None:
            problems.append("%s: %d attempt(s) not in the decision log (no select:run line)"
                            % (rel, src["attempts"]))
            continue
        n = int(entry.get("attempts", -1))
        if n != src["attempts"]:
            problems.append("%s: the log lists %d attempt(s), the ledger holds %d (%d missing)"
                            % (rel, n, src["attempts"], max(0, src["attempts"] - n)))
        elif entry.get("head") != src["attempts_head_sha256"]:
            problems.append("%s: logged chain head %s != ledger head %s"
                            % (rel, entry.get("head"), src["attempts_head_sha256"]))
    for rel in sorted(set(logged) - seen):
        problems.append("%s: logged run has no result root under %s" % (rel, results))
    if report_path is None:
        cand = os.path.join(results, "report.json")
        report_path = cand if os.path.isfile(cand) else None
    if report_path is None:
        for h in HOSTS:
            if log["advanced"].get(h) != "pending":
                problems.append("no dev report: select:advanced host=%s must be 'pending' "
                                "(found %r)" % (h, log["advanced"].get(h)))
        if roots:
            problems.append("dev result roots exist but %s has no report.json "
                            "(run select.py combine)" % results)
        return problems
    with open(report_path, encoding="utf-8") as f:
        report = json.load(f)
    for h, src in sorted((report.get("sources") or {}).items()):
        here = os.path.join(results, src.get("root") or "")
        if os.path.isdir(here) and os.path.isfile(os.path.join(here, ledger.ATTEMPTS)):
            n, head = ledger.head(os.path.join(here, ledger.ATTEMPTS))
            if (n, head) != (src.get("attempts"), src.get("attempts_head_sha256")):
                problems.append("%s: report.json was built from %s attempt(s), the ledger "
                                "now holds %d (rerun combine)" % (h, src.get("attempts"), n))
    try:
        sel = select(report)
    except SelectError as exc:
        problems.append("select: %s" % exc)
        return problems
    for h, ids in sorted(sel["advanced"].items()):
        if log["advanced"].get(h) != ids:
            problems.append("select:advanced host=%s in the log is %r; select.py gives %r"
                            % (h, log["advanced"].get(h), ids))
    return problems


# --------------------------------------------------------------------------
# Freeze
# --------------------------------------------------------------------------

FREEZE_BEGIN = "<!-- P3-9 FREEZE BEGIN -->"
FREEZE_END = "<!-- P3-9 FREEZE END -->"
COMPRESS_CODE = "tokenme/compress"
PINNED = ("tokenme/policy.py", "bench/select.py")


def _norm_sha_file(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read().replace(b"\r\n", b"\n")).hexdigest()


def _compress_files(repo):
    base = os.path.join(repo, COMPRESS_CODE)
    out = []
    for dirpath, _dirs, files in os.walk(base):
        for name in files:
            if name.endswith(".py"):
                out.append(os.path.relpath(os.path.join(dirpath, name), repo).replace(os.sep, "/"))
    return sorted(out)


def compress_code_sha256(repo=CODE_ROOT):
    h = hashlib.sha256()
    for rel in _compress_files(repo):
        h.update(rel.encode() + b"\0" + _norm_sha_file(os.path.join(repo, rel)).encode() + b"\n")
    return h.hexdigest()


def compress_thresholds():
    from tokenme.compress import policy_state as ps
    return {k: getattr(ps, k) for k in ("ACCEPT_FACTOR", "ACCEPT_MIN_TOKENS", "ACCEPT_MIN_PCT",
                                         "ACCEPT_MIN_BYTE_PCT", "DEMOTE_RATE",
                                         "DEMOTE_MIN_EVENTS", "CONTAINMENT_MIN")}


def candidate_hashes(arm, repo=CODE_ROOT):
    """{arm, policy, rendered_sha256, thresholds, threshold_sha256, code_sha256?}."""
    from tokenme import policy
    parts = arm.split("+")
    kind, pid = classify(parts[0])
    if kind == "policy":
        rendered = hashlib.sha256(policy.text(pid).encode("utf-8")).hexdigest()
        thresholds = {"selection_rule_sha256": rule_sha256(),
                      "policy": {"version": policy.POLICY_VERSION,
                                 "max_tokens": policy.MAX_TOKENS,
                                 "max_chars": policy.MAX_CHARS}}
    elif kind == "compress":
        pid, rendered = None, None
        thresholds = {"selection_rule_sha256": rule_sha256()}
    else:
        raise SelectError("cannot freeze %r" % arm)
    out = {"arm": arm, "policy": pid, "rendered_sha256": rendered}
    if kind == "compress" or parts[1:] == ["compress"]:
        thresholds["compress"] = compress_thresholds()
        out["code_sha256"] = compress_code_sha256(repo)
    out["thresholds"] = thresholds
    out["threshold_sha256"] = sha256_obj(thresholds)
    return out


def freeze_doc(sel, repo=CODE_ROOT):
    return {"schema": "tokenme-freeze/1", "rule_sha256": rule_sha256(),
            "report_sha256": sel["report_sha256"],
            "advanced": {h: [candidate_hashes(a, repo) for a in ids]
                         for h, ids in sorted(sel["advanced"].items())},
            "null_check": {h: v["null_check"] for h, v in sorted(sel["hosts"].items())
                           if v["null_check"]}}


def render_freeze(doc):
    lines = [FREEZE_BEGIN, "",
             "Frozen by `python bench/select.py freeze` (P3-9). Tag `v0.5.0-rc1` must point "
             "at a commit where `python bench/select.py verify-freeze --prereg <this file> "
             "--tag v0.5.0-rc1` exits 0.", "",
             "| host | arm | rendered text sha256 | threshold sha256 |", "|---|---|---|---|"]
    for h, items in sorted(doc["advanced"].items()):
        for it in items:
            lines.append("| %s | %s | %s | %s |" % (h, it["arm"],
                                                    (it["rendered_sha256"] or "n/a (no text)")[:16],
                                                    it["threshold_sha256"][:16]))
        if not items:
            lines.append("| %s | none advanced | | |" % h)
    lines += ["", "```json", json.dumps(doc, indent=2, sort_keys=True), "```", "", FREEZE_END]
    return "\n".join(lines)


def write_freeze(prereg_path, doc):
    with open(prereg_path, encoding="utf-8") as f:
        text = f.read()
    block = render_freeze(doc)
    if FREEZE_BEGIN in text and FREEZE_END in text:
        head, rest = text.split(FREEZE_BEGIN, 1)
        _old, tail = rest.split(FREEZE_END, 1)
        text = head + block + tail
    else:
        text = text.rstrip("\n") + "\n\n## Frozen candidates (P3-9)\n\n" + block + "\n"
    with open(prereg_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def read_freeze(prereg_path):
    with open(prereg_path, encoding="utf-8") as f:
        text = f.read()
    if FREEZE_BEGIN not in text or FREEZE_END not in text:
        raise SelectError("%s has no P3-9 freeze block" % prereg_path)
    block = text.split(FREEZE_BEGIN, 1)[1].split(FREEZE_END, 1)[0]
    m = re.search(r"```json\n(.*?)\n```", block, re.S)
    if not m:
        return None                          # the placeholder: nothing frozen yet
    return json.loads(m.group(1))


def _git(repo, *args):
    return subprocess.run(["git", "-C", repo] + list(args), stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, timeout=60)


def verify_freeze(prereg_path, tag=None, repo=CODE_ROOT):
    """Problems (list of str): recomputed hashes and, with *tag*, the tag's sources."""
    doc = read_freeze(prereg_path)
    if doc is None:
        return ["%s: the freeze block is a placeholder (no dev selection frozen yet)"
                % prereg_path]
    problems = []
    if doc.get("rule_sha256") != rule_sha256():
        problems.append("rule hash %s != current %s"
                        % (doc.get("rule_sha256"), rule_sha256()))
    for h, items in sorted(doc.get("advanced", {}).items()):
        for it in items:
            now = candidate_hashes(it["arm"], repo)
            for key in ("rendered_sha256", "threshold_sha256", "code_sha256"):
                if it.get(key) != now.get(key):
                    problems.append("%s %s: %s %s != recomputed %s"
                                    % (h, it["arm"], key, it.get(key), now.get(key)))
    if tag:
        if _git(repo, "rev-parse", "--verify", "-q", "refs/tags/" + tag).returncode != 0:
            problems.append("tag %s does not exist" % tag)
        else:
            for rel in list(PINNED) + _compress_files(repo):
                at = _git(repo, "show", "%s:%s" % (tag, rel))
                if at.returncode != 0:
                    problems.append("%s is not in tag %s" % (rel, tag))
                    continue
                mine = _norm_sha_file(os.path.join(repo, rel))
                if hashlib.sha256(at.stdout.replace(b"\r\n", b"\n")).hexdigest() != mine:
                    problems.append("%s differs from tag %s" % (rel, tag))
    return problems


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

COMMANDS = ("design", "combine", "select", "log-entry", "check-log", "freeze",
            "verify-freeze")


def _load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _write_json(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(obj, indent=2, sort_keys=True) + "\n")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] not in COMMANDS and not argv[0].startswith("-"):
        argv.insert(0, "select")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    d = sub.add_parser("design")
    d.add_argument("--host", required=True, choices=HOSTS)
    d.add_argument("--model", required=True)
    d.add_argument("--effort", default="")
    d.add_argument("--out", required=True)
    d.add_argument("--candidates", help="comma-separated policy ids (codex: exactly 2)")
    d.add_argument("--cc-report", help="dev report to take the 2 Codex candidates from")
    c = sub.add_parser("combine")
    c.add_argument("roots", nargs="+")
    c.add_argument("--out", required=True)
    c.add_argument("--B", type=int)
    s = sub.add_parser("select")
    s.add_argument("report")
    s.add_argument("--json", action="store_true")
    s.add_argument("--out")
    e = sub.add_parser("log-entry")
    e.add_argument("report")
    e.add_argument("--results", default=os.path.join(HERE, "results", "dev"))
    e.add_argument("--title")
    k = sub.add_parser("check-log")
    k.add_argument("log")
    k.add_argument("--results", default=os.path.join(HERE, "results", "dev"))
    k.add_argument("--report")
    f = sub.add_parser("freeze")
    f.add_argument("report")
    f.add_argument("--prereg", required=True)
    v = sub.add_parser("verify-freeze")
    v.add_argument("--prereg", required=True)
    v.add_argument("--tag")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "design":
            cands = [x.strip() for x in args.candidates.split(",")] if args.candidates else None
            if args.host == "codex" and not cands and args.cc_report:
                cands = best_from_report(_load(args.cc_report), RULE["codex_candidates"])
            path, ids, arms = write_design(args.host, args.model, args.out, cands, args.effort)
            if args.host == "claude-code" and "cc_compress" not in arms:
                print("cc_compress not scheduled: %s" % compress_eligible()[1], file=sys.stderr)
            print("%s (%d tasks x k=%d; arms %s; EXPLORATORY)"
                  % (path, len(ids), RULE["k"], ", ".join(arms)))
            return 0
        if args.cmd == "combine":
            out_dir = os.path.dirname(os.path.abspath(args.out))
            doc = combine(args.roots, B=args.B, base=out_dir)
            _write_json(args.out, doc)
            print("WROTE %s (%s; hosts %s)" % (args.out, LABEL, ", ".join(sorted(doc["hosts"]))))
            return 0
        if args.cmd == "select":
            sel = select(_load(args.report))
            if args.out:
                _write_json(args.out, sel)
            if args.json:
                print(json.dumps(sel["advanced"], sort_keys=True))
            else:
                sys.stdout.write(render_text(sel))
            return 0
        if args.cmd == "log-entry":
            sys.stdout.write(log_entry(_load(args.report), args.results, args.title))
            return 0
        if args.cmd == "check-log":
            problems = check_log(args.log, args.results, args.report)
            for p in problems:
                print("MISSING/MISMATCH %s" % p)
            if not problems:
                print("OK %s matches %s (rule %s)"
                      % (args.log, args.results, rule_sha256()[:12]))
            return 1 if problems else 0
        if args.cmd == "freeze":
            doc = freeze_doc(select(_load(args.report)))
            write_freeze(args.prereg, doc)
            print("froze %s in %s" % ({h: [i["arm"] for i in v]
                                       for h, v in doc["advanced"].items()}, args.prereg))
            return 0
        if args.cmd == "verify-freeze":
            problems = verify_freeze(args.prereg, args.tag)
            for p in problems:
                print("FREEZE MISMATCH %s" % p)
            if not problems:
                print("OK freeze in %s%s" % (args.prereg, " at tag " + args.tag if args.tag else ""))
            return 1 if problems else 0
    except (SelectError, analyze.AnalysisError, ledger.LedgerError, OSError, ValueError) as exc:
        print("select: %s" % exc, file=sys.stderr)
        return 2
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
