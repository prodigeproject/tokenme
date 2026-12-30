"""Programme charter checks (P0-9).

bench/charter.json validates against bench/charter.schema.json (with a small
stdlib validator for the keywords the schema uses), the budget cap is a
positive number, the independent author and second analyst exist and differ
from the maintainer, the cut order has at least four entries, and the IA
attestation file exists. The charter is still a template, so the tests also
check that it says so instead of inventing names.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHARTER = ROOT / "bench" / "charter.json"
SCHEMA = ROOT / "bench" / "charter.schema.json"
PLACEHOLDER = re.compile(r"^<[A-Z0-9_]+>$")

_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool,
          "integer": int, "number": (int, float)}


def validate(value, schema, root=None, path="$"):
    """Return a list of error strings (empty when valid)."""
    root = root if root is not None else schema
    if "$ref" in schema:
        node = root
        for part in schema["$ref"].lstrip("#/").split("/"):
            node = node[part]
        return validate(value, node, root, path)
    errors = []
    typ = schema.get("type")
    if typ:
        ok = isinstance(value, _TYPES[typ])
        if typ in ("integer", "number") and isinstance(value, bool):
            ok = False
        if not ok:
            return ["%s: expected %s" % (path, typ)]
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
        props = schema.get("properties", {})
        if len(value) < schema.get("minProperties", 0):
            errors.append("%s: too few properties" % path)
        for key, item in value.items():
            if key in props:
                errors.extend(validate(item, props[key], root, "%s.%s" % (path, key)))
            elif schema.get("additionalProperties") is False:
                errors.append("%s: unexpected %r" % (path, key))
            elif isinstance(schema.get("additionalProperties"), dict):
                errors.extend(validate(item, schema["additionalProperties"], root,
                                       "%s.%s" % (path, key)))
    return errors


class CharterTest(unittest.TestCase):
    def setUp(self):
        self.charter = json.loads(CHARTER.read_text(encoding="utf-8"))
        self.schema = json.loads(SCHEMA.read_text(encoding="utf-8"))

    def test_charter_validates(self):
        self.assertEqual(validate(self.charter, self.schema), [])

    def test_validator_rejects_bad_charter(self):
        bad = json.loads(json.dumps(self.charter))
        bad["budget"]["budget_usd_cap"] = 0
        bad["cut_order"] = bad["cut_order"][:3]
        del bad["second_analyst"]
        errors = validate(bad, self.schema)
        self.assertTrue(any("budget_usd_cap" in e for e in errors), errors)
        self.assertTrue(any("cut_order" in e for e in errors), errors)
        self.assertTrue(any("second_analyst" in e for e in errors), errors)

    def test_budget_cap_positive(self):
        cap = self.charter["budget"]["budget_usd_cap"]
        self.assertIsInstance(cap, (int, float))
        self.assertNotIsInstance(cap, bool)
        self.assertGreater(cap, 0)
        for host, value in self.charter["budget"]["per_host_caps_usd"].items():
            self.assertGreater(value, 0, host)
        self.assertLessEqual(sum(self.charter["budget"]["per_host_caps_usd"].values()), cap)

    def test_independent_roles_differ_from_maintainer(self):
        maintainer = self.charter["maintainer"]["name"]
        ia = self.charter["independent_author"]["name"]
        sa = self.charter["second_analyst"]["name"]
        self.assertTrue(ia and sa)
        self.assertNotEqual(ia, maintainer)
        self.assertNotEqual(sa, maintainer)
        self.assertNotEqual(ia, sa)
        holders = {r["id"]: r["holder"] for r in self.charter["roles"]}
        self.assertEqual(holders["IA"], ia)
        self.assertEqual(holders["SA"], sa)

    def test_cut_order_has_at_least_four_entries(self):
        self.assertGreaterEqual(len(self.charter["cut_order"]), 4)

    def test_ia_attestation_file_exists(self):
        path = ROOT / self.charter["independent_author"]["attestation_file"]
        self.assertTrue(path.is_file(), path)

    def test_template_does_not_invent_names(self):
        # Until the owner signs, every person field is a <PLACEHOLDER> and the
        # charter says it is a template; a signed charter needs a signed IA page.
        people = [self.charter["maintainer"], self.charter["independent_author"],
                  self.charter["second_analyst"]]
        if self.charter["status"] == "template":
            for person in people:
                self.assertRegex(person["name"], PLACEHOLDER)
            self.assertFalse(self.charter["independent_author"]["attestation_signed"])
        else:
            self.assertTrue(self.charter["independent_author"]["attestation_signed"])
            for person in people:
                self.assertNotRegex(person["name"], PLACEHOLDER)

    def test_fallback_label(self):
        self.assertEqual(self.charter["independence_fallback"]["report_label"],
                         "reduced independence")

    def test_cleanroom_assets_listed_exist(self):
        assets = self.charter["asset_preservation"]
        base = ROOT / assets["path"]
        self.assertTrue((ROOT / assets["checksums"]).is_file())
        for rel in assets["files"]:
            self.assertTrue((base / rel).exists(), rel)
        self.assertFalse(assets["shipped"])

    def test_cleanroom_checksums(self):
        # stdlib equivalent of `sha256sum -c bench/_cleanroom/SHA256SUMS`
        base = ROOT / "bench" / "_cleanroom"
        lines = (base / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
        self.assertGreater(len(lines), 0)
        for line in lines:
            digest, name = line.split(None, 1)
            rel = name.lstrip("*").lstrip("./")
            with self.subTest(file=rel):
                data = (base / rel).read_bytes()
                self.assertEqual(hashlib.sha256(data).hexdigest(), digest)


if __name__ == "__main__":
    unittest.main()
