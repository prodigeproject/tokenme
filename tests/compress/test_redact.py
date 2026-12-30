"""P3-3: tokenme.redact, the shared secret detector and redactor."""
from __future__ import annotations

import os
import tempfile
import unittest

from ._compsupport import ROOT  # noqa: F401  (puts the repo on sys.path)

from tokenme import compress as tc, doctor, redact  # noqa: E402


class TestDetect(unittest.TestCase):
    POSITIVE = {
        "url_userinfo": "pip install --index-url https://ci:s3cr3tT0ken9@pypi.internal/simple",
        "key_value": "DB_PASSWORD=Sup3rS3cretPassw0rd!",
        "pem": "-----BEGIN EC PRIVATE KEY-----",
        "cloud_key": "export KEY=AKIAQ3EGTRZ7XK2PLM4N",
        "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
        "high_entropy": "blob Zx9Qv2Lr7Tp4Wn8Ks1Hb6Md3Jf5Gc0Ya2UeXo7RiP3s end",
    }
    NEGATIVE = [
        "postgresql://user:password@localhost/db",          # placeholder password
        "token = self.token",
        "let tokens = bytes.parse::<u64>()",
        "Err(TokenError::Expired { at: 3 })",
        "password=get_password()",
        "api_key: ${API_KEY}",
        "--- PASS: TestAXTreeEngineForcedOnlyCCRRoundTrip (0.10s)",
        "Running unittests src/lib.rs (target/debug/deps/app-0123abcd4567ef89)",
        "test cmds::git::diff_cmd::tests::diffutils_312_shell_quoting_round_trips ... ok",
        "C:\\Users\\dev\\AppData\\Local\\Temp\\squeez-codex-test-1793639866769719900-20124",
        "commit 1d20b015a7c3e5f00b62e4d8c9a1f3b5d7e9c0a2",
        "max_tokens=4096",
    ]

    def test_each_class_is_detected(self):
        for cls, text in self.POSITIVE.items():
            with self.subTest(cls=cls):
                self.assertIn(cls, [h[0] for h in redact.find(text)])

    def test_benign_shapes_are_not_flagged(self):
        for text in self.NEGATIVE:
            with self.subTest(text=text[:40]):
                self.assertEqual(redact.find(text), [])

    def test_entropy_threshold(self):
        self.assertGreaterEqual(redact._entropy("abcdefghijklmnop"), 4.0)
        self.assertLess(redact._entropy("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"), 1.0)
        self.assertFalse(redact.has_secret("a1" * 20))       # long but low entropy


class TestReviewShapes(unittest.TestCase):
    """P3-3 review: credential shapes the entropy rule cannot see (hex never
    reaches 4.0 bits) or that have no key=value form."""
    BEARER_HEX = "9285a0ba0a73a9420a57ed25c6471c899c598d47"
    BASIC = "YWRtaW46UzNjcjN0UGFzc3cwcmQh"
    HEX64 = "4e3143e472637424235bd48a96648085cd4be394d8c252e177161f7a5c5b2fe4"

    def test_authorization_headers(self):
        for text in ("Authorization: Bearer " + self.BEARER_HEX,
                     "curl -H 'Authorization: Bearer 22e5505ee6d1ab73ca83a18f6669dc01' https://api",
                     "Authorization: Basic " + self.BASIC,
                     "Proxy-Authorization: Token abcd1234efgh",
                     '{"authorization": "' + self.BEARER_HEX + '"}',
                     "DEBUG sending bearer " + self.BEARER_HEX):
            with self.subTest(text=text[:40]):
                self.assertEqual(redact.first_kind(text), "auth_header")
                self.assertNotIn(self.BEARER_HEX, redact.scrub(text))
                self.assertNotIn(self.BASIC, redact.scrub(text))

    def test_hex_after_a_credential_word(self):
        for text in ("deploy key " + self.HEX64, "token: " + self.BEARER_HEX,
                     "export SECRET " + self.HEX64[:24], "signature=" + self.HEX64):
            with self.subTest(text=text[:30]):
                self.assertTrue(redact.has_secret(text))
                self.assertNotIn(self.HEX64[:24], redact.scrub(text))

    def test_benign_neighbours(self):
        for text in ("Bearer authentication is required",
                     "Authorization: Bearer $TOKEN",
                     "Authorization: Bearer <token>",
                     "Authorization: Bearer ${API_TOKEN}",
                     "commit " + self.BEARER_HEX,
                     "sha256 " + self.HEX64,
                     "monkey " + self.HEX64,
                     "the key is short: abc123",
                     "id 550e8400-e29b-41d4-a716-446655440000"):
            with self.subTest(text=text[:40]):
                self.assertEqual(redact.find(text), [])

    def test_bearer_output_is_never_stored(self):
        lines = ["tests/test_api.py::test_%d PASSED" % i for i in range(200)]
        lines.append("DEBUG request headers: Authorization: Bearer " + self.BEARER_HEX)
        raw = "\n".join(lines) + "\n"
        with tempfile.TemporaryDirectory() as home:
            res = tc.compress(raw, "pytest -v -s", 0, home=home)
            if res.applied:     # gate 3 per line: shown, never stored
                self.assertIn(self.BEARER_HEX, res.text)
            else:
                self.assertEqual(res.text, raw)
            for dirpath, _, fs in os.walk(home):
                for f in fs:
                    with open(os.path.join(dirpath, f), "rb") as fh:
                        self.assertNotIn(self.BEARER_HEX.encode(), fh.read())


