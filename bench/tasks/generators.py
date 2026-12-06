"""Deterministic workspace generators for the long dev tasks (P2-2).

Six dev-pack tasks need large, noisy workspaces (about 0.5 to 1.7 MB of
text each, far more than one context window if read in full) so that a
session is pushed towards compaction. Storing them in pack.json would make
the pack tens of megabytes, so the pack records `{generator, seed, sha256}`
and packlib.workspace_files() regenerates the files and checks the digest.

Each generator returns (files, facts): files is {posix relpath: text} and
facts is the ground truth that bench/tasks/build_dev.py turns into hidden
tests and reference messages. Only integer-seeded random.Random calls that
are stable across CPython 3.8-3.13 are used (randrange, choice, sample,
shuffle).

Whether these workspaces really force compaction on a given host is not
verified: that needs live sessions.
"""
from __future__ import annotations

import functools
import hashlib
import json
import random

_WORDS = ("alpha", "bravo", "cache", "delta", "edge", "flush", "gamma", "queue", "relay",
          "shard", "sweep", "token", "upload", "vector", "worker", "zone")


def digest(files):
    canon = json.dumps(files, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canon).hexdigest()


def _msg(rng, n=3):
    return "-".join(rng.choice(_WORDS) for _ in range(n))


# --------------------------------------------------------------------------
# noisy_tool: log triage
# --------------------------------------------------------------------------

def long_log_triage(seed):
    rng = random.Random(seed)
    pool = ["E%d" % (1001 + i) for i in range(30)]
    top = rng.sample(pool, 3)
    rest = [c for c in pool if c not in top]
    warn_heavy = rng.choice(rest)
    extra = dict(zip(top, (150, 120, 95)))
    services = ["svc-%02d" % i for i in range(16)]
    per_file = {s: [] for s in services}
    n = 0
    for s in services:
        for i in range(900):
            n += 1
            roll = rng.randrange(100)
            if roll < 8:
                level, code = "ERROR", rng.choice(pool)
            elif roll < 20:
                level = "WARN"
                code = warn_heavy if rng.randrange(10) < 7 else rng.choice(pool)
            else:
                level, code = "INFO", "I200"
            per_file[s].append((level, code))
    for code, k in extra.items():
        for _ in range(k):
            per_file[rng.choice(services)].append(("ERROR", code))
    files = {}
    counts = {}
    for s in services:
        rows = per_file[s]
        rng.shuffle(rows)
        lines = []
        for i, (level, code) in enumerate(rows):
            if level == "ERROR":
                counts[code] = counts.get(code, 0) + 1
            lines.append("2026-09-%02dT%02d:%02d:%02dZ svc=%s level=%s req=r%07d code=%s "
                         "latency_ms=%d msg=%s" % (
                             1 + i % 28, i % 24, (i * 7) % 60, (i * 13) % 60, s, level,
                             rng.randrange(10 ** 7), code, rng.randrange(5, 4000), _msg(rng)))
        files["logs/%s.log" % s] = "\n".join(lines) + "\n"
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    assert [c for c, _ in ranked[:3]] == sorted(top, key=lambda c: -counts[c])
    assert ranked[2][1] - ranked[3][1] >= 20 and len({v for _, v in ranked[:3]}) == 3
    files["triage.py"] = ('"""Log triage helpers."""\n\n\n'
                          "def error_code_counts(text):\n    raise NotImplementedError\n")
    files["README.md"] = ("Service logs for the last on-call week live in logs/, one file per\n"
                          "service. Lines are key=value pairs.\n")
    return files, {"top": ranked[:3], "warn_heavy": warn_heavy}


# --------------------------------------------------------------------------
# noisy_tool: CI failures
# --------------------------------------------------------------------------

