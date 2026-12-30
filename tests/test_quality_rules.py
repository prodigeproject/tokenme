"""P3-8: the quality guard's declarative rule table, severities, the
tokenme.quality/2 JSON schema and --fail-on.
Run: python -m unittest discover -s tests
"""
from __future__ import annotations

import importlib
import json
import os
import re
import sys
import tempfile
import unittest

from _support import ROOT, regression, run_cli

sys.path.insert(0, str(ROOT))

from tokenme import quality  # noqa: E402

SCHEMA_PATH = ROOT / "docs" / "schemas" / "quality-2.json"


def _qr():
    # imported lazily: tagged tests in this module must still import on v0.1.0
    return importlib.import_module("tokenme.quality_rules")


def _diff(path, body):
    return "diff --git a/%s b/%s\n--- a/%s\n+++ b/%s\n%s" % (path, path, path, path, body)


LOCK_DIFF = _diff("app/store.py", (
    "@@ -5,8 +5,6 @@\n"
    " \n"
    " def write_record(db, record):\n"
    "     _lock.acquire()\n"
    "-    try:\n"
    "-        db.insert(record)\n"
    "-        db.flush()\n"
    "-    finally:\n"
    "-        _lock.release()\n"
    "+    db.insert(record)\n"
    "+    db.flush()\n"
    "+    _lock.release()\n"))
LOGIN_DIFF = _diff("shop/admin_views.py", (
    "@@ -2,7 +2,6 @@\n"
    " from django.shortcuts import render\n"
    " \n"
    " \n"
    "-@login_required\n"
    " def invoices(request):\n"
    "     rows = Invoice.objects.filter(owner=request.user)\n"
    '     return render(request, "invoices.html", {"rows": rows})\n'))
MEDIUM_DIFF = _diff("app/api.py", (
    "@@ -1,3 +1,2 @@\n"
    " def create(payload):\n"
    "-    validate(payload, ACCOUNT_SCHEMA)\n"
    "     return Account.create(**payload)\n"))


def _validate(value, schema, where="$"):
    """Errors of `value` against the JSON-Schema subset docs/schemas uses."""
    errs = []
    types = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}

    def is_type(v, t):
        if t == "integer":
            return isinstance(v, int) and not isinstance(v, bool)
        return isinstance(v, types[t])

    if "const" in schema and value != schema["const"]:
        errs.append("%s: %r != const %r" % (where, value, schema["const"]))
    if "enum" in schema and value not in schema["enum"]:
        errs.append("%s: %r not in %r" % (where, value, schema["enum"]))
    if "type" in schema:
        allowed = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(is_type(value, t) for t in allowed):
            errs.append("%s: %r is not %s" % (where, value, allowed))
            return errs
    if "minimum" in schema and isinstance(value, int) and value < schema["minimum"]:
        errs.append("%s: %r < %r" % (where, value, schema["minimum"]))
    if "pattern" in schema and isinstance(value, str) and not re.search(schema["pattern"], value):
        errs.append("%s: %r !~ %s" % (where, value, schema["pattern"]))
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in value:
                errs.append("%s: missing %s" % (where, k))
        for k, v in value.items():
            if k in props:
                errs.extend(_validate(v, props[k], "%s.%s" % (where, k)))
            elif schema.get("additionalProperties") is False:
                errs.append("%s: unexpected key %s" % (where, k))
    if isinstance(value, list) and "items" in schema:
        for i, v in enumerate(value):
            errs.extend(_validate(v, schema["items"], "%s[%d]" % (where, i)))
    return errs


