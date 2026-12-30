"""REPORT.md from one report.json (P2-5).

  python bench/report.py RESULT_ROOT/report.json [--out REPORT.md] [--prereg prereg.json]
  python bench/report.py RESULT_ROOT/report.json --readme README_SNIPPET.md

One table per run with every arm (the A/A row included), cost, the ratio vs
normal with its CI, Holm p, solve rate and the non-inferiority bound,
cached vs fresh input, requests, tool calls and cost per solved task, then
the realized MDE. Never a cross-run comparison.

Wording rules (tests/bench/test_report_wording.py):
  - a cost effect is worded as a decrease only when the CI upper bound is
    below 1.00, the Holm p is below 0.05 and quality non-inferiority holds;
    as an increase only when the CI lower bound is above 1.00 and Holm p is
    below 0.05; a significant ratio below 1.00 without non-inferiority says
    so and makes no cost claim; otherwise the row says 'no detectable
    difference (MDE x%)';
  - descriptive rows carry the CI and the word 'descriptive', no verdict.

Gates and generated defaults (P4-3):

  python bench/report.py --gates bench/results/c1/gates.json \
      --report RUN_CC/report.json --prereg bench/prereg/c1/c1-cc/prereg.json \
      --report RUN_CX/report.json --prereg bench/prereg/c1/c1-cx/prereg.json
  python bench/report.py --sync [--check]

--gates applies the P4-2 decision rules recorded in each prereg to the
decision rows: an optimizer feature passes only when its arm is 'reduced'
(cost CI upper bound below 1.00, Holm p below 0.05, non-inferiority, no
stratum at or below the harm floor) in a valid confirmatory run. The policy
needs one candidate that passes on both hosts; compression also needs the
P3-4 offline gate. --sync writes tokenme/_defaults_generated.py,
hooks/hooks.json and the generated README and CLAIMS.md blocks from
bench/results/c1/gates.json, or from the no-run baseline (everything off)
when there is none. It refuses a gates.json whose passed gate lacks a
prereg-hashed confirmatory report, and refuses while a hand-written README
paragraph still calls a passed feature off by default. --check changes
nothing and exits 1 when any generated file is stale.

A feature passes on a host only when every listed run that tests it passes
there; one failing confirmatory run is never outvoted by another run.

Refusals (exit 2): any arm the prereg lists is missing from report.json;
--readme content from an EXPLORATORY, mock-agent, multi-run or prereg-less
report, or from a run that fails the validity rule: a missing or invalid
in-run A/A check, a status other than complete or the pre-declared
budget_stop, fewer terminal cells than terminal_share_min (0.95) of the
planned ones, a decision family larger than holm_family_max, or a TokenMe
arm below its activation KPI (gates: below activation_min).
A competitor below its activation gate is shown as 'not functional in this
setup' with no ratio, CI or Holm p.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import textwrap

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

ALPHA = 0.05
NOT_FUNCTIONAL = "not functional in this setup"     # bench/arms/activation.py


class Refused(Exception):
    pass


def _pct(x):
    return "n/a" if x is None else "%+.1f%%" % (100.0 * (x - 1.0))


def _num(x, fmt="%.3f"):
    return "n/a" if x is None else fmt % x


def verdict(row, descriptive=False):
    """The only sentences REPORT.md uses to describe a cost effect."""
    if row.get("ratio") is None:
        return "not estimable (too few paired tasks)"
    ci = "ratio %.3f, 95%% CI %.3f to %.3f" % (row["ratio"], row["lo"], row["hi"])
    if descriptive:
        return "descriptive: %s" % ci
    holm = row.get("holm_p")
    ni = (row.get("ni") or {}).get("holds") is True
    if row["hi"] < 1.0 and holm is not None and holm < ALPHA:
        if ni:
            return "reduced cost by %.1f%% (%s)" % (100 * (1 - row["ratio"]), ci)
        return ("cost ratio below 1.00 but quality non-inferiority not shown, so no "
                "cost claim (%s; NI lower bound %s pp)" % (
                    ci, _num((row.get("ni") or {}).get("lb95_pp"), "%.1f")))
    if row["lo"] > 1.0 and holm is not None and holm < ALPHA:
        return "higher cost by %.1f%% (%s)" % (100 * (row["ratio"] - 1), ci)
    mde = row.get("mde_holm")
    return "no detectable difference (MDE %s; %s)" % (
        "n/a" if mde is None else "%.1f%%" % (100 * mde), ci)


def check_arms(report, prereg_arms):
    have = {a["id"] for a in report.get("arms", [])}
    missing = [a for a in (prereg_arms or []) if a not in have]
    if missing:
        raise Refused("prereg arm(s) missing from report.json: %s" % ", ".join(missing))


def render(report):
    pop = report["itt"]
    rows_by_arm = {}
    for fam, rows in pop["families"].items():
        for r in rows:
            if r["vs"] != r["arm"] and fam != "attribution":
                rows_by_arm[r["arm"]] = (fam, r)
    for r in pop["aa"]:
        rows_by_arm[r["arm"]] = ("aa", r)
    totals = {t["arm"]: t for t in pop["totals"]}
    lines = [
        "# Benchmark run %s" % report["run_id"], "",
        "Mode **%s**, agent %s, host %s, model %s, k=%s, status %s. Prereg sha256 `%s`." % (
            report["mode"], report.get("agent"), report["host"], report.get("model"),
            report.get("k"), report["run_status"], report.get("prereg_sha256") or "none"),
        "",
        "This table describes this run only. Rows from other runs or batches are never "
        "placed beside it. Population: ITT (primary).", "",
        "| arm | family | cells | cost USD | vs normal (CI) | Holm p | solve rate | "
        "NI lower bound (pp) | fresh input | cached input | output | requests | tool calls | "
        "cost per solved (CI) | result |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for arm in report["arms"]:
        a = arm["id"]
        t = totals.get(a, {})
        fam, r = rows_by_arm.get(a, (arm["family"], None))
        cps = t.get("cost_per_solved") or {}
        act = (report.get("activation") or {}).get(a) or {}
        if a in (report.get("not_functional") or ()):
            ratio = holm = nilb = "n/a"
            res = "%s (activation %s/%s, below %s; not ranked)" % (
                NOT_FUNCTIONAL, act.get("activated"), act.get("cells", 0) - act.get("unprobed", 0),
                act.get("threshold"))
        elif r is None:
            ratio = holm = nilb = "n/a"
            res = "reference" if arm["family"] == "control" else "n/a"
        else:
            ratio = "%s [%s, %s]" % (_num(r.get("ratio")), _num(r.get("lo")), _num(r.get("hi")))
            holm = _num(r.get("holm_p"), "%.4f")
            nilb = _num((r.get("ni") or {}).get("lb95_pp"), "%.1f")
            if fam == "aa":
                res = "A/A %s (99%% CI %s to %s)" % (
                    "valid" if r.get("valid") else "INVALID", _num(r.get("lo")),
                    _num(r.get("hi")))
            else:
                res = verdict(r, descriptive=(fam == "descriptive"))
                if r.get("harm_alarm"):
                    res += "; harm alarm: %s" % ", ".join(r["harm_alarm"])
                if a in (report.get("below_kpi") or ()):
                    res += "; activation %s/%s below the %s KPI" % (
                        act.get("activated"), act.get("cells", 0) - act.get("unprobed", 0),
                        act.get("threshold"))
        lines.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            a, fam, t.get("cells", 0), _num(t.get("cost_usd"), "%.4f"), ratio, holm,
            _num(t.get("solve_rate"), "%.2f"), nilb, t.get("fresh_input_tokens", 0),
            t.get("cached_input_tokens", 0), t.get("output_tokens", 0), t.get("requests", 0),
            t.get("tool_calls", 0), "%s [%s, %s]" % (_num(cps.get("value"), "%.4f"),
                                                   _num(cps.get("lo"), "%.4f"),
                                                   _num(cps.get("hi"), "%.4f")), res))
    att = pop["families"].get("attribution") or []
    if att:
        lines += ["", "Attribution (candidate vs its neutral arm, own Holm family):", ""]
        lines += ["- %s vs %s: %s, Holm p %s" % (r["arm"], r["vs"], verdict(r),
                                                _num(r.get("holm_p"), "%.4f")) for r in att]
    mde = report.get("realized_mde_holm")
    lines += ["",
              "Realized cost MDE (80%% power, Holm-adjusted alpha): %s. Planned cells %s, "
              "cells with a terminal attempt %s, attempts %s." % (
                  "n/a" if mde is None else "%.1f%%" % (100 * mde), report.get("cells_planned"),
                  report.get("cells_with_terminal_attempt"), report.get("attempts")),
              "",
              "Wording rule: a cost difference is stated only when its CI excludes 1.00, the "
              "Holm p is below 0.05 and quality non-inferiority holds; cost per solved task "
              "is descriptive (ratio of sums, no test).", ""]
    return "\n".join(lines)


def readme_snippet(report):
    problems = validity_problems(report)
    if problems:
        raise Refused(problems[0])
    rows = report["itt"]["families"]["decision"]
    lines = ["<!-- generated by bench/report.py from report.json of run %s -->"
             % report["run_id"]]
    lines += ["- %s on %s: %s" % (r["arm"], report["host"], verdict(r)) for r in rows]
    return "\n".join(lines) + "\n"



# --------------------------------------------------------------------------
# Gates, gate-driven defaults and generated docs (P4-3)
# --------------------------------------------------------------------------

GATES_REL = "bench/results/c1/gates.json"
DEFAULTS_REL = "tokenme/_defaults_generated.py"
HOOKS_REL = "hooks/hooks.json"
OFFLINE_GATE_REL = "tokenme/data/offline_gate.json"
FEATURES = ("compress", "continuity", "policy")
CANDIDATES = ("C1", "C2", "C3")
BLOCKS = {
    "README.md": ("<!-- tokenme:benchmark-block BEGIN (generated by bench/report.py "
                  "--sync; do not edit) -->", "<!-- tokenme:benchmark-block END sha256="),
    "CLAIMS.md": ("<!-- tokenme:claims-block BEGIN (generated by bench/report.py "
                  "--sync; do not edit) -->", "<!-- tokenme:claims-block END sha256="),
}


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _file_sha(path):
    """sha256 with CRLF read as LF (an autocrlf checkout matches)."""
    with open(path, "rb") as f:
        return _sha(f.read().replace(b"\r\n", b"\n"))


def _rel(path, repo):
    return os.path.relpath(os.path.abspath(path), repo).replace(os.sep, "/")


def validity_problems(report, rules=None):
    """Why a run may not support any claim or default (empty: valid).

    *rules* are the decision rules recorded in the prereg (default: the
    P4-2 rules in bench/prereg.py): terminal_share_min and holm_family_max
    are applied here, activation_min and the row conditions in row_gate."""
    if rules is None:
        rules = _rules(None)
    out = []
    if report.get("mode") != "CONFIRMATORY":
        out.append("README content needs a CONFIRMATORY run, this one is %s"
                   % report.get("mode"))
    if report.get("agent") != "real":
        out.append("README content needs real host sessions, not the %s agent"
                   % report.get("agent"))
    if len(report.get("runs") or []) != 1:
        out.append("README content comes from exactly one run, got %r" % report.get("runs"))
    if not report.get("prereg_sha256"):
        out.append("README content needs a pre-registered run")
    # the validity rule (P2-7): a run that may not support claims
    # the A/A check is a condition of validity, so a run without an A/A arm
    # (aa_valid None) is not valid either
    aa_rows = (report.get("itt") or {}).get("aa") or []
    if report.get("aa_valid") is not True or not aa_rows or any(
            r.get("valid") is not True for r in aa_rows):
        out.append("README content needs a valid in-run A/A check")
    # the pre-declared budget stop at completed blocks is a valid end; the
    # terminal-cell share (terminal_share_min) then decides
    if report.get("run_status") not in ("complete", "budget_stop"):
        out.append("README content needs a complete or budget-stopped run, this one ended %r"
                   % report.get("run_status"))
    planned = report.get("cells_planned")
    share_min = float(rules.get("terminal_share_min", 1.0))
    done = report.get("cells_with_terminal_attempt") or 0
    if not planned:
        out.append("README content needs a run with planned cells")
    elif done < planned * share_min - 1e-9:
        out.append("README content needs at least %.0f%% of planned cells with a terminal "
                   "attempt (%s of %s)" % (100 * share_min, done, planned))
    fam_max = (rules.get("holm_family_max") or {}).get(report.get("host"))
    m = len(((report.get("itt") or {}).get("families") or {}).get("decision") or [])
    if fam_max is not None and m > int(fam_max):
        out.append("the %s decision family has %d hypotheses, the prereg allows at most %s"
                   % (report.get("host"), m, fam_max))
    if report.get("below_kpi"):
        out.append("README content needs every TokenMe arm at its activation KPI "
                   "(below: %s)" % ", ".join(report["below_kpi"]))
    return out


def _rules(prereg_doc):
    import prereg
    return dict(prereg.DECISION_RULES, **((prereg_doc or {}).get("decision_rules") or {}))


def row_gate(row, rules, activation=None):
    """Reasons a decision row fails the P4-2 gate (empty: 'reduced').
    *activation* is report.json's activation entry for the row's arm: a
    TokenMe treatment arm needs activation_min['tokenme'] of its cells."""
    out = []
    act_min = (rules.get("activation_min") or {}).get("tokenme")
    if act_min is not None:
        rate = (activation or {}).get("rate")
        if rate is None:
            out.append("activation of %s was not measured" % row.get("arm"))
        elif rate < act_min:
            out.append("activation of %s is %.3f, below %.2f" % (row.get("arm"), rate, act_min))
    hi = row.get("hi")
    if hi is None:
        out.append("cost ratio not estimable")
    elif not hi < rules["cost_ci_upper_below"]:
        out.append("cost CI upper bound %.3f is not below %.2f" % (hi, rules["cost_ci_upper_below"]))
    hp = row.get("holm_p")
    if hp is None or not hp < rules["holm_wilcoxon_alpha"]:
        out.append("Holm-adjusted Wilcoxon p %s is not below %s"
                   % ("n/a" if hp is None else "%.4f" % hp, rules["holm_wilcoxon_alpha"]))
    lb = (row.get("ni") or {}).get("lb95_pp")
    if lb is None or not lb > rules["ni_lower_bound_above_pp"]:
        out.append("solve non-inferiority lower bound %s pp is not above %s pp"
                   % ("n/a" if lb is None else "%.1f" % lb, rules["ni_lower_bound_above_pp"]))
    for st, v in sorted((row.get("strata") or {}).items()):
        d = v.get("solve_diff_pp")
        if d is not None and d <= rules["stratum_solve_floor_pp"]:
            out.append("stratum %s solve difference %.1f pp is at or below %s pp"
                       % (st, d, rules["stratum_solve_floor_pp"]))
    return out


def arm_feature(arm):
    """(feature, candidate) an arm of a prereg tests, or (None, None)."""
    inj = arm.get("injection") or {}
    env = (arm.get("spec") or {}).get("env") or {}
    if inj.get("kind") == "policy" and inj.get("id") in CANDIDATES:
        return "policy", inj["id"]
    if str(env.get("TOKENME_POLICY", "")).upper() in CANDIDATES:
        return "policy", str(env["TOKENME_POLICY"]).upper()
    if env.get("TOKENME_COMPRESS"):
        return "compress", None
    if env.get("TOKENME_CONTINUITY"):
        return "continuity", None
    return None, None


def _load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def compute_gates(pairs, repo):
    """gates.json for [(report.json, prereg.json)] of the confirmatory runs."""
    repo = os.path.abspath(repo)
    reports, evidence = [], {f: [] for f in FEATURES}
    for rpath, ppath in pairs:
        report, pdoc = _load(rpath), _load(ppath)
        psha = _file_sha(ppath)
        if report.get("prereg_sha256") != psha:
            raise Refused("%s was not produced under %s (prereg sha256 %s, report says %s)"
                          % (rpath, ppath, psha[:12], str(report.get("prereg_sha256"))[:12]))
        reports.append({"run_id": report["run_id"], "host": report["host"],
                        "report": _rel(rpath, repo), "report_sha256": _file_sha(rpath),
                        "prereg": _rel(ppath, repo), "prereg_sha256": psha})
        rules = _rules(pdoc)
        invalid = validity_problems(report, rules)
        arms = {a["id"]: a for a in pdoc.get("arms") or []}
        for i, row in enumerate(((report.get("itt") or {}).get("families") or {})
                                .get("decision") or []):
            feat, cand = arm_feature(arms.get(row["arm"]) or {})
            if feat is None:
                continue
            reasons = invalid + row_gate(row, rules,
                                         (report.get("activation") or {}).get(row["arm"]))
            evidence[feat].append({
                "run_id": report["run_id"], "host": report["host"], "arm": row["arm"],
                "candidate": cand, "row": "itt.families.decision.%d" % i,
                "ratio": row.get("ratio"), "hi": row.get("hi"), "holm_p": row.get("holm_p"),
                "ni_lb95_pp": (row.get("ni") or {}).get("lb95_pp"),
                "passed": not reasons, "reasons": reasons})
    gates = {"_meta": {"schema": "tokenme-gates/1",
                       "generator": "bench/report.py --gates",
                       "rule": "P4-2 decision rules recorded in each prereg",
                       "reports": reports}}
    # policy: one candidate must pass on both hosts (the default applies to both).
    # On a host it passes only when every listed run testing it passes there:
    # a failing confirmatory run is never outvoted by another run (P4-3 review)
    ev = evidence["policy"]
    hosts = {e["host"] for e in ev}
    passing = {h: {c for c in {e["candidate"] for e in ev if e["host"] == h}
                   if all(e["passed"] for e in ev if e["host"] == h and e["candidate"] == c)}
               for h in ("claude-code", "codex")}
    common = passing["claude-code"] & passing["codex"]
    if not ev:
        g = {"passed": False, "candidate": None,
             "reason": "no policy candidate in any confirmatory decision family"}
    elif not {"claude-code", "codex"} <= hosts:
        g = {"passed": False, "candidate": None,
             "reason": "the policy default applies to both hosts; tested on %s only"
                       % ", ".join(sorted(hosts))}
    elif not common:
        g = {"passed": False, "candidate": None,
             "reason": "no candidate passed on both hosts"}
    else:
        cc = {e["candidate"]: e["ratio"] for e in ev if e["host"] == "claude-code"}
        best = sorted(common, key=lambda c: (cc.get(c) or 9.9, c))[0]
        g = {"passed": True, "candidate": best,
             "reason": "passed on both hosts; the lowest Claude Code ratio wins a tie"}
    gates["policy"] = dict(g, evidence=ev)
    # compress and continuity: Claude Code only
    for feat in ("compress", "continuity"):
        ev = [e for e in evidence[feat] if e["host"] == "claude-code"]
        ok = bool(ev) and all(e["passed"] for e in ev)
        reason = ("passed on claude-code in every listed run" if ok else
                  "not in any confirmatory decision family" if not ev else
                  "failed the P4-2 gate in %s" % ", ".join(
                      sorted({e["run_id"] for e in ev if not e["passed"]})))
        if feat == "compress" and ok:
            gpath = os.path.join(repo, OFFLINE_GATE_REL)
            off = _load(gpath) if os.path.isfile(gpath) else {}
            if off.get("passed") is not True:
                ok, reason = False, "the P3-4 offline gate has not passed"
        gates[feat] = {"passed": ok, "reason": reason, "evidence": ev}
    return gates


def defaults_problems(gates, repo):
    """Why *gates* may not drive the defaults (empty: it may)."""
    out = []
    meta = gates.get("_meta") or {}
    reports = meta.get("reports") or []
    for f in FEATURES:
        if not isinstance(gates.get(f), dict) or not isinstance(gates[f].get("passed"), bool):
            out.append("gates.json has no boolean %s.passed" % f)
    if not any((gates.get(f) or {}).get("passed") is True for f in FEATURES):
        return out
    if not reports:
        out.append("a passed gate without a confirmatory report")
    for r in reports:
        if len(str(r.get("prereg_sha256") or "")) != 64:
            out.append("report %s has no prereg sha256" % r.get("report"))
            continue
        for key in ("report", "prereg"):
            path = os.path.join(repo, str(r.get(key)))
            if not os.path.isfile(path):
                out.append("%s %s is missing" % (key, r.get(key)))
            elif _file_sha(path) != r.get(key + "_sha256"):
                out.append("%s %s changed since gates.json was written" % (key, r.get(key)))
        rpath = os.path.join(repo, str(r.get("report")))
        if os.path.isfile(rpath):
            rep = _load(rpath)
            if rep.get("prereg_sha256") != r.get("prereg_sha256"):
                out.append("report %s names another prereg" % r.get("report"))
            if rep.get("mode") != "CONFIRMATORY":
                out.append("report %s is %s, not CONFIRMATORY" % (r.get("report"), rep.get("mode")))
    runs = {r.get("run_id") for r in reports}
    for f in FEATURES:
        g = gates.get(f) or {}
        if g.get("passed") is True:
            ev = [e for e in g.get("evidence") or []
                  if f != "policy" or e.get("candidate") == g.get("candidate")]
            if not any(e.get("passed") and e.get("run_id") in runs for e in ev):
                out.append("%s passed without passing evidence from a listed report" % f)
            failed = sorted({str(e.get("run_id")) for e in ev if not e.get("passed")})
            if failed:
                out.append("%s passed although run(s) %s failed its gate"
                           % (f, ", ".join(failed)))
            if f == "policy" and g.get("candidate") not in CANDIDATES:
                out.append("policy passed without a candidate (C1..C3)")
    return out


def render_defaults(gates, source_rel=None, source_sha=None):
    """tokenme/_defaults_generated.py for *gates* (None: no confirmatory run)."""
    g = gates or {}
    flags = {f: (g.get(f) or {}).get("passed") is True for f in FEATURES}
    cand = (g.get("policy") or {}).get("candidate") if flags["policy"] else None
    prereg = {}
    for r in (g.get("_meta") or {}).get("reports") or []:
        prereg[r["run_id"]] = r["prereg_sha256"]
    src = ("%s (sha256 %s)" % (source_rel, source_sha) if source_rel else
           "none (no confirmatory gates.json; every optimizer feature stays off)")
    lines = ["# Generated by `python bench/report.py --sync` (P4-3). Do not edit by hand:",
             "# tests/test_defaults_match_gates.py regenerates it and fails on any difference.",
             "# Source: %s" % src,
             "from __future__ import annotations", "",
             "SOURCE = %r" % (source_rel,),
             "SOURCE_SHA256 = %r" % (source_sha,)]
    if prereg:
        lines.append("PREREG_SHA256 = {")
        lines += ["    %r: %r," % kv for kv in sorted(prereg.items())]
        lines.append("}")
    else:
        lines.append("PREREG_SHA256 = {}")
    lines.append("GATES = {")
    for f in FEATURES:
        if f == "policy":
            lines.append('    "policy": {"passed": %r, "candidate": %r},' % (flags[f], cand))
        else:
            lines.append('    "%s": {"passed": %r},' % (f, flags[f]))
    lines.append("}")
    return "\n".join(lines) + "\n"


def _block(inner, rel):
    begin, end = BLOCKS[rel]
    inner = inner.strip("\n") + "\n"
    return "%s\n\n%s\n%s%s -->" % (begin, inner, end, _sha(inner.encode("utf-8")))


def readme_block(gates, repo):
    """The README benchmark block: generated, never hand-written (P4-3)."""
    reports = ((gates or {}).get("_meta") or {}).get("reports") or []
    if not reports:
        inner = ("TokenMe has **no confirmatory benchmark yet**, so every optimizer feature "
                 "(policy injection, Bash output compression, compaction continuity) is off "
                 "by default. A feature turns on only when a pre-registered confirmatory run "
                 "passes its gate (tokenme/defaults.py, docs/ROLLBACK.md). The earlier "
                 "numbers came from small in-sample runs on the tickets the policy was tuned "
                 "on; they are exploratory and are listed, with their recomputed values, in "
                 "[CLAIMS.md](CLAIMS.md) and [BENCHMARK_RESULTS.md](BENCHMARK_RESULTS.md).")
        return _block(textwrap.fill(inner, 79), "README.md")
    paras = []
    for r in reports:
        rep = _load(os.path.join(repo, r["report"]))
        rows = rep["itt"]["families"]["decision"]
        lines = ["Confirmatory run %s (%s, prereg sha256 `%s`):" % (
            rep["run_id"], rep["host"], r["prereg_sha256"])]
        lines += ["- %s: %s" % (row["arm"], verdict(row)) for row in rows]
        lines.append("<!-- evidence: %s#prereg_sha256 class=confirmatory -->" % r["report"])
        paras.append("\n".join(lines))
    on = ["%s%s" % (f, " (%s)" % gates["policy"]["candidate"] if f == "policy" else "")
          for f in FEATURES if (gates.get(f) or {}).get("passed") is True]
    paras.append(textwrap.fill(
        "On by default after these runs: %s. Every other optimizer feature stays off; "
        "docs/ROLLBACK.md turns any of them off again." % (", ".join(on) if on else "none"),
        79))
    return _block("\n\n".join(paras) + "\n", "README.md")


def claims_block(gates, repo):
    """CLAIMS.md rows for the confirmatory claims (P4-3)."""
    reports = ((gates or {}).get("_meta") or {}).get("reports") or []
    if not reports:
        return _block("None yet: no confirmatory run has been made (P4-2 not executed).\n",
                      "CLAIMS.md")
    lines = ["| ID | Claim | Report | Prereg sha256 |", "|---|---|---|---|"]
    n = 0
    for r in reports:
        rep = _load(os.path.join(repo, r["report"]))
        for row in rep["itt"]["families"]["decision"]:
            n += 1
            lines.append("| R%02d | %s on %s: %s | `%s` | `%s` |" % (
                n, row["arm"], rep["host"], verdict(row), r["report"], r["prereg_sha256"]))
    return _block("\n".join(lines) + "\n", "CLAIMS.md")


def replace_block(text, rel, block):
    begin, end = BLOCKS[rel]
    i = text.find(begin)
    j = text.find(end, i + 1 if i >= 0 else 0)
    if i < 0 or j < 0:
        raise Refused("%s has no generated block (%s ... %s)" % (rel, begin, end))
    k = text.find("-->", j)
    return text[:i] + block + text[k + 3:]


def block_of(text, rel):
    """The generated block in *text* (None when absent)."""
    begin, end = BLOCKS[rel]
    i = text.find(begin)
    j = text.find(end, i + 1 if i >= 0 else 0)
    if i < 0 or j < 0:
        return None
    return text[i:text.find("-->", j) + 3]


# hand-written README text (outside the generated block) that names a feature
# and says it is off by default; once that feature's gate passed, --sync
# refuses until the text is updated (P4-3 review: the README must not
# contradict the shipped defaults)
FEATURE_WORDS = {"policy": re.compile(r"\bpolic(?:y|ies)\b|\bcandidates?\b", re.I),
                 "compress": re.compile(r"\bcompress(?:ion|or)?\b", re.I),
                 "continuity": re.compile(r"\bcontinuity\b", re.I)}
OFF_WORDS = re.compile(r"\boff by default\b|\bnot on by default\b|"
                       r"\bno candidate is on by default\b", re.I)


def readme_text_problems(text, gates):
    """Hand-written README paragraphs that call a passed feature off."""
    passed = [f for f in FEATURES if ((gates or {}).get(f) or {}).get("passed") is True]
    if not passed:
        return []
    block = block_of(text, "README.md")
    if block:
        text = text.replace(block, "")
    out = []
    # paragraphs, headings and list items each stand alone
    for para in re.split(r"\n\s*\n|\n(?=#|\s*(?:\d+\.|[-*])\s)", text):
        if not OFF_WORDS.search(para):
            continue
        for f in passed:
            if FEATURE_WORDS[f].search(para):
                first = " ".join(para.split())[:90]
                out.append("README.md says %s is off by default, but its gate passed: %r"
                           % (f, first))
    return out


def sync_targets(repo):
    """{relpath: expected text} for every generated file, from gates.json or
    the no-run baseline. Raises Refused when gates.json may not drive defaults."""
    sys.path.insert(0, os.path.dirname(HERE))
    from tokenme import defaults as _defaults
    gpath = os.path.join(repo, GATES_REL)
    gates, src, sha = None, None, None
    if os.path.isfile(gpath):
        gates = _load(gpath)
        problems = defaults_problems(gates, repo)
        if problems:
            raise Refused("%s may not drive the defaults: %s" % (GATES_REL, "; ".join(problems)))
        src, sha = GATES_REL, _file_sha(gpath)
    flags = {f: ((gates or {}).get(f) or {}).get("passed") is True for f in FEATURES}
    out = {DEFAULTS_REL: render_defaults(gates, src, sha),
           HOOKS_REL: json.dumps(_defaults.plugin_hooks(policy=flags["policy"],
                                                        continuity=flags["continuity"]),
                                 indent=2) + "\n"}
    for rel, render in (("README.md", readme_block), ("CLAIMS.md", claims_block)):
        with open(os.path.join(repo, rel), encoding="utf-8") as f:
            text = f.read()
        out[rel] = replace_block(text, rel, render(gates, repo))
    problems = readme_text_problems(out["README.md"].replace("\r\n", "\n"), gates)
    if problems:
        raise Refused("; ".join(problems) + " (update the hand-written sections first)")
    return out


def sync(repo, check=False):
    """Write (or, with check, compare) every generated file; returns the stale ones."""
    stale = []
    for rel, want in sorted(sync_targets(repo).items()):
        path = os.path.join(repo, rel)
        with open(path, "rb") as f:
            raw = f.read()
        have = raw.decode("utf-8").replace("\r\n", "\n")
        if have == want:
            continue
        stale.append(rel)
        if not check:
            data = want.replace("\n", "\r\n") if b"\r\n" in raw else want
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(data)
    return stale


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("report", nargs="?")
    ap.add_argument("--out")
    ap.add_argument("--prereg", action="append",
                    help="prereg.json whose arms must all be present (with --gates: one "
                         "per --report, in order)")
    ap.add_argument("--readme", help="also write a README snippet here (confirmatory only)")
    ap.add_argument("--gates", metavar="OUT",
                    help="write gates.json from --report/--prereg pairs (P4-3)")
    ap.add_argument("--report", dest="reports", action="append", default=[],
                    help="with --gates: a confirmatory report.json")
    ap.add_argument("--sync", action="store_true",
                    help="regenerate tokenme/_defaults_generated.py, hooks/hooks.json and "
                         "the README/CLAIMS blocks from bench/results/c1/gates.json")
    ap.add_argument("--check", action="store_true", help="with --sync: change nothing, "
                    "exit 1 when a generated file is stale")
    ap.add_argument("--repo", default=os.path.dirname(HERE))
    args = ap.parse_args(argv)
    repo = os.path.abspath(args.repo)
    if args.sync:
        try:
            stale = sync(repo, check=args.check)
        except (Refused, OSError, ValueError, KeyError) as exc:
            print("report: refused: %s" % exc, file=sys.stderr)
            return 2
        for rel in stale:
            print("%s %s" % ("STALE" if args.check else "WROTE", rel))
        if not stale:
            print("OK: generated defaults, hooks.json and doc blocks match %s"
                  % (GATES_REL if os.path.isfile(os.path.join(repo, GATES_REL))
                     else "the no-run baseline"))
        return 1 if (stale and args.check) else 0
    if args.gates:
        preregs = args.prereg or []
        if not args.reports or len(args.reports) != len(preregs):
            print("report: --gates needs one --prereg per --report", file=sys.stderr)
            return 2
        try:
            gates = compute_gates(list(zip(args.reports, preregs)), repo)
        except (Refused, OSError, ValueError, KeyError) as exc:
            print("report: refused: %s" % exc, file=sys.stderr)
            return 2
        os.makedirs(os.path.dirname(os.path.abspath(args.gates)), exist_ok=True)
        with open(args.gates, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(gates, indent=2, sort_keys=True) + "\n")
        print("WROTE %s (%s)" % (args.gates, ", ".join(
            "%s=%s" % (f, gates[f]["passed"]) for f in FEATURES)))
        return 0
    if not args.report:
        ap.print_usage(sys.stderr)
        return 2
    try:
        with open(args.report, encoding="utf-8") as f:
            report = json.load(f)
        arms = report.get("prereg_arms")
        if args.prereg:
            with open(args.prereg[0], encoding="utf-8") as f:
                arms = [a["id"] for a in json.load(f)["arms"]]
        check_arms(report, arms)
        md = render(report)
        snippet = readme_snippet(report) if args.readme else None
    except (Refused, OSError, ValueError, KeyError) as exc:
        print("report: refused: %s" % exc, file=sys.stderr)
        return 2
    out = args.out or os.path.join(os.path.dirname(os.path.abspath(args.report)), "REPORT.md")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(md)
    print("WROTE %s" % out)
    if snippet is not None:
        with open(args.readme, "w", encoding="utf-8", newline="\n") as f:
            f.write(snippet)
        print("WROTE %s" % args.readme)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
