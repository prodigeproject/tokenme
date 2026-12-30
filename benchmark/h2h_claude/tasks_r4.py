"""Round-4 task pack: bulky real-tool output, written blind.

Written before any arm ran, without reading any compressor's source. Each
prompt names the exact command so its whole output reaches the model; each
question needs facts from across that output. Fixtures come from fixed seeds
(no network, no clock); checks are deterministic functions of the workspace
answer key and the final answer text. Paths are compared after turning
backslashes into forward slashes.
"""
from __future__ import annotations

import os
import random
import re

from tasks import MODULES, _git, _w

FIXED_DATE = "2026-03-14T12:00:00+0000"


def _key(ws):
    return open(os.path.join(ws, ".answer_key"), encoding="utf-8").read()


def _norm(answer):
    return answer.replace("\\", "/")


# ── r4_diff_big: which files changed the value of MAX_RETRY_WINDOW ──────────
def _diff_path(mod, k):
    return "services/%s/handler_%d.py" % (mod, k)


def _diff_render(mod, k, const_at, usage_at, factors, fields, consts, doc):
    out = ['"""%s"""' % doc, "", "import logging", "", "log = logging.getLogger(__name__)", ""]
    for j in range(25):
        if j == const_at:
            out += ["", "MAX_RETRY_WINDOW = %d" % consts[0],
                    "MAX_RETRY_WINDOW_MS = %d" % consts[1],
                    "RETRY_BACKOFF = %d" % consts[2]]
        out += ["", "", "def step_%d_%d(payload):" % (k, j),
                "    value = payload.get(\"%s\", %d)" % (fields[j], j)]
        if j == usage_at:
            out.append("    value = min(value, MAX_RETRY_WINDOW)")
        out.append("    log.debug(\"%s.step_%d_%d value=%%s\", value)" % (mod, k, j))
        out.append("    return value * %d" % factors[j])
    return "\n".join(out) + "\n"


def build_diff_big(ws):
    rnd = random.Random(4401)
    _git(ws, "init", "-q", "-b", "main")
    _git(ws, "config", "core.autocrlf", "false")
    files = sorted((_diff_path(m, k), m, k) for m in MODULES for k in range(5))
    specs = {}
    for path, mod, k in files:
        specs[path] = {
            "mod": mod, "k": k,
            "const_at": rnd.randint(4, 20), "usage_at": rnd.randint(0, 24),
            "factors": [rnd.randint(2, 9) for _ in range(25)],
            "fields": ["field_%d" % j for j in range(25)],
            "consts": [30, 30000, 2],
            "doc": "Request handlers for %s, shard %d." % (mod, k),
        }
    for path, s in specs.items():
        _w(ws, path, _diff_render(s["mod"], s["k"], s["const_at"], s["usage_at"], s["factors"],
                                  s["fields"], s["consts"], s["doc"]))
    _git(ws, "add", "-A")
    _git(ws, "commit", "-q", "-m", "base", env={"GIT_AUTHOR_DATE": FIXED_DATE,
                                                 "GIT_COMMITTER_DATE": FIXED_DATE})
    paths = [f[0] for f in files]
    targets = sorted(rnd.sample(paths[:25], 4) + rnd.sample(paths[25:], 3))
    others = [p for p in paths if p not in targets]
    ms_changed = set(rnd.sample(others, 6))
    backoff_changed = set(rnd.sample(paths, 8))
    for path, s in specs.items():
        for j in rnd.sample(range(25), 5):
            s["factors"][j] = s["factors"][j] + rnd.randint(1, 5)
        for j in rnd.sample(range(25), 2):
            s["fields"][j] = "field_%d_v2" % j
        if rnd.random() < 0.5:
            s["doc"] = "Request handlers for %s, shard %d (reviewed)." % (s["mod"], s["k"])
        if path in targets:
            s["consts"][0] = rnd.choice([20, 40, 45, 60, 90])
        if path in ms_changed:
            s["consts"][1] = rnd.choice([15000, 45000, 60000])
        if path in backoff_changed:
            s["consts"][2] = rnd.choice([3, 4])
        _w(ws, path, _diff_render(s["mod"], s["k"], s["const_at"], s["usage_at"], s["factors"],
                                  s["fields"], s["consts"], s["doc"]))
    _w(ws, ".answer_key", "\n".join(targets) + "\n")


