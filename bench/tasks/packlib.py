"""Task packs for bench/ (P2-2): load, validate, materialize, seal.

A scored pack is one JSON file with `"schema": "tokenme-bench-pack/1"`
(bench/tasks/schema.json). Every task carries its own workspace, hidden
tests, a reference solution and at least two bad solutions, so a pack can
be scored (bench/score/score.py) and self-tested (bench/score/selftest.py)
without any other file.

Packs:
  D        bench/tasks/dev/pack.json. Contaminated: the router and policies
           were tuned on these tickets. Tuning and exploratory runs only.
  C        the sealed confirmatory pack, 48 tasks, 12 per stratum. It lives
           outside this repository; only its sha256 manifest
           (bench/tasks/heldout_C.sha256) is committed.
  EXAMPLE  bench/tasks/example_C/pack.json. A four-task demonstration of
           the format and of the seal; never a result.

Workspaces are built from the task alone. There is no pack-wide template:
the old mechanism runs copied five stale pilot sub-projects into every
workspace (claimsAudit), and validate() refuses a `template` key.

Dev tooling (Python 3.10+). The runtime package never imports it. No network.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BENCH = os.path.dirname(HERE)
REPO = os.path.dirname(BENCH)
for _p in (HERE, BENCH):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import generators  # noqa: E402

PACK_SCHEMA = "tokenme-bench-pack/1"
SCHEMA_PATH = os.path.join(HERE, "schema.json")
STRATA = ("noisy_tool", "reuse_overbuild", "security_validation", "prose_report")
DEV_PACK = os.path.join(HERE, "dev", "pack.json")
EXAMPLE_PACK = os.path.join(HERE, "example_C", "pack.json")
EXAMPLE_SEAL = os.path.join(HERE, "example_C.sha256")
HELDOUT_SEAL = os.path.join(HERE, "heldout_C.sha256")
NAMED_PACKS = {"dev": DEV_PACK, "example": EXAMPLE_PACK}

# Pack C structure (P2-2): 12 per stratum, at least 20 from the public draw
# and at least 28 written by the independent author.
C_PER_STRATUM = 12
C_MIN_PUBLIC = 20
C_MIN_IA = 28
PUBLIC_SOURCE = "public_swebench"
IA_SOURCE = "ia"

# Never part of a workspace snapshot: interpreter and tool caches.
_IGNORED_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".git", ".ruff_cache"}
_IGNORED_SUFFIXES = (".pyc", ".pyo")


class PackError(ValueError):
    pass


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def resolve(name_or_path):
    """'dev', 'example' or a path -> absolute pack.json path."""
    path = NAMED_PACKS.get(name_or_path, name_or_path)
    if os.path.isdir(path):
        path = os.path.join(path, "pack.json")
    return os.path.abspath(path)


def load(path):
    with open(path, "rb") as f:
        pack = json.loads(f.read().decode("utf-8"))
    if not isinstance(pack, dict) or not isinstance(pack.get("tasks"), list):
        raise PackError("%s: not a task pack" % path)
    return pack


def is_scored(pack):
    return isinstance(pack, dict) and pack.get("schema") == PACK_SCHEMA


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _schema():
    with open(SCHEMA_PATH, encoding="utf-8") as f:
        return json.load(f)


def _safe_rel(rel):
    if not isinstance(rel, str) or not rel or "\\" in rel or rel.startswith("/") \
            or ":" in rel:
        return False
    parts = rel.split("/")
    return all(p not in ("", ".", "..") for p in parts)


def validate(pack):
    """Errors (empty when valid) for a scored pack."""
    import prereg  # bench/prereg.py: the schema keyword subset bench/ uses
    errors = prereg.validate(pack, _schema())
    if errors:
        return errors
    if "template" in pack:
        errors.append("$.template: a pack-wide template is not allowed; every task "
                      "carries its own workspace")
    ids = [t["id"] for t in pack["tasks"]]
    if len(set(ids)) != len(ids):
        errors.append("$.tasks: duplicate task ids")
    for t in pack["tasks"]:
        where = "task %s" % t["id"]
        files = t["workspace"].get("files", {})
        for rel in files:
            if not _safe_rel(rel):
                errors.append("%s: unsafe workspace path %r" % (where, rel))
        for sol in [t["reference_solution"]] + list(t["bad_solutions"]):
            for rel in list(sol.get("files", {})) + list(sol.get("delete", [])):
                if not _safe_rel(rel):
                    errors.append("%s: unsafe solution path %r" % (where, rel))
        bad_ids = [b["id"] for b in t["bad_solutions"]]
        if len(set(bad_ids)) != len(bad_ids):
            errors.append("%s: duplicate bad_solution ids" % where)
        for g in t["workspace"].get("generated", []):
            if g["generator"] not in generators.GENERATORS:
                errors.append("%s: unknown generator %r" % (where, g["generator"]))
        kinds = {h["kind"] for h in t["hidden_tests"]}
        if t["source"] == PUBLIC_SOURCE and "swebench" not in kinds:
            errors.append("%s: a public task needs a swebench hidden test" % where)
    return errors


# --------------------------------------------------------------------------
# Workspaces
# --------------------------------------------------------------------------

def workspace_files(task):
    """{relpath: text} of a task's workspace, generated files included."""
    out = dict(task["workspace"].get("files", {}))
    for g in task["workspace"].get("generated", []):
        files = generators.generate(g["generator"], g["seed"])
        digest = generators.digest(files)
        if g.get("sha256") and g["sha256"] != digest:
            raise PackError("task %s: generator %s seed %s produced %s, pack records %s"
                            % (task["id"], g["generator"], g["seed"], digest, g["sha256"]))
        for rel, text in files.items():
            if rel in out:
                raise PackError("task %s: generated file %s clashes" % (task["id"], rel))
            out[rel] = text
    return out


