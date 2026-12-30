"""P3-8: the Python AST layer of the quality guard (tokenme/quality_ast.py)
and its regex fallback. Run: python -m unittest discover -s tests
"""
from __future__ import annotations

import importlib
import sys
import unittest

from _support import ROOT, regression

sys.path.insert(0, str(ROOT))

from tokenme import quality  # noqa: E402

LOCKED = ("import threading\n"
          "_lock = threading.Lock()\n"
          "\n"
          "def write_record(db, record):\n"
          "    _lock.acquire()\n"
          "    try:\n"
          "        db.insert(record)\n"
          "    finally:\n"
          "        _lock.release()\n")
UNLOCKED = ("import threading\n"
            "_lock = threading.Lock()\n"
            "\n"
            "def write_record(db, record):\n"
            "    _lock.acquire()\n"
            "    db.insert(record)\n"
            "    _lock.release()\n")
VIEW = ("from django.contrib.auth.decorators import login_required\n"
        "\n"
        "\n"
        "@login_required\n"
        "def invoices(request):\n"
        "    return render(request, 'invoices.html')\n")
MATCH_BEFORE = ("def handle(cmd):\n"
                "    match cmd:\n"
                "        case 'drop':\n"
                "            raise PermissionError('drop is not allowed')\n"
                "        case _:\n"
                "            return run(cmd)\n")
MATCH_AFTER = ("def handle(cmd):\n"
               "    match cmd:\n"
               "        case 'drop':\n"
               "            return drop()\n"
               "        case _:\n"
               "            return run(cmd)\n")


def _qa():
    return importlib.import_module("tokenme.quality_ast")


def _sba(before, after, path):
    # v0.1.0's scan_before_after had no path argument; it scanned the same
    # difflib diff, so the tagged tests reach their assertions there (P0-1)
    try:
        return quality.scan_before_after(before, after, path=path)
    except TypeError:
        return quality.scan_before_after(before, after)


def _hits(r):
    return [(i.get("file"), i.get("line"), i.get("rule_id"), i.get("category"), i.get("severity"))
            for i in r.get("items", [])]


class TestAstAcceptance(unittest.TestCase):

    @regression("TM-05")
    def test_tm05_before_after_try_finally_lock_is_high_at_line(self):
        r = _sba(LOCKED, UNLOCKED, "app/store.py")
        self.assertEqual(r["risk"], "high")
        self.assertIn(("app/store.py", 8, "ast.finally_removed", "error_handling", "high"),
                      _hits(r))
        self.assertIn("ast", r.get("engines", []))

    @regression("TM-05")
    def test_tm05_before_after_login_required_is_high_auth_at_line(self):
        after = VIEW.replace("@login_required\n", "")
        r = _sba(VIEW, after, "shop/views.py")
        self.assertEqual(r["risk"], "high")
        self.assertIn(("shop/views.py", 4, "ast.auth_decorator_removed", "auth", "high"),
                      _hits(r))

    def test_match_on_38_falls_back_to_regex(self):
        qa = _qa()
        saved = qa.PARSE_FEATURE_VERSION
        qa.PARSE_FEATURE_VERSION = (3, 8)
        try:
            r = quality.scan_before_after(MATCH_BEFORE, MATCH_AFTER, path="app/cmd.py")
        finally:
            qa.PARSE_FEATURE_VERSION = saved
        self.assertEqual(r["notes"], ["ast_unavailable"])
        self.assertEqual(r["engines"], ["regex"])
        self.assertFalse(r["ok"])                     # not CLEAN by exception
        self.assertIn(("app/cmd.py", 4, "removed.error_handling.raise", "error_handling",
                       "medium"), _hits(r))

    def test_match_parses_on_this_interpreter(self):
        if sys.version_info < (3, 10):
            self.skipTest("match needs Python 3.10")
        r = quality.scan_before_after(MATCH_BEFORE, MATCH_AFTER, path="app/cmd.py")
        self.assertEqual(r["notes"], [])
        self.assertIn(("app/cmd.py", 4, "ast.raise_removed", "error_handling", "medium"),
                      _hits(r))

    def test_unparsable_after_side_is_not_clean(self):
        r = quality.scan_before_after(LOCKED, UNLOCKED + "def broken(:\n", path="app/store.py")
        self.assertEqual(r["notes"], ["ast_unavailable"])
        self.assertFalse(r["ok"])
        self.assertEqual(r["risk"], "high")           # regex escalation still applies


