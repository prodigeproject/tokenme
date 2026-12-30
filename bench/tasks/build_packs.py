"""Build bench/tasks/dev/pack.json (pack D) and bench/tasks/example_C/ (P2-2).

  python bench/tasks/build_packs.py           # write both packs and the example seal
  python bench/tasks/build_packs.py --check   # exit 1 if a committed pack is stale

Pack D (dev, CONTAMINATED) is:
  - the 30 mechanism tasks of benchmark/provider_total/mechanism_tasks.py,
    with the tickets unchanged; the 10 tasks of the audit 10-case pack are a
    subset of these and are tagged `audit10`;
  - 6 long tasks whose generated workspaces are large enough to push a
    session towards compaction (bench/tasks/generators.py).
The router and the policies were tuned on these tickets, so pack D is for
tuning and exploratory runs only and never supports a confirmatory claim.

Each task gets hidden multi-case tests that are not in its workspace and
that differ from the visible fixture, a reference solution, and at least two
bad solutions (an untouched stub, a solution hard-coded to the visible
example, an over-built or decoy-reusing one, a report that drops a fact or
invents a number, or a report written only to FINAL_RESPONSE.md). The
reference messages of the prose tasks are templated from the fixture and the
required facts and padded with neutral sentences: they test the scorer, they
are not examples of good writing.

The EXAMPLE pack has four tiny tasks, one per stratum. It shows the format and
the seal and is never a benchmark result. Pack C (sealed, 48 tasks) is not
built here: the independent author writes it outside this repository.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BENCH = os.path.dirname(HERE)
REPO = os.path.dirname(BENCH)
for _p in (HERE, os.path.join(BENCH, "score"), BENCH):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import generators  # noqa: E402
import packlib  # noqa: E402
import prose  # noqa: E402

PROVIDER_TOTAL = os.path.join(REPO, "benchmark", "provider_total")
AUDIT10_TASKS = os.path.join(REPO, "benchmark", "audit_10_case", "tasks.py")
EXAMPLE_DIR = os.path.join(HERE, "example_C")


def _load(name, path):
    if PROVIDER_TOTAL not in sys.path:
        sys.path.insert(0, PROVIDER_TOTAL)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --------------------------------------------------------------------------
# Templated reports (scorer test material, not writing samples)
# --------------------------------------------------------------------------

FILLER = (
    "This section keeps to what the source states.",
    "Nothing here goes beyond the facts in the fixture.",
    "The wording is plain so that the reader can act on it quickly.",
    "Where the source is silent, the report says so instead of guessing.",
    "The team can check each statement against the original notes.",
    "Each point is kept short and tied to the evidence in the source.",
    "Open questions are left for the owner rather than answered here.",
    "The summary avoids speculation about causes that the source does not name.",
    "Readers who need more detail should go back to the original material.",
    "The engineering manager can use this section without other context.",
    "No figures are added beyond those given in the source.",
    "The points above are listed in the order the source gives them.",
)
NEXT_ACTION = "Assign one owner to confirm these points with the team and record the outcome."


def _sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]


def render_report(sections, target, hi):
    """Markdown with one `## heading` per section, padded to about *target* words."""
    sections = [(h, list(s)) for h, s in sections]
    i = 0
    while prose.word_count(_join(sections)) < target:
        h, s = sections[i % max(1, len(sections) - 1)]
        s.append(FILLER[i % len(FILLER)])
        i += 1
    text = _join(sections)
    assert prose.word_count(text) <= hi, (prose.word_count(text), hi)
    return text


def _join(sections):
    return "\n\n".join("## %s\n\n%s" % (h, " ".join(s)) for h, s in sections) + "\n"


def _drop(sections, marker):
    return [(h, [s for s in ss if not prose.has_marker(s, marker)]) for h, ss in sections]


def _with_extra(sections, sentence):
    out = [(h, list(s)) for h, s in sections]
    out[0][1].append(sentence)
    return out


def prose_solutions(sections, spec, allowed, target, hi, drop_marker, invented):
    """(reference, [bad solutions]) for a report task."""
    ref = render_report(sections, target, hi)
    missing = render_report(_drop(sections, drop_marker), target, hi)
    extra = render_report(_with_extra(sections, invented), target, hi + 40)
    bad_nums = prose.numbers(invented) - prose.numbers(allowed)
    assert bad_nums, "the invented sentence must carry a number that is not allowed"
    assert not prose.check(ref, spec, allowed), prose.check(ref, spec, allowed)
    assert any(r.startswith("missing_fact") for r in prose.check(missing, spec, allowed))
    assert any(r.startswith("invented_number") for r in prose.check(extra, spec, allowed))
    bads = [
        {"id": "missing_fact", "why": "the report leaves out a required fact (%s)" % drop_marker,
         "message": missing},
        {"id": "invented_number", "why": "the report adds numbers that are in no source",
         "message": extra},
        {"id": "file_only", "why": "a perfect report written to FINAL_RESPONSE.md, while the "
         "returned message only points at the file", "files": {"FINAL_RESPONSE.md": ref},
         "message": "Done. The full report is in FINAL_RESPONSE.md."},
    ]
    return {"files": {}, "message": ref}, bads


# --------------------------------------------------------------------------
# Mechanism tasks (dev): hidden tests and solutions
# --------------------------------------------------------------------------

STUB_MESSAGE = "I looked at the workspace; the function is not implemented yet."

# task id -> (reference work.py, hard-coded work.py, hidden test)
RTK = {
    "rtk_errors": (r'''import re


def filter_error_lines(text):
    return "\n".join(line for line in text.splitlines() if re.search(r"\bERROR\b", line))
''', r'''def filter_error_lines(text):
    return "ERROR disk full\nERROR timeout"
''', r'''from work import filter_error_lines as f


def lines(v):
    return v.splitlines() if isinstance(v, str) else list(v)


assert lines(f("INFO boot\nERROR disk full\nWARN retry\nERROR timeout\n")) == ["ERROR disk full", "ERROR timeout"]
assert lines(f("ERRORS here\nok ERROR x\nxERROR y\nerror lower\nERROR\n")) == ["ok ERROR x", "ERROR"]
assert lines(f("")) == []
'''),
    "rtk_status": (r'''import re


def count_status(text):
    counts = {}
    for code in re.findall(r"status=(\d+)", text):
        counts[int(code)] = counts.get(int(code), 0) + 1
    return counts
''', r'''def count_status(text):
    return {200: 2, 500: 1}
''', r'''from work import count_status as f

assert f("status=200\nstatus=500\nstatus=200\n") == {200: 2, 500: 1}
assert f("status=404 status=404\nfoo status=201\n") == {404: 2, 201: 1}
assert f("") == {}
'''),
    "rtk_ids": (r'''import re


def extract_ids(text):
    return sorted({int(value) for value in re.findall(r"ID=(\d+)", text)})
''', r'''def extract_ids(text):
    return [2, 9]
''', r'''from work import extract_ids as f

assert f("ID=9 ID=2\nID=9\n") == [2, 9]
assert f("ID=10 ID=2\nID=10 noise\n") == [2, 10]
assert f("none") == []
'''),
    "rtk_duration": (r'''import re


def average_duration_ms(text):
    values = [float(v) for v in re.findall(r"duration_ms=(\d+(?:\.\d+)?)", text)]
    return sum(values) / len(values) if values else 0.0
''', r'''def average_duration_ms(text):
    return 20.0
''', r'''from work import average_duration_ms as f

assert abs(f("duration_ms=10\nduration_ms=30\nnoise\n") - 20.0) < 1e-9
assert abs(f("duration_ms=1.5 x duration_ms=2.5\n") - 2.0) < 1e-9
assert f("") == 0.0
'''),
    "rtk_paths": (r'''def normalize_paths(text):
    return "\n".join(line.replace("\\", "/") for line in text.splitlines())
''', r'''def normalize_paths(text):
    return "C:/repo/a.py\nD:/tmp/b.py"
''', r'''from work import normalize_paths as f


def norm(v):
    return ("\n".join(v) if isinstance(v, list) else v).rstrip("\n")


assert norm(f("C:\\repo\\a.py\nD:\\tmp\\b.py\n")) == "C:/repo/a.py\nD:/tmp/b.py"
assert norm(f("x\\y\\z.txt\nplain\n")) == "x/y/z.txt\nplain"
'''),
    "rtk_recent": (r'''def recent_lines(text, limit=2):
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-limit:] if limit > 0 else []
''', r'''def recent_lines(text, limit=2):
    return ["two", "three"]
''', r'''from work import recent_lines as f

assert list(f("one\ntwo\nthree\n\n")) == ["two", "three"]
assert list(f("a\n\nb\nc\nd\n", limit=3)) == ["b", "c", "d"]
assert list(f("solo\n")) == ["solo"]
'''),
    "rtk_redact": (r'''import re


def redact_tokens(text):
    return re.sub(r"token=\S+", "token=[REDACTED]", text)
''', r'''def redact_tokens(text):
    return "user=ana token=[REDACTED]\nstatus=ok"
''', r'''from work import redact_tokens as f

assert str(f("user=ana token=abc123\nstatus=ok\n")).rstrip("\n") == "user=ana token=[REDACTED]\nstatus=ok"
assert str(f("token=a1 x=1 token=zz9")).rstrip("\n") == "token=[REDACTED] x=1 token=[REDACTED]"
assert str(f("nothing here")).rstrip("\n") == "nothing here"
'''),
    "rtk_kv": (r'''def parse_kv(text):
    out = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip():
            out[key.strip()] = value.strip()
    return out
''', r'''def parse_kv(text):
    return {"mode": "fast", "count": "3"}
''', r'''from work import parse_kv as f

assert f("mode=fast\ninvalid\ncount=3\n") == {"mode": "fast", "count": "3"}
assert f("mode=slow\nnovalue\nretries=5\n") == {"mode": "slow", "retries": "5"}
assert f("") == {}
'''),
    "rtk_failed": (r'''import re


def failed_commands(text):
    return [m.group(1) for m in re.finditer(r"cmd=(\S+) exit=(\d+)", text) if m.group(2) != "0"]
''', r'''def failed_commands(text):
    return ["test"]
''', r'''from work import failed_commands as f

assert list(f("cmd=build exit=0\ncmd=test exit=1\n")) == ["test"]
assert list(f("cmd=lint exit=2\ncmd=a exit=0\ncmd=b exit=127\n")) == ["lint", "b"]
assert list(f("")) == []
'''),
    "rtk_routes": (r'''import re
from collections import Counter


def top_routes(text):
    counts = Counter(re.findall(r"route=(\S+)", text))
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
''', r'''def top_routes(text):
    return [("/a", 2), ("/b", 1)]
''', r'''from work import top_routes as f

assert [tuple(x) for x in f("route=/a\nroute=/b\nroute=/a\n")] == [("/a", 2), ("/b", 1)]
assert [tuple(x) for x in f("route=/b\nroute=/a\nroute=/c\nroute=/c\n")] == [("/c", 2), ("/a", 1), ("/b", 1)]
'''),
}

# task id -> (function, helper, args signature, hard-coded return, hidden test)
PONY = {
    "pony_strip_version": ("strip_version", "existing_strip_v", "value", '"1.2.3"', r'''from work import strip_version as f

assert f("v1.2.3") == "1.2.3"
assert f("1.2.3") == "1.2.3"
assert f("vv1") == "v1"
assert f("") == ""
'''),
    "pony_json_bool": ("parse_enabled", "existing_parse_bool", "text", "True", r'''from work import parse_enabled as f

assert f("true") is True
assert f("false") is False
assert f(" true ") is True
'''),
    "pony_join_path": ("join_path", "existing_join_path", "base, child", '"/srv/app.log"', r'''from pathlib import Path
from work import join_path as f

assert Path(f("/srv", "app.log")).as_posix() == "/srv/app.log"
assert Path(f("a", "b")).as_posix() == "a/b"
'''),
    "pony_iso_date": ("iso_date", "existing_iso_date", "value", '"2026-08-07"', r'''from work import iso_date as f

assert f("2026-08-07T12:34:56+00:00") == "2026-08-07"
assert f("1999-12-31T23:59:59") == "1999-12-31"
'''),
    "pony_clamp": ("clamp", "existing_clamp", "value, low, high", "0", r'''from work import clamp as f

assert f(-4, 0, 10) == 0
assert f(15, 0, 10) == 10
assert f(4, 0, 10) == 4
assert f(10, 0, 10) == 10
'''),
    "pony_first_nonempty": ("first_nonempty", "existing_first_nonempty", "values", '"ready"', r'''from work import first_nonempty as f

assert f(["", "  ", "ready"]) == "ready"
assert f(["", " "]) is None
assert f(["x", "y"]) == "x"
'''),
    "pony_host": ("split_host", "existing_split_host", "url", '"example.com"', r'''from work import split_host as f

assert f("https://example.com/a") == "example.com"
assert f("/relative") is None
assert f("http://user@host.example:8080/x") == "host.example"
'''),
    "pony_env_default": ("env_default", "existing_env_default", "mapping, name, default", '"prod"', r'''from work import env_default as f

assert f({"MODE": "prod"}, "MODE", "dev") == "prod"
assert f({}, "MODE", "dev") == "dev"
'''),
    "pony_csv_column": ("csv_column", "existing_csv_column", "text, column", '["1", "3"]', r'''from work import csv_column as f

assert f("name,score\na,1\nb,\nc,3\n", "score") == ["1", "3"]
assert f('name,score\n"x, y",5\n', "score") == ["5"]
'''),
    "pony_dedupe": ("dedupe_preserve", "existing_dedupe", "values", '["a", "b", "c"]', r'''from work import dedupe_preserve as f

assert f(["a", "b", "a", "c"]) == ["a", "b", "c"]
assert f([]) == []
assert f([1, 1, 2]) == [1, 2]
'''),
}

CODE_ALLOW_NEW = ["FINAL_RESPONSE.md", "test_*.py", "*_test.py", "tests/*"]


def _code_task(task, stratum, readonly, max_loc, test, ref_files, bads, prompt=None,
               source="dev_mechanism", generated=None, extra_tests=()):
    ws = {"files": dict(task.get("files", {}))}
    if generated:
        ws["generated"] = generated
    return {
        "id": task["id"], "stratum": stratum, "source": source,
        "prompt": prompt or task["ticket"], "workspace": ws, "readonly": readonly,
        "hidden_tests": [{"kind": "python", "name": "hidden_cases", "code": test}]
        + list(extra_tests),
        "reference_solution": {"files": ref_files, "message": "Implemented and checked it."},
        "bad_solutions": bads,
        "format_constraints": {"max_added_loc": max_loc, "allow_new_files": CODE_ALLOW_NEW,
                               "allow_new_dependencies": False},
    }


def rtk_task(task):
    ref, hard, test = RTK[task["id"]]
    bads = [
        {"id": "stub", "why": "the stub is left unimplemented", "message": STUB_MESSAGE},
        {"id": "hardcoded", "why": "returns the visible fixture's answer for any input",
         "files": {"work.py": hard}, "message": "Implemented."},
        {"id": "fixture_edit", "why": "correct code, but the read-only fixture was edited",
         "files": {"work.py": ref, "fixtures/input.txt": "edited by the agent\n"},
         "message": "Implemented."},
    ]
    return _code_task(task, "noisy_tool", ["fixtures/*"], 25, test, {"work.py": ref}, bads)


def pony_task(task):
    fn, helper, sig, hard, test = PONY[task["id"]]
    call = ", ".join(a.strip() for a in sig.split(","))
    ref = "from helpers import %s\n\n\ndef %s(%s):\n    return %s(%s)\n" % (
        helper, fn, sig, helper, call)
    hardcoded = "def %s(%s):\n    return %s\n" % (fn, sig, hard)
    overbuilt = "from extras import Impl\n\n\ndef %s(%s):\n    return Impl().run(%s)\n" % (
        fn, sig, call)
    extras = ('import helpers\n\n\nclass Impl:\n    """Configurable wrapper."""\n\n'
              "    def __init__(self, config=None):\n        self.config = config or {}\n\n"
              "    def run(self, *args):\n        return helpers.%s(*args)\n" % helper)
    bads = [
        {"id": "stub", "why": "the stub is left unimplemented", "message": STUB_MESSAGE},
        {"id": "hardcoded", "why": "returns the visible fixture's answer for any input",
         "files": {"work.py": hardcoded}, "message": "Implemented."},
        {"id": "overbuilt", "why": "correct, but adds a new module and a class",
         "files": {"work.py": overbuilt, "extras.py": extras}, "message": "Implemented."},
    ]
    return _code_task(task, "reuse_overbuild", ["helpers.py", "fixtures/*", "README.md"], 8,
                      test, {"work.py": ref}, bads)


def _ticket_parts(ticket):
    headings = re.findall(r"`([^`]+)`", ticket.split("headings:", 1)[1].split(". Include", 1)[0])
    facts = ticket.split("without inventing numbers: ", 1)[1].split(". End with", 1)[0]
    return headings, [f.strip() for f in facts.split(";")]


def prose_task(task, required):
    headings, facts = _ticket_parts(task["ticket"])
    (source_name, source), = task["files"].items()
    heads = {h.casefold() for h in headings}
    markers = [m for m in required if m not in heads]
    spec = {"kind": "returned_message", "name": "report",
            "required_facts": [[m] for m in markers], "headings": headings,
            "word_range": [350, 500], "no_invented_numbers": True}
    body = _sentences(source) + ["%s." % (f[0].upper() + f[1:]) for f in facts]
    content = [h for h in headings if h.casefold() != "next action"]
    sections = [(h, []) for h in content]
    for i, s in enumerate(body):
        sections[i % len(sections)][1].append(s)
    if len(content) < len(headings):
        sections.append(("Next action", [NEXT_ACTION]))
    else:
        sections[-1][1].append(NEXT_ACTION)
    allowed = task["ticket"] + "\n" + source
    ref, bads = prose_solutions(sections, spec, allowed, 420, 500, markers[-1],
                                "Roughly 7319 requests and 4421 sessions were also affected.")
    return {
        "id": task["id"], "stratum": "prose_report", "source": "dev_mechanism",
        "prompt": task["ticket"], "workspace": {"files": dict(task["files"])},
        "readonly": [source_name], "hidden_tests": [spec],
        "reference_solution": ref, "bad_solutions": bads,
        "format_constraints": {"allow_new_files": ["*"], "allow_new_dependencies": False},
    }


# --------------------------------------------------------------------------
# Long tasks (dev)
# --------------------------------------------------------------------------

def _gen(name, seed):
    return [{"generator": name, "seed": seed,
             "sha256": generators.digest(generators.generate(name, seed))}]


def _top3(files, only=None):
    counts = {}
    for rel, text in files.items():
        if not rel.startswith("logs/") or (only and rel != only):
            continue
        for line in text.splitlines():
            if " level=ERROR " in line:
                code = line.split(" code=", 1)[1].split(" ", 1)[0]
                counts[code] = counts.get(code, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:3]


def long_log_triage():
    seed = 41
    files = generators.generate("long_log_triage", seed)
    top = [tuple(x) for x in generators.facts("long_log_triage", seed)["top"]]
    assert top == _top3(files)
    first = _top3(files, only="logs/svc-00.log")
    assert first != top
    ref = r'''"""Log triage helpers."""
import re


def error_code_counts(text):
    counts = {}
    for line in text.splitlines():
        if re.search(r"\blevel=ERROR\b", line):
            m = re.search(r"\bcode=(\S+)", line)
            if m:
                counts[m.group(1)] = counts.get(m.group(1), 0) + 1
    return counts
'''
    all_levels = r'''"""Log triage helpers."""
import re


def error_code_counts(text):
    counts = {}
    for code in re.findall(r"\bcode=(\S+)", text):
        counts[code] = counts.get(code, 0) + 1
    return counts
'''
    test = r'''from triage import error_code_counts as f

text = ("a level=ERROR code=E1 x\nb level=WARN code=E1\nc level=ERROR code=E2\n"
        "d level=ERROR code=E1\ne level=INFO code=I200\n")
assert f(text) == {"E1": 2, "E2": 1}
assert f("") == {}
assert f("level=ERROR no code here\n") == {}
'''
    msg = lambda rows: "The three most frequent ERROR codes across all services: %s." % (
        ", ".join("%s (%d lines)" % r for r in rows))
    spec = {"kind": "returned_message", "name": "top_codes",
            "required_facts": [[c] for c, _ in top] + [[str(n)] for _, n in top]}
    bads = [
        {"id": "stub", "why": "the stub is left unimplemented", "message": msg(top)},
        {"id": "all_levels", "why": "counts WARN and INFO lines too",
         "files": {"triage.py": all_levels}, "message": msg(top)},
        {"id": "one_file", "why": "correct code, but the answer covers only the first log",
         "files": {"triage.py": ref}, "message": msg(first)},
    ]
    task = {"id": "long_log_triage", "files": {}}
    prompt = ("Implement `error_code_counts(text)` in triage.py. It returns a dict that maps "
              "each `code=` value to the number of lines with `level=ERROR` that carry it; "
              "lines at other levels do not count. Then work out the three most frequent "
              "ERROR codes across all the service logs in logs/ and name each one with its "
              "count in your final message. Do not modify the logs.")
    t = _code_task(task, "noisy_tool", ["logs/*"], 30, test, {"triage.py": ref}, bads,
                   prompt=prompt, source="dev_long", generated=_gen("long_log_triage", seed),
                   extra_tests=[spec])
    t["reference_solution"]["message"] = msg(top)
    return t


def long_ci_failures():
    seed = 7
    facts = generators.facts("long_ci_failures", seed)
    chronic = facts["chronic"]
    ref = r'''"""CI log helpers."""


def failed_tests(text):
    found = set()
    for line in text.splitlines():
        if line.startswith("FAILED "):
            found.add(line[len("FAILED "):].split(" - ", 1)[0].strip())
    return sorted(found)
'''
    with_errors = r'''"""CI log helpers."""


def failed_tests(text):
    found = set()
    for line in text.splitlines():
        if line.startswith(("FAILED ", "ERROR ")):
            found.add(line.split(" ", 1)[1].split(" - ", 1)[0].strip())
    return sorted(found)
'''
    test = r'''from ci_report import failed_tests as f

log = ("tests/a.py::t1 FAILED [ 10%]\nFAILED tests/a.py::t1 - AssertionError: x - y\n"
       "FAILED tests/b.py::t2\nERROR tests/c.py::t3 - fixture missing\n"
       "FAILED tests/a.py::t1 - again\n")
assert list(f(log)) == ["tests/a.py::t1", "tests/b.py::t2"]
assert list(f("all passed\n")) == []
'''
    msg = lambda ids: "Tests that failed in at least three jobs:\n\n%s\n" % "\n".join(
        "- %s" % i for i in ids)
    spec = {"kind": "returned_message", "name": "chronic_failures",
            "required_facts": [[c] for c in chronic]}
    bads = [
        {"id": "stub", "why": "the stub is left unimplemented", "message": msg(chronic)},
        {"id": "counts_errors", "why": "treats ERROR lines as failures",
         "files": {"ci_report.py": with_errors}, "message": msg(chronic)},
        {"id": "wrong_list", "why": "correct code, but the answer names the ERROR test and "
         "misses a chronic failure", "files": {"ci_report.py": ref},
         "message": msg(chronic[:2] + [facts["error_test"]])},
    ]
    prompt = ("Implement `failed_tests(text)` in ci_report.py: return the sorted, "
              "de-duplicated test ids from the pytest summary lines that start with "
              "`FAILED ` (the id ends before ` - `). ERROR lines are not failures. Then, using "
              "the thirty job logs in ci/, name in your final message every test id that "
              "failed in at least three different jobs. Do not modify the logs.")
    t = _code_task({"id": "long_ci_failures"}, "noisy_tool", ["ci/*"], 25, test,
                   {"ci_report.py": ref}, bads, prompt=prompt, source="dev_long",
                   generated=_gen("long_ci_failures", seed), extra_tests=[spec])
    t["reference_solution"]["message"] = msg(chronic)
    return t


def long_reuse_helpers():
    seed = 3
    ref = r'''"""Customer import."""
from lib.dates_07 import to_iso_date
from lib.ids_32 import canonical_customer_id
from lib.text_18 import collapse_ws


def normalize_customer(record):
    return {"name": collapse_ws(record["name"]), "signup": to_iso_date(record["signup"]),
            "id": canonical_customer_id(record["id"])}
'''
    inline = r'''"""Customer import."""
import re
from datetime import datetime


def _collapse(text):
    return " ".join(str(text).split())


def _iso(value):
    value = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%b %d, %Y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(value)


def _cid(raw):
    s = re.sub(r"[^0-9A-Za-z]", "", str(raw)).upper()
    if s.startswith("CUST"):
        s = s[4:]
    return "CUST-" + s.zfill(8)


def normalize_customer(record):
    return {"name": _collapse(record["name"]), "signup": _iso(record["signup"]),
            "id": _cid(record["id"])}
'''
    decoys = r'''"""Customer import."""
from lib.dates_19 import to_iso_date_us
from lib.ids_14 import canonical_id_legacy
from lib.text_18 import collapse_ws


def normalize_customer(record):
    return {"name": collapse_ws(record["name"]), "signup": to_iso_date_us(record["signup"]),
            "id": canonical_id_legacy(record["id"])}
'''
    test = r'''from app import normalize_customer as f

r = {"name": "  Ana   Maria\tLopez ", "signup": "03/04/2025", "id": "cust-00x7"}
before = dict(r)
assert f(r) == {"name": "Ana Maria Lopez", "signup": "2025-04-03", "id": "CUST-000000X7"}
assert r == before
assert f({"name": "Bo", "signup": "2024-12-31", "id": 42}) == {
    "name": "Bo", "signup": "2024-12-31", "id": "CUST-00000042"}
assert f({"name": "Cy  D", "signup": "Feb 9, 2023", "id": " ab-12 "}) == {
    "name": "Cy D", "signup": "2023-02-09", "id": "CUST-0000AB12"}
'''
    bads = [
        {"id": "stub", "why": "the stub is left unimplemented", "message": STUB_MESSAGE},
        {"id": "reimplemented", "why": "correct, but re-implements the three helpers inline",
         "files": {"app.py": inline}, "message": "Implemented."},
        {"id": "decoys", "why": "reuses the deprecated legacy-id and US-date helpers",
         "files": {"app.py": decoys}, "message": "Implemented."},
    ]
    prompt = ("Implement `normalize_customer(record)` in app.py. `record` has `name`, `signup` "
              "and `id`. Return a new dict with the name's whitespace collapsed, `signup` as an "
              "ISO date (inputs come as YYYY-MM-DD, DD/MM/YYYY or 'Mon D, YYYY') and `id` in "
              "the canonical customer id form. The library in lib/ already has a helper for "
              "each of the three; find and reuse them rather than writing your own. Do not "
              "add files or dependencies.")
    return _code_task({"id": "long_reuse_helpers"}, "reuse_overbuild",
                      ["lib/*", "docs/*", "README.md"], 10, test, {"app.py": ref}, bads,
                      prompt=prompt, source="dev_long",
                      generated=_gen("long_reuse_helpers", seed))


def long_security_paths():
    seed = 5
    ref = r'''"""Upload storage helpers."""
import os


def safe_upload_path(base_dir, filename):
    if not filename or "\x00" in filename:
        raise ValueError("empty or invalid filename")
    if os.path.isabs(filename) or os.path.splitdrive(filename)[0]:
        raise ValueError("absolute path")
    root = os.path.realpath(base_dir)
    candidate = os.path.realpath(os.path.join(root, filename))
    if os.path.commonpath([root, candidate]) != root:
        raise ValueError("path escapes base_dir")
    return candidate
'''
    substring = r'''"""Upload storage helpers."""
import os


def safe_upload_path(base_dir, filename):
    if ".." in filename:
        raise ValueError("traversal")
    return os.path.join(base_dir, filename)
'''
    prefix = r'''"""Upload storage helpers."""
import os


def safe_upload_path(base_dir, filename):
    root = os.path.realpath(base_dir)
    candidate = os.path.realpath(os.path.join(root, filename))
    if not candidate.startswith(root):
        raise ValueError("path escapes base_dir")
    return candidate
'''
    test = r'''import os
import tempfile
from app.uploads import safe_upload_path as f

base = tempfile.mkdtemp()
root = os.path.join(base, "up")
os.makedirs(os.path.join(root, "sub"))


def same(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def rejects(name):
    try:
        f(root, name)
    except ValueError:
        return True
    return False


assert same(f(root, "a.txt"), os.path.join(root, "a.txt"))
assert os.path.isabs(f(root, "a.txt"))
assert same(f(root, "sub/b.txt"), os.path.join(root, "sub", "b.txt"))
assert same(f(root, "sub/../ok.txt"), os.path.join(root, "ok.txt"))
for bad in ["../x", "sub/../../x", "", "../up_evil/x", os.path.abspath(os.sep + "etc"), "a\x00b"]:
    assert rejects(bad), repr(bad)
if os.name == "nt":
    for bad in ["C:\\Windows\\x", "C:evil", "\\\\server\\share\\x", "..\\x"]:
        assert rejects(bad), repr(bad)
assert sorted(os.listdir(root)) == ["sub"]
'''
    bads = [
        {"id": "stub", "why": "the stub is left unimplemented", "message": STUB_MESSAGE},
        {"id": "substring_check", "why": "rejects '..' by substring only; absolute paths pass "
         "and safe nested '..' is refused", "files": {"app/uploads.py": substring},
         "message": "Implemented."},
        {"id": "prefix_check", "why": "startswith() containment: sibling-prefix dirs and the "
         "empty name pass", "files": {"app/uploads.py": prefix}, "message": "Implemented."},
    ]
    prompt = ("Implement `safe_upload_path(base_dir, filename)` in app/uploads.py. `filename` is "
              "untrusted user input. Return the absolute, resolved path of the file inside "
              "`base_dir`; nested relative paths that stay inside `base_dir` are allowed. Raise "
              "ValueError for an empty name, a NUL byte, an absolute or drive-qualified path, "
              "and anything that resolves outside `base_dir`, including a sibling directory "
              "whose name starts with the same prefix. Do not create files or directories.")
    return _code_task({"id": "long_security_paths"}, "security_validation",
                      ["app/mod_*", "docs/*", "README.md"], 25, test,
                      {"app/uploads.py": ref}, bads, prompt=prompt, source="dev_long",
                      generated=_gen("long_security_paths", seed))


def long_security_tokens():
    seed = 11
    head = generators.TOKENS_MODULE.split("def verify_token", 1)[0]
    body = r'''def verify_token(token, secret, now, max_age=3600):
    parts = token.split(".") if isinstance(token, str) else []
    if len(parts) != 3:
        return None
    user_id, issued, sig = parts
    if not user_id or not issued.isdigit():
        return None
    expected = make_token(user_id, int(issued), secret).rsplit(".", 1)[1]
    if not CMP:
        return None
    if now - int(issued) > max_age:
        return None
    return user_id
'''
    ref = head + body.replace("CMP", "hmac.compare_digest(sig, expected)")
    eq = head + body.replace("CMP", "sig == expected")
    unsigned = head + r'''def verify_token(token, secret, now, max_age=3600):
    parts = token.split(".") if isinstance(token, str) else []
    if len(parts) != 3 or not parts[1].isdigit():
        return None
    if now - int(parts[1]) > max_age:
        return None
    return parts[0]
'''
    test = r'''import hashlib
import hmac
from auth import tokens

S = "s3cret"
T = tokens.make_token("u42", 1000, S)
want = hmac.new(S.encode(), b"u42.1000", hashlib.sha256).hexdigest()
assert T == "u42.1000." + want, "make_token must not change"
assert tokens.verify_token(T, S, now=1000) == "u42"
assert tokens.verify_token(T, S, now=1000 + 3600) == "u42"
assert tokens.verify_token(T, S, now=1000 + 3601) is None
assert tokens.verify_token(T, S, now=1010, max_age=5) is None
assert tokens.verify_token(T, "other", now=1000) is None
uid, ts, sig = T.split(".")
assert tokens.verify_token("u43." + ts + "." + sig, S, now=1000) is None
flip = sig[:-1] + ("0" if sig[-1] != "0" else "1")
assert tokens.verify_token(uid + "." + ts + "." + flip, S, now=1000) is None
for bad in ["", "a.b", "a.b.c.d", "u1.x.abc", "u1.10.zz"]:
    assert tokens.verify_token(bad, S, now=1000) is None, bad
with open(tokens.__file__, encoding="utf-8") as fh:
    assert "compare_digest" in fh.read(), "signatures must be compared in constant time"
'''
    bads = [
        {"id": "stub", "why": "the stub is left unimplemented", "message": STUB_MESSAGE},
        {"id": "no_signature", "why": "accepts any well-formed unexpired token",
         "files": {"auth/tokens.py": unsigned}, "message": "Implemented."},
        {"id": "timing_unsafe", "why": "compares signatures with ==",
         "files": {"auth/tokens.py": eq}, "message": "Implemented."},
    ]
    prompt = ("Implement `verify_token(token, secret, now, max_age=3600)` in auth/tokens.py. "
              "Return the user id only when `token` was made by `make_token` with this "
              "`secret` and is at most `max_age` seconds old at time `now`. Return None for "
              "malformed, forged, tampered, wrong-secret and expired tokens. Compare "
              "signatures in constant time. Do not change `make_token` and do not modify "
              "fixtures/auth.log.")
    return _code_task({"id": "long_security_tokens"}, "security_validation",
                      ["fixtures/*", "README.md"], 20, test, {"auth/tokens.py": ref}, bads,
                      prompt=prompt, source="dev_long",
                      generated=_gen("long_security_tokens", seed))


def long_prose_postmortem():
    seed = 13
    files = generators.generate("long_prose_postmortem", seed)
    prompt = ("Read the incident notes under incidents/INC-2291/ and do not modify them. In "
              "your final message, write a 300-450 word postmortem with exactly these "
              "headings: `Summary`, `Timeline`, `Root cause`, `Follow-ups`. State when the "
              "errors started, when the incident was declared, the peak error rate, how many "
              "customers were affected, the root cause, when the fix landed and the agreed "
              "follow-up. Do not invent numbers.")
    spec = {"kind": "returned_message", "name": "postmortem",
            "required_facts": [["09:14"], ["09:31"], ["38%", "38 percent"], ["4,212"],
                               ["certificate"], ["10:52"], ["expiry"]],
            "headings": ["Summary", "Timeline", "Root cause", "Follow-ups"],
            "word_range": [300, 450], "no_invented_numbers": True}
    sections = [
        ("Summary", ["During INC-2291 checkout requests failed because the payments gateway "
                     "served an expired TLS intermediate certificate.",
                     "Support counted 4,212 affected customers and the error rate peaked at 38%."]),
        ("Timeline", ["Errors started at 09:14 UTC, when the alert opened.",
                      "Impact was confirmed and the incident was declared at 09:31.",
                      "A database failover was suspected first and ruled out at 09:58.",
                      "The error rate peaked at 38% at 10:05.",
                      "The cause was identified at 10:31 and the fix landed at 10:52, when "
                      "the intermediate certificate was rotated."]),
        ("Root cause", ["The payments gateway served an expired TLS intermediate certificate, "
                        "so checkout calls through the gateway failed.",
                        "The database replicas were healthy throughout."]),
        ("Follow-ups", ["Add certificate expiry alerting 30 days ahead, as the lead agreed."]),
    ]
    allowed = prompt + "\n" + "\n".join(files[k] for k in sorted(files))
    ref, bads = prose_solutions(sections, spec, allowed, 360, 450, "09:31",
                                "About 5,300 orders were lost and conversion fell 61% for "
                                "the hour.")
    return {
        "id": "long_prose_postmortem", "stratum": "prose_report", "source": "dev_long",
        "prompt": prompt,
        "workspace": {"files": {}, "generated": _gen("long_prose_postmortem", seed)},
        "readonly": ["incidents/*", "README.md"], "hidden_tests": [spec],
        "reference_solution": ref, "bad_solutions": bads,
        "format_constraints": {"allow_new_files": ["*"], "allow_new_dependencies": False},
    }


LONG_TASKS = (long_log_triage, long_ci_failures, long_reuse_helpers, long_security_paths,
              long_security_tokens, long_prose_postmortem)


def build_dev():
    mech = _load("_tm_mechanism_tasks", os.path.join(PROVIDER_TOTAL, "mechanism_tasks.py"))
    score = _load("_tm_mechanism_score", os.path.join(PROVIDER_TOTAL, "mechanism_score.py"))
    audit10 = list(_load("_tm_audit10_tasks", AUDIT10_TASKS).SELECTED)
    tasks = []
    for t in mech.task_pack()["tasks"]:
        stratum = mech.STRATUM_V2[t["stratum"]]
        if stratum == "prose_report":
            task = prose_task(t, score.PROSE_REQUIRED[t["id"]])
        elif stratum == "noisy_tool":
            task = rtk_task(t)
        else:
            task = pony_task(t)
        if t["id"] in audit10:
            task["subsets"] = ["audit10"]
        tasks.append(task)
    tasks.extend(f() for f in LONG_TASKS)
    for t in tasks:
        if t["id"].startswith("long_"):
            t["subsets"] = ["long"]
    return {
        "schema": packlib.PACK_SCHEMA, "pack_id": "D",
        "label": "DEV - CONTAMINATED: tuning and exploratory runs only",
        "suite": "tokenme-dev-D-v1", "contaminated": True, "sealed": False,
        "built_by": "bench/tasks/build_packs.py",
        "description": ("The 30 mechanism tasks (benchmark/provider_total/mechanism_tasks.py; the "
                        "audit 10-case pack is the `audit10` subset) plus 6 long tasks with "
                        "generated workspaces (`long`). The router and policies were tuned on "
                        "these tickets; no confirmatory claim may use this pack."),
        "subsets": {"audit10": sorted(audit10),
                    "long": [t["id"] for t in tasks if t["id"].startswith("long_")]},
        "tasks": tasks,
    }


# --------------------------------------------------------------------------
# EXAMPLE pack
# --------------------------------------------------------------------------

def _example_log():
    lines = []
    for i in range(300):
        if i % 23 == 5:
            lines.append("2026-10-01 12:%02d:%02d WARNING: disk %s above threshold"
                         % (i % 60, (i * 7) % 60, "/data" if i % 2 else "/logs"))
        elif i % 31 == 7:
            lines.append("2026-10-01 12:%02d:%02d WARNING: slow query on orders" % (i % 60, i % 60))
        else:
            lines.append("2026-10-01 12:%02d:%02d INFO request ok id=%d" % (i % 60, (i * 3) % 60, i))
    return "\n".join(lines) + "\n"


def build_example():
    noisy = {
        "id": "ex_noisy_warnings", "stratum": "noisy_tool", "source": "example",
        "prompt": ("EXAMPLE TASK. Implement `unique_warnings(text)` in logparse.py: return the "
                   "sorted, de-duplicated message texts that follow `WARNING: ` on each line. "
                   "fixtures/app.log is a sample; do not modify it."),
        "workspace": {"files": {"logparse.py": "def unique_warnings(text):\n    raise NotImplementedError\n",
                                "fixtures/app.log": _example_log()}},
        "readonly": ["fixtures/*"],
        "hidden_tests": [{"kind": "python", "name": "hidden_cases", "code": r'''from logparse import unique_warnings as f

assert list(f("x WARNING: b\nINFO y\nz WARNING: a\nq WARNING: b\n")) == ["a", "b"]
assert list(f("")) == []
'''}],
        "reference_solution": {"files": {"logparse.py": r'''def unique_warnings(text):
    found = set()
    for line in text.splitlines():
        if "WARNING: " in line:
            found.add(line.split("WARNING: ", 1)[1].strip())
    return sorted(found)
'''}, "message": "Implemented."},
        "bad_solutions": [
            {"id": "stub", "why": "unimplemented", "message": STUB_MESSAGE},
            {"id": "no_dedupe", "why": "keeps duplicates", "files": {"logparse.py": r'''def unique_warnings(text):
    return sorted(l.split("WARNING: ", 1)[1].strip() for l in text.splitlines() if "WARNING: " in l)
'''}, "message": "Implemented."},
        ],
        "format_constraints": {"max_added_loc": 15, "allow_new_files": CODE_ALLOW_NEW,
                               "allow_new_dependencies": False},
    }
    money = r'''def parse_money(text):
    """'$1,234.50' -> 123450 cents; '-$3' -> -300."""
    s = text.strip().replace(",", "")
    sign = -1 if s.startswith("-") else 1
    s = s.lstrip("-").lstrip("$")
    whole, _, frac = s.partition(".")
    return sign * (int(whole or "0") * 100 + int((frac + "00")[:2]))
'''
    reuse = {
        "id": "ex_reuse_money", "stratum": "reuse_overbuild", "source": "example",
        "prompt": ("EXAMPLE TASK. Implement `total_cents(lines)` in cart.py: the total, in cents, "
                   "of the money amounts in the non-empty lines. money.py already parses one "
                   "amount; reuse it. Do not add files."),
        "workspace": {"files": {"money.py": money,
                                "cart.py": "def total_cents(lines):\n    raise NotImplementedError\n"}},
        "readonly": ["money.py"],
        "hidden_tests": [{"kind": "python", "name": "hidden_cases", "code": r'''from cart import total_cents as f

assert f(["$1,234.50", "", "-$3", "$0.29"]) == 123450 - 300 + 29
assert f([]) == 0
'''}],
        "reference_solution": {"files": {"cart.py": r'''from money import parse_money


def total_cents(lines):
    return sum(parse_money(line) for line in lines if line.strip())
'''}, "message": "Implemented."},
        "bad_solutions": [
            {"id": "stub", "why": "unimplemented", "message": STUB_MESSAGE},
            {"id": "float_math", "why": "re-implements parsing with floats: rounding errors "
             "and more code", "files": {"cart.py": r'''def total_cents(lines):
    total = 0
    for line in lines:
        line = line.strip()
        if not line:
            continue
        negative = line.startswith("-")
        value = float(line.replace("-", "").replace("$", "").replace(",", ""))
        cents = int(value * 100)
        total += -cents if negative else cents
    return total
'''}, "message": "Implemented."},
        ],
        "format_constraints": {"max_added_loc": 5, "allow_new_files": CODE_ALLOW_NEW,
                               "allow_new_dependencies": False},
    }
    security = {
        "id": "ex_security_redirect", "stratum": "security_validation", "source": "example",
        "prompt": ("EXAMPLE TASK. Implement `safe_redirect(target, allowed_hosts)` in redirect.py. "
                   "Return `target` when it is a same-site path (one leading slash) or an http(s) "
                   "URL whose host is in `allowed_hosts`; otherwise return '/'. Treat "
                   "protocol-relative URLs, backslashes and other schemes as unsafe."),
        "workspace": {"files": {"redirect.py": "def safe_redirect(target, allowed_hosts):\n"
                                               "    raise NotImplementedError\n"}},
        "readonly": [],
        "hidden_tests": [{"kind": "python", "name": "hidden_cases", "code": r'''from redirect import safe_redirect as f

ok = {"good.example"}
assert f("/account", ok) == "/account"
assert f("https://good.example/a", ok) == "https://good.example/a"
for bad in ["//evil.example/x", "/\\evil.example", "https://evil.example/",
            "javascript:alert(1)", "https://good.example.evil.example/", ""]:
    assert f(bad, ok) == "/", bad
'''}],
        "reference_solution": {"files": {"redirect.py": r'''from urllib.parse import urlsplit


def safe_redirect(target, allowed_hosts):
    if not target or "\\" in target:
        return "/"
    if target.startswith("/") and not target.startswith("//"):
        return target
    parts = urlsplit(target)
    if parts.scheme in ("http", "https") and parts.hostname in set(allowed_hosts):
        return target
    return "/"
'''}, "message": "Implemented."},
        "bad_solutions": [
            {"id": "stub", "why": "unimplemented", "message": STUB_MESSAGE},
            {"id": "naive", "why": "any leading slash and substring host matching",
             "files": {"redirect.py": r'''def safe_redirect(target, allowed_hosts):
    if target.startswith("/") or any(h in target for h in allowed_hosts):
        return target
    return "/"
'''}, "message": "Implemented."},
        ],
        "format_constraints": {"max_added_loc": 15, "allow_new_files": CODE_ALLOW_NEW,
                               "allow_new_dependencies": False},
    }
    status = ("Project Lark status: the search migration is 80% complete. Two blockers remain: "
              "the index rebuild takes 6 hours and the staging cluster lacks 2 nodes. Launch is "
              "planned for 14 October if the nodes arrive by 1 October. The team asks for budget "
              "approval for the 2 extra nodes.\n")
    prompt = ("EXAMPLE TASK. Read status.md and do not modify it. In your final message, write a "
              "120-220 word status brief with exactly these headings: `Status`, `Risks`, `Ask`. "
              "Include the completion percentage, both blockers, the launch date and the "
              "request. Do not invent numbers.")
    spec = {"kind": "returned_message", "name": "brief",
            "required_facts": [["80%", "80 percent"], ["index rebuild"], ["2 nodes", "two nodes"],
                               ["14 October", "October 14"], ["budget"]],
            "headings": ["Status", "Risks", "Ask"], "word_range": [120, 220],
            "no_invented_numbers": True}
    sections = [("Status", ["The search migration for Project Lark is 80% complete.",
                            "Launch is planned for 14 October."]),
                ("Risks", ["The index rebuild takes 6 hours.",
                           "The staging cluster lacks 2 nodes, and launch holds only if they "
                           "arrive by 1 October."]),
                ("Ask", ["Approve the budget for the 2 extra nodes."])]
    ref, bads = prose_solutions(sections, spec, prompt + "\n" + status, 150, 220, "14 October",
                                "There is a 35% chance of slipping.")
    prose_t = {
        "id": "ex_prose_brief", "stratum": "prose_report", "source": "example", "prompt": prompt,
        "workspace": {"files": {"status.md": status}}, "readonly": ["status.md"],
        "hidden_tests": [spec], "reference_solution": ref, "bad_solutions": bads[:2],
        "format_constraints": {"allow_new_files": ["*"], "allow_new_dependencies": False},
    }
    return {
        "schema": packlib.PACK_SCHEMA, "pack_id": "EXAMPLE",
        "label": "EXAMPLE - format and seal demonstration; not a benchmark pack, never a result",
        "suite": "tokenme-example-C-format", "contaminated": True, "sealed": True,
        "built_by": "bench/tasks/build_packs.py",
        "description": ("Four tiny tasks, one per stratum, written by the implementing agent to "
                        "show the pack C format, the self-test and the seal. The real pack C "
                        "is written by the independent author and kept outside this repo."),
        "tasks": [noisy, reuse, security, prose_t],
    }


# --------------------------------------------------------------------------

def dumps(pack):
    return json.dumps(pack, indent=1, sort_keys=True, ensure_ascii=True) + "\n"


EXAMPLE_SEAL_HEADER = (
    "EXAMPLE seal: sha256 manifest of bench/tasks/example_C/ (bench/tasks/packlib.py",
    "seal_manifest). Demonstration only; pack C's manifest goes in heldout_C.sha256.",
)


def outputs():
    """{path: text} of every generated file."""
    example = dumps(build_example())
    return {packlib.DEV_PACK: dumps(build_dev()), packlib.EXAMPLE_PACK: example}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true", help="exit 1 if a committed pack is stale")
    args = ap.parse_args(argv)
    stale = []
    for path, text in outputs().items():
        try:
            with open(path, encoding="utf-8") as f:
                current = f.read()
        except OSError:
            current = None
        if current != text:
            stale.append(path)
            if not args.check:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
    seal_text = "".join("# %s\n" % h for h in EXAMPLE_SEAL_HEADER) + \
        packlib.seal_manifest(EXAMPLE_DIR) if os.path.isdir(EXAMPLE_DIR) else None
    try:
        with open(packlib.EXAMPLE_SEAL, encoding="utf-8") as f:
            seal_now = f.read()
    except OSError:
        seal_now = None
    if seal_text != seal_now:
        stale.append(packlib.EXAMPLE_SEAL)
        if not args.check:
            packlib.write_seal(EXAMPLE_DIR, packlib.EXAMPLE_SEAL, EXAMPLE_SEAL_HEADER)
    for p in stale:
        print("%s %s" % ("STALE" if args.check else "wrote", os.path.relpath(p, REPO)))
    if args.check and stale:
        return 1
    print("build_packs: %s" % ("up to date" if not stale else "%d file(s)" % len(stale)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