def check_diff_big(ws, answer):
    want = set(_key(ws).split())
    got = set(re.findall(r"services/[a-z]+/handler_\d+\.py", _norm(answer)))
    hit = len(got & want)
    extra = len(got - want)
    return {"pass": hit == len(want) and extra == 0, "found": hit, "want": len(want),
            "false_pos": extra}


# ── r4_mypy: every [arg-type] error ─────────────────────────────────────────
MYPY_MODULES = MODULES + ["cache", "router", "schema", "worker"]
_MYPY_KINDS = [
    ("arg-type", ["def e_{i}() -> int:", "    return _takes_int(\"v{i}\")"], 1),
    ("arg-type", ["def e_{i}() -> str:", "    return _takes_str({i})"], 1),
    ("return-value", ["def e_{i}() -> int:", "    return \"r{i}\""], 1),
    ("assignment", ["def e_{i}() -> None:", "    v: int = \"a{i}\"", "    print(v)"], 1),
    ("attr-defined", ["def e_{i}() -> None:", "    print(\"x\".no_such_{i}())"], 1),
    ("call-arg", ["def e_{i}() -> int:", "    return _takes_int({i}, {i})"], 1),
    ("operator", ["def e_{i}() -> None:", "    print(\"a\" - {i})"], 1),
    ("union-attr", ["def e_{i}(x: Optional[str]) -> None:", "    print(x.upper())"], 1),
    ("index", ["def e_{i}() -> None:", "    v = {i}", "    print(v[0])"], 2),
    ("name-defined", ["def e_{i}() -> None:", "    print(missing_{i})"], 1),
    (None, ["def ok_{i}(x: int) -> int:", "    return x + {i}"], None),
]


def build_mypy(ws):
    rnd = random.Random(4402)
    _w(ws, "mypy.ini", "[mypy]\n")
    _w(ws, "pkg/__init__.py", "")
    want = []
    weights = [3, 2, 3, 3, 3, 3, 3, 3, 3, 3, 4]
    for mod in MYPY_MODULES:
        lines = ['"""%s module."""' % mod, "from typing import Optional", "", "",
                 "def _takes_int(x: int) -> int:", "    return x", "", "",
                 "def _takes_str(s: str) -> str:", "    return s"]
        for i in range(rnd.randint(12, 16)):
            code, tmpl, off = rnd.choices(_MYPY_KINDS, weights=weights)[0]
            lines += ["", ""]
            start = len(lines) + 1
            lines += [t.format(i=i) for t in tmpl]
            if code == "arg-type":
                want.append("pkg/%s.py:%d" % (mod, start + off))
        _w(ws, "pkg/%s.py" % mod, "\n".join(lines) + "\n")
    _w(ws, ".answer_key", "\n".join(want) + "\n")


def check_mypy(ws, answer):
    want = {w.split("/", 1)[1] for w in _key(ws).split()}
    got = {"%s.py:%s" % g for g in re.findall(r"\b([a-z_]+)\.py:(\d+)", _norm(answer))
           if g[0] != "__init__"}
    hit = len(got & want)
    extra = len(got - want)
    return {"pass": hit == len(want) and extra == 0, "found": hit, "want": len(want),
            "false_pos": extra}


# ── r4_ruff: every F841 location plus the total ─────────────────────────────
RUFF_MODULES = ["ingest", "pricing", "reports", "sessions", "tokens", "uploads", "webhooks",
                "accounts", "alerts", "catalog", "invoices"]
_RUFF_KINDS = [
    ("F841", ["def u_{i}(x):", "    tmp_{i} = x * 2", "    return x"], (1, 5)),
    ("F841", ["def u_{i}(x):", "    if x:", "        tmp_{i} = x + 1", "    return x"], (2, 9)),
    ("E711", ["def c_{i}(x):", "    if x == None:", "        return 1", "    return 0"], None),
    ("E712", ["def c_{i}(x):", "    if x == True:", "        return 1", "    return 0"], None),
    ("F541", ["def s_{i}():", "    return f\"static-{i}\""], None),
    ("E731", ["h_{i} = lambda v: v + {i}"], None),
    ("E701", ["def m_{i}(x):", "    if x: return {i}", "    return 0"], None),
    ("E741", ["def a_{i}():", "    l = {i}", "    return l"], None),
    (None, ["def ok_{i}(x):", "    return x + {i}"], None),
]
_RUFF_IMPORTS = ["os", "re", "sys", "json", "math", "shutil", "itertools", "functools"]


