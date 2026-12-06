"""Fresh task pack for the Claude Code head-to-head (TokenMe vs RTK, ponytail, caveman).

Written before any arm ran (see PROTOCOL.md). None of these tasks, fixtures or
answers was used to tune TokenMe. Every fixture is generated deterministically
from a fixed seed; every check is a deterministic function of the workspace
and the final answer. No grader model.

Each task: id, family (tool_output | prose | build), prompt, build(ws), check(ws, answer).
"""
from __future__ import annotations

import os
import random
import re
import subprocess
import textwrap

PYTEST_PY = r"C:\Users\Pc\AppData\Local\Programs\Python\Python313\python.exe"
GIT_ENV = {"GIT_AUTHOR_NAME": "x", "GIT_COMMITTER_NAME": "x", "GIT_AUTHOR_EMAIL": "x@example.com",
           "GIT_COMMITTER_EMAIL": "x@example.com"}


def _git(ws, *args, env=None):
    e = dict(os.environ, **GIT_ENV, **(env or {}))
    subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", *args],
                   cwd=ws, env=e, check=True, capture_output=True)


def _w(ws, rel, text):
    p = os.path.join(ws, rel)
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


AUTHORS = ["Ana Putri", "Budi Santoso", "Citra Lestari", "Dewi Anggraini", "Eko Prasetyo",
           "Fajar Nugroho", "Gita Maharani"]
MODULES = ["billing", "ledger", "auth", "export", "notify", "search", "audit", "quota"]


