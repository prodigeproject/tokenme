"""Vendor install recipes for competitor arms (P2-4), as data.

  python bench/arms/install.py plan [ARM...] [--host claude-code] [--vendor-root DIR]
  python bench/arms/install.py execute ARM --vendor-root DIR     # container only

`plan` prints, per arm, the pinned version and sha, the licence note and the
vendor's install steps with ${VENDOR_ROOT} and ${SOURCE} filled in. It runs
nothing.

`execute` refuses (exit 2) unless every one of these holds, so that no
competitor (or its test suite) is ever installed on a workstation:
  - Linux, inside the disposable container (/.dockerenv exists and
    TOKENME_BENCH_IN_CONTAINER=1, as bench/container/Dockerfile sets);
  - the arm's recipe is verified (vendor.verified = true) and its source is
    a real URL, not an OWNER placeholder;
  - --vendor-root is given.
Per-cell steps ('per cell: ...') are never run here: the runner applies them
against each cell's sandboxed HOME / CLAUDE_CONFIG_DIR / CODEX_HOME.
hostcheck snapshots (scripts/hostcheck.py) are taken before and after.

Nothing here has been executed: every competitor install is deferred to the
container run.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import armlib  # noqa: E402

CONTAINER_ENV = "TOKENME_BENCH_IN_CONTAINER"
PER_CELL = "per cell:"


def fill(step, vendor_root, source):
    return step.replace("${VENDOR_ROOT}", vendor_root).replace("${SOURCE}", source)


def plan(arm, host, vendor_root="${VENDOR_ROOT}"):
    """The install plan of one vendor arm on *host* (a dict; nothing runs)."""
    v = arm.get("vendor")
    if not v:
        return {"arm": arm["id"], "install_method": arm["install_method"], "steps": []}
    steps = v["install"].get(host)
    if steps is None:
        raise armlib.ArmError("arm %s has no install steps for %s" % (arm["id"], host))
    filled = [fill(s, vendor_root, v["source"]) for s in steps]
    return {"arm": arm["id"], "name": v["name"], "version": v["version"], "sha": v["sha"],
            "license": v["license"], "run_as": v["run_as"], "vendored": v["vendored"],
            "verified": v["verified"], "source": v["source"], "host": host,
            "container_steps": [s for s in filled if not s.startswith(PER_CELL)],
            "per_cell_steps": [s[len(PER_CELL):].strip() for s in filled
                               if s.startswith(PER_CELL)],
            "post_cell": dict(v.get("post_cell") or {}),
            "uninstall": [fill(s, vendor_root, v["source"]) for s in v.get("uninstall", [])]}


def execute_problems(arm, vendor_root, environ=None, platform=None, dockerenv=None):
    """Why `execute` must refuse (empty: it may run)."""
    environ = os.environ if environ is None else environ
    platform = sys.platform if platform is None else platform
    dockerenv = os.path.exists("/.dockerenv") if dockerenv is None else dockerenv
    out = []
    if not platform.startswith("linux"):
        out.append("not Linux: competitor installs run only in the disposable container")
    if not dockerenv or environ.get(CONTAINER_ENV) != "1":
        out.append("not inside the bench container (/.dockerenv and %s=1)" % CONTAINER_ENV)
    v = arm.get("vendor")
    if not v:
        out.append("arm %s is not a vendor arm" % arm["id"])
    else:
        if not v.get("verified"):
            out.append("recipe not verified against the vendor's docs (vendor.verified)")
        if not str(v.get("source", "")).startswith("https://"):
            out.append("source is a placeholder: %s" % v.get("source"))
    if not vendor_root:
        out.append("--vendor-root is required")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("plan")
    p.add_argument("arms", nargs="*")
    p.add_argument("--host", default="claude-code")
    p.add_argument("--vendor-root", default="${VENDOR_ROOT}")
    e = sub.add_parser("execute")
    e.add_argument("arm")
    e.add_argument("--host", default="claude-code")
    e.add_argument("--vendor-root")
    args = ap.parse_args(argv)
    arms, problems = armlib.load_all()
    if args.cmd == "plan":
        ids = args.arms or sorted(a for a, x in arms.items() if x.get("vendor"))
        try:
            out = [plan(arms[i], args.host, args.vendor_root) for i in ids]
        except (KeyError, armlib.ArmError) as exc:
            print("install: %s" % exc, file=sys.stderr)
            return 2
        print(json.dumps(out, indent=2, sort_keys=True))
        return 0
    if args.cmd == "execute":
        arm = arms.get(args.arm)
        if arm is None:
            print("refused: unknown or invalid arm %s %s" % (args.arm, problems.get(
                args.arm + ".toml", "")), file=sys.stderr)
            return 2
        why = execute_problems(arm, args.vendor_root)
        if why:
            for w in why:
                print("refused: %s" % w, file=sys.stderr)
            return 2
        pl = plan(arm, args.host, args.vendor_root)
        for step in pl["container_steps"]:
            print("+ " + step, flush=True)
            rc = subprocess.call(step, shell=True)
            if rc:
                print("install step failed (%d): %s" % (rc, step), file=sys.stderr)
                return 1
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