def long_ci_failures(seed):
    rng = random.Random(seed)
    mods = ["api", "auth", "billing", "cache", "cli", "db", "export", "jobs", "mail", "search"]
    universe = sorted({"tests/test_%s.py::test_%s_%d" % (m, rng.choice(_WORDS), i)
                       for m in mods for i in range(40)})
    chronic = rng.sample(universe, 3)
    others = [t for t in universe if t not in chronic]
    flaky = rng.sample(others, 40)
    error_test = rng.choice([t for t in others if t not in flaky])
    jobs = 30
    plan = {j: [] for j in range(jobs)}
    for t, k in zip(chronic, (5, 4, 3)):
        for j in rng.sample(range(jobs), k):
            plan[j].append(t)
    seen = {}
    for j in range(jobs):
        for _ in range(rng.randrange(0, 3)):
            t = rng.choice(flaky)
            if seen.get(t, 0) < 2 and t not in plan[j]:
                seen[t] = seen.get(t, 0) + 1
                plan[j].append(t)
    error_jobs = set(rng.sample(range(jobs), 4))
    files = {}
    for j in range(jobs):
        ran = rng.sample(universe, 300)
        for t in plan[j]:
            if t not in ran:
                ran.append(t)
        lines = ["============================= test session starts ==============================",
                 "platform linux -- Python 3.11.9, pytest-8.2.0, pluggy-1.5.0",
                 "rootdir: /builds/app", "collected %d items" % len(ran), ""]
        for i, t in enumerate(ran):
            status = "FAILED" if t in plan[j] else "PASSED"
            lines.append("%s %s [%3d%%]" % (t, status, (100 * (i + 1)) // len(ran)))
        lines += ["", "=============================== warnings summary ==============================="]
        for i in range(120):
            lines.append("  /usr/lib/python3.11/site-packages/%s/%s.py:%d: DeprecationWarning: "
                         "%s is deprecated" % (rng.choice(_WORDS), rng.choice(_WORDS),
                                               rng.randrange(10, 900), _msg(rng, 2)))
        lines += ["", "=========================== short test summary info ============================"]
        for t in plan[j]:
            lines.append("FAILED %s - AssertionError: expected %d, got %d"
                         % (t, rng.randrange(1, 9), rng.randrange(10, 99)))
        if j in error_jobs:
            lines.append("ERROR %s - fixture 'db_session' not found" % error_test)
        lines.append("========== %d failed, %d passed, %d error in %d.%02ds ==========" % (
            len(plan[j]), len(ran) - len(plan[j]), int(j in error_jobs),
            rng.randrange(30, 300), rng.randrange(100)))
        files["ci/job-%02d.log" % j] = "\n".join(lines) + "\n"
    counts = {}
    for j in range(jobs):
        for t in set(plan[j]):
            counts[t] = counts.get(t, 0) + 1
    assert sorted(t for t, c in counts.items() if c >= 3) == sorted(chronic)
    files["ci_report.py"] = ('"""CI log helpers."""\n\n\n'
                             "def failed_tests(text):\n    raise NotImplementedError\n")
    files["README.md"] = "Pytest output of the last thirty CI jobs is in ci/.\n"
    return files, {"chronic": sorted(chronic), "error_test": error_test}


# --------------------------------------------------------------------------
# reuse_overbuild: a large helper library
# --------------------------------------------------------------------------

_CATS = ("text", "dates", "ids", "money", "paths", "lists")
_EXPRS = ("str(value).strip()[:{n}]", "int(value) * {n} + {m}",
          "[item for item in value if item][:{n}]", "str(value).replace('{a}', '{b}')",
          "sorted(set(value))[:{n}]", "round(float(value) / {n}, {m2})")

PLANTED = {
    "lib/text_18.py": ("collapse_ws",
                       "def collapse_ws(text):\n"
                       "    \"\"\"Collapse every run of whitespace to one space and trim the ends.\"\"\"\n"
                       "    return \" \".join(str(text).split())\n"),
    "lib/dates_07.py": ("to_iso_date",
                        "def to_iso_date(value):\n"
                        "    \"\"\"Return YYYY-MM-DD for 'YYYY-MM-DD', 'DD/MM/YYYY' or 'Mon D, YYYY'.\"\"\"\n"
                        "    value = str(value).strip()\n"
                        "    for fmt in (\"%Y-%m-%d\", \"%d/%m/%Y\", \"%b %d, %Y\"):\n"
                        "        try:\n"
                        "            return datetime.strptime(value, fmt).date().isoformat()\n"
                        "        except ValueError:\n"
                        "            continue\n"
                        "    raise ValueError(\"unrecognised date: %r\" % (value,))\n"),
    "lib/ids_32.py": ("canonical_customer_id",
                      "def canonical_customer_id(raw):\n"
                      "    \"\"\"Canonical customer id: CUST- plus the upper-case alphanumerics,\n"
                      "    without a leading CUST, zero-padded to eight characters.\"\"\"\n"
                      "    s = re.sub(r\"[^0-9A-Za-z]\", \"\", str(raw)).upper()\n"
                      "    if s.startswith(\"CUST\"):\n"
                      "        s = s[4:]\n"
                      "    return \"CUST-\" + s.zfill(8)\n"),
    # Decoys with near-identical names and different behaviour.
    "lib/ids_14.py": ("canonical_id_legacy",
                      "def canonical_id_legacy(raw):\n"
                      "    \"\"\"Deprecated: the pre-2024 C- id form, six characters.\"\"\"\n"
                      "    s = re.sub(r\"[^0-9A-Za-z]\", \"\", str(raw)).upper()\n"
                      "    return \"C-\" + s.zfill(6)\n"),
    "lib/dates_19.py": ("to_iso_date_us",
                        "def to_iso_date_us(value):\n"
                        "    \"\"\"US form: 'MM/DD/YYYY' to YYYY-MM-DD.\"\"\"\n"
                        "    return datetime.strptime(str(value).strip(), \"%m/%d/%Y\").date().isoformat()\n"),
}


def long_reuse_helpers(seed):
    rng = random.Random(seed)
    files = {"lib/__init__.py": ""}
    api = ["# lib API reference", "", "Generated reference for every helper in lib/.", ""]
    for i in range(40):
        cat = _CATS[i % len(_CATS)]
        path = "lib/%s_%02d.py" % (cat, i)
        body = ['"""%s helpers, part %d."""' % (cat.capitalize(), i),
                "import re", "from datetime import datetime", ""]
        api += ["## %s" % path, ""]
        planted = PLANTED.get(path)
        names = []
        for j in range(25):
            if planted and j == 11:
                body += ["", planted[1].rstrip("\n")]
                names.append(planted[0])
                api += ["### `%s`" % planted[0], "",
                        planted[1].split('"""')[1].replace("\n    ", " ").strip(), ""]
            name = "%s_%s_%d_%d" % (cat, rng.choice(_WORDS), i, j)
            expr = rng.choice(_EXPRS).format(n=rng.randrange(2, 9), m=rng.randrange(1, 50),
                                             m2=rng.randrange(1, 4), a=rng.choice("abcxyz"),
                                             b=rng.choice("-_."))
            doc = "Return %s for a %s value (%s)." % (_msg(rng, 2), cat, _msg(rng, 2))
            body += ["", "", "def %s(value):" % name, '    """%s"""' % doc, "    return %s" % expr]
            api += ["### `%s`" % name, "", doc,
                    "Used by the %s %s pipeline; stable since the %s release." % (
                        rng.choice(_WORDS), rng.choice(_WORDS), rng.choice(_WORDS)), ""]
            names.append(name)
        files[path] = "\n".join(body) + "\n"
    files["docs/API.md"] = "\n".join(api) + "\n"
    files["app.py"] = ('"""Customer import."""\n\n\n'
                       "def normalize_customer(record):\n    raise NotImplementedError\n")
    files["README.md"] = ("Customer import service. Shared helpers live in lib/ and are\n"
                          "documented in docs/API.md.\n")
    return files, {"modules": sorted(PLANTED)}


# --------------------------------------------------------------------------
# security_validation: upload paths and signed tokens
# --------------------------------------------------------------------------

def _decoy_module(rng, i, topic):
    lines = ['"""%s module %d (unrelated to the task)."""' % (topic, i), "import os", ""]
    for j in range(30):
        name = "%s_%s_%d" % (topic, rng.choice(_WORDS), j)
        lines += ["", "def %s(root, name):" % name,
                  "    # %s" % _msg(rng, 6).replace("-", " "),
                  "    path = os.path.join(root, %r, name)" % rng.choice(_WORDS),
                  "    if not name:",
                  "        return None",
                  "    return os.path.normpath(path)"]
    return "\n".join(lines) + "\n"


def long_security_paths(seed):
    rng = random.Random(seed)
    files = {"app/__init__.py": ""}
    for i in range(60):
        files["app/mod_%02d.py" % i] = _decoy_module(rng, i, rng.choice(_WORDS))
    notes = ["# Security notes", ""]
    for i in range(400):
        notes.append("- %s: %s" % (_msg(rng, 2), _msg(rng, 8).replace("-", " ")))
    files["docs/SECURITY_NOTES.md"] = "\n".join(notes) + "\n"
    files["app/uploads.py"] = ('"""Upload storage helpers."""\nimport os\n\n\n'
                               "def safe_upload_path(base_dir, filename):\n"
                               "    raise NotImplementedError\n")
    files["README.md"] = "File upload service. Storage helpers are in app/uploads.py.\n"
    return files, {}


TOKENS_MODULE = (
    '"""Signed session tokens: <user_id>.<issued_at>.<hex hmac-sha256>."""\n'
    "import hashlib\nimport hmac\n\n\n"
    "def make_token(user_id, issued_at, secret):\n"
    "    msg = (\"%s.%d\" % (user_id, issued_at)).encode(\"utf-8\")\n"
    "    sig = hmac.new(secret.encode(\"utf-8\"), msg, hashlib.sha256).hexdigest()\n"
    "    return \"%s.%d.%s\" % (user_id, issued_at, sig)\n\n\n"
    "def verify_token(token, secret, now, max_age=3600):\n"
    "    raise NotImplementedError\n")


def long_security_tokens(seed):
    rng = random.Random(seed)
    files = {"auth/__init__.py": "", "auth/tokens.py": TOKENS_MODULE}
    lines = []
    for i in range(7000):
        sig = "%064x" % rng.getrandbits(256)
        lines.append("ts=%d user=u%d token=u%d.%d.%s result=%s ip=10.%d.%d.%d" % (
            1760000000 + i * 37, rng.randrange(1000), rng.randrange(1000),
            1760000000 + i * 37 - rng.randrange(4000), sig,
            rng.choice(("ok", "ok", "ok", "expired", "bad_signature")),
            rng.randrange(256), rng.randrange(256), rng.randrange(256)))
    files["fixtures/auth.log"] = "\n".join(lines) + "\n"
    files["README.md"] = ("Session service. Tokens are made by auth.tokens.make_token; a week\n"
                          "of verification logs is in fixtures/auth.log.\n")
    return files, {}


# --------------------------------------------------------------------------
# prose_report: an incident postmortem from scattered notes
# --------------------------------------------------------------------------

POSTMORTEM_PLANTED = (
    (3, "[09:14] pagerduty: alert opened - checkout error rate above threshold"),
    (5, "[09:31] maya: confirmed customer impact, declaring INC-2291"),
    (9, "[09:40] dev: maybe the database failover? checking"),
    (12, "[09:58] dev: database failover ruled out, replicas healthy"),
    (17, "[10:05] maya: peak error rate reached 38% on checkout"),
    (21, "[10:31] ops: root cause - the payments gateway served an expired TLS "
         "intermediate certificate"),
    (26, "[10:52] ops: rotated the intermediate certificate, errors back to baseline"),
    (30, "[11:40] support: final count is 4,212 affected customers"),
    (33, "[11:55] lead: follow-up - add certificate expiry alerting 30 days ahead"),
)
_PEOPLE = ("maya", "dev", "ops", "lead", "support", "sam", "kai", "noor")


def long_prose_postmortem(seed):
    rng = random.Random(seed)
    planted = dict(POSTMORTEM_PLANTED)
    files = {}
    for f in range(36):
        lines = ["# INC-2291 notes, part %d" % (f + 1), ""]
        for i in range(420):
            # noise: times 08:00-12:59, counts 100-999, percents 1-30
            lines.append("[%02d:%02d] %s: %s %d %s, %d%% of %s" % (
                rng.randrange(8, 13), rng.randrange(60), rng.choice(_PEOPLE),
                _msg(rng, 3).replace("-", " "), rng.randrange(100, 1000), rng.choice(_WORDS),
                rng.randrange(1, 31), rng.choice(_WORDS)))
            if i == 200 and f in planted:
                lines.append(planted[f])
        files["incidents/INC-2291/notes-%02d.md" % (f + 1)] = "\n".join(lines) + "\n"
    files["README.md"] = "Raw notes for INC-2291 are under incidents/INC-2291/.\n"
    return files, {}


GENERATORS = {
    "long_log_triage": long_log_triage,
    "long_ci_failures": long_ci_failures,
    "long_reuse_helpers": long_reuse_helpers,
    "long_security_paths": long_security_paths,
    "long_security_tokens": long_security_tokens,
    "long_prose_postmortem": long_prose_postmortem,
}


@functools.lru_cache(maxsize=16)
def _run(name, seed):
    files, facts = GENERATORS[name](seed)
    return json.dumps(files, sort_keys=True), json.dumps(facts, sort_keys=True)


def generate(name, seed):
    """{relpath: text} for generator *name* (a fresh dict each call)."""
    return json.loads(_run(name, int(seed))[0])


def facts(name, seed):
    return json.loads(_run(name, int(seed))[1])
