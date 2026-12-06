"""P2-8 quality-guard evaluation helpers (dev tooling, never imported by tokenme).

The labelled corpus layout (bench/quality/dev/):

  labels.json                 {"cases": [{id, label, kind, category, languages, files, desc}]}
  diffs/<id>.diff             the unified diff the guard scans (byte-exact)
  cases/<id>/before/<path>    the file versions the comparators scan
  cases/<id>/after/<path>

label is "risky" or "benign"; kind is "removed-safeguard", "added-weakening"
or "benign". A case counts as flagged by a detector when the detector reports
at least one finding for it; recall and FPR are over cases, not findings.
"""
from __future__ import annotations

import difflib
import hashlib
import importlib.util
import json
import os
import sys
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
DEV = os.path.join(HERE, "dev")
BASELINE = os.path.join(HERE, "baseline", "quality_v010.py")
KINDS = ("removed-safeguard", "added-weakening", "benign")

# the audit's confusion matrix for v0.1.0 on the 42 dev diffs (wf2, TM-05..07)
AUDIT_V010 = {"tp": 10, "fn": 15, "fp": 8, "tn": 9}


def load_corpus(path: str = DEV) -> list:
    with open(os.path.join(path, "labels.json"), encoding="utf-8") as fh:
        cases = json.load(fh)["cases"]
    for c in cases:
        if c["label"] not in ("risky", "benign") or c["kind"] not in KINDS:
            raise ValueError("bad label in %s" % c["id"])
        if (c["label"] == "benign") != (c["kind"] == "benign"):
            raise ValueError("label/kind disagree in %s" % c["id"])
    return cases


def read_diff(case: dict, path: str = DEV) -> str:
    with open(os.path.join(path, "diffs", case["id"] + ".diff"), encoding="utf-8",
              newline="") as fh:
        return fh.read()


def read_pair(case: dict, rel: str, path: str = DEV) -> tuple:
    parts = rel.split("/")
    out = []
    for side in ("before", "after"):
        p = os.path.join(path, "cases", case["id"], side, *parts)
        if os.path.exists(p):
            with open(p, encoding="utf-8", newline="") as fh:
                out.append(fh.read())
        else:
            out.append("")
    return out[0], out[1]


def changed_after_lines(before: str, after: str) -> set:
    """1-based line numbers of the after file that the change added or replaced."""
    sm = difflib.SequenceMatcher(None, before.splitlines(), after.splitlines(),
                                 autojunk=False)
    lines = set()
    for tag, _i1, _i2, j1, j2 in sm.get_opcodes():
        if tag in ("replace", "insert"):
            lines.update(range(j1 + 1, j2 + 1))
    return lines


def diff_window_after_lines(before: str, after: str, n: int = 3) -> set:
    """1-based AFTER line numbers a unified diff with `n` lines of context
    shows: the added or replaced lines plus the context around every change,
    deletions included. A pure deletion has no changed AFTER line, so a
    comparator could never get credit on a removed safeguard if only
    changed_after_lines counted (P2-8 review)."""
    sm = difflib.SequenceMatcher(None, before.splitlines(), after.splitlines(),
                                 autojunk=False)
    lines = set()
    for group in sm.get_grouped_opcodes(n):
        for _tag, _i1, _i2, j1, j2 in group:
            lines.update(range(j1 + 1, j2 + 1))
        _t, _a, _b, j1, j2 = group[-1]
        if j1 == j2:                     # change at the end of the file
            lines.add(max(1, j1))
    return lines


def corpus_files(path: str = DEV) -> list:
    """Every corpus file as (relative posix path, sha256), sorted."""
    out = []
    for dirpath, dirnames, filenames in os.walk(path):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, path).replace(os.sep, "/")
            with open(full, "rb") as fh:
                out.append((rel, hashlib.sha256(fh.read()).hexdigest()))
    return sorted(out)


def corpus_digest(path: str = DEV) -> str:
    h = hashlib.sha256()
    for rel, digest in corpus_files(path):
        h.update(("%s  %s\n" % (digest, rel)).encode("utf-8"))
    return h.hexdigest()


def confusion(cases: list, flagged: dict) -> dict:
    """flagged: {case id: bool}. Returns tp/fn/fp/tn plus recall and FPR."""
    m = {"tp": 0, "fn": 0, "fp": 0, "tn": 0}
    for c in cases:
        hit = bool(flagged[c["id"]])
        if c["label"] == "risky":
            m["tp" if hit else "fn"] += 1
        else:
            m["fp" if hit else "tn"] += 1
    m["recall"] = _ratio(m["tp"], m["tp"] + m["fn"])
    m["fpr"] = _ratio(m["fp"], m["fp"] + m["tn"])
    return m


def recall_on(cases: list, flagged: dict, kind: str) -> Fraction:
    sub = [c for c in cases if c["kind"] == kind]
    if not sub:
        return Fraction(0)
    return Fraction(sum(1 for c in sub if flagged[c["id"]]), len(sub))


def _ratio(a: int, b: int) -> float:
    return round(a / b, 4) if b else 0.0


def load_module(path: str, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod          # dataclasses need the module registered
    spec.loader.exec_module(mod)
    return mod


def baseline_guard():
    """The frozen v0.1.0 guard (bench/quality/baseline/quality_v010.py)."""
    return load_module(BASELINE, "tokenme_quality_v010")


def current_guard():
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    from tokenme import quality
    return quality


def guard_flags(guard, cases: list, path: str = DEV) -> dict:
    return {c["id"]: not guard.scan_diff(read_diff(c, path))["ok"] for c in cases}


def stub_flags(cases: list, value: bool) -> dict:
    """The always-flag (True) and never-flag (False) instrument stubs."""
    return {c["id"]: value for c in cases}


def instrument_selftest(cases: list, path: str = DEV) -> list:
    """Problems with the evaluator itself; empty when it is sound."""
    problems = []
    old = confusion(cases, guard_flags(baseline_guard(), cases, path))
    got = {k: old[k] for k in AUDIT_V010}
    if got != AUDIT_V010:
        problems.append("v0.1.0 baseline gives %s, the audit recorded %s" % (got, AUDIT_V010))
    always = confusion(cases, stub_flags(cases, True))
    never = confusion(cases, stub_flags(cases, False))
    if (always["recall"], always["fpr"]) != (1.0, 1.0):
        problems.append("always-flag stub scores %s/%s" % (always["recall"], always["fpr"]))
    if (never["recall"], never["fpr"]) != (0.0, 0.0):
        problems.append("never-flag stub scores %s/%s" % (never["recall"], never["fpr"]))
    return problems