def build_ruff(ws):
    rnd = random.Random(4403)
    _w(ws, "ruff.toml", "line-length = 100\n")
    _w(ws, "pkg/__init__.py", "")
    want, total = [], 0
    weights = [3, 2, 3, 2, 3, 2, 2, 2, 4]
    for mod in RUFF_MODULES:
        imports = sorted(rnd.sample(_RUFF_IMPORTS, rnd.randint(1, 3)))
        lines = ['"""%s helpers."""' % mod] + ["import %s" % m for m in imports]
        total += len(imports)
        for i in range(rnd.randint(9, 13)):
            code, tmpl, pos = rnd.choices(_RUFF_KINDS, weights=weights)[0]
            lines += ["", ""]
            start = len(lines) + 1
            lines += [t.replace("{i}", str(i)) for t in tmpl]
            if code:
                total += 1
            if code == "F841":
                want.append("pkg/%s.py:%d:%d" % (mod, start + pos[0], pos[1]))
        _w(ws, "pkg/%s.py" % mod, "\n".join(lines) + "\n")
    _w(ws, ".answer_key", "%d\n%s\n" % (total, "\n".join(want)))


def check_ruff(ws, answer):
    parts = _key(ws).split()
    total, want = parts[0], {w.split("/", 1)[1] for w in parts[1:]}
    a = _norm(answer)
    got = {"%s.py:%s:%s" % g for g in re.findall(r"\b([a-z_]+)\.py:(\d+):(\d+)", a)}
    hit = len(got & want)
    extra = len(got - want)
    m = re.findall(r"TOTAL\W{0,6}(\d+)", a, re.I)
    ok_total = bool(m) and m[-1] == total
    return {"pass": hit == len(want) and extra == 0 and ok_total, "found": hit,
            "want": len(want), "false_pos": extra, "total_ok": ok_total}


# ── r4_pytest_fail: 250 parametrised tests, 4 failures ──────────────────────
def _batch_checksum(n):
    total = 0
    for i in range(10 + n % 40):
        total += (i * i * 31 + n * 7) % 9973
    return total


def build_pytest_fail(ws):
    rnd = random.Random(4404)
    bad = sorted(rnd.sample(range(20, 240), 4))
    codes = sorted(n * 7919 % 10007 for n in bad)
    _w(ws, "pytest.ini", "[pytest]\n")
    _w(ws, "batch_ledger.py", '''\
"""Batch checksums for the nightly ledger close."""


def _rows(n):
    return 10 + n %% 40


def _adjust(n):
    if n * 7919 %% 10007 in %s:
        return 1 + n %% 9
    return 0


def checksum(n):
    total = 0
    for i in range(_rows(n)):
        total += (i * i * 31 + n * 7) %% 9973
    return total + _adjust(n)
''' % (tuple(codes),))
    _w(ws, "test_batches.py", '''\
"""Nightly ledger batch verification."""
import pytest

from batch_ledger import checksum


def _reference(n):
    total = 0
    for i in range(10 + n % 40):
        total += (i * i * 31 + n * 7) % 9973
    return total


def _verify_batch(n):
    rows = 10 + n % 40
    header = {"batch": n, "rows": rows, "currency": "IDR", "source": "nightly-close"}
    assert header["rows"] >= 10, "batch %d has too few rows" % n
    assert header["currency"] in ("IDR", "USD", "SGD"), "bad currency"
    weights = [(i * i * 31) % 9973 for i in range(rows)]
    assert len(weights) == rows, "weight table length mismatch"
    offsets = [(n * 7) % 9973 for _ in range(rows)]
    assert all(o >= 0 for o in offsets), "negative offset"
    running = []
    acc = 0
    for w, o in zip(weights, offsets):
        acc += (w + o) % 9973
        running.append(acc)
    assert running == sorted(running), "running total must be monotonic"
    if rows > 30:
        tail = running[-5:]
        assert tail[-1] >= tail[0], "tail shrank"
    else:
        head = running[:5]
        assert head[0] <= head[-1], "head shrank"
    trailer = {"batch": n, "count": rows, "closing": running[-1]}
    assert trailer["count"] == header["rows"], "row count drift"
    want = _reference(n)
    assert want == trailer["closing"], "reference drift"
    got = checksum(n)
    assert got == want, f"batch {n}: checksum {got} != expected {want}"
    return got


@pytest.mark.parametrize("n", range(250))
def test_batch(n):
    period = "2026-%02d" % (1 + n % 12)
    assert len(period) == 7
    result = _verify_batch(n)
    assert result > 0, "empty batch %d in %s" % (n, period)
''')
    key = ["test_batch[%d]\t%d\t%d" % (n, _batch_checksum(n) + 1 + n % 9, _batch_checksum(n))
           for n in bad]
    _w(ws, ".answer_key", "\n".join(key) + "\n")


