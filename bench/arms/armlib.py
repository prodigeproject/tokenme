"""Benchmark arms as data (P2-4): load, validate and resolve bench/arms/*.toml.

An arm file says what runs, how it is installed and how a cell proves the arm
was active. The rules JSON Schema cannot express live in validate():

  - A competitor name (ponytail, rtk, caveman, squeez, token-optimizer) in
    the id, title or vendor block makes the arm a shipped-product arm: it
    needs install_method 'vendor', a pinned version and sha, the vendor's
    install steps and at least one activation probe. A prompt-text imitation
    of a competitor is therefore not expressible (and 'text' is not an
    injection kind at all).
  - token-optimizer is excluded (PolyForm Noncommercial, and not needed).
  - Competitor arms are 'descriptive' only, so they never share a Holm
    family with TokenMe's own decisions.
  - TokenMe arms install from this checkout ('repo_plugin') and need a probe;
    baselines install nothing and inject nothing.
  - Activation gates: competitor >= 0.90 per cell before any comparative
    statement, TokenMe treatment >= 0.99 (KPI); see activation.py.

resolve() turns an arm into the runner/prereg arm dict
({id, family, injection, neutral?, activation, ...}); 'attribution' becomes
the prereg family 'neutral', and a neutral_policy injection picks the
length-matched neutral of the design's TokenMe candidate.

Dev tooling (Python 3.11+ for tomllib); the runtime package never imports it.
"""
from __future__ import annotations

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BENCH = os.path.dirname(HERE)
CODE_ROOT = os.path.dirname(BENCH)
for _p in (BENCH, CODE_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    import tomllib
except ImportError:          # Python < 3.11
    tomllib = None

SCHEMA_PATH = os.path.join(HERE, "schema.json")
COMPETITORS = ("ponytail", "rtk", "caveman", "squeez", "token-optimizer")
EXCLUDED = {"token-optimizer": "excluded: PolyForm Noncommercial licence, and not needed"}
THRESHOLDS = {"competitor": 0.90, "tokenme": 0.99}
PREREG_FAMILY = {"control": "control", "aa": "aa", "decision": "decision",
                 "attribution": "neutral", "descriptive": "descriptive"}
FAMILIES_BY_KIND = {"baseline": ("control", "aa"),
                    "tokenme": ("decision", "attribution", "descriptive"),
                    "competitor": ("descriptive",)}
INSTALL_BY_KIND = {"baseline": "none", "tokenme": "repo_plugin", "competitor": "vendor"}
VENDOR_ROOT_ENV = "TOKENME_BENCH_VENDOR_ROOT"
HINT_FLAG = "TOKENME_EXPERIMENTAL_TASK_MODES"


class ArmError(ValueError):
    pass


def _norm(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s or "").lower())


def competitor_named(arm):
    """The competitor an arm names (id, title or vendor name), or None."""
    hay = " ".join(_norm(x) for x in (arm.get("id"), arm.get("title"),
                                       (arm.get("vendor") or {}).get("name")))
    for name in COMPETITORS:
        if re.search(r"(^|-)%s(-|$)" % re.escape(name), hay.replace(" ", "-")):
            return name
    return None


def load(path):
    if tomllib is None:
        raise ArmError("reading arm files needs Python 3.11+ (tomllib)")
    with open(path, "rb") as f:
        try:
            return tomllib.load(f)
        except tomllib.TOMLDecodeError as exc:
            raise ArmError("%s: %s" % (path, exc))


def _schema():
    with open(SCHEMA_PATH, encoding="utf-8") as f:
        return json.load(f)