def _write(root, rel, text):
    if not _safe_rel(rel):
        raise PackError("unsafe path %r" % rel)
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def materialize(task, dest):
    """Create *dest* (must not exist) holding exactly this task's workspace."""
    os.makedirs(dest)
    for rel, text in sorted(workspace_files(task).items()):
        _write(dest, rel, text)


def apply_solution(workspace, solution):
    """Write a reference or bad solution's files into *workspace*."""
    for rel in solution.get("delete", []):
        path = os.path.join(workspace, *rel.split("/"))
        if os.path.exists(path):
            os.remove(path)
    for rel, text in sorted(solution.get("files", {}).items()):
        _write(workspace, rel, text)


def _ignored(rel):
    parts = rel.split("/")
    return any(p in _IGNORED_DIRS for p in parts) or rel.endswith(_IGNORED_SUFFIXES)


def walk_files(root):
    """Sorted posix relpaths of the files under *root* (caches skipped)."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _IGNORED_DIRS)
        for name in filenames:
            rel = os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/")
            if not _ignored(rel):
                out.append(rel)
    return sorted(out)


def snapshot(root):
    """{relpath: sha256} of every file under *root*."""
    out = {}
    for rel in walk_files(root):
        with open(os.path.join(root, *rel.split("/")), "rb") as f:
            out[rel] = sha256_bytes(f.read())
    return out


def expected_snapshot(task):
    """The snapshot a fresh materialization of *task* has (no disk writes)."""
    return {rel: sha256_bytes(text.encode("utf-8"))
            for rel, text in workspace_files(task).items()}


def readonly_paths(task, rels):
    pats = task.get("readonly", [])
    return sorted(r for r in rels if any(fnmatch.fnmatchcase(r, p) for p in pats))


# --------------------------------------------------------------------------
# Seal (sha256 manifest of an unsealed pack directory)
# --------------------------------------------------------------------------

def seal_manifest(pack_dir):
    """sha256sum-style manifest of every file in *pack_dir*, sorted."""
    lines = []
    for rel in walk_files(pack_dir):
        with open(os.path.join(pack_dir, *rel.split("/")), "rb") as f:
            lines.append("%s  %s" % (sha256_bytes(f.read()), rel))
    return "\n".join(lines) + "\n"


def read_seal(path):
    """The manifest lines of a seal file (comments and blanks dropped)."""
    with open(path, encoding="utf-8") as f:
        return [ln.strip() for ln in f if ln.strip() and not ln.lstrip().startswith("#")]


def write_seal(pack_dir, path, header=()):
    text = "".join("# %s\n" % h for h in header) + seal_manifest(pack_dir)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return sha256_bytes(seal_manifest(pack_dir).encode("utf-8"))


def verify_seal(pack_dir, seal_path):
    """Problems (empty when the unsealed pack matches its committed manifest)."""
    if not os.path.isfile(seal_path):
        return ["seal file missing: %s" % seal_path]
    recorded = read_seal(seal_path)
    if not recorded:
        return ["seal %s records no pack (nothing has been sealed yet)" % seal_path]
    actual = seal_manifest(pack_dir).splitlines()
    if recorded == actual:
        return []
    rec, act = dict(_split(recorded)), dict(_split(actual))
    problems = []
    for rel in sorted(set(rec) | set(act)):
        if rel not in act:
            problems.append("sealed file missing from the pack: %s" % rel)
        elif rel not in rec:
            problems.append("file not in the seal: %s" % rel)
        elif rec[rel] != act[rel]:
            problems.append("sha256 differs from the seal: %s" % rel)
    return problems or ["seal manifest differs from the pack"]


def _split(lines):
    for ln in lines:
        digest, _, rel = ln.partition("  ")
        yield rel, digest


# --------------------------------------------------------------------------
# Pack C structure, the public draw and the descriptive subset
# --------------------------------------------------------------------------

def strata_counts(pack):
    out = {s: 0 for s in STRATA}
    for t in pack["tasks"]:
        out[t["stratum"]] = out.get(t["stratum"], 0) + 1
    return out


def check_pack_c(pack, seed=None, candidates=None):
    """Problems with pack C's structure; with *seed* and *candidates* the
    public draw is re-run and must reproduce the recorded selection."""
    problems = []
    counts = strata_counts(pack)
    for s in STRATA:
        if counts.get(s, 0) != C_PER_STRATUM:
            problems.append("stratum %s has %d tasks, need exactly %d"
                            % (s, counts.get(s, 0), C_PER_STRATUM))
    extra = sorted(set(counts) - set(STRATA))
    if extra:
        problems.append("unknown strata: %s" % ", ".join(extra))
    public = [t for t in pack["tasks"] if t["source"] == PUBLIC_SOURCE]
    ia = [t for t in pack["tasks"] if t["source"] == IA_SOURCE]
    if len(public) < C_MIN_PUBLIC:
        problems.append("%d public-draw tasks, need at least %d" % (len(public), C_MIN_PUBLIC))
    if len(ia) < C_MIN_IA:
        problems.append("%d IA-written tasks, need at least %d" % (len(ia), C_MIN_IA))
    other = [t["id"] for t in pack["tasks"] if t["source"] not in (PUBLIC_SOURCE, IA_SOURCE)]
    if other:
        problems.append("tasks from neither the draw nor the IA: %s" % ", ".join(other[:5]))
    draw = pack.get("public_draw")
    if public and not isinstance(draw, dict):
        problems.append("public tasks but no public_draw record")
    if isinstance(draw, dict) and seed is not None and candidates is not None:
        import public_draw
        problems.extend(public_draw.verify(draw, candidates, seed))
        drawn = {i for ids in draw.get("selected", {}).values() for i in ids}
        used = {h.get("instance_id") for t in public for h in t["hidden_tests"]
                if h["kind"] == "swebench"}
        if used - drawn:
            problems.append("public tasks not from the recorded draw: %s"
                            % ", ".join(sorted(used - drawn)[:5]))
    return problems


def descriptive_subset(pack, seed, per_stratum=6):
    """Seeded stratified subset for the descriptive arms: {stratum: [ids]}."""
    out = {}
    for s in STRATA:
        ids = sorted(t["id"] for t in pack["tasks"] if t["stratum"] == s)
        if len(ids) < per_stratum:
            raise PackError("stratum %s has %d tasks, need %d" % (s, len(ids), per_stratum))
        out[s] = sorted(random.Random("%s:descriptive:%s" % (seed, s)).sample(ids, per_stratum))
    return out


# --------------------------------------------------------------------------
# Independent-author attestation (charter, P0-9)
# --------------------------------------------------------------------------

def _placeholder(value):
    return not isinstance(value, str) or not value.strip() or "<" in value


def check_attestation(repo, charter):
    """Problems with the IA attestation that a sealed pack needs."""
    if not charter:
        return ["no charter (bench/charter.json): the IA is unknown"]
    ia = charter.get("independent_author") or {}
    maint = (charter.get("maintainer") or {}).get("name")
    problems = []
    name = ia.get("name")
    if _placeholder(name):
        problems.append("charter names no independent author")
    if _placeholder(maint):
        problems.append("charter names no maintainer")
    if not problems and name.strip().casefold() == maint.strip().casefold():
        problems.append("the independent author is the maintainer")
    if not ia.get("attestation_signed"):
        problems.append("charter: attestation_signed is false")
    rel = ia.get("attestation_file") or "bench/attestations/IA_ATTESTATION.md"
    path = os.path.join(repo, *rel.split("/"))
    if not os.path.isfile(path):
        problems.append("attestation missing: %s" % rel)
        return problems
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if "not signed" in text.lower() or "<" in text.split("Signed:", 1)[-1]:
        problems.append("attestation %s is not signed" % rel)
    elif not _placeholder(name) and name.strip() not in text:
        problems.append("attestation %s does not name the charter's IA" % rel)
    return problems
