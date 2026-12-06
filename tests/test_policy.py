"""Policy v2 candidates, their CLI entries and the drift test (P1-7).
The skill activation tests (TM-23) are in test_skill.py.

The size and length-match tests use the o200k_base counts pinned in
tokenme/policy.py; the exact leg (tiktoken with a cached o200k_base BPE, as
in the ci.yml exact-tokenizer job) recounts them with the real encoder and
skips elsewhere.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tokenme import cli, policy, prompt  # noqa: E402
from _support import ROOT, run_cli  # noqa: E402

SKILL_DIR = ROOT / "skills" / "tokenme"
REF_NAMES = ("layer1-prose.md", "layer2-code.md", "layer3-tools.md",
             "layer4-context.md")


def _real_o200k():
    """The real o200k_base encoder if tiktoken and its cached BPE exist."""
    try:
        import tiktoken  # noqa: F401  (optional extra)
    except ImportError:
        return None
    from test_invariants import fresh_estimate
    from tokenme import estimate
    with fresh_estimate():
        return estimate._load("o200k_base")


def _pinned(pid):
    n, method = policy.token_count(pid)
    if method != "tiktoken:o200k_base":
        t = policy.text(pid)
        raise AssertionError(
            "policy.O200K[%r] is stale; new sha256 %s (recount with the exact leg)"
            % (pid, hashlib.sha256(t.encode("utf-8")).hexdigest()))
    return n


def drift_problems(skill, refs, core, policies):
    """[] when every invariant phrase is in each pinned text (P1-7 drift test)."""
    texts = {"SKILL.md": skill, "references": refs, "COMPILED_CORE": core}
    texts.update(("policy " + k, v) for k, v in policies.items())
    return ["%s lacks %r" % (name, phrase)
            for name, text in texts.items()
            for phrase in policy.INVARIANT_PHRASES if phrase not in text.lower()]


def _skill():
    return (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")


def _refs():
    return "\n".join((SKILL_DIR / "references" / n).read_text(encoding="utf-8")
                     for n in REF_NAMES)


class TestCandidates(unittest.TestCase):

    def test_policy_size(self):
        for pid in policy.POLICY_IDS:
            with self.subTest(pid=pid):
                self.assertLessEqual(_pinned(pid), policy.MAX_TOKENS)
                self.assertLessEqual(len(policy.text(pid)), policy.MAX_CHARS)

    def test_policy_size_exact_leg(self):
        enc = _real_o200k()
        if enc is None:
            self.skipTest("tiktoken or its cached o200k_base BPE not available")
        for pid in policy.POLICY_IDS:
            t = policy.text(pid)
            n = len(enc.encode(t, disallowed_special=()))
            with self.subTest(pid=pid):
                self.assertEqual(
                    policy.O200K[pid],
                    (hashlib.sha256(t.encode("utf-8")).hexdigest(), n),
                    "update policy.O200K[%r]" % pid)
                if pid in policy.CANDIDATES:
                    self.assertLessEqual(n, policy.MAX_TOKENS)

    def test_neutral_length(self):
        for neutral, cand in policy.NEUTRAL_FOR.items():
            c, n = _pinned(cand), _pinned(neutral)
            with self.subTest(candidate=cand):
                self.assertLessEqual(abs(n - c) / c, 0.05)
                self.assertEqual(policy.NEUTRAL_TEXT[cand], policy.body(neutral))

    def test_marker_format_and_nesting(self):
        for pid in policy.POLICY_IDS:
            first, _, rest = policy.text(pid).partition("\n")
            self.assertRegex(first, r"^TOKENME POLICY v2 [0-9a-f]{8}$")
            self.assertEqual(rest, policy.body(pid))
        self.assertEqual(len({policy.marker(p) for p in policy.POLICY_IDS}), 6)
        c1, c2, c3 = (policy.body(c) for c in policy.CANDIDATES)
        self.assertTrue(c2.startswith(c1 + " ") and c3.startswith(c2 + " "))

    def test_no_userpromptsubmit(self):
        for pid in policy.POLICY_IDS:
            low = policy.text(pid).lower()
            for word in policy.FORBIDDEN_WORDS:
                self.assertNotIn(word, low, (pid, word))
        for host in ("claude-code", "codex"):
            for shell in ("bash", "powershell"):
                for flag in (False, True):
                    cfg = cli.hook_config(host, shell, sys.executable, policy=flag)
                    self.assertNotIn("UserPromptSubmit", cfg["hooks"])
        plugin = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        self.assertNotIn("UserPromptSubmit", plugin["hooks"])

    def test_texts_do_not_depend_on_env(self):
        before = {p: policy.text(p) for p in policy.POLICY_IDS}
        with mock.patch.dict(os.environ, {"TOKENME_EXPERIMENTAL_TASK_MODES": "1",
                                          "TOKENME_ENCODING": "cl100k_base"}):
            self.assertEqual(before, {p: policy.text(p) for p in policy.POLICY_IDS})

    def test_selected_default_off(self):
        self.assertIsNone(policy.selected({}))
        for off in ("", "0", "off", "OFF", "none", "C9", "c1;rm"):
            self.assertIsNone(policy.selected({"TOKENME_POLICY": off}), off)
        self.assertEqual(policy.selected({"TOKENME_POLICY": " c2 "}), "C2")
        self.assertEqual(policy.selected({"TOKENME_POLICY": "N3"}), "N3")


class TestDrift(unittest.TestCase):

    def _policies(self):
        return {c: policy.text(c) for c in policy.CANDIDATES}

    def test_invariants_present_everywhere(self):
        self.assertEqual(drift_problems(_skill(), _refs(), prompt.COMPILED_CORE,
                                        self._policies()), [])

    def test_drift_detects_removed_validation(self):
        core = prompt.COMPILED_CORE.replace("validation", "")
        self.assertIn("COMPILED_CORE lacks 'validation'",
                      drift_problems(_skill(), _refs(), core, self._policies()))
        skill = _skill().replace("validation", "")
        self.assertIn("SKILL.md lacks 'validation'",
                      drift_problems(skill, _refs(), prompt.COMPILED_CORE,
                                     self._policies()))


class TestCliPolicy(unittest.TestCase):

    def test_print_hooks_policy_entries(self):
        cfg = cli.hook_config("claude-code", "bash", sys.executable, policy=True)["hooks"]
        ss, sa = cfg["SessionStart"][0], cfg["SubagentStart"][0]
        self.assertEqual(ss["matcher"], "startup|resume|clear|compact")
        self.assertNotIn("matcher", sa)
        for group, mode in ((ss, "session-start"), (sa, "subagent-start")):
            h = group["hooks"][0]
            self.assertNotIn("async", h)          # the host must wait for context
            self.assertTrue(h["command"].endswith("entry.py' %s || true" % mode))
        self.assertNotIn("SessionStart",
                         cli.hook_config("claude-code", "bash", sys.executable)["hooks"])
        codex = cli.hook_config("codex", "bash", sys.executable, policy=True)["hooks"]
        self.assertNotIn("matcher", codex["SessionStart"][0])
        self.assertIn("SubagentStart", codex)

    def test_print_agents_md_prints_only(self):
        with tempfile.TemporaryDirectory() as base:
            work = pathlib.Path(base) / "work"
            work.mkdir()
            proc = run_cli(["print-agents-md", "--policy", "c2"], base, cwd=work)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(list(work.iterdir()), [])
        out = proc.stdout.decode("utf-8")
        self.assertIn(policy.text("C2"), out.replace("\r\n", "\n"))
        self.assertIn("nothing was written", proc.stderr.decode("utf-8"))

    def test_print_agents_md_rejects_unknown(self):
        with tempfile.TemporaryDirectory() as base:
            proc = run_cli(["print-agents-md", "--policy", "C9"], base)
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