def validate(arm, path=None):
    """Every problem with *arm* (empty list: valid)."""
    import prereg
    errors = ["schema: " + e for e in prereg.validate(arm, _schema())]
    if path and arm.get("id") != os.path.splitext(os.path.basename(path))[0]:
        errors.append("id %r does not match the file name" % arm.get("id"))
    kind, family = arm.get("kind"), arm.get("family")
    method = arm.get("install_method")
    probes = (arm.get("activation") or {}).get("probes") or []
    named = competitor_named(arm)
    if named in EXCLUDED:
        errors.append("%s is %s" % (named, EXCLUDED[named]))
    if named:
        if method != "vendor":
            errors.append("%s names a shipped competitor, so install_method must be "
                          "'vendor' (no prompt-text imitation arms)" % arm.get("id"))
        if not probes:
            errors.append("%s names a shipped competitor and has no activation probe"
                          % arm.get("id"))
        if kind != "competitor":
            errors.append("%s names a shipped competitor, so kind must be 'competitor'"
                          % arm.get("id"))
    if kind == "competitor" and not named:
        errors.append("a competitor arm must name its product (%s)" % ", ".join(COMPETITORS))
    if kind in INSTALL_BY_KIND and method != INSTALL_BY_KIND[kind]:
        errors.append("kind %s needs install_method %r" % (kind, INSTALL_BY_KIND[kind]))
    if kind in FAMILIES_BY_KIND and family not in FAMILIES_BY_KIND[kind]:
        errors.append("kind %s may only be in famil%s %s" % (
            kind, "y" if len(FAMILIES_BY_KIND[kind]) == 1 else "ies",
            "/".join(FAMILIES_BY_KIND[kind])))
    if method == "vendor" and not arm.get("vendor"):
        errors.append("install_method 'vendor' needs a [vendor] block (version, sha, "
                      "install steps)")
    if method != "vendor" and arm.get("vendor"):
        errors.append("only a vendor arm has a [vendor] block")
    if kind in ("tokenme", "competitor") and not probes:
        errors.append("a %s arm needs an activation probe" % kind)
    if kind == "baseline":
        if probes:
            errors.append("a baseline arm has no activation probe")
        if (arm.get("injection") or {}).get("kind") != "none":
            errors.append("a baseline arm injects nothing")
    thr = (arm.get("activation") or {}).get("threshold")
    if thr is not None and kind in THRESHOLDS and thr < THRESHOLDS[kind]:
        errors.append("activation threshold %.2f is below the %s minimum %.2f"
                      % (thr, kind, THRESHOLDS[kind]))
    inj = arm.get("injection") or {}
    from tokenme import policy
    if inj.get("kind") == "policy" and inj.get("id") not in policy.CANDIDATES:
        errors.append("policy injection id must be one of %s" % ", ".join(policy.CANDIDATES))
    if inj.get("kind") == "neutral_policy":
        m = inj.get("matched") or {}
        if sorted(m) != sorted(policy.CANDIDATES) or any(
                policy.NEUTRAL_FOR.get(n) != c for c, n in m.items()):
            errors.append("neutral_policy.matched must map every candidate to its "
                          "length-matched neutral %s" % json.dumps(
                              {c: n for n, c in policy.NEUTRAL_FOR.items()}, sort_keys=True))
    if (family == "attribution") != (inj.get("kind") == "neutral_policy"):
        errors.append("the attribution family is exactly the neutral_policy arm")
    if family == "decision" and kind == "tokenme" and not arm.get("neutral"):
        errors.append("a TokenMe decision arm names its attribution arm (neutral = ...)")
    for i, p in enumerate(probes):
        pat = p.get("pattern")
        if pat is not None:
            try:
                rx = re.compile(pat, re.M)
            except re.error as exc:
                errors.append("probe %d: bad pattern: %s" % (i, exc))
                continue
            if "example" in p and not rx.search(p["example"]):
                errors.append("probe %d: pattern does not match its example" % i)
        if p["kind"] in ("transcript_regex", "output_regex", "post_cell_regex") and not pat:
            errors.append("probe %d: %s needs a pattern" % (i, p["kind"]))
        if p["kind"] == "bash_prefix" and not p.get("prefix"):
            errors.append("probe %d: bash_prefix needs a prefix" % i)
        if p["kind"] == "post_cell_regex" and not p.get("file"):
            errors.append("probe %d: post_cell_regex needs a file" % i)
    return errors


def arms_dir():
    return HERE


def load_all(directory=None):
    """({id: arm}, {file: [errors]}) for every *.toml in *directory*."""
    directory = directory or HERE
    arms, problems = {}, {}
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".toml"):
            continue
        path = os.path.join(directory, name)
        try:
            arm = load(path)
        except ArmError as exc:
            problems[name] = [str(exc)]
            continue
        errs = validate(arm, path)
        if errs:
            problems[name] = errs
        else:
            arms[arm["id"]] = arm
    return arms, problems


def threshold(arm):
    return (arm.get("activation") or {}).get("threshold") or THRESHOLDS.get(arm.get("kind"))


def _runner_injection(arm, host, candidate):
    inj = dict(arm["injection"])
    kind = inj["kind"]
    if kind == "policy":
        return {"kind": "policy", "id": inj["id"]}
    if kind == "neutral_policy":
        if candidate is None:
            raise ArmError("%s: no TokenMe candidate in the design to length-match"
                           % arm["id"])
        return {"kind": "policy", "id": inj["matched"][candidate]}
    if kind == "route_hint":
        return {"kind": "route_hint", "experimental_task_modes":
                bool(inj.get("experimental_task_modes", True))}
    if arm["install_method"] == "vendor":
        v = arm["vendor"]
        return {"kind": "vendor", "name": v["name"], "version": v["version"],
                "sha": v["sha"], "run_as": v["run_as"]}
    if kind == "plugin_dir":
        return {"kind": "plugin_dir", "path": inj["path"]}
    return {"kind": "none"}