class TestKeyValueBoundary(unittest.TestCase):
    """The key word of key_value must be a whole identifier part: real repo
    output (rg, git diff) is full of tiktoken, tokenme and tokenizer, which
    refused whole outputs before, while every credential key still counts."""

    STILL_SECRET = [
        "DB_PASSWORD=Sup3rS3cretPassw0rd!",
        "GITHUB_TOKEN=abcd1234efgh5678",
        "api_token: 'q8w7e6r5t4y3'",
        "export AUTH_TOKEN=\"9f8e7d6c5b4a\"",
        "accessToken = \"abc123def456\"",
        "slackToken: \"mysecretvalue1\"",
        "client_secret=abcdefgh123",
        "password1 = 'abcd1234xyz'",
        "passwords=hunter22hunter",
        "token.value = abcdefgh123",
        "private_key: abcdefghijkl99",
        "  \"refresh_token\": \"r3fr3sh-t0k3n-val\"",
        "dbPassword=letmein123",
        "TOKEN=zxcvbnm123",
        "secret_key='k3y-v4lu3-xyz'",
        "token:12345678abc",
        "app/config.py:7:TOKEN=zxcvbnm123",
        "config.yml:3:secret:abcdefgh12",
        "deploy.sh:9:export API_KEY=prod-key-9f8e7d",
    ]
    NOT_A_KEY = [
        "- {python: \"3.8\", tiktoken: \"0.7.0rc12\"}",
        "TOKENME_HOME=\"$RUNNER_TEMP/tm-home\"",
        "<!-- tokenme:claims-block BEGIN (generated by bench/report.py --sync) -->",
        "_TIKTOKEN_OK: Optional[bool] = None",
        "tokenizer = load_encoding_for_model",
        "assert m == 'tiktoken:o200k_base', m",
        "maxTokenCount: abcdefghij",
        "self.assertIn(method, (\"tiktoken:o200k_base\", \"~est\"))",
        "detokenize=whitespace_rules",
        "tokenme: notice: nothing was written",
        "src/auth/apikey.go:42:	func NewKey() {",
        "app/tokens.py:12:import os",
        "internal/domain/auth/apikey_test.go:118-    t.Run(\"ok\")",
        "arn:aws:secretsmanager:ap-southeast-3:111111111111:secret:prod-db-AbCdEf",
    ]

    def test_credential_keys_still_flagged(self):
        for text in self.STILL_SECRET:
            with self.subTest(text=text):
                self.assertIn("key_value", [h[0] for h in redact.find(text)])

    def test_words_that_merely_contain_a_key_are_not(self):
        for text in self.NOT_A_KEY:
            with self.subTest(text=text):
                self.assertNotIn("key_value", [h[0] for h in redact.find(text)])

    def test_other_classes_are_unaffected(self):
        self.assertTrue(redact.has_secret("tiktoken: AKIAQ3EGTRZ7XK2PLM4N"))
        self.assertTrue(redact.has_secret(
            "tokenme_blob Zx9Qv2Lr7Tp4Wn8Ks1Hb6Md3Jf5Gc0Ya2UeXo7RiP3s end"))


class TestScrub(unittest.TestCase):

    def test_scrub_replaces_only_the_secret(self):
        text = "deploy with password=Sup3rS3cretPassw0rd! now"
        out = redact.scrub(text)
        self.assertEqual(out, "deploy with password=<redacted:key_value> now")
        self.assertEqual(redact.scrub("nothing here"), "nothing here")

    def test_pem_block_is_removed_whole(self):
        text = "a\n-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA\n-----END RSA PRIVATE KEY-----\nb"
        out = redact.scrub(text)
        self.assertNotIn("MIIEpAIBAAKCAQEA", out)
        self.assertTrue(out.startswith("a\n<redacted:pem>") and out.endswith("\nb"), out)

    def test_scrub_obj_is_deep(self):
        obj = {"a": ["x", {"k": "AKIAQ3EGTRZ7XK2PLM4N"}], "n": 3, "AKIAQ3EGTRZ7XK2PLM4N": True}
        out = redact.scrub_obj(obj)
        self.assertNotIn("AKIAQ3EGTRZ7XK2PLM4N", repr(out))
        self.assertEqual(out["n"], 3)

    def test_doctor_bundle_uses_the_shared_redactor(self):
        out = doctor.redact("token in url https://ci:s3cr3tT0ken9@pypi.internal/simple", home="/nohome")
        self.assertNotIn("s3cr3tT0ken9", out)


if __name__ == "__main__":
    unittest.main()