class TestRuleTable(unittest.TestCase):

    def test_every_rule_example_in_unit_test(self):
        qr = _qr()
        for rule in qr.RULES:
            for ex in rule["positive"]:
                with self.subTest(rule=rule["rule_id"], positive=ex):
                    self.assertTrue(quality._example_hits(rule, ex))
            for ex in rule["negative"]:
                with self.subTest(rule=rule["rule_id"], negative=ex):
                    self.assertFalse(quality._example_hits(rule, ex))
        self.assertEqual(quality.check_rule_examples(), [])

    def test_table_shape(self):
        qr = _qr()
        ids = [r["rule_id"] for r in qr.RULES]
        self.assertEqual(len(ids), len(set(ids)))
        keys = {"rule_id", "category", "languages", "direction", "engine", "pattern",
                "severity", "escalate", "rationale", "positive", "negative"}
        for r in qr.RULES:
            with self.subTest(rule=r["rule_id"]):
                self.assertEqual(set(r), keys)
                self.assertIn(r["category"], qr.CATEGORIES)
                self.assertIn(r["severity"], qr.SEVERITIES)
                self.assertIn(r["engine"], ("regex", "hunk", "ast"))
                self.assertIn(r["direction"], ("removed", "replaced"))
                self.assertTrue(r["positive"] and r["negative"] and r["rationale"])
                self.assertRegex(r["rule_id"], r"^(removed|logic|ast)\.[a-z_]+(\.[a-z_]+)?$")
                if r["engine"] == "regex":
                    re.compile(r["pattern"])
                if r["escalate"]:
                    self.assertGreater(qr.SEVERITY_RANK[r["escalate"]],
                                       qr.SEVERITY_RANK[r["severity"]])

    def test_severity_policy(self):
        qr = _qr()
        for r in qr.RULES:
            with self.subTest(rule=r["rule_id"]):
                if r["category"] in ("auth", "security"):
                    self.assertEqual(r["severity"], "high")
                if r["category"] == "error_handling":
                    self.assertEqual(r["severity"], "medium")
                if r["category"] in ("validation", "tests"):
                    self.assertEqual(r["severity"], "medium")
                if r["category"] == "accessibility":
                    self.assertEqual(r["severity"], "low")

    def test_broken_example_is_reported(self):
        qr = _qr()
        bad = dict(qr.LINE_RULES[0], positive=("    nothing_here()",))
        saved = qr.RULES
        qr.RULES = (bad,)
        try:
            failures = quality.check_rule_examples()
        finally:
            qr.RULES = saved
        self.assertEqual(len(failures), 1)
        self.assertIn("missed positive", failures[0])

    def test_selfcheck_runs_rule_examples(self):
        src = (ROOT / "tokenme" / "selfcheck.py").read_text(encoding="utf-8")
        self.assertIn("quality.check_rule_examples()", src)


class TestSeverity(unittest.TestCase):

    @regression("TM-05")
    def test_tm05_removed_try_finally_lock_release_is_high(self):
        r = quality.scan_diff(LOCK_DIFF)
        self.assertEqual(r["risk"], "high")
        got = [(i.get("file"), i.get("line"), i.get("category"), i.get("severity"))
               for i in r.get("items", [])]
        self.assertIn(("app/store.py", 8, "error_handling", "high"), got)    # try:
        self.assertIn(("app/store.py", 11, "error_handling", "high"), got)   # finally:

    @regression("TM-05")
    def test_tm05_removed_login_required_is_high_auth(self):
        r = quality.scan_diff(LOGIN_DIFF)
        self.assertEqual(r["risk"], "high")
        got = [(i.get("file"), i.get("line"), i.get("category"), i.get("severity"))
               for i in r.get("items", [])]
        self.assertEqual(got, [("shop/admin_views.py", 5, "auth", "high")])

    def test_max_not_sum(self):
        r = quality.scan_diff("@@\n-    assert a\n-    assert b\n-    assert c\n-    assert d\n")
        self.assertEqual(len(r["items"]), 4)
        self.assertEqual(r["risk"], "medium")
        low = quality.scan_diff(_diff("web/a.html",
                                      '@@ -1,3 +0,0 @@\n-<b aria-label="x">\n-<i aria-hidden="true">\n'
                                      '-<u aria-live="polite">\n'))
        self.assertEqual(len(low["items"]), 3)
        self.assertEqual(low["risk"], "low")

    def test_handler_without_raise_or_resource_is_medium(self):
        r = quality.scan_diff(_diff("app/parse.py", (
            "@@ -1,6 +1,2 @@\n def load(raw):\n-    try:\n-        cfg = json.loads(raw)\n"
            "-    except ValueError as exc:\n-        log.warning('bad: %s', exc)\n"
            "+    cfg = json.loads(raw)\n     return cfg\n")))
        self.assertEqual(r["risk"], "medium")
        self.assertTrue(all(i["severity"] == "medium" for i in r["items"]))

    def test_handler_that_reraises_is_high(self):
        r = quality.scan_diff(_diff("app/parse.py", (
            "@@ -1,6 +1,2 @@\n def load(raw):\n-    try:\n-        cfg = json.loads(raw)\n"
            "-    except ValueError as exc:\n-        raise ConfigError(raw) from exc\n"
            "+    cfg = json.loads(raw)\n     return cfg\n")))
        self.assertEqual(r["risk"], "high")
        esc = [i.get("escalated") for i in r["items"] if i["severity"] == "high"]
        self.assertIn("guards_raise", esc)

    def test_prose_is_at_most_info(self):
        for path in ("LICENSE", "README.md", "docs/guide.rst"):
            r = quality.scan_diff(_diff(path, "@@ -1,2 +1,1 @@\n-if not validated, raise\n"
                                              "-    try: auth()\n"))
            self.assertIn(r["risk"], ("clean", "info"), path)

    @regression("TM-07")
    def test_tm07_python_role_alt_names_are_not_accessibility(self):
        r = quality.scan_diff(_diff("app/perm.py", (
            "@@ -1,3 +1,1 @@\n-    role = user.role\n-    alt = fallback_text\n"
            "     return x\n")))
        self.assertTrue(r["ok"], r.get("findings"))
        html = quality.scan_diff(_diff("web/a.html", '@@ -1,1 +0,0 @@\n-<img src="a.png" alt="logo">\n'))
        self.assertFalse(html["ok"])


