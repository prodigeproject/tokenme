"""Round-2 tasks with bulky output: the prompt names the command, so its full
output reaches the model and an output compressor has something to do.

Written before round 2 ran; fixed seeds; deterministic checks. Not blind:
the TokenMe side wrote them (see PROTOCOL.md).
"""
from __future__ import annotations

import os
import random
import re
import subprocess

from tasks import MODULES, _git, _p, _w


def build_pytest_big(ws):
    _w(ws, "calc.py", "def f(x):\n    return x * 2 if x not in (137, 211, 271) else x * 2 + 1\n")
    tests = ["from calc import f", ""]
    for i in range(300):
        tests.append("def test_double_%03d():\n    assert f(%d) == %d\n" % (i, i, 2 * i))
    _w(ws, "test_calc.py", "\n".join(tests))
    _w(ws, ".answer_key", "test_double_137,test_double_211,test_double_271\n275,423,543\n")


def check_pytest_big(ws, answer):
    names, vals = open(os.path.join(ws, ".answer_key"), encoding="utf-8").read().split()
    ok_n = all(n in answer for n in names.split(","))
    ok_v = all(v in answer for v in vals.split(","))
    extra = set(re.findall(r"test_double_\d{3}", answer)) - set(names.split(","))
    return {"pass": ok_n and ok_v and not extra, "names": ok_n, "values": ok_v,
            "extra": len(extra)}


def build_logstat(ws):
    rnd = random.Random(1010)
    _git(ws, "init", "-q", "-b", "main")
    last = None
    pool = ["src/%s/m%d.py" % (m, k) for m in MODULES for k in range(6)]
    for i in range(60):
        files = rnd.sample(pool, 6)
        if i in (12, 31, 44):
            files.append("config/limits.yaml")
        for f in files:
            _w(ws, f, ("rev %d\n" % i) * (1 + rnd.randint(0, 5)))
        _git(ws, "add", "-A")
        date = "2026-%02d-%02dT09:00:00+0000" % (1 + i // 28, 1 + i % 28)
        subj = "%s: change set %d" % (rnd.choice(MODULES), i)
        _git(ws, "commit", "-q", "-m", subj, "-m", "Body line one.\nBody line two.",
             env={"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date})
        if i == 44:
            last = (subprocess.run(["git", "rev-parse", "HEAD"], cwd=ws, capture_output=True,
                                   text=True).stdout.strip(), subj)
    _w(ws, ".answer_key", "%s\t%s\n" % last)


def check_logstat(ws, answer):
    h, subj = open(os.path.join(ws, ".answer_key"), encoding="utf-8").read().strip().split("\t")
    return {"pass": h[:7] in answer and subj in answer, "hash": h[:7] in answer,
            "subject": subj in answer}


def build_ls_big(ws):
    rnd = random.Random(1111)
    big = []
    for i in range(260):
        n = "rec_%03d.dat" % i
        size = rnd.randint(80001, 99000) if rnd.random() < 0.03 else rnd.randint(1000, 79000)
        if size > 80000:
            big.append(n)
        with open(_p(ws, "data/" + n), "wb") as fh:
            fh.write(b"x" * size)
    _w(ws, ".answer_key", ",".join(sorted(big)) + "\n")


def check_ls_big(ws, answer):
    want = set(open(os.path.join(ws, ".answer_key"), encoding="utf-8").read().strip().split(","))
    got = set(re.findall(r"rec_\d{3}\.dat", answer))
    return {"pass": got == want, "found": len(got & want), "want": len(want),
            "extra": len(got - want)}


def build_rg_big(ws):
    rnd = random.Random(1212)
    sites = []
    for f in range(30):
        lines = []
        for n in range(80):
            r = rnd.random()
            if r < 0.05:
                lines.append("    retry_budget = cfg.retry_budget  # read")
                sites.append(("src/svc_%02d.py" % f, len(lines)))
            elif r < 0.25:
                lines.append("    budget = compute_budget(%d)  # retry not here" % n)
            else:
                lines.append("    x_%d = y_%d + %d" % (n, n, n))
        _w(ws, "src/svc_%02d.py" % f, "\n".join(lines) + "\n")
    _w(ws, ".answer_key", "\n".join("%s:%d" % s for s in sites) + "\n")


def check_rg_big(ws, answer):
    want = open(os.path.join(ws, ".answer_key"), encoding="utf-8").read().split()
    got = {"%s:%s" % g for g in re.findall(r"(src/svc_\d\d\.py):(\d+)", answer.replace("\\", "/"))}
    hit = sum(w in got for w in want)
    return {"pass": hit == len(want) and not (got - set(want)), "found": hit, "want": len(want),
            "false_pos": len(got - set(want))}


TASKS = [
    {"id": "t9_pytest_big", "family": "bulky", "build": build_pytest_big,
     "check": check_pytest_big,
     "prompt": "Run `python -m pytest -v test_calc.py` and tell me exactly which tests fail and "
               "what value f returned in each failing test. Do not edit any file."},
    {"id": "t10_logstat", "family": "bulky", "build": build_logstat, "check": check_logstat,
     "prompt": "Run `git log --stat -60` and, from its output, tell me the most recent commit "
               "that changed config/limits.yaml: its hash and its subject."},
    {"id": "t11_ls_big", "family": "bulky", "build": build_ls_big, "check": check_ls_big,
     "prompt": "Run `ls -la data` and list every file in it larger than 80000 bytes, by name."},
    {"id": "t12_rg_big", "family": "bulky", "build": build_rg_big, "check": check_rg_big,
     "prompt": "Run `rg -n retry_budget src` in Bash and list every match as path:line, one per "
               "line. Use forward slashes in paths. Do not edit files."},
]