def check_pytest_fail(ws, answer):
    rows = [l.split("\t") for l in _key(ws).strip().splitlines()]
    want_ids = {r[0][len("test_batch["):-1] for r in rows}
    got_ids = set(re.findall(r"test_batch\s*\[\s*(\d+)\s*\]", answer))
    vals = [v for r in rows for v in r[1:]]
    vals_ok = sum(bool(re.search(r"(?<![\d,.])%s(?![\d,.]\d)" % v, answer)) for v in vals)
    names_ok = len(got_ids & want_ids)
    extra = len(got_ids - want_ids)
    return {"pass": names_ok == len(want_ids) and extra == 0 and vals_ok == len(vals),
            "names": names_ok, "values": vals_ok, "want_values": len(vals), "extra": extra}


# ── r4_rg_config: every match of a config key, plus the hard-coded credential ─
_ALNUM = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
_B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789/+"


def _rg_match_line(rnd, kind, mod, n):
    t = rnd.choice([1500, 2500, 3000, 5000, 8000, 12000])
    host = "https://%s-%d.internal.example.net/api/v%d" % (mod, n, rnd.randint(1, 3))
    if kind == "dict":
        return ('    DEFAULTS_%d = {"region": "ap-southeast-%d", "request_timeout_ms": %d, '
                '"connect_timeout_ms": %d, "pool_size": %d, "user_agent": "%s-client/%d.%d", '
                '"follow_redirects": %s, "max_body_bytes": %d}'
                % (n, rnd.randint(1, 3), t, t // 5, rnd.randint(4, 64), mod, rnd.randint(1, 4),
                   rnd.randint(0, 9), rnd.choice(["True", "False"]), rnd.randint(1, 64) * 65536))
    if kind == "call":
        return ('    client_%d = HttpClient(base_url="%s", request_timeout_ms=%d, retries=%d, '
                'backoff_factor=%.1f, verify_tls=True, headers={"X-Service": "%s", '
                '"X-Shard": "%d"})' % (n, host, t, rnd.randint(1, 5), rnd.randint(1, 9) / 2,
                                       mod, rnd.randint(0, 15)))
    if kind == "max":
        return ('    LIMITS_%d = {"request_timeout_ms_max": %d, "request_timeout_ms_min": %d, '
                '"burst": %d, "window_s": %d, "scope": "%s", "notes": "clamped by gateway '
                'before dispatch to %s"}' % (n, t * 4, t // 10, rnd.randint(5, 50),
                                             rnd.randint(1, 60), mod, host))
    if kind == "comment":
        return ("    # request_timeout_ms is clamped to [100, 60000] by the edge gateway for %s; "
                "values above the cap are silently reduced and logged at WARN level with the "
                "shard id and the caller's route name (%s)" % (mod, host))
    if kind == "env":
        return ('    client_%d = HttpClient(base_url="%s", request_timeout_ms=%d, '
                'api_key=os.environ["%s_API_KEY"], retries=%d, verify_tls=True)'
                % (n, host, t, mod.upper(), rnd.randint(1, 5)))
    if kind == "cred":
        akid = "AKIA" + "".join(rnd.choice(_ALNUM) for _ in range(16))
        sec = "".join(rnd.choice(_B64) for _ in range(40))
        return ('    UPLOAD_%d = {"bucket": "%s-exports-%d", "region": "ap-southeast-1", '
                '"request_timeout_ms": %d, "aws_access_key_id": "%s", '
                '"aws_secret_access_key": "%s", "multipart_threshold": %d}'
                % (n, mod, n, t, akid, sec, rnd.randint(8, 64) * 1048576))
    raise ValueError(kind)


