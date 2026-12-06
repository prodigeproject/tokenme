"""Read-only host-hygiene snapshot for the maintainer machine and CI (P0-1).

Prints a JSON snapshot of how this host resolves Python: `py --list-paths`
(Windows launcher), the HKCU/HKLM Software\\Python registry keys, PATH, what
`python`, `python3`, `py` and `bash` resolve to, and ~/.local/bin.

With --assert-clean it exits 1 when:
  * the launcher's default (*) interpreter lives under a temp or scratchpad
    directory (a test suite installed it there and it will vanish or drift), or
  * a registered PythonCore entry's executable does not exist.

It never changes anything: no registry writes, no installs, no network.
Remediation is an owner action, e.g. `py uninstall 3.15` or
`py install --refresh`, then re-run this script.

Usage:
  python scripts/hostcheck.py [--assert-clean] [--from-fixture FILE] [--out FILE]
  python scripts/hostcheck.py --compare BEFORE.json AFTER.json   # P2-4 wiring check

--from-fixture reads a snapshot (JSON, or plain `py --list-paths` text)
instead of probing the host; `%TEMP%` in fixture paths expands to the
temp dir. Exit codes: 0 clean, 1 problems found (--assert-clean), 2 usage.
Python 3.8+, stdlib only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

# `-V:3.15 *        C:\...\python.exe` (py --list-paths); the path is optional
# because plain `py --list` prints a description instead.
_PY_LINE = re.compile(r"^\s*-V:(?P<tag>\S+)\s+(?P<default>\*)?\s*(?P<rest>.*?)\s*$")
_SCRATCH_MARKERS = ("scratchpad",)


def _temp_roots():
    roots = {tempfile.gettempdir()}
    for var in ("TEMP", "TMP", "TMPDIR"):
        if os.environ.get(var):
            roots.add(os.environ[var])
    return sorted(os.path.normcase(os.path.abspath(r)) for r in roots)


def parse_py_list(text):
    """Entries of `py --list[-paths]` output: [{tag, default, path|None, raw}]."""
    out = []
    for line in (text or "").splitlines():
        m = _PY_LINE.match(line)
        if not m:
            continue
        rest = m.group("rest")
        looks_path = bool(re.match(r"^([A-Za-z]:[\\/]|/|\\\\)", rest))
        out.append({"tag": m.group("tag"), "default": bool(m.group("default")),
                    "path": rest if looks_path else None, "raw": line.strip()})
    return out


def _run(argv):
    try:
        r = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           stdin=subprocess.DEVNULL, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"argv": argv, "error": "%s: %s" % (type(exc).__name__, exc)}
    return {"argv": argv, "rc": r.returncode,
            "stdout": r.stdout.decode("utf-8", "replace"),
            "stderr": r.stderr.decode("utf-8", "replace")}


def _registry():
    """[{hive, company, tag, install_path, executable}] from Software\\Python."""
    try:
        import winreg  # Windows only
    except ImportError:
        return []
    found = []
    for hive_name in ("HKEY_CURRENT_USER", "HKEY_LOCAL_MACHINE"):
        hive = getattr(winreg, hive_name)
        try:
            root = winreg.OpenKey(hive, r"Software\Python")
        except OSError:
            continue
        with root:
            for company in _subkeys(winreg, root):
                try:
                    ckey = winreg.OpenKey(root, company)
                except OSError:
                    continue
                with ckey:
                    for tag in _subkeys(winreg, ckey):
                        entry = {"hive": hive_name, "company": company, "tag": tag,
                                 "install_path": None, "executable": None}
                        try:
                            with winreg.OpenKey(ckey, tag + r"\InstallPath") as ip:
                                entry["install_path"] = _value(winreg, ip, "")
                                entry["executable"] = _value(winreg, ip, "ExecutablePath")
                        except OSError:
                            pass
                        if not entry["executable"] and entry["install_path"]:
                            entry["executable"] = os.path.join(entry["install_path"],
                                                               "python.exe")
                        found.append(entry)
    return found


def _subkeys(winreg, key):
    i = 0
    while True:
        try:
            yield winreg.EnumKey(key, i)
        except OSError:
            return
        i += 1


def _value(winreg, key, name):
    try:
        return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def _local_bin():
    d = os.path.join(os.path.expanduser("~"), ".local", "bin")
    try:
        return {"dir": d, "entries": sorted(os.listdir(d))}
    except OSError:
        return {"dir": d, "entries": None}


def snapshot():
    """Probe this host (read-only)."""
    snap = {"platform": sys.platform, "python": sys.version.split()[0],
            "executable": sys.executable, "temp_roots": _temp_roots(),
            "path": os.environ.get("PATH", "").split(os.pathsep),
            "which": {n: shutil.which(n) for n in ("python", "python3", "py", "bash")},
            "local_bin": _local_bin(), "registry": _registry(),
            "py_list": None}
    if snap["which"]["py"]:
        snap["py_list"] = _run([snap["which"]["py"], "--list-paths"])
    return snap


def load_fixture(path):
    with open(path, "r", encoding="utf-8-sig") as fh:
        text = fh.read()
    tmp = tempfile.gettempdir()
    if text.lstrip().startswith("{"):
        snap = json.loads(text.replace("%TEMP%", tmp.replace("\\", "\\\\")))
    else:
        snap = {"py_list": {"stdout": text.replace("%TEMP%", tmp)}}
    if not isinstance(snap, dict):
        raise ValueError("fixture must be a JSON object or py --list text")
    snap.setdefault("temp_roots", _temp_roots())
    snap.setdefault("registry", [])
    return snap


def _norm(path):
    # Case- and separator-insensitive, so a Windows fixture checks the same on
    # every OS.
    return re.sub(r"[\\/]+", "/", str(path)).rstrip("/").lower()


def _under(path, roots):
    p = _norm(path)
    for r in roots:
        r = _norm(r)
        if r and (p == r or p.startswith(r + "/")):
            return True
    return any(m in p.split("/") for m in _SCRATCH_MARKERS)


def problems(snap):
    """Human-readable problems that make --assert-clean fail."""
    out = []
    roots = snap.get("temp_roots") or _temp_roots()
    listing = snap.get("py_list") or {}
    text = listing.get("stdout") if isinstance(listing, dict) else listing
    exists = snap.get("existing_files")
    is_file = (lambda p: p in exists) if isinstance(exists, list) else os.path.isfile
    for entry in parse_py_list(text):
        if entry["default"] and entry["path"] and _under(entry["path"], roots):
            out.append("default interpreter -V:%s lives under a temp/scratchpad "
                       "directory: %s" % (entry["tag"], entry["path"]))
    for reg in snap.get("registry") or []:
        if reg.get("company") != "PythonCore":
            continue
        exe = reg.get("executable")
        if not exe or not is_file(exe):
            out.append("registered PythonCore %s (%s) has no executable: %s"
                       % (reg.get("tag"), reg.get("hive"), exe))
    return out


# What a benchmark wiring check must leave untouched (P2-4).
COMPARE_KEYS = ("py_list", "registry", "path", "local_bin", "which")


def _comparable(snap, key):
    value = snap.get(key)
    if key == "py_list" and isinstance(value, dict):
        return value.get("stdout")       # rc/stderr noise is not a host change
    return value


def compare(before, after):
    """Keys of COMPARE_KEYS whose value differs between two snapshots."""
    return [k for k in COMPARE_KEYS if _comparable(before, k) != _comparable(after, k)]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--assert-clean", action="store_true",
                    help="exit 1 if a hygiene problem is found")
    ap.add_argument("--from-fixture", metavar="FILE",
                    help="check a saved snapshot instead of this host")
    ap.add_argument("--out", metavar="FILE", help="also write the JSON here")
    ap.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"),
                    help="exit 1 if two saved snapshots differ in `py --list`, the "
                         "Python registry keys, PATH, ~/.local/bin or `which`")
    args = ap.parse_args(argv)
    if args.compare:
        try:
            snaps = [load_fixture(p) for p in args.compare]
        except (OSError, ValueError) as exc:
            print("hostcheck: error: %s" % exc, file=sys.stderr)
            return 2
        diff = compare(*snaps)
        print(json.dumps({"changed": diff}, sort_keys=True))
        return 1 if diff else 0
    try:
        snap = load_fixture(args.from_fixture) if args.from_fixture else snapshot()
    except (OSError, ValueError) as exc:
        print("hostcheck: error: %s" % exc, file=sys.stderr)
        return 2
    found = problems(snap)
    snap["problems"] = found
    text = json.dumps(snap, indent=2, sort_keys=True)
    print(text)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    if args.assert_clean and found:
        for p in found:
            print("hostcheck: " + p, file=sys.stderr)
        print("hostcheck: not clean. Owner action: e.g. `py uninstall <tag>` or "
              "`py install --refresh`, then re-run.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
