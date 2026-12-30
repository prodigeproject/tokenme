"""Tokenizer choice, offline guarantee and the calibrated heuristic (P1-5).

TM-18: anchored model -> encoding table, o200k_base default, special-token
       text counted with disallowed_special=().
TM-19: router budgets are the o200k counts of the rendered prompt strings.
TM-32: an uncached BPE is never downloaded; one notice, none in hooks.

The calibration tests check that the committed numbers (estimate.py block,
benchmark/calibration/heuristic_vs_o200k.json, docs/measurement.md) agree and
reproduce from the runtime code; they run without tiktoken. Tests that need
the real o200k_base BPE skip when it is not cached.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tokenme import estimate, prompt, router  # noqa: E402
from _support import ROOT, regression  # noqa: E402
from test_invariants import NetProbe, fake_tiktoken, fresh_estimate  # noqa: E402

CAL_DIR = ROOT / "benchmark" / "calibration"
CAL_JSON = CAL_DIR / "heuristic_vs_o200k.json"
TOKCAL = ROOT / "tests" / "fixtures" / "tokcal"


def _calibrate_module():
    """benchmark/calibration/calibrate.py (a dev tool), or None if absent."""
    path = CAL_DIR / "calibrate.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("tokcal_calibrate", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _real_o200k():
    """The real o200k_base encoder if tiktoken and its cached BPE exist."""
    try:
        import tiktoken  # noqa: F401  (optional extra)
    except ImportError:
        return None
    with fresh_estimate():
        return estimate._load("o200k_base")


@contextlib.contextmanager
def _env(**kv):
    with mock.patch.dict(os.environ):
        for k, v in kv.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield


def _load_jsonl(name):
    with open(TOKCAL / name, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


class TestModelMap(unittest.TestCase):

    @regression("TM-18")
    def test_tm18_model_map(self):
        # the default is pinned to cl100k here so that a name the table does
        # not match (hello1) cannot pass by landing on o200k by default
        o200k = ("gpt-4o", "gpt-4o-mini", "gpt-5", "gpt-5.6-luna", "gpt-5-codex",
                 "gpt-4.1", "gpt-4.1-mini", "codex-mini-latest", "o1", "o3",
                 "o3-mini", "o4-mini", "openai/gpt-5")
        cl100k = ("gpt-3.5-turbo", "gpt-4", "gpt-4-turbo", "gpt-4-0613")
        with _env(TOKENME_ENCODING="cl100k_base"):
            for model in o200k:
                with self.subTest(model=model):
                    self.assertEqual(estimate._enc_for_model(model), "o200k_base")
            for model in cl100k + ("hello1", "pro3", "solo4-x", "gpt-40"):
                with self.subTest(model=model):
                    self.assertEqual(estimate._enc_for_model(model), "cl100k_base")

    def test_default_is_o200k_and_env_overrides(self):
        with _env(TOKENME_ENCODING=None):
            self.assertEqual(estimate.default_encoding(), "o200k_base")
            self.assertEqual(estimate._enc_for_model(None), "o200k_base")
            self.assertEqual(estimate._enc_for_model("claude-opus-4"), "o200k_base")
            self.assertIsNone(estimate._model_encoding("hello1"))
        with _env(TOKENME_ENCODING="cl100k_base"):
            self.assertEqual(estimate.default_encoding(), "cl100k_base")
            self.assertEqual(estimate._enc_for_model("gpt-5"), "o200k_base")
        with _env(TOKENME_ENCODING="  "):
            self.assertEqual(estimate.default_encoding(), "o200k_base")

    def test_count_uses_default_encoding(self):
        seen = []
        with mock.patch.object(estimate, "_load",
                               lambda name: seen.append(name)), \
                _env(TOKENME_ENCODING=None):
            estimate.count("hello")
            estimate.count_for_model("hello", "gpt-4")
        self.assertEqual(seen, ["o200k_base", "cl100k_base"])


class TestSpecialTokens(unittest.TestCase):

    def test_special_tokens_real_tiktoken(self):
        enc = _real_o200k()
        if enc is None:
            self.skipTest("tiktoken or its cached o200k_base BPE not available")
        text = "a <|endoftext|> b"
        with fresh_estimate(), _env(TOKENME_ENCODING=None), NetProbe() as net:
            n, method = estimate.count(text)
        self.assertEqual(method, "tiktoken:o200k_base")
        self.assertEqual(n, len(enc.encode(text, disallowed_special=())))
        self.assertEqual(net.attempts, [])

    def test_special_tokens_pass_disallowed_special(self):
        # stand-in with tiktoken's rule: special-token text raises unless
        # disallowed_special=() is passed
        calls = []

        class Enc:
            def encode(self, text, allowed_special=frozenset(), disallowed_special="all"):
                calls.append(disallowed_special)
                if disallowed_special == "all" and "<|endoftext|>" in text:
                    raise ValueError("disallowed special token")
                return text.split()

        with fresh_estimate(), mock.patch.dict(estimate._ENCODINGS, {"o200k_base": Enc()}), \
                _env(TOKENME_ENCODING=None):
            n, method = estimate.count("a <|endoftext|> b")
        self.assertEqual((n, method), (3, "tiktoken:o200k_base"))
        self.assertEqual(calls, [()])


class TestOffline(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = pathlib.Path(self.tmp.name) / "empty-bpe-cache"
        self.cache.mkdir()

    def test_no_network_with_tiktoken_and_empty_cache(self):
        hits = []
        try:
            import tiktoken  # noqa: F401
            modules = {}                         # the real library
        except ImportError:
            modules = {"tiktoken": fake_tiktoken(hits)}
        err = io.StringIO()
        with fresh_estimate(), NetProbe() as net, \
                mock.patch.dict(sys.modules, modules), \
                mock.patch.dict(estimate._NOTICE, {"shown": False, "quiet": False}), \
                mock.patch.object(sys, "stderr", err), \
                _env(TIKTOKEN_CACHE_DIR=str(self.cache), TOKENME_ENCODING=None):
            n1, m1 = estimate.count("hello world, a test")
            n2, m2 = estimate.count_for_model("hello", "gpt-4")
            n3, m3 = estimate.count_for_model("hello", "gpt-5")
        self.assertEqual((m1, m2, m3), ("~est",) * 3)
        self.assertGreater(n1, 0)
        self.assertEqual(net.attempts, [])
        self.assertEqual(hits, [])
        # one notice per process, not one per encoding or call
        self.assertEqual(err.getvalue().count("not cached"), 1, err.getvalue())
        self.assertIn("'~est'", err.getvalue())

    def test_notice_suppressed_in_hooks(self):
        from tokenme import _hook
        hits = []
        err = io.StringIO()
        with fresh_estimate(), NetProbe() as net, \
                mock.patch.dict(sys.modules, {"tiktoken": fake_tiktoken(hits)}), \
                mock.patch.dict(estimate._NOTICE, {"shown": False, "quiet": False}), \
                mock.patch.object(sys, "stderr", err), \
                _env(TIKTOKEN_CACHE_DIR=str(self.cache)):
            _hook.heuristic_count("some tool output")
            estimate.count("after a hook ran in this process")
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(net.attempts, [])

    def test_no_notice_without_tiktoken(self):
        err = io.StringIO()
        with fresh_estimate(), \
                mock.patch.object(estimate, "_tiktoken_installed", lambda: False), \
                mock.patch.dict(estimate._NOTICE, {"shown": False, "quiet": False}), \
                mock.patch.object(sys, "stderr", err), \
                _env(TIKTOKEN_CACHE_DIR=str(self.cache)):
            estimate.count("hello")
        self.assertEqual(err.getvalue(), "")

    @regression("TM-18")
    def test_unknown_encoding_notice_TM18(self):
        # a typo in TOKENME_ENCODING is reported as unknown, not as uncached
        err = io.StringIO()
        # v0.1.0 had no notice state: the test must still reach its assertions
        notice = (mock.patch.dict(estimate._NOTICE, {"shown": False, "quiet": False})
                  if hasattr(estimate, "_NOTICE") else contextlib.nullcontext())
        with fresh_estimate(), NetProbe() as net, notice, \
                mock.patch.object(sys, "stderr", err), \
                _env(TIKTOKEN_CACHE_DIR=str(self.cache), TOKENME_ENCODING="bogus"):
            n, method = estimate.count("hello world")
        self.assertEqual(method, "~est")
        self.assertGreater(n, 0)
        self.assertIn("unknown encoding 'bogus'", err.getvalue())
        self.assertNotIn("not cached", err.getvalue())
        self.assertEqual(net.attempts, [])


class TestModuleBudgets(unittest.TestCase):

    def _strings(self):
        out = {"core": prompt.render_instructions({"modules": []}).strip()}
        out.update(prompt.COMPILED_MODULES)
        return out

    def _o200k(self):
        """{name: o200k count}: live tiktoken, else the committed fixture
        (whose hashes must match the current strings)."""
        strings = self._strings()
        enc = _real_o200k()
        if enc is not None:
            return {k: len(enc.encode(v, disallowed_special=())) for k, v in strings.items()}
        table = json.loads((TOKCAL / "prompt_o200k.json").read_text(encoding="utf-8"))
        out = {}
        for name, text in strings.items():
            row = table["strings"].get(name, {})
            self.assertEqual(row.get("sha256"), hashlib.sha256(text.encode("utf-8")).hexdigest(),
                             "%s changed: rerun benchmark/calibration/calibrate.py" % name)
            out[name] = row["tokens"]
        return out

    @regression("TM-19")
    def test_tm19_module_budgets(self):
        ref = self._o200k()
        for name, budget in router.MODULE_BUDGET_TOKENS.items():
            with self.subTest(module=name):
                self.assertLessEqual(abs(budget - ref[name]), 0.05 * ref[name],
                                     (name, budget, ref[name]))
        core = getattr(router, "CORE_BUDGET_TOKENS")
        self.assertLessEqual(abs(core - ref["core"]), 0.05 * ref["core"])

    def test_route_budget_matches_rendered_policy(self):
        enc = _real_o200k()
        if enc is None:
            self.skipTest("tiktoken or its cached o200k_base BPE not available")
        route = router.route_text("implement the fix, inspect pytest output, "
                                  "summarize, checkpoint context")
        self.assertEqual(route["layers"], [1, 2, 3, 4])
        rendered = len(enc.encode(prompt.render_instructions(route), disallowed_special=()))
        est = route["core_budget_tokens"] + route["estimated_module_tokens"]
        self.assertLessEqual(abs(est - rendered), 0.05 * rendered, (est, rendered))

    def test_prompt_table_current(self):
        pkg = json.loads((ROOT / "tokenme" / "data" / "prompt_tokens.json")
                         .read_text(encoding="utf-8"))
        fixture = json.loads((TOKCAL / "prompt_o200k.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg, fixture)
        for name, text in self._strings().items():
            self.assertEqual(pkg["strings"][name]["sha256"],
                             hashlib.sha256(text.encode("utf-8")).hexdigest(), name)
        self.assertEqual(router.BUDGET_BASIS, "tiktoken:o200k_base")
        self.assertEqual(router.route_text("explain")["budget_basis"], "tiktoken:o200k_base")

    def test_edited_string_falls_back_to_labelled_estimate(self):
        edited = dict(prompt.COMPILED_MODULES, **{"layer2-code": "Code: something new."})
        with mock.patch.object(prompt, "COMPILED_MODULES", edited):
            budgets, basis = router._compute_budgets()
        self.assertEqual(basis, "~est")
        self.assertEqual(budgets["layer2-code"],
                         estimate.heuristic_tokens_calibrated("Code: something new.", "prose"))
        self.assertEqual(budgets["layer1-prose"], router.MODULE_BUDGET_TOKENS["layer1-prose"])


class TestCalibration(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.result = json.loads(CAL_JSON.read_text(encoding="utf-8"))
        cls.cal = _calibrate_module()

    def test_constants_match_json(self):
        self.assertEqual(list(estimate._TOKCAL_FEATURES), self.result["features"])
        for kind, row in self.result["classes"].items():
            with self.subTest(kind=kind):
                self.assertEqual(list(estimate._TOKCAL[kind]["coef"]), row["coef"])
                self.assertEqual(estimate._TOKCAL[kind]["lower"], row["lower"])

    def test_corpus_is_the_calibrated_one(self):
        c = self.result["corpus"]
        for name, key in (("fit.jsonl", "fit_sha256"), ("heldout.jsonl", "heldout_sha256")):
            self.assertEqual(hashlib.sha256((TOKCAL / name).read_bytes()).hexdigest(), c[key])

    def test_heldout_is_disjoint_and_sized(self):
        fit, held = _load_jsonl("fit.jsonl"), _load_jsonl("heldout.jsonl")
        self.assertEqual(len(held), 120)
        for kind in estimate.KINDS:
            self.assertEqual(sum(r["kind"] == kind for r in held), 30, kind)
        fg = {(r["kind"], r["group"]) for r in fit}
        self.assertFalse(fg & {(r["kind"], r["group"]) for r in held})
        ft = {r["text"] for r in fit}
        self.assertFalse(ft & {r["text"] for r in held})

    def test_heldout_numbers_reproduce_from_runtime(self):
        if self.cal is None:
            self.skipTest("benchmark/calibration/calibrate.py not present")
        o200k = self.result["o200k"]
        held = _load_jsonl("heldout.jsonl")
        for r in held:
            r["y"] = o200k[r["id"]]
        for kind in estimate.KINDS:
            rows = [r for r in held if r["kind"] == kind]
            got = self.cal.stats(
                rows, lambda r: estimate.heuristic_tokens_calibrated(r["text"], kind),
                lambda r: estimate.heuristic_tokens_lower(r["text"], kind))
            self.assertEqual(got, self.result["heldout"][kind], kind)
            mixed = self.cal.stats(
                rows, lambda r: estimate.heuristic_tokens_calibrated(r["text"]),
                lambda r: estimate.heuristic_tokens_lower(r["text"]))
            self.assertEqual(mixed, self.result["heldout_mixed_model"][kind], kind)

    def test_gate_verdict_consistent(self):
        shares = [self.result["heldout"][k]["share"] for k in estimate.KINDS]
        self.assertEqual(self.result["gate"]["pass"],
                         all(s >= self.result["gate_share"] for s in shares))

    def test_calibration_doc(self):
        if self.cal is None:
            self.skipTest("benchmark/calibration/calibrate.py not present")
        doc = (ROOT / "docs" / "measurement.md").read_text(encoding="utf-8")
        block = self.cal.render_doc_block(self.result)
        self.assertIn(block, doc)
        verdict = "**pass**" if self.result["gate"]["pass"] else "**fail**"
        self.assertIn(verdict, block)

    def test_estimate_block_rendered_from_json(self):
        if self.cal is None:
            self.skipTest("benchmark/calibration/calibrate.py not present")
        src = (ROOT / "tokenme" / "estimate.py").read_text(encoding="utf-8")
        self.assertIn(self.cal.render_est_block(self.result), src)

    def test_calibrate_check_no_drift(self):
        if self.cal is None or _real_o200k() is None:
            self.skipTest("needs calibrate.py, tiktoken and the cached o200k_base BPE")
        out = io.StringIO()
        with fresh_estimate(), NetProbe() as net, \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", out):
            rc = self.cal.main(["--check"])
        self.assertEqual(rc, 0, out.getvalue())
        self.assertEqual(net.attempts, [])


class TestCalibratedHeuristic(unittest.TestCase):

    def test_empty_and_none(self):
        for fn in (estimate.heuristic_tokens_calibrated, estimate.heuristic_tokens_lower):
            self.assertEqual(fn(""), 0)
            self.assertEqual(fn(None), 0)
            self.assertGreaterEqual(fn("x"), 1)

    def test_lower_bound_below_estimate(self):
        samples = ["The quick brown fox jumps over the lazy dog. " * 10,
                   "def f(x):\n    return x + 1\n" * 10,
                   '{"a": 1, "b": [1, 2, 3]}\n' * 10,
                   "2026-01-01T00:00:00Z INFO worker started id=42\n" * 10]
        for text in samples:
            for kind in estimate.KINDS + (None, "unknown"):
                with self.subTest(kind=kind, text=text[:20]):
                    self.assertLessEqual(estimate.heuristic_tokens_lower(text, kind),
                                         estimate.heuristic_tokens_calibrated(text, kind))

    def test_count_heuristic_is_calibrated_mixed(self):
        text = "Some prose, with numbers 12345 and code `x = 1`."
        n, method = estimate.count(text, force_heuristic=True)
        self.assertEqual(method, "~est")
        self.assertEqual(n, estimate.heuristic_tokens_calibrated(text))

    def test_guess_kind(self):
        self.assertEqual(estimate.guess_kind('{"a": 1,\n "b": 2}'), "json")
        self.assertEqual(estimate.guess_kind(
            "2026-01-01T10:00:00Z INFO start\n2026-01-01T10:00:01Z ERROR boom\n"), "log")
        self.assertEqual(estimate.guess_kind(
            "def f(x):\n    return x\n\nclass A:\n    pass\n"), "code")
        self.assertEqual(estimate.guess_kind(
            "This is a plain paragraph of prose. It has two sentences."), "prose")

    def test_large_input_is_linear(self):
        # hooks count up to 8 MiB; the features are single regex passes
        text = "word 123 {x}: y\n" * 50000
        n = estimate.heuristic_tokens_calibrated(text)
        self.assertGreater(n, 0)
        self.assertAlmostEqual(n / estimate.heuristic_tokens_calibrated(text[: len(text) // 2]),
                               2.0, delta=0.01)


if __name__ == "__main__":
    unittest.main()
