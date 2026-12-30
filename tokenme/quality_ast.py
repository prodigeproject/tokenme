"""Python before/after AST comparison for the quality guard (P3-8).

Parses both versions of a .py file with the stdlib `ast` module and reports
protective constructs that are gone from a scope (module, class or function)
that still exists after the change:

  - except handlers and finally blocks of a try,
  - raise and assert statements,
  - authentication, CSRF and rate-limit decorators,

and guard conditions (if / while) that were rewritten in the same changed
region: a comparison operator loosened with the same operands, a negation
dropped, an 'and' operand dropped, or the test replaced by a constant.

Matching is by count per scope: a scope that has two raises before and one
after reports the raise whose expression no longer appears. A scope that is
gone entirely (a deleted, renamed or moved function) reports nothing here;
the line rules still see its lines in the diff.

compare() returns None when either side does not parse (for example a match
statement on Python 3.8). The caller then falls back to the line rules and
adds the note 'ast_unavailable', failing toward reporting, never toward
CLEAN. Python only; other languages use the line rules.
"""
from __future__ import annotations

import ast
import difflib
import re

from . import quality_rules as qr

# Tests set this to (3, 8) to parse with the Python 3.8 grammar.
PARSE_FEATURE_VERSION = None

_AUTH_NAMES = frozenset({
    "login_required", "permission_required", "permission_classes",
    "user_passes_test", "staff_member_required", "jwt_required", "requires_auth",
    "auth_required", "admin_required", "roles_required", "requires_permission",
    "authenticated", "fresh_login_required",
})
_SECURITY_NAMES = frozenset({
    "csrf_protect", "ensure_csrf_cookie", "requires_csrf_token", "ratelimit",
    "rate_limit", "rate_limited", "throttle", "throttle_classes",
})
_RELEASE_ATTRS = frozenset({
    "release", "close", "unlock", "rollback", "shutdown", "cleanup", "dispose",
    "disconnect", "terminate", "free", "abort",
})
_LOOSER = {
    ("LtE", "Lt"): "<= -> <", ("GtE", "Gt"): ">= -> >", ("NotEq", "Eq"): "!= -> ==",
    ("IsNot", "Is"): "is not -> is", ("NotIn", "In"): "not in -> in",
}
_FINALLY_RE = re.compile(r"^\s*finally\s*:")


def _parse(source: str):
    if PARSE_FEATURE_VERSION is not None:
        return ast.parse(source, feature_version=PARSE_FEATURE_VERSION)
    return ast.parse(source)


def _dump(node) -> str:
    return ast.dump(node) if node is not None else ""


def _dotted(node) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    parts.append(node.id)
    return ".".join(reversed(parts))


def _decorator_kind(name: str) -> str | None:
    last = name.rsplit(".", 1)[-1]
    if last in _AUTH_NAMES:
        return "auth_decorator"
    if last in _SECURITY_NAMES or name.endswith("limiter.limit") or last.startswith("throttle"):
        return "security_decorator"
    return None


def _walk(body):
    for stmt in body:
        for node in ast.walk(stmt):
            yield node


def _raises(body) -> bool:
    return any(isinstance(n, ast.Raise) for n in _walk(body))


def _releases(body) -> bool:
    for n in _walk(body):
        if isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if name in _RELEASE_ATTRS:
                return True
    return False


class _Facts(ast.NodeVisitor):
    """Collects (kind, scope, key, line, meta) facts and if/while conditions."""

    def __init__(self, lines: list):
        self.lines = lines
        self.scope: list = []
        self.scopes = {"<module>"}
        self.facts: list = []
        self.conds: list = []

    def _q(self) -> str:
        return ".".join(self.scope) or "<module>"

    def _add(self, kind, key, line, meta=None, scope=None):
        self.facts.append({"kind": kind, "scope": scope or self._q(), "key": key,
                           "line": line, "meta": meta or {}})

    def _def(self, node):
        qual = ".".join(self.scope + [node.name])
        self.scopes.add(qual)
        for dec in node.decorator_list:
            name = _dotted(dec)
            kind = _decorator_kind(name) if name else None
            if kind:
                self._add(kind, name, dec.lineno, scope=qual)
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    visit_FunctionDef = _def
    visit_AsyncFunctionDef = _def
    visit_ClassDef = _def

    def visit_Try(self, node):
        for h in node.handlers:
            self._add("handler", _dump(h.type), h.lineno,
                      {"raises": _raises(h.body), "resource": _releases(h.body)})
        if node.finalbody:
            self._add("finally", "\n".join(_dump(s) for s in node.finalbody),
                      self._finally_line(node),
                      {"raises": _raises(node.finalbody),
                       "resource": _releases(node.finalbody)})
        self.generic_visit(node)

    visit_TryStar = visit_Try            # Python 3.11+ except*

    def _finally_line(self, node) -> int:
        first = node.finalbody[0].lineno
        for ln in range(first, max(node.lineno, 1) - 1, -1):
            if 0 < ln <= len(self.lines) and _FINALLY_RE.match(self.lines[ln - 1]):
                return ln
        return first

    def visit_Raise(self, node):
        self._add("raise", _dump(node.exc), node.lineno)
        self.generic_visit(node)

    def visit_Assert(self, node):
        self._add("assert", _dump(node.test), node.lineno)
        self.generic_visit(node)

    def visit_If(self, node):
        self.conds.append((self._q(), node))
        self.generic_visit(node)

    visit_While = visit_If


