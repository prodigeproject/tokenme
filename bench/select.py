"""CLI for the P3-9 dev candidate selection: see bench/selection.py.

  python bench/select.py bench/results/dev/report.json
  python bench/select.py {design,combine,check-log,freeze,verify-freeze} ...

This file is named by the plan, but `select` is also a stdlib module (POSIX
subprocess imports it). Run as a script it takes bench/ off the front of
sys.path before anything imports `select`; imported as `select` because
bench/ is on sys.path, it hands back the stdlib module instead of itself.
"""
from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))


def _not_here(path):
    return os.path.abspath(path or os.curdir) != _HERE


if __name__ == "__main__":
    sys.path[:] = [p for p in sys.path if _not_here(p)]
    import subprocess  # noqa: F401,E402  (caches the stdlib select on POSIX)
    sys.path.append(_HERE)
    import selection  # noqa: E402
    raise SystemExit(selection.main())
else:
    import importlib.machinery
    import importlib.util
    _spec = (importlib.machinery.BuiltinImporter.find_spec("select")
             or importlib.machinery.PathFinder.find_spec(
                 "select", [p for p in sys.path if _not_here(p)]))
    if _spec is None:
        raise ImportError("stdlib select not found")
    _mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    sys.modules[__name__] = _mod
    globals().update({k: v for k, v in vars(_mod).items() if not k.startswith("__")})
