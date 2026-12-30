"""Replication kit for the confirmatory results (P4-4).

  python bench/replicate.py publish RAW_ROOT [RAW_ROOT ...] [--out bench/results/c1]
                                   [--scrub TEXT]
      Maintainer step after P4-2. Writes the redacted, publishable copy of
      each raw result root to OUT/<root name>/: attempts.jsonl and
      events.jsonl (redacted; re-chained when redaction changed a line),
      run-<id>.json (its prereg path made repo-relative), report.json
      (byte for byte; refused if it would need redaction), and per attempt
      prompt.md, result.json (the scored record) and delivered.json. Workspaces,
      host transcripts and stderr logs are not published. REDACTION.json
      records what was replaced and the original-to-new ledger hashes. The
      copy must then pass the leak scan, `ledger.py verify` and an
      analysis-only replication, or publish exits 1.

  python bench/replicate.py analysis-only [--results bench/results/c1] [--out DIR]
                                          [--replicator NAME] [--role SA]
      Anyone, from a clean checkout. For every published root: verify the
      ledger chain, scan the published tree for leaks, re-run
      bench/analyze.py on the redacted data with the committed prereg, and
      compare the sha256 of the regenerated report.json with the published
      one. When gates.json is published, it is recomputed from the reports
      and compared too. Prints a bench/REPLICATIONS.md entry to paste.

  python bench/replicate.py live --prereg PREREG --binary HOST_CLI --result-root DIR
                                 [-- RUNNER_ARGS ...]
      Paid, with your own API keys: re-runs the pre-registered design through
      bench/runner.py --agent real, then verifies and analyzes the new root.
      Refuses unless TOKENME_BENCH_ALLOW_SPEND=1. A live replication is a new
      sample: compare its effects with the published ones, never its hashes.

  python bench/replicate.py check-log [--log bench/REPLICATIONS.md]
      The P4-4 acceptance check: at least one entry by the charter's second
      analyst (SA), who differs from the maintainer, recording a sha256 match
      for every published report.

bench/replicate.sh and bench/replicate.ps1 wrap this file
(`--analysis-only`, `--live`, `--publish`, `--check-log`).

Exit codes: 0 ok / match, 1 mismatch, leak, broken ledger or invalid log
entry, 2 usage error or not evaluable (nothing published, no SA entry yet).
Python 3.10+, stdlib only, no network (live mode starts the host CLI,
which does call the model API).
"""
from __future__ import annotations

