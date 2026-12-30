"""Ticket-overlap lint for the default router and prompt (P1-6, TM-04).

Router v4 matched phrases copied from the benchmark tickets it was scored on,
so its saving was in-sample. This lint keeps that from coming back: no
default-active router, prompt or policy literal may share a 5-word n-gram with
any dev or sealed task/ticket text.

Both sides are lowercased and every run of non-word characters becomes one
space, so a regex literal such as r"\\b(word report|report for)\\b" is checked
as the words it contains. A shared n-gram listed in
docs/lint_overlap_allowlist.txt (one normalised 5-gram per line, reviewed) is
ignored.

Literals (default-active only):
  - string constants in tokenme/router.py and tokenme/prompt.py, docstrings
    excluded. tokenme/_experimental.py (the quarantined v4 modes, kept
    verbatim for replication) is deliberately not scanned;
  - the rendered default instructions for every task mode and summary mode;
  - skills/tokenme/SKILL.md.
Tickets:
  - benchmark/provider_total/mechanism_tasks.py task_pack() (dev);
  - benchmark/provider_total/tasks.json (dev);
  - tests/fixtures/router_heldout.jsonl (sealed held-out set);
  - bench/tasks/dev/pack.json and bench/tasks/example_C/pack.json (task
    `prompt`s, P2-2). A sealed pack C is checked by bench/runner.py at unseal,
    or by hand with --ticket-source <pack.json>.

Usage:
  python bench/lint_overlap.py [--literal-source FILE ...] [--ticket-source FILE ...]
                               [--only-given] [--n 5] [--json]
--literal-source takes a .py file (string constants) or any text file.
--ticket-source takes .jsonl/.json (fields ticket/text/prompt) or plain text.
--only-given checks just the given sources. Exit codes: 0 clean, 1 overlap
found, 2 usage error. Dev tooling (Python 3.10+); the runtime package never
imports it. No network.
"""
from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST = ROOT / "docs" / "lint_overlap_allowlist.txt"
DEFAULT_LITERAL_SOURCES = ("tokenme/router.py", "tokenme/prompt.py", "tokenme/policy.py",
                           "skills/tokenme/SKILL.md")
DEFAULT_TICKET_SOURCES = ("benchmark/provider_total/tasks.json",
                          "tests/fixtures/router_heldout.jsonl",
                          "bench/tasks/dev/pack.json",
                          "bench/tasks/example_C/pack.json")
MECHANISM_TASKS = ROOT / "benchmark" / "provider_total" / "mechanism_tasks.py"
_NONWORD = re.compile(r"[\W_]+", re.UNICODE)


def normalise(text: str) -> list[str]:
    return [w for w in _NONWORD.sub(" ", text.lower()).split() if w]


def ngrams(words: list[str], n: int) -> set[str]:
    return {" ".join(words[i:i + n]) for i in range(len(words) - n + 1)}


def _docstring_nodes(tree: ast.AST) -> set[int]:
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(
                    getattr(body[0], "value", None), ast.Constant) and isinstance(
                    body[0].value.value, str):
                out.add(id(body[0].value))
    return out