def resolve(arm, host, candidate=None):
    """The runner/prereg arm dict for *arm* on *host*."""
    if host not in arm["hosts"]:
        raise ArmError("arm %s does not run on %s" % (arm["id"], host))
    out = {"id": arm["id"], "family": PREREG_FAMILY[arm["family"]],
           "kind": arm["kind"], "injection": _runner_injection(arm, host, candidate),
           "activation": {"probes": list((arm.get("activation") or {}).get("probes") or []),
                          "threshold": threshold(arm)}}
    if arm.get("neutral"):
        out["neutral"] = arm["neutral"]
    if arm.get("env"):
        out["env"] = dict(arm["env"])
    if arm.get("vendor"):
        v = arm["vendor"]
        out["vendor"] = {"name": v["name"], "version": v["version"], "sha": v["sha"],
                         "run_as": v["run_as"], "post_cell": dict(v.get("post_cell") or {})}
    return out


def design_arms(ids, host, directory=None):
    """Resolved arms for *ids* on *host*; neutral arms match the design's candidate."""
    arms, problems = load_all(directory)
    missing = [i for i in ids if i not in arms]
    if missing:
        detail = "; ".join("%s: %s" % (k, "; ".join(v)) for k, v in sorted(problems.items())
                           if os.path.splitext(k)[0] in missing)
        raise ArmError("unknown or invalid arm(s) %s%s" % (", ".join(missing),
                                                           " (" + detail + ")" if detail else ""))
    cands = sorted({arms[i]["injection"].get("id") for i in ids
                    if arms[i]["injection"]["kind"] == "policy"})
    candidate = cands[0] if len(cands) == 1 else None
    out = []
    for i in ids:
        arm = arms[i]
        if arm["injection"]["kind"] == "neutral_policy" and candidate is None:
            raise ArmError("%s needs exactly one policy candidate in the design (found %s)"
                           % (i, ", ".join(cands) or "none"))
        out.append(resolve(arm, host, candidate))
    ids_set = set(ids)
    for a in out:
        if a.get("neutral") and a["neutral"] not in ids_set:
            a.pop("neutral")          # no attribution pair in this design
    return out


def competitors(resolved, directory=None):
    """The prereg 'competitors' list (name, version, sha, install) for *resolved* arms."""
    arms, _ = load_all(directory)
    out = []
    for a in resolved:
        v = (arms.get(a["id"]) or {}).get("vendor")
        if v:
            steps = []
            for host, cmds in sorted(v["install"].items()):
                steps.append("%s: %s" % (host, " && ".join(cmds)))
            out.append({"name": v["name"], "version": v["version"], "sha": v["sha"],
                        "install": "; ".join(steps)})
    return out


def hint_v01_text(ticket):
    """The retracted v4 treatment for *ticket*, byte-identical (P1-6 flag on)."""
    from tokenme import prompt, router
    old = os.environ.get(HINT_FLAG)
    os.environ[HINT_FLAG] = "1"
    try:
        return prompt.render_instructions(router.adaptive_route(ticket), header=True)
    finally:
        if old is None:
            os.environ.pop(HINT_FLAG, None)
        else:
            os.environ[HINT_FLAG] = old


def hint_renderer_sha256(repo):
    """sha256 over the modules that render tm_hint_v01 (for the prereg)."""
    import hashlib
    h = hashlib.sha256()
    for rel in ("tokenme/_experimental.py", "tokenme/router.py", "tokenme/prompt.py"):
        with open(os.path.join(repo, rel), "rb") as f:
            h.update(rel.encode() + b"\0" + hashlib.sha256(f.read()).hexdigest().encode())
    return h.hexdigest()


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Validate bench/arms/*.toml")
    ap.add_argument("--dir", default=HERE)
    ap.add_argument("--resolve", nargs="*", metavar="ARM")
    ap.add_argument("--host", default="claude-code")
    args = ap.parse_args(argv)
    arms, problems = load_all(args.dir)
    for name, errs in sorted(problems.items()):
        for e in errs:
            print("%s: %s" % (name, e), file=sys.stderr)
    if args.resolve:
        print(json.dumps(design_arms(args.resolve, args.host, args.dir), indent=2,
                         sort_keys=True))
    else:
        print("%d arm(s) valid: %s" % (len(arms), ", ".join(sorted(arms))))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