import argparse
import datetime
import glob
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for _p in (HERE, os.path.join(REPO, "benchmark")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import analyze  # noqa: E402
import ledger  # noqa: E402
import redact  # noqa: E402  (benchmark/redact.py)
import report as reportlib  # noqa: E402

RESULTS_REL = "bench/results/c1"
LOG_REL = "bench/REPLICATIONS.md"
CHARTER_REL = "bench/charter.json"
GATES = "gates.json"
REDACTION = "REDACTION.json"
ATTEMPT_FILES = ("prompt.md", "result.json", "delivered.json")
ENTRY_KEYS = ("date", "kind", "replicator", "role", "independence", "commit", "platform",
              "command", "result")


class Problem(Exception):
    pass


def _sha_text(text):
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def _rel(path, base=REPO):
    return os.path.relpath(os.path.abspath(path), base).replace(os.sep, "/")


def _inside(path, base):
    """*path* is *base* or below it. Case-insensitive where the filesystem
    is (normcase: Windows), so 'c:/users/x' and 'C:/Users/X' agree."""
    a = os.path.normcase(os.path.abspath(path))
    b = os.path.normcase(os.path.abspath(base))
    try:
        return os.path.commonpath([a, b]) == b
    except ValueError:      # another drive on Windows
        return False


def published_roots(results):
    """Sub-directories of *results* that hold a ledger, sorted."""
    if not os.path.isdir(results):
        return []
    return sorted(d for d in os.listdir(results)
                  if os.path.isfile(os.path.join(results, d, ledger.ATTEMPTS)))


def _manifest(root):
    paths = sorted(glob.glob(os.path.join(root, "run-*.json")))
    if not paths:
        raise Problem("no run manifest in %s" % root)
    with open(paths[0], encoding="utf-8") as f:
        return paths[0], json.load(f)


# --------------------------------------------------------------------------
# publish (maintainer)
# --------------------------------------------------------------------------

def _publish_files(raw):
    """Paths relative to *raw* that are published, ledgers first (attempts
    before events, so the events' head anchors are remapped)."""
    out = [ledger.ATTEMPTS, ledger.EVENTS]
    out += sorted(os.path.basename(p) for p in glob.glob(os.path.join(raw, "run-*.json")))
    out.append("report.json")
    for adir in sorted(glob.glob(os.path.join(raw, "cells", "*", "attempt-*"))):
        for name in ATTEMPT_FILES:
            if os.path.isfile(os.path.join(adir, name)):
                out.append(_rel(os.path.join(adir, name), raw))
    return [r for r in out if os.path.isfile(os.path.join(raw, r))]


def publish_root(raw, dest, scrub=(), repo=REPO):
    """Write the redacted copy of one raw root; returns the REDACTION.json dict."""
    ledger.verify_root(raw)
    if not os.path.isfile(os.path.join(raw, "report.json")):
        raise Problem("%s has no report.json: run bench/analyze.py on it first" % raw)
    if os.path.exists(dest) and os.listdir(dest):
        raise Problem("%s already exists; publish writes a fresh copy" % dest)
    red = redact.Redactor(scrub=scrub)
    files = {}
    for rel in _publish_files(raw):
        with open(os.path.join(raw, rel), encoding="utf-8") as f:
            text = f.read()
        name = os.path.basename(rel)
        if rel == "report.json":
            doc = json.loads(text)
            if red.value(doc) != doc:
                raise Problem("%s/report.json holds text the redactor would change; "
                              "fix the analysis input, never the published report" % raw)
            new = text.replace("\r\n", "\n")
        elif redact.is_ledger(rel, text):
            new = red.ledger(rel, text)
        elif name.startswith("run-") and name.endswith(".json"):
            man = json.loads(text)
            p = man.get("prereg")
            if p and os.path.isabs(p):
                man["prereg"] = _rel(p, repo) if _inside(p, repo) else None
            new = json.dumps(red.value(man), indent=2, sort_keys=True) + "\n"
        else:
            new = red.file_text(name.lower(), text)
        out = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            f.write(new)
        files[rel.replace(os.sep, "/")] = _sha_text(new)
    doc = {"schema": "tokenme-redaction/1", "generator": "bench/replicate.py publish",
           "root": os.path.basename(os.path.abspath(raw)),
           "redactor": "benchmark/redact.py", "replaced": dict(sorted(red.counts.items())),
           "ledgers": red.ledgers, "report_sha256": files.get("report.json"),
           "files": files}
    with open(os.path.join(dest, REDACTION), "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    return doc


def cmd_publish(args):
    out = os.path.abspath(args.out)
    for raw in args.roots:
        if not os.path.isdir(raw):
            print("replicate: not a directory: %s" % raw, file=sys.stderr)
            return 2
        if _inside(out, raw):
            print("replicate: --out must not be inside %s" % raw, file=sys.stderr)
            return 2
    for raw in args.roots:
        dest = os.path.join(out, os.path.basename(os.path.abspath(raw)))
        try:
            doc = publish_root(raw, dest, args.scrub, os.path.abspath(args.repo))
        except (Problem, ledger.LedgerError, ValueError, OSError) as exc:
            print("replicate: refused: %s" % exc, file=sys.stderr)
            return 2 if isinstance(exc, Problem) else 1
        print("PUBLISHED %s -> %s (%d file(s); replaced %s)" % (
            raw, dest, len(doc["files"]), ", ".join(
                "%s %d" % kv for kv in doc["replaced"].items()) or "nothing"))
    # the published copy must replicate before anyone else tries
    return run_analysis_only(out, None, os.path.abspath(args.repo), None, None, quiet=False)


# --------------------------------------------------------------------------
# analysis-only (anyone; the SA's minimum bar)
# --------------------------------------------------------------------------

def _prereg_for(root, repo):
    """The committed prereg the root's manifest names, or None for a prereg-less run."""
    _, man = _manifest(root)
    if not man.get("prereg_sha256"):
        return None
    p = man.get("prereg")
    cand = os.path.join(repo, p) if p and not os.path.isabs(p) else p
    if not cand or not os.path.isfile(cand):
        raise Problem("%s: the run recorded prereg sha256 %s but its prereg (%r) is not in "
                      "this checkout" % (os.path.basename(root), man["prereg_sha256"][:12], p))
    return cand


def replicate_root(root, repo, out_dir):
    """(published sha, regenerated sha, regenerated path) for one published root."""
    ledger.verify_root(root)
    pub = os.path.join(root, "report.json")
    if not os.path.isfile(pub):
        raise Problem("%s has no published report.json" % root)
    prereg = _prereg_for(root, repo)
    try:
        rep = analyze.analyze(root, prereg=prereg)
    except analyze.AnalysisError as exc:
        raise Problem("analysis of %s failed: %s" % (root, exc))
    text = analyze.dumps(rep)
    out = os.path.join(out_dir, os.path.basename(root), "report.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return ledger.sha256_text_file(pub), _sha_text(text), out


def regenerate_gates(results, repo):
    """(published sha, recomputed sha) of gates.json, or None when none is published."""
    path = os.path.join(results, GATES)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        meta = json.load(f).get("_meta") or {}
    pairs = [(os.path.join(repo, r["report"]), os.path.join(repo, r["prereg"]))
             for r in meta.get("reports") or []]
    try:
        gates = reportlib.compute_gates(pairs, repo)
    except (reportlib.Refused, OSError, ValueError, KeyError) as exc:
        raise Problem("gates.json could not be recomputed: %s" % exc)
    return ledger.sha256_text_file(path), _sha_text(json.dumps(gates, indent=2,
                                                               sort_keys=True) + "\n")


def _commit(repo):
    git = shutil.which("git")
    if not git:
        return "unknown"
    try:
        head = subprocess.run([git, "-C", repo, "rev-parse", "HEAD"], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                              timeout=30, check=True).stdout.decode().strip()
        dirty = subprocess.run([git, "-C", repo, "status", "--porcelain"],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               stdin=subprocess.DEVNULL, timeout=30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return head + (" (dirty tree)" if dirty else "")


def entry_text(rows, gates, ok, repo, replicator=None, role=None, independence=None):
    lines = ["### %s analysis-only replication" % datetime.date.today().isoformat(), "",
             "- date: %s" % datetime.date.today().isoformat(),
             "- kind: analysis-only",
             "- replicator: %s" % (replicator or "<YOUR NAME>"),
             "- role: %s" % (role or "<SA | external>"),
             "- independence: %s" % (independence or "<full | reduced>"),
             "- commit: %s" % _commit(repo),
             "- platform: %s, Python %s" % (platform.system() or "unknown",
                                           platform.python_version()),
             "- command: sh bench/replicate.sh --analysis-only",
             "- result: %s" % ("match" if ok else "FAILED")]
    for name, pub, new in rows:
        lines.append("- report %s/report.json: published %s regenerated %s" % (name, pub, new))
    if gates:
        lines.append("- gates gates.json: published %s regenerated %s" % gates)
    return "\n".join(lines) + "\n"


def run_analysis_only(results, out_dir, repo, replicator, role, quiet=False,
                      independence=None):
    roots = published_roots(results)
    if not roots:
        print("NOT EVALUABLE: no published result root under %s (P4-2 has not run)"
              % _rel(results, repo))
        return 2
    leaks = redact.check_paths([results])
    for rel, no, name, _sample in leaks[:50]:
        print("LEAK %s:%d %s" % (rel, no, name))     # the sample is never echoed
    print("%s redaction scan: %d leak(s)" % ("OK" if not leaks else "FAIL", len(leaks)))
    tmp = None
    if out_dir is None:
        tmp = tempfile.TemporaryDirectory(prefix="tokenme-replicate-")
        out_dir = tmp.name
    rows, ok = [], not leaks
    try:
        for name in roots:
            root = os.path.join(results, name)
            try:
                pub, new, _ = replicate_root(root, repo, out_dir)
            except (Problem, ledger.LedgerError) as exc:
                print("FAIL %s: %s" % (name, exc))
                ok = False
                continue
            same = pub == new
            ok = ok and same
            rows.append((name, pub, new))
            print("%s %s/report.json sha256 published %s regenerated %s" % (
                "MATCH" if same else "MISMATCH", name, pub, new))
        gates = None
        try:
            gates = regenerate_gates(results, repo)
        except Problem as exc:
            print("FAIL gates.json: %s" % exc)
            ok = False
        if gates:
            ok = ok and gates[0] == gates[1]
            print("%s gates.json sha256 published %s regenerated %s"
                  % ("MATCH" if gates[0] == gates[1] else "MISMATCH", gates[0], gates[1]))
    finally:
        if tmp is not None:
            tmp.cleanup()
    if not quiet:
        print("\nEntry for %s (append it unedited; never edit an existing entry):\n" % LOG_REL)
        print(entry_text(rows, gates, ok, repo, replicator, role, independence))
    print("REPLICATION %s" % ("OK: every published report regenerated byte for byte"
                              if ok else "FAILED"))
    return 0 if ok else 1


def cmd_analysis_only(args):
    repo = os.path.abspath(args.repo)
    results = os.path.abspath(args.results or os.path.join(repo, RESULTS_REL))
    return run_analysis_only(results, args.out, repo, args.replicator, args.role,
                             independence=args.independence)


# --------------------------------------------------------------------------
# live (paid, the replicator's own keys)
# --------------------------------------------------------------------------

def live_argv(args, python=sys.executable):
    return [python, os.path.join(HERE, "runner.py"), "--prereg", args.prereg,
            "--agent", "real", "--binary", args.binary,
            "--result-root", args.result_root] + list(args.runner_args or [])


def cmd_live(args):
    if os.environ.get("TOKENME_BENCH_ALLOW_SPEND") != "1":
        print("replicate: refused: live replication starts paid host sessions with your "
              "own keys; set TOKENME_BENCH_ALLOW_SPEND=1 to allow it", file=sys.stderr)
        return 2
    if os.path.exists(args.result_root) and os.listdir(args.result_root):
        print("replicate: refused: %s is not empty" % args.result_root, file=sys.stderr)
        return 2
    rc = subprocess.call(live_argv(args))
    if rc != 0:
        return 1
    rc = subprocess.call([sys.executable, os.path.join(HERE, "ledger.py"), "verify",
                          args.result_root])
    if rc != 0:
        return 1
    rc = subprocess.call([sys.executable, os.path.join(HERE, "analyze.py"), args.result_root,
                          "--prereg", args.prereg])
    print("LIVE replication written to %s: a new sample; compare its effects and CIs "
          "with the published report, not its sha256" % args.result_root)
    return 0 if rc == 0 else 1


# --------------------------------------------------------------------------
# check-log (P4-4 acceptance 3)
# --------------------------------------------------------------------------

ENTRY_HEAD = re.compile(r"^### (.+)$")
FIELD = re.compile(r"^- ([a-z]+)(?: ([^:]+))?: (.*)$")
SHA_PAIR = re.compile(r"published ([0-9a-f]{64}) regenerated ([0-9a-f]{64})")


def parse_log(text):
    """Entries between '<!-- entries BEGIN -->' and '<!-- entries END -->'."""
    m = re.search(r"<!-- entries BEGIN -->(.*?)<!-- entries END -->", text, re.S)
    if not m:
        raise Problem("no '<!-- entries BEGIN -->' ... '<!-- entries END -->' block")
    entries, cur = [], None
    for line in m.group(1).splitlines():
        h = ENTRY_HEAD.match(line)
        if h:
            cur = {"title": h.group(1).strip(), "reports": {}, "gates": None}
            entries.append(cur)
            continue
        f = FIELD.match(line.strip())
        if cur is None or not f:
            continue
        key, sub, val = f.group(1), f.group(2), f.group(3).strip()
        if key == "report" and sub:
            cur["reports"][sub.strip().split("/")[0]] = SHA_PAIR.search(val)
        elif key == "gates":
            cur["gates"] = SHA_PAIR.search(val)
        else:
            cur[key] = val
    return entries


def _name(x):
    return (x or "").strip().lower()


def entry_problems(e, charter, current):
    """Why entry *e* does not meet the P4-4 bar (empty: it does)."""
    out = ["missing field %r" % k for k in ENTRY_KEYS if not e.get(k)]
    maint = _name((charter.get("maintainer") or {}).get("name"))
    sa = _name((charter.get("second_analyst") or {}).get("name"))
    fallback = (charter.get("independence_fallback") or {}).get("in_use") is True
    who = _name(e.get("replicator"))
    if e.get("role") == "SA":
        if not sa or sa.startswith("<"):
            out.append("the charter names no second analyst yet")
        elif who != sa:
            out.append("replicator %r is not the charter's SA" % e.get("replicator"))
        if who and who == maint:
            out.append("the SA entry is by the maintainer")
        want = "reduced" if fallback else "full"
        if e.get("independence") != want:
            out.append("independence must be %r (charter independence_fallback.in_use=%s)"
                       % (want, fallback))
    if e.get("result") != "match":
        out.append("result is %r, not 'match'" % e.get("result"))
    for name, sha in current.items():
        m = e["reports"].get(name)
        if not m:
            out.append("no sha256 recorded for %s/report.json" % name)
        elif not (m.group(1) == m.group(2) == sha):
            out.append("%s/report.json: recorded %s/%s, published now %s"
                       % (name, m.group(1)[:12], m.group(2)[:12], sha[:12]))
    return out


def check_log(log, results, charter_path):
    with open(log, encoding="utf-8") as f:
        entries = parse_log(f.read())
    with open(charter_path, encoding="utf-8") as f:
        charter = json.load(f)
    roots = published_roots(results)
    current = {n: ledger.sha256_text_file(os.path.join(results, n, "report.json"))
               for n in roots if os.path.isfile(os.path.join(results, n, "report.json"))}
    if not current:
        return 2, ["not evaluable: no published report under %s" % results]
    if not entries:
        return 2, ["not evaluable: %s has no entry yet" % os.path.basename(log)]
    msgs, sa_ok, bad = [], False, False
    for e in entries:
        probs = entry_problems(e, charter, current)
        if e.get("role") == "SA" and not probs:
            sa_ok = True
        if e.get("role") == "SA" and probs:
            bad = True
        msgs += ["%s: %s" % (e["title"], p) for p in probs]
    if bad:
        return 1, msgs
    if not sa_ok:
        return 2, msgs + ["not evaluable: no entry by the charter's SA yet"]
    return 0, msgs


def cmd_check_log(args):
    repo = os.path.abspath(args.repo)
    log = args.log or os.path.join(repo, LOG_REL)
    results = os.path.abspath(args.results or os.path.join(repo, RESULTS_REL))
    charter = args.charter or os.path.join(repo, CHARTER_REL)
    try:
        rc, msgs = check_log(log, results, charter)
    except (Problem, OSError, ValueError) as exc:
        print("replicate: refused: %s" % exc, file=sys.stderr)
        return 2
    for m in msgs:
        print(m)
    print({0: "OK: the charter's SA recorded a sha256 match for every published report",
           1: "FAILED", 2: "NOT EVALUABLE"}[rc])
    return rc


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=REPO,
                        help="the checkout the preregs and results live in (default: this one)")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("publish", parents=[common],
                       help="write the redacted, publishable copy (maintainer)")
    p.add_argument("roots", nargs="+")
    p.add_argument("--out", default=os.path.join(REPO, RESULTS_REL))
    p.add_argument("--scrub", action="append", default=[], metavar="TEXT")
    p = sub.add_parser("analysis-only", parents=[common],
                       help="regenerate report.json from the published data")
    p.add_argument("--results")
    p.add_argument("--out", help="keep the regenerated reports here (default: a temp dir)")
    p.add_argument("--replicator")
    p.add_argument("--role", choices=("SA", "external"))
    p.add_argument("--independence", choices=("full", "reduced"))
    p = sub.add_parser("live", parents=[common], help="paid re-run with your own keys")
    p.add_argument("--prereg", required=True)
    p.add_argument("--binary", required=True)
    p.add_argument("--result-root", required=True)
    p.add_argument("runner_args", nargs=argparse.REMAINDER)
    p = sub.add_parser("check-log", parents=[common], help="check bench/REPLICATIONS.md (P4-4)")
    p.add_argument("--log")
    p.add_argument("--results")
    p.add_argument("--charter")
    args = ap.parse_args(argv)
    if args.cmd == "live" and args.runner_args[:1] == ["--"]:
        args.runner_args = args.runner_args[1:]
    handler = {"publish": cmd_publish, "analysis-only": cmd_analysis_only,
               "live": cmd_live, "check-log": cmd_check_log}.get(args.cmd)
    if handler is None:
        ap.print_usage(sys.stderr)
        return 2
    return handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