def python_literals(path: Path) -> list[str]:
    """String constants of a Python file, docstrings excluded.

    Adjacent literals are already one constant after parsing, so a regex or
    prompt split over several source lines is checked as a whole.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    skip = _docstring_nodes(tree)
    return [node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
            and id(node) not in skip]


def literal_texts(path: Path) -> list[str]:
    if path.suffix == ".py":
        return python_literals(path)
    return [path.read_text(encoding="utf-8")]


def rendered_policies() -> list[str]:
    """Every default rendering: modules x task mode x summary mode."""
    os.environ.pop("TOKENME_EXPERIMENTAL_TASK_MODES", None)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from tokenme import prompt, router  # noqa: E402 (dev tool, repo checkout)
    modules = [router.MODULES[k] for k in sorted(router.MODULES)]
    out = []
    for mode in router.TASK_MODES:
        for summary in ("brief", "expanded"):
            route = {"modules": modules, "task_mode": mode, "summary_mode": summary,
                     "experimental_task_modes": False}
            out.append(prompt.render_instructions(route, header=True))
    return out


def _ticket_fields(obj) -> list[str]:
    if isinstance(obj, dict):
        texts = [obj[k] for k in ("ticket", "text", "prompt") if isinstance(obj.get(k), str)]
        for value in obj.values():
            if isinstance(value, (list, dict)):
                texts.extend(_ticket_fields(value))
        return texts
    if isinstance(obj, list):
        out = []
        for item in obj:
            out.extend(_ticket_fields(item))
        return out
    return []


def ticket_texts(path: Path) -> list[str]:
    raw = path.read_text(encoding="utf-8")
    if path.suffix == ".jsonl":
        out = []
        for line in raw.splitlines():
            if line.strip():
                out.extend(_ticket_fields(json.loads(line)))
        return out
    if path.suffix == ".json":
        return _ticket_fields(json.loads(raw))
    return [raw]


def mechanism_tickets() -> list[str]:
    if not MECHANISM_TASKS.exists():
        return []
    spec = importlib.util.spec_from_file_location("_tm_mechanism_tasks", MECHANISM_TASKS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return [task["ticket"] for task in module.task_pack()["tasks"]]


def load_allowlist(path: Path = ALLOWLIST) -> set[str]:
    if not path.exists():
        return set()
    out = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.add(" ".join(normalise(line)))
    return out


def find_overlaps(literals: dict[str, list[str]], tickets: dict[str, list[str]],
                  n: int = 5, allow: set[str] | None = None) -> list[dict]:
    allow = allow or set()
    ticket_grams: dict[str, str] = {}
    for source, texts in tickets.items():
        for text in texts:
            for gram in ngrams(normalise(text), n):
                ticket_grams.setdefault(gram, source)
    found = []
    seen = set()
    for source, texts in literals.items():
        for text in texts:
            for gram in sorted(ngrams(normalise(text), n)):
                if gram in ticket_grams and gram not in allow and (source, gram) not in seen:
                    seen.add((source, gram))
                    found.append({"literal_source": source, "ngram": gram,
                                  "ticket_source": ticket_grams[gram]})
    return found


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--literal-source", action="append", default=[])
    ap.add_argument("--ticket-source", action="append", default=[])
    ap.add_argument("--only-given", action="store_true",
                    help="check only the --literal-source/--ticket-source files given")
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--allowlist", default=str(ALLOWLIST))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.n < 2:
        print("lint_overlap: --n must be at least 2", file=sys.stderr)
        return 2

    literals: dict[str, list[str]] = {}
    tickets: dict[str, list[str]] = {}
    try:
        lit_paths = list(args.literal_source)
        tick_paths = list(args.ticket_source)
        if not args.only_given:
            lit_paths += [str(ROOT / p) for p in DEFAULT_LITERAL_SOURCES]
            tick_paths += [str(ROOT / p) for p in DEFAULT_TICKET_SOURCES]
            literals["<rendered default policy>"] = rendered_policies()
            tickets[MECHANISM_TASKS.relative_to(ROOT).as_posix()] = mechanism_tickets()
        for p in lit_paths:
            path = Path(p)
            if path.exists():
                literals[_rel(path)] = literal_texts(path)
            elif args.only_given or p in args.literal_source:
                raise FileNotFoundError(p)
        for p in tick_paths:
            path = Path(p)
            if path.exists():
                tickets[_rel(path)] = ticket_texts(path)
            elif args.only_given or p in args.ticket_source:
                raise FileNotFoundError(p)
    except (OSError, ValueError, SyntaxError) as exc:
        print(f"lint_overlap: {exc}", file=sys.stderr)
        return 2

    found = find_overlaps(literals, tickets, args.n, load_allowlist(Path(args.allowlist)))
    if args.json:
        print(json.dumps({"n": args.n, "overlaps": found,
                          "literal_sources": sorted(literals),
                          "ticket_sources": sorted(tickets),
                          "tickets": sum(len(v) for v in tickets.values())}, indent=2))
    else:
        for row in found:
            print(f"{row['literal_source']}: shares {args.n}-gram '{row['ngram']}' "
                  f"with {row['ticket_source']}")
        print(f"lint_overlap: {len(found)} overlap(s); "
              f"{sum(len(v) for v in tickets.values())} ticket text(s), "
              f"{len(literals)} literal source(s)")
    return 1 if found else 0


def _rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


if __name__ == "__main__":
    sys.exit(main())