def _collect(source: str) -> _Facts:
    tree = _parse(source)
    facts = _Facts(source.splitlines())
    facts.visit(tree)
    return facts


def _group_key(f: dict) -> tuple:
    if f["kind"] in ("auth_decorator", "security_decorator"):
        return (f["kind"], f["scope"], f["key"])
    return (f["kind"], f["scope"])


_KIND_RULE = {
    "handler": "ast.handler_removed", "finally": "ast.finally_removed",
    "raise": "ast.raise_removed", "assert": "ast.assert_removed",
    "auth_decorator": "ast.auth_decorator_removed",
    "security_decorator": "ast.security_decorator_removed",
}


def _is_const(node) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, (bool, int))


def _logic(before, after):
    """(rule_id, detail) for a rewritten guard condition, or None."""
    if _is_const(after) and not _is_const(before):
        return "ast.constant_guard", "guard replaced by constant %r" % (after.value,)
    if (isinstance(before, ast.UnaryOp) and isinstance(before.op, ast.Not)
            and _dump(before.operand) == _dump(after)):
        return "ast.negation_removed", "guard negation removed (not X -> X)"
    if isinstance(before, ast.BoolOp) and isinstance(before.op, ast.And):
        bvals = [_dump(v) for v in before.values]
        if isinstance(after, ast.BoolOp) and isinstance(after.op, ast.And):
            avals = [_dump(v) for v in after.values]
        else:
            avals = [_dump(after)]
        if set(avals) < set(bvals):
            return "ast.condition_dropped", "'and' operand dropped from guard"
    if (isinstance(before, ast.Compare) and isinstance(after, ast.Compare)
            and len(before.ops) == len(after.ops)
            and _dump(before.left) == _dump(after.left)
            and [_dump(c) for c in before.comparators] == [_dump(c) for c in after.comparators]):
        for ob, oa in zip(before.ops, after.ops):
            label = _LOOSER.get((type(ob).__name__, type(oa).__name__))
            if label:
                return "ast.compare_loosened", "comparison changed in guard (%s)" % label
    return None


def _item(rule_id, path, line, lines, detail=None, escalated=None):
    rule = qr.BY_ID[rule_id]
    sev = rule["severity"]
    if escalated and rule.get("escalate"):
        sev = rule["escalate"]
    text = lines[line - 1].strip()[:160] if 0 < line <= len(lines) else ""
    if detail:
        text = ("%s: %s" % (detail, text))[:200]
    it = {"rule_id": rule_id, "category": rule["category"], "severity": sev,
          "file": path, "line": line, "side": "removed", "text": text, "engine": "ast"}
    if escalated and rule.get("escalate"):
        it["escalated"] = escalated
    return it


def compare(before: str, after: str, path: str | None = None):
    """AST findings for one Python file, or None when either side does not
    parse. Each finding is a dict like the line-rule items, with engine 'ast'
    and the old-file line number."""
    try:
        fb = _collect(before)
        fa = _collect(after)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    lines = fb.lines
    items: list = []

    groups_b: dict = {}
    groups_a: dict = {}
    for f in fb.facts:
        groups_b.setdefault(_group_key(f), []).append(f)
    for f in fa.facts:
        groups_a.setdefault(_group_key(f), []).append(f)
    for gk, blist in groups_b.items():
        if gk[1] not in fa.scopes:
            continue                     # the whole scope went away
        alist = groups_a.get(gk, [])
        surplus = len(blist) - len(alist)
        if surplus <= 0:
            continue
        left: dict = {}
        for f in alist:
            left[f["key"]] = left.get(f["key"], 0) + 1
        unmatched = []
        for f in blist:
            if left.get(f["key"], 0) > 0:
                left[f["key"]] -= 1
            else:
                unmatched.append(f)
        for f in unmatched[:surplus]:
            rule_id = _KIND_RULE[f["kind"]]
            if f["kind"] == "assert" and f["scope"].rsplit(".", 1)[-1].startswith("test"):
                rule_id = "ast.test_assert_removed"
            meta = f["meta"]
            why = "guards_raise" if meta.get("raises") else (
                "guards_resource" if meta.get("resource") else None)
            items.append(_item(rule_id, path, f["line"], lines, escalated=why))

    # guard conditions rewritten inside one changed region
    sm = difflib.SequenceMatcher(None, fb.lines, fa.lines, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "replace":
            continue
        bc = [(q, n) for q, n in fb.conds if i1 < n.lineno <= i2]
        ac = [(q, n) for q, n in fa.conds if j1 < n.lineno <= j2]
        for (qb, nb), (qa, na) in zip(bc, ac):
            if qb != qa:
                continue
            hit = _logic(nb.test, na.test)
            if hit:
                items.append(_item(hit[0], path, nb.lineno, lines, detail=hit[1]))
    items.sort(key=lambda it: (it["line"], it["rule_id"]))
    return items