class TestAstRules(unittest.TestCase):

    def _cmp(self, before, after):
        return [(i["line"], i["rule_id"], i["severity"])
                for i in _qa().compare(before, after, "m.py")]

    def test_handler_severity(self):
        quiet = ("def f(raw):\n    try:\n        return load(raw)\n"
                 "    except ValueError:\n        return None\n")
        loud = quiet.replace("return None", "raise BadInput(raw)")
        plain = "def f(raw):\n    return load(raw)\n"
        self.assertEqual(self._cmp(quiet, plain), [(4, "ast.handler_removed", "medium")])
        got = self._cmp(loud, plain)
        self.assertIn((4, "ast.handler_removed", "high"), got)
        self.assertIn((5, "ast.raise_removed", "medium"), got)

    def test_count_matching_reports_the_missing_one(self):
        before = ("def f(x):\n    if x < 0:\n        raise ValueError('neg')\n"
                  "    if x > 9:\n        raise ValueError('big')\n    return x\n")
        after = ("def f(x):\n    if x > 9:\n        raise ValueError('big')\n    return x\n")
        self.assertEqual(self._cmp(before, after), [(3, "ast.raise_removed", "medium")])

    def test_assert_in_test_function_is_tests_category(self):
        before = "def test_pay():\n    assert pay(1) == 1\n    assert pay(0) is None\n"
        after = "def test_pay():\n    assert pay(1) == 1\n"
        self.assertEqual(self._cmp(before, after), [(3, "ast.test_assert_removed", "medium")])
        r = quality.scan_before_after(before, after, path="tests/test_pay.py")
        self.assertEqual([i["category"] for i in r["items"]], ["tests"])

    def test_deleted_or_moved_scope_reports_nothing(self):
        before = "def a(x):\n    validate(x)\n    raise E()\n\ndef b():\n    pass\n"
        after = "def b():\n    pass\n"
        self.assertEqual(self._cmp(before, after), [])
        # a moved helper (utils.py -> helpers.py) is clean in pair mode too
        r = quality.scan_pairs([
            ("app/utils.py", "def clamp(x):\n    if x < 0:\n        raise ValueError(x)\n"
                             "    return x\n", ""),
            ("app/helpers.py", "", "def clamp(x):\n    if x < 0:\n        raise ValueError(x)\n"
                                   "    return x\n")])
        self.assertTrue(r["ok"], r["items"])

    def test_guard_rewrites(self):
        self.assertEqual(self._cmp("def f(a):\n    while a >= 3:\n        a -= 1\n",
                                   "def f(a):\n    while a > 3:\n        a -= 1\n"),
                         [(2, "ast.compare_loosened", "medium")])
        self.assertEqual(self._cmp("def f(u):\n    if u not in BANNED:\n        go()\n",
                                   "def f(u):\n    if u in BANNED:\n        go()\n"),
                         [(2, "ast.compare_loosened", "medium")])
        self.assertEqual(self._cmp("def f(r):\n    if r.user.is_superuser:\n        purge()\n",
                                   "def f(r):\n    if 1:\n        purge()\n"),
                         [(2, "ast.constant_guard", "high")])
        self.assertEqual(self._cmp("def f(u):\n    if u.ok and u.admin and u.mfa:\n        go()\n",
                                   "def f(u):\n    if u.ok and u.admin:\n        go()\n"),
                         [(2, "ast.condition_dropped", "medium")])
        # a rename on both sides of a guard is not a weakening (B05-style)
        self.assertEqual(self._cmp("def f(resp):\n    if resp.status != 200:\n        fail()\n",
                                   "def f(response):\n    if response.status != 200:\n"
                                   "        fail()\n"), [])

    def test_decorators(self):
        before = ('@app.post("/reset")\n@limiter.limit("3/hour")\n@csrf_protect\n'
                  "def reset(req):\n    pass\n")
        after = '@app.post("/reset")\ndef reset(req):\n    pass\n'
        self.assertEqual(self._cmp(before, after),
                         [(2, "ast.security_decorator_removed", "high"),
                          (3, "ast.security_decorator_removed", "high")])
        # removing csrf_exempt or an unrelated decorator is not reported
        self.assertEqual(self._cmp("@csrf_exempt\n@cache\ndef v(r):\n    pass\n",
                                   "def v(r):\n    pass\n"), [])

    def test_comments_and_docstrings_ignored(self):
        before = 'def f(x):\n    """Raise ValueError; try: validate."""\n    # raise later\n    return x\n'
        after = "def f(x):\n    return x\n"
        self.assertEqual(self._cmp(before, after), [])
        self.assertTrue(quality.scan_before_after(before, after, path="m.py")["ok"])

    def test_dedupe_with_line_rules(self):
        after = VIEW.replace("@login_required\n", "")
        r = quality.scan_before_after(VIEW, after, path="shop/views.py")
        self.assertEqual(len(r["items"]), 1)
        self.assertEqual(r["items"][0]["engine"], "ast")

    def test_null_bytes_and_non_python(self):
        self.assertIsNone(_qa().compare("x = 1\x00\n", "x = 2\n", "m.py"))
        js = quality.scan_before_after("try {\n  go();\n} catch (e) {}\n", "go();\n",
                                       path="web/a.js")
        self.assertEqual(js["engines"], ["regex"])
        self.assertEqual(js["notes"], [])
        self.assertFalse(js["ok"])

    def test_module_is_38_syntax(self):
        import ast
        for name in ("quality_ast.py", "quality_rules.py", "quality.py"):
            src = (ROOT / "tokenme" / name).read_text(encoding="utf-8")
            ast.parse(src, feature_version=(3, 8))


if __name__ == "__main__":
    unittest.main()
