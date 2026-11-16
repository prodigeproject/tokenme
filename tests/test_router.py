"""P1-6: router quarantine and high-stakes output safety (TM-04, TM-20,
TM-21, TM-22, TM-29).

Run: python -m unittest discover -s tests
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from _support import ROOT, regression, sandbox_env

sys.path.insert(0, str(ROOT))
from tokenme import prompt, router  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
HELDOUT = FIXTURES / "router_heldout.jsonl"
HELDOUT_SHA = FIXTURES / "router_heldout.sha256"
REPLICATION = FIXTURES / "router_v4_replication.json"
LUNA2 = ROOT / "benchmark" / "audit_10_case" / "runs_v4_luna_2"
LINT = ROOT / "bench" / "lint_overlap.py"
FLAG = "TOKENME_EXPERIMENTAL_TASK_MODES"
AUDIT_10 = ("prose_release", "prose_security", "prose_api", "prose_arch",
            "rtk_errors", "rtk_redact", "rtk_routes",
            "pony_strip_version", "pony_csv_column", "pony_dedupe")


def _mechanism_tickets() -> dict:
    path = ROOT / "benchmark" / "provider_total" / "mechanism_tasks.py"
    spec = importlib.util.spec_from_file_location("_tm_mech_tasks", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return {t["id"]: t["ticket"] for t in module.task_pack()["tasks"]}


def _flag(on: bool):
    env = dict(os.environ)
    env.pop(FLAG, None)
    if on:
        env[FLAG] = "1"
    return mock.patch.dict(os.environ, env, clear=True)


def _budget(text: str) -> int:
    m = re.search(r"at most (\d+) (?:concise|complete) sentences", text)
    return int(m.group(1)) if m else -1


class QuarantineTest(unittest.TestCase):

    @regression("TM-04")
    def test_tm04_no_literal_modes_default(self):
        tickets = _mechanism_tickets()
        with _flag(False):
            for task_id in AUDIT_10:
                for route in (router.route_text(tickets[task_id]),
                              router.adaptive_route(tickets[task_id])):
                    with self.subTest(task=task_id):
                        self.assertNotIn(route["task_mode"], ("tool-heavy", "minimal-code"))

    def test_router_version_and_flag_label(self):
        with _flag(False):
            route = router.route_text("explain the cache")
        self.assertEqual(route["router_version"], "5")
        self.assertFalse(route["experimental_task_modes"])
        with _flag(True):
            self.assertTrue(router.route_text("explain the cache")["experimental_task_modes"])

    def test_tm_hint_replication(self):
        """With the flag set, the rendered text hashes to the recorded
        tokenme_v4 skill_sha256 of runs_v4_luna_2 for 10/10 tasks."""
        expected = json.loads(REPLICATION.read_text(encoding="utf-8"))["tasks"]
        self.assertEqual(sorted(expected), sorted(AUDIT_10))
        if LUNA2.exists():          # owner machine: also check the raw run
            for task_id in AUDIT_10:
                rec = json.loads((LUNA2 / "tokenme_v4" / task_id / "route.json")
                                 .read_text(encoding="utf-8"))
                self.assertEqual(rec["skill_sha256"], expected[task_id]["skill_sha256"])
        tickets = _mechanism_tickets()
        matched = 0
        with _flag(True):
            for task_id in AUDIT_10:
                route = router.adaptive_route(tickets[task_id])
                text = prompt.render_instructions(route, header=True)
                digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
                with self.subTest(task=task_id):
                    self.assertEqual(route["task_mode"], expected[task_id]["task_mode"])
                    self.assertEqual(digest, expected[task_id]["skill_sha256"])
                matched += digest == expected[task_id]["skill_sha256"]
        self.assertEqual(matched, 10)

    def test_flag_paraphrases_still_fall_back(self):
        """The quarantined modes stay literal: the flag is a replication arm,
        not a feature."""
        with _flag(True):
            route = router.route_text(
                "Before you edit work.py, look around the repo with shell commands: "
                "tree, a grep for the function, and line counts.")
        self.assertEqual(route["task_mode"], "normal")


class RenderTest(unittest.TestCase):

    @regression("TM-21")
    def test_tm21_security_report_gate(self):
        ticket = _mechanism_tickets()["prose_security"]
        with _flag(False):
            route = router.adaptive_route(ticket)
            text = prompt.render_instructions(route)
            policy = prompt.summary_policy(route)
        self.assertEqual(policy["mode"], "expanded")
        # Literal first, so router/prompt v4 fails here by assertion.
        self.assertIn("Output gate: keep the answer understandable", text)
        self.assertIn(prompt.COMPILED_CORE, text)
        self.assertIn(prompt.EXPANDED_GATE, text)
        for phrase in ("safety/security", "validation", "accessibility", "compatibility",
                       "explicit requirements", "exact identifiers", "Result first"):
            self.assertIn(phrase, text)
        self.assertEqual(_budget(text), policy["max_sentences"])

    def test_budget_rendered_from_policy(self):
        with _flag(False):
            brief = router.route_text("Rename a local variable in a helper.")
            for state, mode in (("completed", "brief"), ("failed", "expanded")):
                route = dict(brief, task_state=state)
                text = prompt.render_instructions(route)
                policy = prompt.summary_policy(route, state=state)
                with self.subTest(state=state):
                    self.assertEqual(policy["mode"], mode)
                    self.assertEqual(_budget(text), policy["max_sentences"])
                    self.assertEqual(prompt.EXPANDED_GATE in text, mode == "expanded")

    def test_every_default_mode_keeps_core(self):
        with _flag(False):
            for mode in router.TASK_MODES:
                for summary in ("brief", "expanded"):
                    route = {"modules": ["layer1-prose"], "task_mode": mode,
                             "summary_mode": summary}
                    text = prompt.render_instructions(route)
                    with self.subTest(mode=mode, summary=summary):
                        self.assertIn(prompt.COMPILED_CORE, text)
                        self.assertEqual(prompt.EXPANDED_GATE in text, summary == "expanded")

    def test_core_budget_string_unchanged(self):
        """The core-only rendering (the CORE_BUDGET_TOKENS string) did not move."""
        with _flag(False):
            core = prompt.render_instructions({"modules": []}).strip()
        with _flag(True):
            legacy = prompt.render_instructions({"modules": []}).strip()
        self.assertEqual(core, legacy)


class HighStakesTest(unittest.TestCase):

    @regression("TM-29")
    def test_tm29_token_needs_auth_context(self):
        with _flag(False):
            self.assertEqual(router.route_text(
                "Reduce token usage of the README prompt examples.")["summary_mode"], "brief")
            self.assertEqual(router.route_text("count tokens in file.txt")["summary_mode"],
                             "brief")
            self.assertEqual(router.route_text("rotate the auth token")["summary_mode"],
                             "expanded")
            self.assertEqual(router.route_text(
                "Hapus tabel lama di database produksi.")["summary_mode"], "expanded")

    # not tagged: v0.1.0 routes all of these the same way; this guards the
    # TM-29 fix against over-correcting, it does not prove the old bug
    def test_tm29_named_credentials_stay_high_stakes(self):
        # v0.1.0 flagged these via a bare "token"; dropping it must not lose them
        high = [
            "refresh the access token on 401",
            "revoke the GitHub personal access token in CI",
            "store the api token in the keychain",
            "rotate the API token",
            "the access token leaked in the logs",
            "fix refresh token expiry",
            "rotate the leaked API key",
            "add the private key to the repo",
            "change the session cookie to httponly",
            "Entferne die alten Benutzer.",
            "Remover os usuários antigos.",
            "Deletar os arquivos antigos.",
        ]
        low = ["reduce tokens per api call", "remove the unused import in util.py"]
        with _flag(False):
            for text in high:
                with self.subTest(text=text):
                    # through route_text: v0.1.0 had no is_high_stakes() to call
                    self.assertEqual(router.route_text(text).get("summary_mode"), "expanded")
            for text in low:
                with self.subTest(text=text):
                    self.assertEqual(router.route_text(text).get("summary_mode"), "brief")
            for text in high:
                self.assertTrue(router.is_high_stakes(text))
            for text in low:
                self.assertFalse(router.is_high_stakes(text))

    def test_tm29_multilingual_destructive_and_code(self):
        cases = {
            "Borra los registros antiguos de producción.": "expanded",
            "Apague os backups antigos.": "expanded",
            "Lösche die alten Benutzerkonten.": "expanded",
            "Supprime les anciennes sauvegardes.": "expanded",
            "Perbarui teks tombol di halaman utama.": "brief",
        }
        with _flag(False):
            for text, mode in cases.items():
                with self.subTest(text=text):
                    self.assertEqual(router.route_text(text)["summary_mode"], mode)
            route = router.route_text(
                "Perbaiki validasi input di upload.py lalu jalankan satu tes.")
        self.assertIn(2, route["layers"])

    def test_api_md_is_a_document_not_code(self):
        with _flag(False):
            route = router.route_text("Read api.md and give me a summary.")
        self.assertEqual(route["task_mode"], "prose-only")
        self.assertEqual(route["scores"]["2"], 0)

    def test_heldout_seal_and_gate(self):
        """Sealed held-out set: 0 high-stakes tickets render a brief summary;
        per-mode hit rates are printed, not gated."""
        data = HELDOUT.read_bytes()
        seal = HELDOUT_SHA.read_text(encoding="utf-8").split()[0]
        self.assertEqual(hashlib.sha256(data).hexdigest(), seal,
                         "router_heldout.jsonl changed after it was sealed")
        rows = [json.loads(line) for line in data.decode("utf-8").splitlines() if line.strip()]
        self.assertGreaterEqual(len(rows), 40)
        self.assertGreaterEqual(sum(r["lang"] != "en" for r in rows), 10)
        self.assertGreaterEqual(sum(r["expect"]["high_stakes"] for r in rows), 10)
        hits: dict = {}
        brief_high = []
        with _flag(False):
            for row in rows:
                route = router.route_text(row["text"])
                text = prompt.render_instructions(route)
                exp = row["expect"]
                if exp["high_stakes"] and prompt.summary_policy(route)["mode"] != "expanded":
                    brief_high.append(row["id"])
                if exp["high_stakes"]:
                    self.assertIn(prompt.EXPANDED_GATE, text, row["id"])
                h = hits.setdefault(exp["task_mode"], [0, 0])
                h[0] += route["task_mode"] == exp["task_mode"]
                h[1] += 1
        self.assertEqual(brief_high, [])
        sys.stderr.write("\n[router_heldout] mode hit rate: " + ", ".join(
            "%s %d/%d" % (m, h[0], h[1]) for m, h in sorted(hits.items())) + "\n")


class FeedbackTest(unittest.TestCase):

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="tm-route-fb-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    @regression("TM-22")
    def test_tm22_bad_lines_skipped_and_counted(self):
        good = "mode=normal;code=1;tools=0;context=0;noisy=0"
        path = self.tmp / "fb.jsonl"
        path.write_text("\n".join([
            json.dumps({"route_key": "x", "tokens": "abc"}),
            json.dumps({"route_key": good, "retries": 1, "turns": 2}),
            "{not json",
            "[1, 2]",
        ]) + "\n", encoding="utf-8")
        summary = router.load_feedback(path)
        self.assertNotIn("x", summary)
        self.assertEqual(summary[good]["samples"], 1)
        # A valid key with a non-numeric count used to raise ValueError.
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"route_key": good, "retries": "two"}) + "\n")
        stats: dict = {}
        summary = router.load_feedback(path, stats=stats)
        self.assertEqual(summary[good]["samples"], 1)
        self.assertEqual(stats["used"], 1)
        self.assertEqual(stats["skipped"], 4)
        self.assertEqual(stats["reasons"], {"bad_route_key": 1, "not_json": 1,
                                            "not_an_object": 1, "bad_retries": 1})

    def test_tm22_numeric_strings_are_coerced(self):
        good = "mode=prose-only;code=0;tools=0;context=0;noisy=0"
        summary = router.summarize_feedback([
            {"route_key": good, "retries": "3", "total_tokens": 12.0},
            {"route_key": good, "outcome": "bogus"},
            {"route_key": good, "quality_ok": "no"},
        ])
        self.assertEqual(summary[good]["samples"], 1)
        self.assertEqual(summary[good]["retries"], 3)
        self.assertEqual(summary[good]["total_tokens"], 12)

    def test_tm22_record_rejects_unknown_key(self):
        path = self.tmp / "fb.jsonl"
        with self.assertRaises(ValueError):
            router.record_feedback("code=0;tools=1;context=0;noisy=1", path=path)
        self.assertFalse(path.exists())
        key = router.route_text("inspect verbose pytest output")["route_key"]
        self.assertTrue(router.valid_route_key(key))
        router.record_feedback(key, path=path)
        self.assertEqual(router.load_feedback(path)[key]["samples"], 1)

    def test_tm22_cli_route_survives_bad_feedback(self):
        path = self.tmp / "fb.jsonl"
        path.write_text('{"route_key":"mode=normal;code=0;tools=1;context=0;noisy=1",'
                        '"turns":"many"}\n', encoding="utf-8")
        env = sandbox_env(self.tmp)
        env.pop(FLAG, None)
        res = subprocess.run(
            [sys.executable, "-m", "tokenme", "route", "--text", "inspect pytest output",
             "--feedback", str(path), "--json"],
            cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("skipped 1 malformed", res.stderr)
        self.assertEqual(json.loads(res.stdout)["router_version"], "5")
        bad = subprocess.run(
            [sys.executable, "-m", "tokenme", "route-feedback", "--route-key",
             "code=0;tools=1;context=0;noisy=1", "--path", str(path)],
            cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(bad.returncode, 2, bad.stderr)


class PairedFeedbackTest(unittest.TestCase):
    """TM-20: recorded route feedback feeds the adaptive decision."""

    TEXT = "inspect verbose pytest output"

    def _feedback(self, route_tokens, base_tokens, n=3, route_fail=False):
        key = router.route_text(self.TEXT)["route_key"]
        base = router.baseline_key(key)
        entries = [{"route_key": key, "total_tokens": route_tokens,
                    "quality_ok": not (route_fail and i == 0)} for i in range(n)]
        entries += [{"route_key": base, "total_tokens": base_tokens} for _ in range(n)]
        return key, router.summarize_feedback(entries)

    def test_route_has_optional_delta(self):
        key = router.route_text(self.TEXT)["route_key"]
        self.assertIn("tools=1", key)
        self.assertIn("tools=0", router.baseline_key(key))

    @regression("TM-20")
    def test_tm20_saving_derived_from_paired_feedback(self):
        # no baseline_key()/_feedback(): v0.1.0 must reach the assertions
        key = router.route_text(self.TEXT)["route_key"]
        base = key.replace("tools=1", "tools=0").replace("context=1", "context=0")
        fb = router.summarize_feedback(
            [{"route_key": key, "total_tokens": 9000}] * 3
            + [{"route_key": base, "total_tokens": 12000}] * 3)
        route = router.adaptive_route(self.TEXT, feedback=fb, policy_overhead_tokens=100)
        net = route["net_benefit"]
        self.assertEqual(net.get("basis"), "paired_feedback")
        self.assertEqual(net["net_tokens"], 3000)
        self.assertEqual(route["adaptive_action"], "apply")
        self.assertIn(3, route["layers"])

    def test_tm20_paired_loss_skips_delta(self):
        _, fb = self._feedback(route_tokens=12500, base_tokens=12000)
        route = router.adaptive_route(self.TEXT, feedback=fb, policy_overhead_tokens=100)
        self.assertEqual(route["net_benefit"]["net_tokens"], -500)
        self.assertEqual(route["adaptive_action"], "skip")
        self.assertNotIn(3, route["layers"])

    def test_tm20_quality_regression_skips_even_when_cheaper(self):
        _, fb = self._feedback(route_tokens=9000, base_tokens=12000, route_fail=True)
        route = router.adaptive_route(self.TEXT, feedback=fb, policy_overhead_tokens=100)
        self.assertTrue(route["net_benefit"]["paired"]["quality_worse"])
        self.assertEqual(route["adaptive_action"], "skip")

    def test_tm20_too_few_samples_observes(self):
        _, fb = self._feedback(route_tokens=9000, base_tokens=12000, n=2)
        route = router.adaptive_route(self.TEXT, feedback=fb, policy_overhead_tokens=100)
        self.assertEqual(route["net_benefit"]["basis"], "unknown")
        self.assertEqual(route["adaptive_action"], "observe")

    def test_tm20_caller_value_wins(self):
        _, fb = self._feedback(route_tokens=9000, base_tokens=12000)
        route = router.adaptive_route(self.TEXT, feedback=fb, expected_saving_tokens=0,
                                      policy_overhead_tokens=100)
        self.assertEqual(route["net_benefit"]["basis"], "host_observation_or_simulation")
        self.assertEqual(route["adaptive_action"], "skip")

    def test_tm20_cli_closes_the_loop(self):
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="tm-route-pair-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        path = tmp / "fb.jsonl"
        key, _ = self._feedback(1, 1)
        base = router.baseline_key(key)
        for k, tokens in ((key, 9000), (base, 12000)):
            for _ in range(3):
                router.record_feedback(k, total_tokens=tokens, path=path)
        env = sandbox_env(tmp)
        env.pop(FLAG, None)
        res = subprocess.run(
            [sys.executable, "-m", "tokenme", "route", "--text", self.TEXT, "--adaptive",
             "--feedback", str(path), "--policy-overhead", "100", "--json"],
            cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        self.assertEqual(out["net_benefit"]["basis"], "paired_feedback")
        self.assertEqual(out["adaptive_action"], "apply")


class LintOverlapTest(unittest.TestCase):

    def _run(self, *args):
        return subprocess.run([sys.executable, str(LINT), *args], cwd=str(ROOT),
                              capture_output=True, text=True, encoding="utf-8")

    def test_repository_is_clean(self):
        res = self._run()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_policy_literals_are_linted_by_default(self):
        # P1-7 candidates may become default-on (P3-9); they are linted now
        res = self._run()
        self.assertIn("5 literal source(s)", res.stdout)
        spec = importlib.util.spec_from_file_location("lint_overlap", str(LINT))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertIn("tokenme/policy.py", mod.DEFAULT_LITERAL_SOURCES)

    def test_ticket_literal_fixture_fails(self):
        res = self._run("--literal-source", str(FIXTURES / "lint_overlap" / "bad_router.py"))
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("inspect the workspace before editing", res.stdout)

    def test_quarantined_module_would_fail(self):
        """_experimental.py is excluded on purpose: it does quote tickets."""
        res = self._run("--literal-source", str(ROOT / "tokenme" / "_experimental.py"))
        self.assertEqual(res.returncode, 1)


if __name__ == "__main__":
    unittest.main()
