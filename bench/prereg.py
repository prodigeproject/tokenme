"""Pre-registration for benchmark runs (P2-1).

`write` turns a design file into prereg.json (validated against
bench/prereg.schema.json) and a human-readable PREREG-<run>.md, both
write-once. It records what has to be fixed before the first session:

  - the TokenMe git SHA, the rendered injection sha256 per arm and the
    plugin bundle sha256 (hooks.json, .claude-plugin/, skills/, tokenme/);
  - competitor versions/SHAs and their vendor install commands;
  - the host CLI version and binary sha256, model id and effort;
  - the OS, shell and container image digest;
  - the task pack sha256 and the analysis scripts' sha256 (text files are
    hashed with CRLF read as LF, so a checkout with core.autocrlf matches);
  - per arm, the resolved bench/arms/<id>.toml spec (env, activation probes
    and threshold, vendor post-cell commands) and the TOML's sha256: the
    runner takes these from the prereg, never from the live TOML;
  - endpoints, margins, n, k, seed and families;
  - the budget cap, stop/exclusion/retry rules and the charter's cut order.

`check` is what `bench/runner.py --confirmatory` runs: the tree must be
clean, prereg.json must be committed in a commit that is an ancestor of
HEAD and unchanged since, the charter must exist, every hash recorded
above must still match the files on disk, the pack must not be declared
contaminated, and the host binary sha256 must be recorded (not 'unknown').

`freeze` (P4-1) writes the confirmatory preregs of both hosts from
bench/prereg/c1.json and the registered index bench/prereg/PREREG-C1.md. It
refuses a dirty tree, any PENDING value, a missing v0.5.0-rc1 tag, a P3-9
freeze block that is still PENDING, a held-out seal touched by more than one
commit, and a pack C that is already unsealed: the pack hash comes from the
committed seal, and pack C is unsealed only after the prereg commit, when
`check` (run by the runner) verifies it against the seal. `timeline` checks
a confirmatory result root: the prereg commit is an ancestor of the commit
the run started from, and the first attempt started after the prereg commit.

Usage:
  python bench/prereg.py write --design DESIGN.json --out DIR [--repo ROOT] [--probe-binary]
  python bench/prereg.py check --prereg DIR/prereg.json [--repo ROOT] [--prereg-commit SHA]
  python bench/prereg.py freeze --design bench/prereg/c1.json [--check-only] [--pack-dir DIR]
  python bench/prereg.py timeline RESULT_ROOT [--repo ROOT]
Exit codes: 0 ok, 1 check failed, 2 usage error.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import fnmatch
import hashlib
import json
import os
import platform
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CODE_ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
if CODE_ROOT not in sys.path:
    sys.path.insert(1, CODE_ROOT)

import ledger  # noqa: E402

SCHEMA_PATH = os.path.join(HERE, "prereg.schema.json")
ANALYSIS_SCRIPTS = ("bench/analyze.py", "bench/stats.py", "bench/power.py", "bench/report.py",
                    "bench/runner.py", "bench/ledger.py", "bench/prereg.py",
                    "bench/hosts/__init__.py", "bench/hosts/claude_code.py",
                    "bench/hosts/codex.py", "bench/hosts/mock.py",
                    # the solved endpoint (P2-3) and the task packs' tooling (P2-2)
                    "bench/score/score.py", "bench/score/prose.py",
                    "bench/score/selftest.py", "bench/tasks/packlib.py",
                    "bench/tasks/generators.py",
                    # arms and their activation probes (P2-4): per-protocol
                    # population and the competitor gates depend on them
                    "bench/arms/armlib.py", "bench/arms/activation.py",
                    "bench/arms/schema.json", "bench/arms_path.py",
                    # the sealed-pack overlap gate (P2-2)
                    "bench/lint_overlap.py")
SPEC_KEYS = ("kind", "env", "activation", "vendor")
PLUGIN_GLOBS = ("hooks/hooks.json", ".claude-plugin/*.json", "skills/tokenme/*",
                "tokenme/*.py", "tokenme/hooks/*.py", "tokenme/data/*.json",
                # the compressor's thresholds and kinds (P3-2..P3-5): a one-byte
                # change of a gate margin must refuse a confirmatory run (P4-1)
                "tokenme/compress/*.py", "tokenme/compress/kinds/*.py")
CHARTER = "bench/charter.json"
FAMILY_OF = {"decision": "decision", "descriptive": "descriptive"}

DEFAULT_ENDPOINTS = {
    "primary": "geometric-mean ratio of per-task mean cost (USD, P1-4 ledger) vs normal",
    "secondary": ["per-task solve-fraction difference vs normal (non-inferiority)",
                  "total, fresh and cached input tokens", "output tokens",
                  "requests", "tool calls", "cost per solved task (descriptive)"],
}
DEFAULT_MARGINS = {"ni_solve_pp": 7.5, "harm_alarm_pp": 15.0, "aa_ci_level": 0.99}
# The P4-2 decision rules, recorded in every confirmatory prereg (P4-1). A
# candidate is 'reduced' (eligible for default-on, P4-3) only when all four
# hold against the control arm, Holm-adjusted within its host's decision family.
DECISION_RULES = {
    "reference_arm": "normal",
    "cost_ci_upper_below": 1.0,
    "cost_ci_level": 0.95,
    "cost_statistic": "geometric-mean ratio of per-task mean cache-aware cost, "
                      "cluster bootstrap over tasks (design.bootstrap_B resamples, prereg seed)",
    "holm_wilcoxon_alpha": 0.05,
    "ni_lower_bound_above_pp": -7.5,
    "stratum_solve_floor_pp": -15.0,
    "holm_family_max": {"claude-code": 3, "codex": 1},
    "attribution": "a causal claim for TokenMe's content also needs conditions 1 and 2 "
                   "against the length-matched neutral arm",
    "aa_validity": "the 99% cluster-bootstrap CI of normal_b/normal contains 1.00; "
                   "otherwise the run is invalid and is re-run after diagnosis, never "
                   "reinterpreted",
    "activation_min": {"tokenme": 0.99, "competitor": 0.90},
    "terminal_share_min": 0.95,
    "null_wording": "no detectable difference (MDE x%)",
    "descriptive": "own Holm family, descriptive CIs only, never a default",
}
DEFAULT_RULES = {
    "stop": "stop after the last complete block when spent plus the next block's "
            "projected cost would exceed the budget cap; record budget_stop",
    "exclusion": "none: every planned cell with a terminal attempt is analysed (ITT); "
                 "per-protocol keeps cells whose terminal attempt is ok and activated",
    "retry": "only an infrastructure failure before the first API call, as attempt n+1; "
             "no attempt is deleted",
    "max_retries": 2,
}


# --------------------------------------------------------------------------
# Hashing helpers
# --------------------------------------------------------------------------

def git(repo, *args, check=True):
    out = subprocess.run(["git", "-C", os.fspath(repo)] + list(args),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         stdin=subprocess.DEVNULL, timeout=60)
    if check and out.returncode != 0:
        raise RuntimeError("git %s: %s" % (" ".join(args),
                                           out.stderr.decode("utf-8", "replace").strip()))
    return out


def head_sha(repo):
    try:
        return git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    except (RuntimeError, OSError):
        return "unknown"


def _walk_files(repo):
    for dirpath, dirnames, filenames in os.walk(repo):
        dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", ".venv")]
        for name in filenames:
            yield os.path.relpath(os.path.join(dirpath, name), repo).replace(os.sep, "/")


def plugin_files(repo):
    """Sorted relpaths of the files a plugin install ships."""
    return sorted(rel for rel in _walk_files(repo)
                  if any(fnmatch.fnmatch(rel, g) and rel.count("/") == g.count("/")
                         for g in PLUGIN_GLOBS))


def plugin_bundle(repo):
    """(sha256, file count) over the files a plugin install ships."""
    files = plugin_files(repo)
    h = hashlib.sha256()
    for rel in files:
        h.update(rel.encode("utf-8") + b"\0")
        h.update(ledger.sha256_text_file(os.path.join(repo, rel)).encode() + b"\n")
    return h.hexdigest(), len(files)


def analysis_hashes(repo):
    return {rel: ledger.sha256_text_file(os.path.join(repo, rel))
            for rel in ANALYSIS_SCRIPTS if os.path.isfile(os.path.join(repo, rel))}


def _candidate_of(arms):
    from tokenme import policy
    ids = sorted({(a.get("injection") or {}).get("id") for a in arms
                  if (a.get("injection") or {}).get("kind") == "policy"} & set(policy.CANDIDATES))
    return ids[0] if len(ids) == 1 else None


def arm_specs(arms, host, arms_dir=None):
    """{arm id: (spec, toml sha256)} for arms with a bench/arms/<id>.toml for
    *host*: the env, activation probes/threshold, kind and vendor commands the
    runner applies (P2-4). Arms without a TOML are absent."""
    import arms_path  # noqa: F401
    import armlib
    arms_dir = arms_dir or armlib.arms_dir()
    if not os.path.isdir(arms_dir):
        return {}
    known, _ = armlib.load_all(arms_dir)
    cand = _candidate_of(arms)
    out = {}
    for a in arms:
        arm = known.get(a["id"])
        if arm is None or host not in arm["hosts"]:
            continue
        try:
            spec = armlib.resolve(arm, host, cand)
        except armlib.ArmError:
            spec = {}
        out[a["id"]] = ({k: spec[k] for k in SPEC_KEYS if k in spec},
                        ledger.sha256_text_file(os.path.join(arms_dir, a["id"] + ".toml")))
    return out


def repo_arms_dir(repo):
    return os.path.join(repo, "bench", "arms")


def render_injection(injection, repo):
    """The exact text an arm injects (policy text, a text file, or '')."""
    kind = injection.get("kind", "none")
    if kind == "none":
        return ""
    if kind == "policy":
        from tokenme import policy
        return policy.text(injection["id"])
    if kind == "text":
        with open(os.path.join(repo, injection["path"]), "rb") as f:
            return f.read().decode("utf-8")
    if kind == "plugin_dir":
        path = injection["path"]
        root = path if os.path.isabs(path) else os.path.join(repo, path)
        h = hashlib.sha256()
        for rel in sorted(_walk_files(root)):
            h.update(rel.encode() + b"\0" + ledger.sha256_file(os.path.join(root, rel)).encode())
        return "plugin_dir:" + h.hexdigest()
    if kind == "route_hint":
        # per-task text (tm_hint_v01): pin the renderer, not one rendering
        import arms_path  # noqa: F401  (puts bench/arms on sys.path)
        import armlib
        return "route_hint:v4:" + armlib.hint_renderer_sha256(repo)
    if kind == "vendor":
        return "vendor:%s@%s#%s" % (injection["name"], injection["version"], injection["sha"])
    raise ValueError("unknown injection kind %r" % kind)


def expand_arms(design_arms, host):
    """Design arms given as bench/arms ids (strings) -> resolved arm dicts (P2-4)."""
    if not any(isinstance(a, str) for a in design_arms):
        return list(design_arms)
    import arms_path  # noqa: F401
    import armlib
    resolved = {a["id"]: a for a in armlib.design_arms(
        [a if isinstance(a, str) else a["id"] for a in design_arms], host)}
    return [resolved[a] if isinstance(a, str) else a for a in design_arms]


def _arm_competitors(expanded):
    if not any(a.get("vendor") for a in expanded):
        return []
    import arms_path  # noqa: F401
    import armlib
    return armlib.competitors(expanded)


def load_pack(path):
    with open(path, "rb") as f:
        pack = json.loads(f.read().decode("utf-8"))
    tasks = pack.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("%s: no tasks" % path)
    ids = [t.get("id") for t in tasks]
    if len(set(ids)) != len(ids) or not all(isinstance(i, str) and i for i in ids):
        raise ValueError("%s: task ids must be unique non-empty strings" % path)
    return pack


def families(arms):
    decision = [a["id"] for a in arms if a["family"] == "decision"]
    return {"decision": decision,
            "attribution": [a["id"] for a in arms
                            if a["family"] == "decision" and a.get("neutral")],
            "descriptive": [a["id"] for a in arms if a["family"] == "descriptive"]}


# --------------------------------------------------------------------------
# Schema validation (the keywords prereg.schema.json uses)
# --------------------------------------------------------------------------

_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool,
          "integer": int, "number": (int, float)}


def validate(value, schema=None, root=None, path="$"):
    """Errors (empty list when valid) of *value* against the prereg schema."""
    if schema is None:
        with open(SCHEMA_PATH, encoding="utf-8") as f:
            schema = json.load(f)
    root = root if root is not None else schema
    if "$ref" in schema:
        node = root
        for part in schema["$ref"].lstrip("#/").split("/"):
            node = node[part]
        return validate(value, node, root, path)
    typ = schema.get("type")
    if typ:
        ok = isinstance(value, _TYPES[typ]) and not (
            typ in ("integer", "number") and isinstance(value, bool))
        if not ok:
            return ["%s: expected %s" % (path, typ)]
    errors = []
    if "const" in schema and value != schema["const"]:
        errors.append("%s: must be %r" % (path, schema["const"]))
    if "enum" in schema and value not in schema["enum"]:
        errors.append("%s: %r not in %r" % (path, value, schema["enum"]))
    if isinstance(value, str) and len(value) < schema.get("minLength", 0):
        errors.append("%s: too short" % path)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append("%s: below minimum" % path)
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            errors.append("%s: must be > %r" % (path, schema["exclusiveMinimum"]))
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            errors.append("%s: fewer than %d items" % (path, schema["minItems"]))
        for i, item in enumerate(value):
            if "items" in schema:
                errors.extend(validate(item, schema["items"], root, "%s[%d]" % (path, i)))
    if isinstance(value, dict):
        for key in schema.get("required", ()):
            if key not in value:
                errors.append("%s: missing %r" % (path, key))
        if len(value) < schema.get("minProperties", 0):
            errors.append("%s: too few properties" % path)
        props = schema.get("properties", {})
        extra = schema.get("additionalProperties")
        for key, item in value.items():
            if key in props:
                errors.extend(validate(item, props[key], root, "%s.%s" % (path, key)))
            elif extra is False:
                errors.append("%s: unexpected %r" % (path, key))
            elif isinstance(extra, dict):
                errors.extend(validate(item, extra, root, "%s.%s" % (path, key)))
    return errors


# --------------------------------------------------------------------------
# Build and render
# --------------------------------------------------------------------------

def load_charter(repo):
    path = os.path.join(repo, CHARTER)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def build(design, repo, probe_binary=False, now=None):
    """The prereg document for *design* (a dict) against the tree at *repo*."""
    repo = os.path.abspath(repo)
    charter = load_charter(repo) or {}
    host = dict(design["host"])
    if probe_binary and host.get("binary"):
        import hosts
        info = hosts.binary_info(host["binary"])
        host.setdefault("cli_version", info.get("version") or "unknown")
        host.setdefault("binary_sha256", info.get("sha256") or "unknown")
    pack_rel = design["pack"]
    pack_path = os.path.join(repo, pack_rel)
    sealed = design.get("_sealed_pack")
    if sealed:
        # P4-1 freeze: pack C is still sealed, so its hash comes from the
        # committed seal manifest and n from the design; the runner checks
        # the unsealed pack against both (check())
        pack_sha, n_tasks = sealed["sha256"], int(sealed["n_tasks"])
        strata = dict(sealed.get("strata") or {})
    else:
        pack = load_pack(pack_path)
        pack_sha, n_tasks = ledger.sha256_file(pack_path), len(pack["tasks"])
        strata = {}
        for t in pack["tasks"]:
            s = t.get("stratum", "unstratified")
            strata[s] = strata.get(s, 0) + 1
    arms = []
    expanded = expand_arms(design["arms"], host["name"])
    specs = arm_specs(expanded, host["name"], repo_arms_dir(repo))
    for a in expanded:
        arm = {"id": a["id"], "family": a["family"], "injection": a.get("injection", {"kind": "none"})}
        if a.get("neutral"):
            arm["neutral"] = a["neutral"]
        # what the runner applies: the design's own keys win over the TOML
        spec = dict(specs.get(a["id"], ({}, None))[0])
        spec.update({k: a[k] for k in SPEC_KEYS if k in a})
        arm["spec"] = spec
        if a["id"] in specs:
            arm["spec_sha256"] = specs[a["id"]][1]
        arm["rendered_sha256"] = ledger.sha256_bytes(
            render_injection(arm["injection"], repo).encode("utf-8"))
        arms.append(arm)
    bundle, nfiles = plugin_bundle(repo)
    budget = design.get("budget") or {}
    cap = budget.get("cap_usd")
    if cap is None:
        cap = (charter.get("budget", {}).get("per_host_caps_usd", {}) or {}).get(
            host["name"]) or charter.get("budget", {}).get("budget_usd_cap")
    d = design.get("design", {})
    now = now or _dt.datetime.now(_dt.timezone.utc)
    doc = {
        "schema_version": 1,
        "run_id": design["run_id"],
        "created_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mode": design.get("mode", "confirmatory"),
        "tokenme": {"sha": head_sha(repo), "plugin_bundle_sha256": bundle,
                    "plugin_files": nfiles},
        "host": {"name": host["name"], "cli_version": str(host.get("cli_version", "unknown")),
                 "binary_sha256": str(host.get("binary_sha256", "unknown")),
                 "model": host["model"], "effort": str(host.get("effort", ""))},
        "environment": {
            "os": design.get("environment", {}).get("os") or platform.platform(),
            "shell": design.get("environment", {}).get("shell")
            or os.environ.get("SHELL") or os.environ.get("COMSPEC") or "unknown",
            "container_image_digest": design.get("environment", {}).get(
                "container_image_digest", "none"),
        },
        "pack": {"path": pack_rel.replace(os.sep, "/"), "sha256": pack_sha,
                 "n_tasks": n_tasks, "strata": strata},
        "analysis_scripts": analysis_hashes(repo),
        "arms": arms,
        "competitors": design.get("competitors") or _arm_competitors(expanded),
        "endpoints": design.get("endpoints", DEFAULT_ENDPOINTS),
        "margins": dict(DEFAULT_MARGINS, **design.get("margins", {})),
        "design": {"n": n_tasks, "k": int(d.get("k", 3)),
                   "seed": int(d.get("seed", 20261107)), "workers": int(d.get("workers", 4)),
                   "bootstrap_B": int(d.get("bootstrap_B", 10000))},
        "families": families(arms),
        "budget": dict({"cap_usd": cap, "source": budget.get("source", CHARTER)},
                       **({"est_cell_usd": budget["est_cell_usd"]}
                          if budget.get("est_cell_usd") is not None else {})),
        "rules": dict(DEFAULT_RULES, **design.get("rules", {})),
        "cut_order": list(charter.get("cut_order") or design.get("cut_order") or []),
    }
    if doc["mode"] == "confirmatory" or design.get("decision_rules"):
        doc["decision_rules"] = dict(DECISION_RULES, **(design.get("decision_rules") or {}))
    for key in ("sizing", "freeze"):
        if design.get(key):
            doc[key] = design[key]
    return doc


def render_md(doc):
    lines = ["# Pre-registration %s" % doc["run_id"], "",
             "Mode: **%s**. Written %s, before the first session. This file and "
             "prereg.json are committed before the run; bench/runner.py "
             "--confirmatory refuses to start if any hash below changed." %
             (doc["mode"].upper(), doc["created_utc"]), "",
             "## Build", "",
             "- TokenMe SHA: `%s`" % doc["tokenme"]["sha"],
             "- Plugin bundle sha256: `%s` (%d files)" % (doc["tokenme"]["plugin_bundle_sha256"],
                                                         doc["tokenme"]["plugin_files"]),
             "- Host: %s, CLI `%s`, binary sha256 `%s`" % (
                 doc["host"]["name"], doc["host"]["cli_version"], doc["host"]["binary_sha256"]),
             "- Model `%s`, effort `%s`" % (doc["host"]["model"], doc["host"]["effort"]),
             "- OS `%s`, shell `%s`, container `%s`" % (
                 doc["environment"]["os"], doc["environment"]["shell"],
                 doc["environment"]["container_image_digest"]),
             "- Pack `%s` sha256 `%s`, %d tasks, strata %s" % (
                 doc["pack"]["path"], doc["pack"]["sha256"], doc["pack"]["n_tasks"],
                 json.dumps(doc["pack"]["strata"], sort_keys=True)),
             "", "## Analysis scripts", ""]
    lines += ["- `%s` `%s`" % kv for kv in sorted(doc["analysis_scripts"].items())]
    lines += ["", "## Arms", "", "| arm | family | injection | rendered sha256 |",
              "|---|---|---|---|"]
    for a in doc["arms"]:
        lines.append("| %s | %s | %s | `%s` |" % (a["id"], a["family"],
                                                   json.dumps(a["injection"], sort_keys=True),
                                                   a["rendered_sha256"][:16]))
    lines += ["", "## Competitors", ""]
    lines += ["- %s %s (`%s`): `%s`" % (c["name"], c["version"], c["sha"], c["install"])
              for c in doc["competitors"]] or ["- none"]
    lines += ["", "## Endpoints and design", "",
              "- Primary: %s" % doc["endpoints"]["primary"]]
    lines += ["- Secondary: %s" % s for s in doc["endpoints"].get("secondary", [])]
    m, d = doc["margins"], doc["design"]
    lines += ["- Non-inferiority margin %.1f pp; stratum harm alarm %.1f pp; A/A CI level %s"
              % (m["ni_solve_pp"], m["harm_alarm_pp"], m["aa_ci_level"]),
              "- n=%d, k=%d, seed %d, %d workers, %d bootstrap resamples"
              % (d["n"], d["k"], d["seed"], d["workers"], d["bootstrap_B"]),
              "- Families: decision %s; attribution %s; descriptive %s" % (
                  doc["families"]["decision"], doc["families"]["attribution"],
                  doc["families"]["descriptive"]),
              "", "## Budget and rules", "",
              "- Budget cap: %s USD (%s)" % (doc["budget"]["cap_usd"], doc["budget"]["source"])]
    lines += ["- %s: %s" % (k, v) for k, v in sorted(doc["rules"].items())]
    lines += ["", "Cut order:", ""] + ["- %s" % c for c in doc["cut_order"]]
    return "\n".join(lines) + "\n"


def write(doc, out_dir):
    errors = validate(doc)
    if errors:
        raise ValueError("prereg does not match the schema:\n  " + "\n  ".join(errors))
    os.makedirs(out_dir, exist_ok=True)
    data = json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    sha = ledger.write_once(os.path.join(out_dir, "prereg.json"), data)
    ledger.write_once(os.path.join(out_dir, "PREREG-%s.md" % doc["run_id"]), render_md(doc))
    return sha


# --------------------------------------------------------------------------
# Confirmatory checks
# --------------------------------------------------------------------------

def check(prereg_path, repo, prereg_commit=None, require_clean=True, require_binary=True):
    """Problems that forbid a confirmatory run (empty list: go)."""
    repo = os.path.abspath(repo)
    problems = []
    charter = load_charter(repo)
    if charter is None:
        problems.append("missing charter: %s" % CHARTER)
    if require_clean:
        try:
            st = git(repo, "status", "--porcelain", "--untracked-files=normal").stdout
        except (RuntimeError, OSError) as exc:
            return problems + ["not a git work tree: %s" % exc]
        if st.strip():
            first = st.decode("utf-8", "replace").splitlines()[0]
            problems.append("dirty tree (%s ...): commit or stash before a confirmatory run"
                            % first.strip())
    if not os.path.isfile(prereg_path):
        return problems + ["prereg not found: %s" % prereg_path]
    with open(prereg_path, "rb") as f:
        raw = f.read().replace(b"\r\n", b"\n")    # autocrlf checkouts (P2-1 review)
    try:
        doc = json.loads(raw.decode("utf-8"))
    except ValueError:
        return problems + ["prereg is not valid JSON"]
    problems += ["prereg schema: %s" % e for e in validate(doc)]
    if doc.get("mode") != "confirmatory":
        problems.append("prereg mode is %r, not confirmatory" % doc.get("mode"))
    rel = os.path.relpath(os.path.abspath(prereg_path), repo).replace(os.sep, "/")
    try:
        commit = prereg_commit or git(repo, "log", "-n", "1", "--format=%H", "--",
                                      rel).stdout.decode().strip()
        if not commit:
            problems.append("prereg is not committed: %s" % rel)
        else:
            anc = git(repo, "merge-base", "--is-ancestor", commit, "HEAD", check=False)
            if anc.returncode != 0:
                problems.append("prereg commit %s is not an ancestor of HEAD" % commit[:12])
            shown = git(repo, "show", "%s:%s" % (commit, rel), check=False)
            if shown.returncode != 0 or ledger.sha256_bytes(
                    shown.stdout.replace(b"\r\n", b"\n")) != ledger.sha256_bytes(raw):
                problems.append("prereg hash mismatch: %s differs from commit %s"
                                % (rel, commit[:12]))
        sha = doc.get("tokenme", {}).get("sha")
        if sha and sha != "unknown":
            anc = git(repo, "merge-base", "--is-ancestor", sha, "HEAD", check=False)
            if anc.returncode != 0:
                problems.append("prereg TokenMe SHA %s is not an ancestor of HEAD" % sha[:12])
    except (RuntimeError, OSError) as exc:
        problems.append("git: %s" % exc)
    now_scripts = analysis_hashes(repo)
    for path, want in sorted((doc.get("analysis_scripts") or {}).items()):
        if now_scripts.get(path) != want:
            problems.append("prereg mismatch: %s changed since the pre-registration" % path)
    pack = doc.get("pack") or {}
    ppath = os.path.join(repo, pack.get("path", ""))
    frozen = doc.get("freeze") or {}
    if frozen.get("seal") and frozen.get("pack_dir"):
        # frozen before the unseal (P4-1): the unsealed pack must match the
        # seal committed in Phase 2
        problems += ["pack C: %s" % p for p in _verify_unsealed(
            repo, frozen["seal"], frozen["pack_dir"], frozen.get("seal_sha256"))]
    if not os.path.isfile(ppath) or ledger.sha256_file(ppath) != pack.get("sha256"):
        problems.append("prereg mismatch: task pack %s changed or missing" % pack.get("path"))
    else:
        try:
            pk = load_pack(ppath)
        except ValueError:
            pk = {}
        if pk.get("tasks") is not None and len(pk["tasks"]) != pack.get("n_tasks"):
            problems.append("pack %s has %d tasks, the prereg registered %s"
                            % (pack.get("path"), len(pk["tasks"]), pack.get("n_tasks")))
        if pk.get("contaminated"):
            problems.append("pack %s (pack_id %s) is declared contaminated: tuning and "
                            "exploratory runs only, never confirmatory"
                            % (pack.get("path"), pk.get("pack_id")))
    bundle, _ = plugin_bundle(repo)
    if bundle != doc.get("tokenme", {}).get("plugin_bundle_sha256"):
        problems.append("prereg mismatch: plugin bundle changed")
    if require_binary and str((doc.get("host") or {}).get("binary_sha256") or "unknown") \
            in ("unknown", "None"):
        problems.append("host binary sha256 is not recorded (write the prereg with "
                        "--probe-binary or set host.binary_sha256)")
    for arm in doc.get("arms") or []:
        try:
            got = ledger.sha256_bytes(render_injection(arm["injection"], repo).encode("utf-8"))
        except (OSError, ValueError, KeyError) as exc:
            got = "error: %s" % exc
        if got != arm.get("rendered_sha256"):
            problems.append("prereg mismatch: rendered injection of arm %s changed" % arm["id"])
    problems += spec_problems(doc, repo_arms_dir(repo))
    return problems


def spec_problems(doc, arms_dir):
    """Arm specs (bench/arms/<id>.toml) that changed since the prereg."""
    problems = []
    arms = doc.get("arms") or []
    host = (doc.get("host") or {}).get("name")
    try:
        now = arm_specs(arms, host, arms_dir)
    except Exception as exc:  # a broken arms dir must refuse, not crash
        return ["arm specs unreadable: %s" % exc]
    for arm in arms:
        if "spec" not in arm:
            problems.append("prereg arm %s records no resolved spec (re-write the prereg)"
                            % arm["id"])
            continue
        if arm.get("spec_sha256") != (now.get(arm["id"]) or (None, None))[1]:
            problems.append("prereg mismatch: bench/arms/%s.toml changed, appeared or "
                            "disappeared since the pre-registration" % arm["id"])
    return problems


def code_root_problems(doc, code_root):
    """The checkout whose runner, hosts, scorer and tokenme code actually run
    must match the prereg too, not only --repo (P2-1 review)."""
    problems = []
    now = analysis_hashes(code_root)
    for path, want in sorted((doc.get("analysis_scripts") or {}).items()):
        if now.get(path) != want:
            problems.append("running code differs from the prereg: %s in %s" % (path, code_root))
    bundle, _ = plugin_bundle(code_root)
    if bundle != (doc.get("tokenme") or {}).get("plugin_bundle_sha256"):
        problems.append("running code differs from the prereg: plugin bundle (tokenme/, "
                        "hooks, skills) in %s" % code_root)
    return problems


# --------------------------------------------------------------------------
# Freeze of the confirmatory run (P4-1)
# --------------------------------------------------------------------------

FREEZE_TAG = "v0.5.0-rc1"
HELDOUT_SEAL = "bench/tasks/heldout_C.sha256"
DRAFT = "bench/prereg/PREREG-C1.draft.md"
P39_BEGIN, P39_END = "<!-- P3-9 FREEZE BEGIN -->", "<!-- P3-9 FREEZE END -->"
PENDING = "PENDING"


def pending_paths(node, path="$"):
    """JSON paths of every string in *node* that still says PENDING."""
    out = []
    if isinstance(node, dict):
        for k, v in sorted(node.items()):
            if not str(k).startswith("_"):      # _comment keys are prose
                out += pending_paths(v, "%s.%s" % (path, k))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            out += pending_paths(v, "%s[%d]" % (path, i))
    elif isinstance(node, str) and PENDING in node:
        out.append(path)
    return out


def dirty_problems(repo):
    try:
        st = git(repo, "status", "--porcelain", "--untracked-files=normal").stdout
    except (RuntimeError, OSError) as exc:
        return ["not a git work tree: %s" % exc]
    if st.strip():
        first = st.decode("utf-8", "replace").splitlines()[0]
        return ["dirty tree (%s ...): commit or stash before the freeze" % first.strip()]
    return []


def _packlib():
    tasks_dir = os.path.join(HERE, "tasks")
    if tasks_dir not in sys.path:
        sys.path.insert(0, tasks_dir)
    import packlib
    return packlib


def _seal_sha(repo, seal_rel):
    with open(os.path.join(repo, seal_rel), "rb") as f:
        return ledger.sha256_bytes(f.read().replace(b"\r\n", b"\n"))


def _verify_unsealed(repo, seal_rel, pack_dir, seal_sha=None):
    """Problems of the unsealed pack against the committed seal (run time)."""
    if not os.path.isdir(pack_dir):
        return ["not unsealed yet: no directory %s" % pack_dir]
    if seal_sha and _seal_sha(repo, seal_rel) != seal_sha:
        return ["%s changed since the freeze" % seal_rel]
    return _packlib().verify_seal(pack_dir, os.path.join(repo, seal_rel))


def sealed_entry(repo, seal_rel, pack_dir, pack_path):
    """sha256 the committed seal records for *pack_path* inside *pack_dir*
    (None when the seal has no such file)."""
    rel = os.path.relpath(os.path.abspath(pack_path), os.path.abspath(pack_dir))
    rel = rel.replace(os.sep, "/")
    for line in _packlib().read_seal(os.path.join(repo, seal_rel)):
        digest, _, name = line.partition("  ")
        if name == rel:
            return digest
    return None


def seal_history_problems(repo, seal_rel=HELDOUT_SEAL, pack_dir=None):
    """The held-out seal must have been touched by exactly one commit (the
    Phase 2 seal). Pack C must still be sealed: P4-1 commits the prereg
    first and unseals after it, so a pack already present at *pack_dir* is
    refused; bench/runner.py --confirmatory checks it against the seal once
    it is unsealed (check())."""
    problems = []
    try:
        log = git(repo, "log", "--format=%H", "--follow", "--", seal_rel).stdout
    except (RuntimeError, OSError) as exc:
        return ["git log %s: %s" % (seal_rel, exc)]
    commits = [c for c in log.decode().split() if c]
    if len(commits) != 1:
        problems.append("%s was touched by %d commits; the seal must be committed exactly "
                        "once (a re-seal needs a new pack)" % (seal_rel, len(commits)))
    if pack_dir is None:
        problems.append("no pack C directory given (pack_dir: where pack C will be "
                        "unsealed after the prereg commit)")
    elif os.path.isdir(pack_dir) and os.listdir(pack_dir):
        problems.append("pack C is already unsealed at %s; P4-1 commits the prereg before "
                        "the unseal (move the pack away and freeze again)" % pack_dir)
    if not os.path.isfile(os.path.join(repo, seal_rel)) or \
            not _packlib().read_seal(os.path.join(repo, seal_rel)):
        problems.append("%s records no sealed pack" % seal_rel)
    return problems


def draft_freeze_problems(repo, draft_rel=DRAFT):
    """The P3-9 freeze block of the draft must be filled in (no PENDING)."""
    path = os.path.join(repo, draft_rel)
    if not os.path.isfile(path):
        return ["missing %s" % draft_rel]
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if P39_BEGIN not in text or P39_END not in text:
        return ["%s has no P3-9 freeze block" % draft_rel]
    block = text.split(P39_BEGIN, 1)[1].split(P39_END, 1)[0]
    if PENDING in block or not block.strip():
        return ["%s: the P3-9 freeze block is still PENDING (bench/select.py freeze)"
                % draft_rel]
    return []


def tag_sha(repo, tag):
    out = git(repo, "rev-parse", "-q", "--verify", "refs/tags/%s^{commit}" % tag, check=False)
    return out.stdout.decode().strip() if out.returncode == 0 else None


def _run_pack(run, repo):
    p = run.get("pack")
    if not p or PENDING in str(p):
        return None
    return p if os.path.isabs(p) else os.path.join(repo, p)


def _inside(path, base):
    a = os.path.normcase(os.path.abspath(path))
    b = os.path.normcase(os.path.abspath(base))
    try:
        return os.path.commonpath([a, b]) == b
    except ValueError:          # another drive on Windows
        return False


def _pack_dir(spec, repo, pack_dir=None):
    pd = pack_dir or spec.get("pack_dir")
    if not pd or PENDING in str(pd):
        return None
    return pd if os.path.isabs(pd) else os.path.join(repo, pd)


def freeze_problems(spec, repo, tag=FREEZE_TAG, pack_dir=None):
    """Everything that forbids writing the confirmatory preregs (empty: go)."""
    problems = dirty_problems(repo)
    problems += ["design still PENDING at %s" % p for p in pending_paths(spec)]
    charter = load_charter(repo)
    if charter is None:
        problems.append("missing charter: %s" % CHARTER)
    elif charter.get("status") == "template":
        problems.append("charter is still a template (bench/charter.json status)")
    sha = tag_sha(repo, tag)
    if sha is None:
        problems.append("tag %s does not exist (the P3-9 freeze tag comes first)" % tag)
    elif git(repo, "merge-base", "--is-ancestor", sha, "HEAD", check=False).returncode != 0:
        problems.append("tag %s is not an ancestor of HEAD" % tag)
    problems += draft_freeze_problems(repo)
    pd = _pack_dir(spec, repo, pack_dir)
    problems += seal_history_problems(repo, spec.get("seal", HELDOUT_SEAL), pd)
    runs = spec.get("runs")
    if not isinstance(runs, list) or not runs:
        problems.append("design has no runs")
    else:
        ids = [r.get("run_id") for r in runs]
        if len(set(ids)) != len(ids):
            problems.append("duplicate run ids: %s" % ids)
        hosts_seen = {(r.get("host") or {}).get("name") for r in runs}
        for h in ("claude-code", "codex"):
            if h not in hosts_seen:
                problems.append("no run for host %s (P4-1 freezes both hosts)" % h)
        out = os.path.join(repo, spec.get("out", "bench/prereg/c1"))
        seal_rel = spec.get("seal", HELDOUT_SEAL)
        for r in runs:
            ppath = _run_pack(r, repo)
            if pd and ppath and _inside(ppath, pd):
                # a run on sealed pack C: n and the pack hash come from the
                # design and the seal, not from the (not yet unsealed) pack
                n = (r.get("sizing") or {}).get("n")
                if not isinstance(n, int) or isinstance(n, bool) or n < 1:
                    problems.append("run %s: sizing.n (the sealed pack's task count) is not "
                                    "a positive integer" % r.get("run_id"))
                if os.path.isfile(os.path.join(repo, seal_rel)) and \
                        sealed_entry(repo, seal_rel, pd, ppath) is None:
                    problems.append("run %s: pack %s is not in the seal %s"
                                    % (r.get("run_id"), r["pack"], seal_rel))
            if os.path.exists(os.path.join(out, str(r.get("run_id")), "prereg.json")):
                problems.append("prereg for run %s already exists (write-once)"
                                % r.get("run_id"))
    return problems


def freeze(spec, repo, tag=FREEZE_TAG, probe_binary=False, pack_dir=None, now=None):
    """Write one prereg per run plus bench/prereg/PREREG-C1.md (P4-1).

    Refuses (ValueError) on any freeze problem: a dirty tree, PENDING values,
    no freeze tag, an unfilled P3-9 block, a seal touched by more than one
    commit, a run pack the seal does not list, or a pack C that is already
    unsealed. Pack C stays sealed: each prereg takes its pack sha256 from the
    committed seal and n from sizing.n, and records the seal and pack_dir so
    `bench/runner.py --confirmatory` checks the unsealed pack after the
    prereg commit."""
    repo = os.path.abspath(repo)
    problems = freeze_problems(spec, repo, tag, pack_dir)
    if problems:
        raise ValueError("freeze refused:\n  " + "\n  ".join(problems))
    raw = json.dumps(spec, sort_keys=True).encode("utf-8")
    seal_rel = spec.get("seal", HELDOUT_SEAL)
    pd = _pack_dir(spec, repo, pack_dir)
    frozen = {"tag": tag, "tag_sha": tag_sha(repo, tag),
              "seal_sha256": _seal_sha(repo, seal_rel), "seal": seal_rel,
              "pack_dir": pd.replace(os.sep, "/"),
              "design_sha256": ledger.sha256_bytes(raw)}
    out = os.path.join(repo, spec.get("out", "bench/prereg/c1"))
    written = []
    for run in spec["runs"]:
        design = dict(run, mode="confirmatory", freeze=frozen)
        ppath = _run_pack(run, repo)
        if _inside(ppath, pd):
            design["_sealed_pack"] = {"sha256": sealed_entry(repo, seal_rel, pd, ppath),
                                      "n_tasks": run["sizing"]["n"],
                                      "strata": run["sizing"].get("strata")}
        for key in ("budget", "decision_rules", "cut_order"):
            if key in spec and key not in design:
                design[key] = spec[key]
        doc = build(design, repo, probe_binary=probe_binary, now=now)
        sha = write(doc, os.path.join(out, run["run_id"]))
        written.append((run["run_id"], doc, sha))
    index = render_index(frozen, written, out, repo)
    ledger.write_once(os.path.join(repo, spec.get("index", "bench/prereg/PREREG-C1.md")), index)
    return written


def render_index(frozen, written, out, repo):
    lines = ["# PREREG-C1 (registered)", "",
             "Generated by `python bench/prereg.py freeze`. Commit this file and every "
             "prereg.json below in one commit after tag `%s`; pack C is unsealed only "
             "after that commit, and `bench/runner.py --confirmatory` refuses any run "
             "whose code, policy text, compressor thresholds, arms or analysis scripts "
             "differ from these hashes." % frozen["tag"], "",
             "- Freeze tag `%s` at `%s`" % (frozen["tag"], frozen["tag_sha"]),
             "- Held-out seal sha256 `%s`" % frozen["seal_sha256"],
             "- Design sha256 `%s`" % frozen["design_sha256"], "",
             "| run | host | arms | n | k | prereg.json sha256 |", "|---|---|---|---|---|---|"]
    for run_id, doc, sha in written:
        rel = os.path.relpath(os.path.join(out, run_id, "prereg.json"), repo).replace(os.sep, "/")
        lines.append("| %s | %s | %s | %d | %d | `%s` (%s) |" % (
            run_id, doc["host"]["name"], ", ".join(a["id"] for a in doc["arms"]),
            doc["design"]["n"], doc["design"]["k"], sha, rel))
    rules = written[0][1].get("decision_rules") or DECISION_RULES
    lines += ["", "## Decision rules (P4-2)", ""]
    lines += ["- %s: %s" % (k, json.dumps(v, sort_keys=True) if isinstance(v, dict) else v)
              for k, v in sorted(rules.items())]
    b = written[0][1]["budget"]
    lines += ["", "## Budget", "", "- Cap %s USD (%s)" % (b["cap_usd"], b["source"]),
              "", "Cut order:", ""] + ["- %s" % c for c in written[0][1]["cut_order"]]
    return "\n".join(lines) + "\n"


def parse_utc(text):
    """A UTC datetime from an ISO 8601 timestamp (Z or an offset)."""
    text = str(text).strip().replace("Z", "+00:00")
    main, sign, tz = text, "", ""
    for ch in "+-":
        idx = text.rfind(ch)
        if idx > 10:        # an offset, not a date separator
            main, sign, tz = text[:idx], ch, text[idx + 1:]
            break
    if "." in main:         # fromisoformat before 3.11 wants 6 fraction digits
        head, _, frac = main.partition(".")
        main = "%s.%s" % (head, (frac + "000000")[:6])
    dt = _dt.datetime.fromisoformat(main + (sign + tz if sign else ""))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_dt.timezone.utc)
    return dt.astimezone(_dt.timezone.utc)


def commit_time_utc(repo, commit):
    out = git(repo, "show", "-s", "--format=%cI", commit).stdout.decode().strip()
    return parse_utc(out).strftime("%Y-%m-%dT%H:%M:%SZ")


def prereg_commit(repo, prereg_path):
    """The last commit that touched *prereg_path* (None when uncommitted)."""
    rel = os.path.relpath(os.path.abspath(prereg_path), repo).replace(os.sep, "/")
    try:
        out = git(repo, "log", "-n", "1", "--format=%H", "--", rel).stdout.decode().strip()
    except (RuntimeError, OSError):
        return None
    return out or None


def timeline_problems(root, repo):
    """The prereg commit must be an ancestor of the commit the run started
    from, and the first attempt must start after the prereg commit (P4-1)."""
    problems = []
    if not os.path.isdir(root):
        return ["no result root %s" % root]
    manifests = sorted(n for n in os.listdir(root) if n.startswith("run-") and n.endswith(".json"))
    if not manifests:
        return ["no run manifest in %s" % root]
    for name in manifests:
        try:
            with open(os.path.join(root, name), encoding="utf-8") as f:
                man = json.load(f)
        except (OSError, ValueError) as exc:
            problems.append("%s: unreadable run manifest (%s)" % (name, exc))
            continue
        if not isinstance(man, dict):
            problems.append("%s: run manifest is not a JSON object" % name)
            continue
        if man.get("mode") != "CONFIRMATORY":
            problems.append("%s: mode %s, not CONFIRMATORY" % (name, man.get("mode")))
            continue
        pc, head = man.get("prereg_commit"), man.get("repo_head")
        if not pc or not head:
            problems.append("%s records no prereg_commit/repo_head" % name)
            continue
        if git(repo, "merge-base", "--is-ancestor", pc, head, check=False).returncode != 0:
            problems.append("%s: prereg commit %s is not an ancestor of the run commit %s"
                            % (name, pc[:12], head[:12]))
        try:
            when = parse_utc(commit_time_utc(repo, pc))
        except (RuntimeError, OSError, ValueError) as exc:
            problems.append("%s: prereg commit time: %s" % (name, exc))
            continue
        # ledger.py verify trusts the recorded time, so it must match git's
        try:
            recorded = parse_utc(man.get("prereg_commit_utc"))
        except (TypeError, ValueError):
            recorded = None
        if recorded != when:
            problems.append("%s: recorded prereg_commit_utc %r does not match the prereg "
                            "commit time %s" % (name, man.get("prereg_commit_utc"),
                                                when.strftime("%Y-%m-%dT%H:%M:%SZ")))
        try:
            starts = [(parse_utc(r["started_utc"]), r["started_utc"])
                      for r in ledger.read_records(os.path.join(root, ledger.ATTEMPTS))
                      if r.get("run_id") == man.get("run_id") and r.get("started_utc")]
        except (OSError, ValueError, TypeError) as exc:
            problems.append("%s: unreadable attempts (%s)" % (name, exc))
            continue
        if starts and min(starts)[0] <= when:
            problems.append("%s: first attempt %s is not later than the prereg commit time %s"
                            % (name, min(starts)[1], when.strftime("%Y-%m-%dT%H:%M:%SZ")))
    return problems



def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    w = sub.add_parser("write")
    w.add_argument("--design", required=True)
    w.add_argument("--out", required=True)
    w.add_argument("--repo", default=CODE_ROOT)
    w.add_argument("--probe-binary", action="store_true",
                   help="run the host CLI's --version and hash its binary (no API call)")
    c = sub.add_parser("check")
    c.add_argument("--prereg", required=True)
    c.add_argument("--repo", default=CODE_ROOT)
    c.add_argument("--prereg-commit")
    z = sub.add_parser("freeze", help="write the confirmatory preregs for both hosts (P4-1)")
    z.add_argument("--design", required=True, help="bench/prereg/c1.json")
    z.add_argument("--repo", default=CODE_ROOT)
    z.add_argument("--tag", default=FREEZE_TAG)
    z.add_argument("--pack-dir", help="where pack C will be unsealed after the prereg commit "
                                      "(default: design pack_dir); it must not exist yet")
    z.add_argument("--probe-binary", action="store_true")
    z.add_argument("--check-only", action="store_true",
                   help="list what blocks the freeze; write nothing")
    t = sub.add_parser("timeline", help="prereg commit before the run (P4-1)")
    t.add_argument("root")
    t.add_argument("--repo", default=CODE_ROOT)
    args = ap.parse_args(argv)
    if args.cmd == "write":
        with open(args.design, encoding="utf-8") as f:
            design = json.load(f)
        try:
            doc = build(design, args.repo, probe_binary=args.probe_binary)
            sha = write(doc, args.out)
        except (ValueError, KeyError, FileExistsError) as exc:
            print("prereg: %s" % exc, file=sys.stderr)
            return 2
        print("WROTE %s (sha256 %s)" % (os.path.join(args.out, "prereg.json"), sha))
        return 0
    if args.cmd == "check":
        problems = check(args.prereg, args.repo, args.prereg_commit)
        for p in problems:
            print("REFUSED: %s" % p)
        if not problems:
            print("OK: prereg matches the tree")
        return 1 if problems else 0
    if args.cmd == "freeze":
        try:
            with open(args.design, encoding="utf-8") as f:
                spec = json.load(f)
        except (OSError, ValueError) as exc:
            print("prereg: %s" % exc, file=sys.stderr)
            return 2
        if args.check_only:
            problems = freeze_problems(spec, os.path.abspath(args.repo), args.tag,
                                       args.pack_dir)
            for p in problems:
                print("REFUSED: %s" % p)
            if not problems:
                print("OK: nothing blocks the freeze")
            return 1 if problems else 0
        try:
            written = freeze(spec, args.repo, args.tag, args.probe_binary, args.pack_dir)
        except ValueError as exc:
            print("prereg: %s" % exc, file=sys.stderr)
            return 1
        except (KeyError, FileExistsError) as exc:
            print("prereg: %s" % exc, file=sys.stderr)
            return 2
        for run_id, _, sha in written:
            print("WROTE prereg %s (sha256 %s)" % (run_id, sha))
        print("next: commit bench/prereg/PREREG-C1.md and the prereg.json files in one "
              "commit, then unseal pack C")
        return 0
    if args.cmd == "timeline":
        problems = timeline_problems(args.root, os.path.abspath(args.repo))
        for p in problems:
            print("REFUSED: %s" % p)
        if not problems:
            print("OK: every confirmatory attempt started after its prereg commit")
        return 1 if problems else 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
