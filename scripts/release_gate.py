"""Release gate (P4-3): refuse to publish unless every check passes.

  python scripts/release_gate.py --tag v0.5.0rc1 [--open-blockers N] [--root DIR]
  python scripts/release_gate.py --only claims_lint --root FIXTURE    (dry run)

Checks, in order (each one names its command):
  version        the tag (vX.Y.Z or vX.Y.ZrcN) equals the version in
                 pyproject.toml and tokenme/__init__.py. The hyphen form
                 vX.Y.Z-rcN is the P3-9/P4-1 protocol freeze tag, never a
                 release (release.yml does not trigger on it);
  claims_lint    scripts/claims_lint.py exits 0 (README cost/token numbers
                 only with confirmatory, prereg-hashed anchors);
  recompute      benchmark/recompute.py --check CLAIMS.md exits 0;
  wheel          tests/test_plugin_package.py passes with the wheel build
                 required (TOKENME_REQUIRE_WHEEL=1: a skip is a failure);
  defaults       tests/test_defaults_match_gates.py passes (the defaults,
                 hooks.json and README/CLAIMS blocks match the gates);
  soak           a final release only: its newest release candidate tag is an
                 annotated tag at least 7 days old (tagger date, and never
                 older than its commit), the final tag points at that same
                 commit, and --open-blockers (open P0/P1 field issues,
                 counted by the workflow) is 0. A pre-release skips it. A
                 lightweight rc tag has no creation date of its own (git
                 reports the commit date), so it is refused. The tagger date
                 is still set by whoever tags: the soak trusts the
                 maintainer's clock, the 'next' since column of
                 docs/RELEASE_CHECKLIST.md records the publish date.

Exit codes: 0 every check passed (publish may go ahead), 1 refused,
2 usage error. The workflow (.github/workflows/release.yml) runs this
before any publish job. Python 3.8+, stdlib only, no network.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHECKS = ("version", "claims_lint", "recompute", "wheel", "defaults", "soak")
SOAK_DAYS = 7
# vX.Y.Z or vX.Y.ZrcN; vX.Y.Z-rcN is the protocol freeze tag (bench/prereg.py
# FREEZE_TAG), not a release, so it neither publishes nor counts as a soak
TAG = re.compile(r"^v(?P<base>\d+\.\d+\.\d+)(?P<pre>rc\d+)?$")


def pep440(tag):
    """'v0.5.0rc1' -> ('0.5.0rc1', '0.5.0', 'rc1'); None for other names
    (the freeze tag 'v0.5.0-rc1' included)."""
    m = TAG.match(tag or "")
    if not m:
        return None
    return m.group("base") + (m.group("pre") or ""), m.group("base"), m.group("pre")


def _run(cmd, root, env=None, cwd=None):
    e = dict(os.environ)
    e.update(env or {})
    proc = subprocess.run(cmd, cwd=cwd or root, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, env=e, timeout=1800)
    tail = proc.stdout.decode("utf-8", "replace").strip().splitlines()[-8:]
    return proc.returncode, tail


def check_version(root, tag):
    v = pep440(tag)
    if v is None:
        return ["tag %r is not vX.Y.Z or vX.Y.ZrcN (vX.Y.Z-rcN is the protocol freeze "
                "tag, not a release)" % tag]
    out = []
    with open(os.path.join(root, "pyproject.toml"), encoding="utf-8") as f:
        m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', f.read())
    if not m or m.group(1) != v[0]:
        out.append("pyproject.toml version %s is not the tag's %s"
                   % (m.group(1) if m else "missing", v[0]))
    init = os.path.join(root, "tokenme", "__init__.py")
    if os.path.isfile(init):
        with open(init, encoding="utf-8") as f:
            m = re.search(r'(?m)^__version__\s*=\s*"([^"]+)"', f.read())
        if not m or m.group(1) != v[0]:
            out.append("tokenme/__init__.py version %s is not the tag's %s"
                       % (m.group(1) if m else "missing", v[0]))
    return out


def check_cmd(name, cmd, root, env=None, cwd=None):
    rc, tail = _run(cmd, root, env, cwd)
    if rc != 0:
        return ["%s failed (exit %d): %s" % (name, rc, " | ".join(tail))]
    return []


def _utc(text):
    text = text.strip()
    if not text:
        return None
    return _dt.datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(_dt.timezone.utc)


def rc_tags(root, base):
    """[(tag, soak start UTC or None, commit sha)] of base's release candidates,
    oldest first. The soak start is the annotated tag's tagger date, never
    earlier than its commit's committer date; None for a lightweight tag."""
    fmt = "%09".join(("%(refname:short)", "%(objecttype)", "%(taggerdate:iso-strict)",
                      "%(*committerdate:iso-strict)", "%(*objectname)", "%(objectname)"))
    proc = subprocess.run(["git", "-C", root, "for-each-ref", "--sort=creatordate",
                           "--format=" + fmt, "refs/tags"],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    out = []
    for line in proc.stdout.decode("utf-8", "replace").splitlines():
        parts = line.split("\t")
        if len(parts) != 6:
            continue
        name, kind, tagged, committed, peeled, obj = parts
        v = pep440(name)
        if not (v and v[1] == base and v[2]):
            continue
        if kind != "tag":           # lightweight: no creation date of its own
            out.append((name, None, obj))
            continue
        start = max(d for d in (_utc(tagged), _utc(committed)) if d is not None)
        out.append((name, start, peeled or obj))
    return out


def tag_commit(root, tag):
    """The commit a tag points at (peeled), or None."""
    proc = subprocess.run(["git", "-C", root, "rev-parse", "-q", "--verify",
                           tag + "^{commit}"], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=60)
    sha = proc.stdout.decode("utf-8", "replace").strip()
    return sha if proc.returncode == 0 and sha else None


def check_soak(root, tag, open_blockers, now=None):
    v = pep440(tag)
    if v is None:
        return ["tag %r is not a release tag" % tag]
    if v[2]:
        return []                       # a pre-release is the soak itself
    now = now or _dt.datetime.now(_dt.timezone.utc)
    out = []
    rcs = rc_tags(root, v[1])
    if not rcs:
        out.append("no release candidate tag for %s: publish %src1 first and let it soak "
                   "%d days" % (v[1], v[1], SOAK_DAYS))
    else:
        # the newest candidate by rc number, not by (forgeable) date
        name, when, commit = sorted(rcs, key=lambda r: int(pep440(r[0])[2][2:]))[-1]
        if when is None:
            out.append("candidate %s is a lightweight tag with no creation date; tag "
                       "candidates with `git tag -a`" % name)
        else:
            age = (now - when).total_seconds() / 86400.0
            if age < SOAK_DAYS:
                out.append("newest candidate %s is %.1f days old; the final release waits "
                           "%d days" % (name, age, SOAK_DAYS))
        final = tag_commit(root, tag)
        if final is None:
            out.append("tag %s does not exist in this checkout" % tag)
        elif final != commit:
            out.append("tag %s points at %s, not at the soaked candidate %s (%s): a "
                       "changed commit needs a new candidate and a new soak"
                       % (tag, final[:12], name, commit[:12]))
    if open_blockers is None:
        out.append("open P0/P1 field issues not counted (pass --open-blockers)")
    elif open_blockers > 0:
        out.append("%d open P0/P1 field issue(s)" % open_blockers)
    return out


def run(root, tag, only=None, open_blockers=None, now=None):
    """{check: [problems]} for the selected checks."""
    py = sys.executable
    tests = os.path.join(root, "tests")
    plan = {
        "version": lambda: check_version(root, tag) if tag else ["no --tag given"],
        "claims_lint": lambda: check_cmd(
            "claims_lint", [py, os.path.join(root, "scripts", "claims_lint.py"),
                            "--root", root], root),
        "recompute": lambda: check_cmd(
            "recompute", [py, os.path.join(root, "benchmark", "recompute.py"), "--check",
                          "CLAIMS.md"], root),
        "wheel": lambda: check_cmd(
            "wheel contents", [py, "-m", "unittest", "test_plugin_package"], root,
            {"TOKENME_REQUIRE_WHEEL": "1",
             "TOKENME_WHEEL_PYTHON": os.environ.get("TOKENME_WHEEL_PYTHON", py)}, tests),
        "defaults": lambda: check_cmd(
            "defaults match gates", [py, "-m", "unittest", "test_defaults_match_gates"],
            root, None, tests),
        "soak": lambda: check_soak(root, tag, open_blockers, now) if tag else [],
    }
    return {name: plan[name]() for name in CHECKS if not only or name in only}


def main(argv=None):
    ap = argparse.ArgumentParser(description="refuse to publish unless every check passes")
    ap.add_argument("--tag", help="the release tag (default: GITHUB_REF_NAME)")
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--only", action="append", choices=CHECKS,
                    help="run only this check (repeatable; a dry run on a fixture)")
    ap.add_argument("--open-blockers", type=int,
                    help="open P0/P1 field issues (the workflow counts them)")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    tag = args.tag or os.environ.get("GITHUB_REF_NAME")
    results = run(os.path.abspath(args.root), tag, args.only, args.open_blockers)
    refused = False
    for name, problems in results.items():
        if problems:
            refused = True
            for p in problems:
                print("REFUSED %s: %s" % (name, p))
        else:
            print("OK      %s" % name)
    if refused:
        print("release gate: refusing to publish %s" % (tag or "(no tag)"))
        return 1
    print("release gate: every check passed for %s; publishing may go ahead" % tag)
    return 0


if __name__ == "__main__":
    sys.exit(main())