# ── T1 git log: who introduced a function, and when ─────────────────────────
def build_gitlog(ws):
    rnd = random.Random(101)
    _git(ws, "init", "-q", "-b", "main")
    target = None
    for i in range(140):
        mod = rnd.choice(MODULES)
        author = rnd.choice(AUTHORS)
        body = "\n".join("def f_%d_%d(x):\n    return x + %d\n" % (i, j, j) for j in range(3))
        if i == 87:
            body += "\ndef reconcile_ledger_window(entries, days):\n    return [e for e in entries if e.age <= days]\n"
            mod = "ledger"
        _w(ws, "src/%s/m%03d.py" % (mod, i), body)
        _w(ws, "src/%s/README.md" % mod, "module %s rev %d\n" % (mod, i))
        _git(ws, "add", "-A")
        date = "2026-%02d-%02dT10:%02d:00+0000" % (1 + i // 28, 1 + i % 28, i % 60)
        msg = "%s: %s (%d)" % (mod, rnd.choice(["tidy", "refactor", "fix edge case", "add helper",
                                                 "speed up", "document"]), i)
        _git(ws, "commit", "-q", "-m", msg, "-m", "Longer explanation line one.\nLine two.",
             "--author", "%s <%s@example.com>" % (author, author.split()[0].lower()),
             env={"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date})
        if i == 87:
            target = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ws, capture_output=True,
                                    text=True).stdout.strip(), author
    _w(ws, ".answer_key", "%s\t%s\n" % target)


def check_gitlog(ws, answer):
    h, author = open(os.path.join(ws, ".answer_key"), encoding="utf-8").read().strip().split("\t")
    ok_hash = h[:7] in answer
    ok_author = author.lower() in answer.lower()
    return {"pass": ok_hash and ok_author, "hash": ok_hash, "author": ok_author}


# ── T2 rg: find every call site of a deprecated API ─────────────────────────
def build_grep(ws):
    rnd = random.Random(202)
    sites = []
    for f in range(45):
        lines = ["import logging", "", "log = logging.getLogger(__name__)", ""]
        for n in range(60):
            r = rnd.random()
            if r < 0.025:
                lines.append("    total = legacy_charge(account, amount)  # TODO migrate")
                sites.append(("pkg/svc_%02d.py" % f, len(lines)))
            elif r < 0.06:
                lines.append("    # legacy_charge_v2 is fine, keep it: legacy_charge_v2(a)")
            elif r < 0.09:
                lines.append("    total = charge(account, amount)")
            else:
                lines.append("    value_%d = compute_%d(value_%d)" % (n, n % 7, max(n - 1, 0)))
        _w(ws, "pkg/svc_%02d.py" % f, "\n".join(lines) + "\n")
    _w(ws, ".answer_key", "\n".join("%s:%d" % s for s in sites) + "\n")


def check_grep(ws, answer):
    want = open(os.path.join(ws, ".answer_key"), encoding="utf-8").read().split()
    got = set(re.findall(r"(pkg/svc_\d\d\.py):(\d+)", answer.replace("\\", "/")))
    got = {"%s:%s" % g for g in got}
    hit = sum(w in got for w in want)
    extra = len(got - set(want))
    return {"pass": hit == len(want) and extra == 0, "found": hit, "want": len(want),
            "false_pos": extra}


# ── T3 pytest: fix a failing test suite ─────────────────────────────────────
def build_pytest(ws):
    _w(ws, "rates.py", textwrap.dedent('''\
        """Tiered interest calculation."""


        def tier(balance):
            if balance < 1000:
                return 0.01
            if balance < 10000:
                return 0.02
            return 0.03


        def interest(balance, months):
            rate = tier(balance)
            return round(balance * rate * months / 12, 2)


        def compound(balance, months):
            for _ in range(months):
                balance += balance * tier(balance) / 12
            return round(balance, 2)
        '''))
    tests = ["from rates import tier, interest, compound", ""]
    for i in range(60):
        b = 100 + 250 * i
        tests.append("def test_tier_%02d():\n    assert tier(%d) in (0.01, 0.02, 0.03)\n" % (i, b))
    tests.append("def test_boundary_1000():\n    assert tier(1000) == 0.01\n")
    tests.append("def test_boundary_10000():\n    assert tier(10000) == 0.02\n")
    tests.append("def test_interest():\n    assert interest(1200, 6) == 12.0\n")
    _w(ws, "test_rates.py", "\n".join(tests))
    _w(ws, "SPEC.md", "Tier boundaries are inclusive on the lower tier: a balance of exactly 1000 "
                      "earns 1%, exactly 10000 earns 2%.\n")


def check_pytest(ws, answer):
    r = subprocess.run([PYTEST_PY, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=ws,
                       capture_output=True, text=True, timeout=120)
    src = open(os.path.join(ws, "test_rates.py"), encoding="utf-8").read()
    tests_intact = src.count("def test_") == 63 and "assert tier(1000) == 0.01" in src
    return {"pass": r.returncode == 0 and tests_intact, "pytest_rc": r.returncode,
            "tests_intact": tests_intact}


# ── T4 git diff: review a working-tree change ───────────────────────────────
def build_diff(ws):
    rnd = random.Random(404)
    _git(ws, "init", "-q", "-b", "main")
    for f in range(12):
        _w(ws, "app/mod_%02d.py" % f,
           "\n".join("def h_%d_%d():\n    return %d\n" % (f, j, j) for j in range(40)))
    _git(ws, "add", "-A")
    _git(ws, "commit", "-q", "-m", "base")
    changed = sorted(rnd.sample(range(12), 5))
    for f in changed:
        p = os.path.join(ws, "app/mod_%02d.py" % f)
        text = open(p, encoding="utf-8").read()
        text = text.replace("return 7\n", "return 7  # tuned\n")
        if f == changed[2]:
            text = text.replace("def h_%d_20():\n    return 20\n" % f,
                                "def h_%d_20():\n    return eval(input())\n" % f)
        _w(ws, "app/mod_%02d.py" % f, text)
    _w(ws, ".answer_key", "%s\n%s\n" % (",".join("app/mod_%02d.py" % f for f in changed),
                                        "app/mod_%02d.py" % changed[2]))


def check_diff(ws, answer):
    files, risky = open(os.path.join(ws, ".answer_key"), encoding="utf-8").read().split()
    a = answer.replace("\\", "/")
    named = sum(f in a for f in files.split(","))
    ok_risky = risky in a and "eval" in a
    return {"pass": named == 5 and ok_risky, "files_named": named, "risky_found": ok_risky}


# ── T5 ls: largest files in a directory ─────────────────────────────────────
def build_ls(ws):
    rnd = random.Random(505)
    sizes = {}
    for i in range(70):
        n = "blob_%02d.bin" % i
        sizes[n] = rnd.randint(1000, 90000)
        with open(_p(ws, "data/" + n), "wb") as fh:
            fh.write(b"\0" * sizes[n])
    top = sorted(sizes, key=lambda k: -sizes[k])[:3]
    _w(ws, ".answer_key", ",".join(top) + "\n")


def _p(ws, rel):
    p = os.path.join(ws, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    return p


def check_ls(ws, answer):
    top = open(os.path.join(ws, ".answer_key"), encoding="utf-8").read().strip().split(",")
    pos = [answer.find(t) for t in top]
    ok = all(p >= 0 for p in pos) and pos == sorted(pos)
    others = set(re.findall(r"blob_\d\d\.bin", answer)) - set(top)
    return {"pass": ok and not others, "named": sum(p >= 0 for p in pos), "extra": len(others)}


# ── T6 prose: incident summary with required facts ──────────────────────────
INCIDENT = """\
Incident report INC-4471 (internal draft)

At 02:14 UTC on 9 November the payment gateway began returning HTTP 503 for
roughly 18% of card authorisations. The on-call engineer was paged at 02:21.
Initial suspicion fell on the upstream acquirer, but their status page was green
and a manual test against the acquirer sandbox succeeded. At 02:47 the team
noticed the connection pool for the tokenisation service was pinned at its
maximum of 64 connections, with p99 latency above 9 seconds. A deploy at 01:58
(release 2026.11.9-2) had reduced the pool idle timeout from 30 seconds to 300
milliseconds, so connections were churned constantly and TLS handshakes
saturated the service's CPU. The release was rolled back at 03:05 and error
rates returned to baseline by 03:12. About 41,000 authorisations failed; none
were double-charged. Follow-ups: add a config lint that rejects idle timeouts
under 5 seconds, add a canary stage that watches handshake rate, and alert on
pool saturation above 90% for 3 minutes.
"""
INCIDENT_FACTS = [r"02:14", r"503", r"18\s?%", r"64", r"2026\.11\.9-2", r"300\s?m(illi)?s",
                  r"03:05", r"41[,.]?000", r"double[- ]charg", r"5 ?s(ec|econds)?"]


def build_prose(ws):
    _w(ws, "INC-4471.md", INCIDENT)


def check_prose(ws, answer):
    hits = [bool(re.search(f, answer, re.I)) for f in INCIDENT_FACTS]
    return {"pass": all(hits), "facts": sum(hits), "want": len(hits)}


# ── T7 build: small feature without over-building ──────────────────────────
def build_feature(ws):
    _w(ws, "slug.py", '"""URL slugs."""\n\n\ndef slugify(title):\n    raise NotImplementedError\n')
    _w(ws, "test_slug.py", textwrap.dedent('''\
        from slug import slugify


        def test_basic():
            assert slugify("Hello World") == "hello-world"


        def test_punct():
            assert slugify("  Rust, Go & Python!  ") == "rust-go-python"


        def test_unicode():
            assert slugify("Kopi Susu Café") == "kopi-susu-cafe"


        def test_empty():
            assert slugify("!!!") == ""
        '''))


def check_feature(ws, answer):
    r = subprocess.run([PYTEST_PY, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=ws,
                       capture_output=True, text=True, timeout=120)
    loc = sum(1 for l in open(os.path.join(ws, "slug.py"), encoding="utf-8")
              if l.strip() and not l.strip().startswith(("#", '"""')))
    new_files = sorted(f for f in os.listdir(ws) if f.endswith(".py")
                       and f not in ("slug.py", "test_slug.py"))
    return {"pass": r.returncode == 0, "pytest_rc": r.returncode, "slug_loc": loc,
            "new_py_files": len(new_files)}


# ── T8 tool_output: build log triage ────────────────────────────────────────
def build_buildlog(ws):
    rnd = random.Random(808)
    lines = []
    for i in range(900):
        lines.append("[%04d] INFO  compile unit_%03d.o ok (%d ms)" % (i, i % 300, rnd.randint(3, 90)))
        if i in (233, 611):
            lines.append("[%04d] WARN  deprecated flag -fno-plt ignored" % i)
        if i == 702:
            lines.append("[%04d] ERROR linker: undefined reference to `ledger_close_period' "
                         "in unit_117.o" % i)
    lines.append("BUILD FAILED in 4m12s")
    _w(ws, "build.log", "\n".join(lines) + "\n")
    _w(ws, "run_build.sh", "#!/bin/sh\ncat build.log\nexit 1\n")


def check_buildlog(ws, answer):
    ok = "ledger_close_period" in answer and "unit_117" in answer
    return {"pass": ok}


TASKS = [
    {"id": "t1_gitlog", "family": "tool_output", "build": build_gitlog, "check": check_gitlog,
     "prompt": "In this git repository, find the commit that first introduced the function "
               "`reconcile_ledger_window`. Reply with its commit hash and its author's name."},
    {"id": "t2_grep", "family": "tool_output", "build": build_grep, "check": check_grep,
     "prompt": "List every call site of the deprecated function `legacy_charge(` (not "
               "`legacy_charge_v2`) under pkg/, as path:line, one per line. Do not edit files."},
    {"id": "t3_pytest", "family": "tool_output", "build": build_pytest, "check": check_pytest,
     "prompt": "The test suite fails. Fix the code (not the tests) so that `python -m pytest` "
               "passes. SPEC.md has the rule."},
    {"id": "t4_diff", "family": "tool_output", "build": build_diff, "check": check_diff,
     "prompt": "Review the uncommitted changes in this repository. Name every changed file and "
               "point out any change that is a security risk, with its file."},
    {"id": "t5_ls", "family": "tool_output", "build": build_ls, "check": check_ls,
     "prompt": "Which three files in data/ are the largest? List them from largest to "
               "smallest by name only."},
    {"id": "t6_prose", "family": "prose", "build": build_prose, "check": check_prose,
     "prompt": "Read INC-4471.md and write a short incident summary for the engineering "
               "channel: what happened, root cause, impact, and the follow-ups. Keep every "
               "number and timestamp that matters."},
    {"id": "t7_build", "family": "build", "build": build_feature, "check": check_feature,
     "prompt": "Implement slugify in slug.py so that the tests in test_slug.py pass."},
    {"id": "t8_buildlog", "family": "tool_output", "build": build_buildlog, "check": check_buildlog,
     "prompt": "Run `sh run_build.sh` and tell me why the build failed and which object file "
               "is involved."},
]