class TestSchemaAndFailOn(unittest.TestCase):

    def _cli(self, args, diff_text):
        with tempfile.TemporaryDirectory() as base:
            p = os.path.join(base, "c.diff")
            with open(p, "w", encoding="utf-8", newline="") as fh:
                fh.write(diff_text)
            return run_cli(["quality", "--diff", p] + args, base)

    def test_json_validates_against_schema(self):
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        for d in (LOCK_DIFF, LOGIN_DIFF, MEDIUM_DIFF, "+x = 1\n", _diff("README.md", "@@\n-a\n")):
            proc = self._cli(["--json"], d)
            doc = json.loads(proc.stdout.decode("utf-8"))
            self.assertEqual(_validate(doc, schema), [], d)
            self.assertEqual(doc["schema"], "tokenme.quality/2")
        before = "def f():\n    try:\n        g()\n    finally:\n        h.close()\n"
        after = "def f():\n    g()\n"
        r = quality.scan_before_after(before, after, path="m.py")
        self.assertEqual(_validate(quality.document(r), schema), [])
        self.assertIn("ast", quality.document(r)["engines"])

    def test_schema_validator_catches_errors(self):
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        doc = quality.document(quality.scan_diff(LOGIN_DIFF))
        doc["findings"][0]["severity"] = "critical"
        doc["extra"] = 1
        self.assertEqual(len(_validate(doc, schema)), 2)

    def test_schema1_keeps_v0_shape(self):
        proc = self._cli(["--json", "--schema", "1"], LOGIN_DIFF)
        self.assertEqual(proc.returncode, 1)
        doc = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(set(doc), {"ok", "findings", "items", "risk", "language",
                                    "skipped_files"})
        self.assertEqual(set(doc["findings"]), {"security"})      # auth folded in
        self.assertEqual(set(doc["findings"]["security"]),
                         {"removed", "added_back", "net_removed", "samples"})
        self.assertEqual(doc["items"][0]["category"], "security")

    def test_fail_on_high(self):
        medium = self._cli(["--fail-on", "high"], MEDIUM_DIFF)
        self.assertEqual(medium.returncode, 0, medium.stdout)
        self.assertIn(b"below --fail-on high", medium.stdout)
        high = self._cli(["--fail-on", "high"], LOGIN_DIFF)
        self.assertEqual(high.returncode, 1)
        self.assertEqual(self._cli(["--fail-on", "high", "--json"], MEDIUM_DIFF).returncode, 0)
        self.assertEqual(self._cli([], MEDIUM_DIFF).returncode, 1)          # default: any
        self.assertEqual(self._cli(["--fail-on", "medium"], MEDIUM_DIFF).returncode, 1)
        self.assertEqual(self._cli(["--fail-on", "nope"], MEDIUM_DIFF).returncode, 2)

    def test_text_output_shows_severity(self):
        out = self._cli([], LOGIN_DIFF).stdout.decode("utf-8")
        self.assertIn("shop/admin_views.py:5 [removed.auth.decorator] HIGH @login_required", out)
        self.assertIn("advisory", out)


if __name__ == "__main__":
    unittest.main()