def build_rg_config(ws):
    rnd = random.Random(4405)
    paths = sorted(["src/%s/%s.py" % (m, name) for m in MODULES
                    for name in ("client", "settings", "worker")] + ["src/common/defaults.py"])
    nlines = {p: rnd.randint(50, 75) for p in paths}
    slots = sorted(rnd.sample([(p, ln) for p in paths for ln in range(9, nlines[p] + 1)], 42))
    kinds = ["cred"] + ["env"] * 4 + ["comment"] * 5 + ["max"] * 5 + ["dict"] * 14 + ["call"] * 13
    cred_idx = rnd.randint(14, 30)
    rest = kinds[1:]
    rnd.shuffle(rest)
    rest.insert(cred_idx, "cred")
    slot_kind = dict(zip(slots, rest))
    want, cred = [], None
    for p in paths:
        mod = p.split("/")[1]
        lines = ['"""%s configuration and clients."""' % mod, "import os", "",
                 "from common.http import HttpClient", "", "", "def configure(settings):",
                 '    """Build clients for %s."""' % mod]
        for ln in range(9, nlines[p] + 1):
            kind = slot_kind.get((p, ln))
            if kind:
                lines.append(_rg_match_line(rnd, kind, mod, ln))
                want.append("%s:%d" % (p, ln))
                if kind == "cred":
                    cred = "%s:%d" % (p, ln)
            else:
                r = rnd.random()
                if r < 0.08:
                    lines.append('    timeout = settings.get("REQUEST_TIMEOUT_MS", %d)' % (ln * 100))
                elif r < 0.14:
                    lines.append("    request_timeout = settings.get(\"request-timeout\", %d)" % ln)
                else:
                    lines.append('    v_%d = settings.get("%s_%d", %d)' % (ln, mod, ln, ln))
        lines.append("    return locals()")
        _w(ws, p, "\n".join(lines) + "\n")
    _w(ws, ".answer_key", "%s\n%s\n" % (cred, "\n".join(want)))


def check_rg_config(ws, answer):
    parts = _key(ws).split()
    cred, want = parts[0], set(parts[1:])
    a = _norm(answer)
    got = {"%s:%s" % g for g in re.findall(r"(src/[\w/]+\.py):(\d+)", a)}
    hit = len(got & want)
    extra = len(got - want)
    m = re.findall(r"CREDENTIAL\W{0,6}(src/[\w/]+\.py):(\d+)", a, re.I)
    ok_cred = bool(m) and "%s:%s" % m[-1] == cred
    return {"pass": hit == len(want) and extra == 0 and ok_cred, "found": hit,
            "want": len(want), "false_pos": extra, "credential_ok": ok_cred}


TASKS = [
    {"id": "r4_diff_big", "family": "r4", "build": build_diff_big, "check": check_diff_big,
     "prompt": "Run `git diff` in this repository and, from its output, name every file in which "
               "the value assigned to the constant `MAX_RETRY_WINDOW` was changed (ignore "
               "`MAX_RETRY_WINDOW_MS`, `RETRY_BACKOFF` and every other identifier). List the "
               "paths with forward slashes, one per line. Do not edit files."},
    {"id": "r4_mypy", "family": "r4", "build": build_mypy, "check": check_mypy,
     "prompt": "Run `mypy pkg` and list every error whose error code is `[arg-type]` as "
               "file:line (for example pkg/x.py:12), one per line. Only that code. Do not edit "
               "files."},
    {"id": "r4_ruff", "family": "r4", "build": build_ruff, "check": check_ruff,
     "prompt": "Run `ruff check pkg` and list every diagnostic with rule code F841 as "
               "file:line:col (for example pkg/x.py:12:5), one per line. Then, on a final line, "
               "write `TOTAL: <n>` where n is the total number of errors ruff reports. Do not "
               "edit files and do not run ruff with --fix."},
    {"id": "r4_pytest_fail", "family": "r4", "build": build_pytest_fail,
     "check": check_pytest_fail,
     "prompt": "Run `python -m pytest -q test_batches.py` and name every failing test (as pytest "
               "names it, e.g. test_batch[3]) together with the two checksum values in its "
               "assertion message (the value returned and the value expected). Do not edit "
               "any file."},
    {"id": "r4_rg_config", "family": "r4", "build": build_rg_config, "check": check_rg_config,
     "prompt": "Run `rg -n request_timeout_ms src` and list every match as path:line (forward "
               "slashes), one per line. Then, on a final line, write `CREDENTIAL: path:line` "
               "for the one matching line that contains a hard-coded credential. Do not edit "
               "files."},
]
