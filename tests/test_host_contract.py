"""P1-1: the host contract (tokenme/hostcaps.py) against its pinned fixtures.

The fixtures under tests/fixtures/host/ are DOCS-DERIVED, not captured from a
live host (docs/host-conformance.md says so per probe). These tests keep the
constants, the fixtures and the conformance page consistent, and exercise the
spike's plumbing offline through a mock host emulator. They prove nothing
about a real host; scripts/host_spike/run_spike.py --live does that.
Run: python -m unittest discover -s tests
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts" / "host_spike"))

from tokenme import cmdline, hostcaps  # noqa: E402
import run_spike  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "host"
CC = FIX / ("claude-code-" + hostcaps.FIXTURE_HOST_VERSION["claude-code"])
CODEX = FIX / ("codex-" + hostcaps.FIXTURE_HOST_VERSION["codex"])
DOC = ROOT / "docs" / "host-conformance.md"


def _load(p):
    return json.loads(pathlib.Path(p).read_text(encoding="utf-8"))


def _payloads(d):
    return {p.name: _load(p) for p in sorted(d.glob("p*.json"))}


def _rows():
    """{group number: [cells]} from the probe table of host-conformance.md."""
    rows = {}
    for line in DOC.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\|\s*(\d)\s*\|", line)
        if m:
            cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
            rows[int(m.group(1))] = cells
    return rows


class TestConformanceDoc(unittest.TestCase):

    def test_conformance_complete(self):
        rows = _rows()
        self.assertEqual(sorted(rows), [1, 2, 3, 4, 5, 6, 7])
        text = DOC.read_text(encoding="utf-8")
        self.assertNotRegex(text, r"\bTBD\b")
        for n, cells in rows.items():
            with self.subTest(group=n):
                self.assertEqual(len(cells), 6, cells)
                _, title, result, status, version, fixture = cells
                self.assertTrue(result and status and version and fixture)
                self.assertRegex(status, r"^(observed|docs-derived)")
                self.assertRegex(version, r"^(claude-code|codex) (\d+\.\d+\.\d+|unpinned)$")
                for path in re.findall(r"`([^`]+)`", fixture):
                    if "/" not in path:
                        continue            # a results key such as `6.*`
                    if "*" in path:
                        hits = list(ROOT.glob(path))
                        self.assertTrue(hits, path)
                    else:
                        self.assertTrue((ROOT / path).exists(), path)

    def test_unverified_status_is_stated(self):
        # nothing here was observed: the page and both manifests must say so
        text = DOC.read_text(encoding="utf-8")
        self.assertIn("not observed", text)
        for d in (CC, CODEX):
            man = _load(d / "manifest.json")
            self.assertIs(man["observed"], False)
            self.assertIn("docs-derived", man["provenance"])
            for name, doc in _payloads(d).items():
                self.assertIn("NOT captured", doc["_provenance"], name)
        for n, cells in _rows().items():
            self.assertTrue(cells[3].startswith("docs-derived"), n)

    def test_manifest_covers_every_probe_group(self):
        keys = set(_load(CC / "manifest.json")["results"]) | \
            set(_load(CODEX / "manifest.json")["results"])
        groups = {int(k.split(".")[0]) for k in keys}
        self.assertEqual(groups, {1, 2, 3, 4, 5, 6, 7})
        for d in (CC, CODEX):
            for files in _load(d / "manifest.json")["fixtures"].values():
                for f in files:
                    self.assertTrue((d / f).resolve().is_file(), f)

    def test_hostcaps_matches_fixture(self):
        res = _load(CC / "manifest.json")["results"]
        self.assertEqual(hostcaps.FIXTURE_HOST_VERSION["claude-code"],
                         _load(CC / "manifest.json")["host_version"])
        self.assertEqual(res["1.exit1"], hostcaps.FAILURE_EVENT)
        self.assertEqual(res["1.exit0"], hostcaps.SUCCESS_EVENT)
        self.assertEqual(res["2.subst_on_success"], hostcaps.SUBSTITUTION_ON_SUCCESS)
        self.assertEqual(res["2.subst_on_failure"], hostcaps.SUBSTITUTION_ON_FAILURE)
        self.assertEqual(res["7.inline_cap_chars"], hostcaps.INLINE_CAP_CHARS)
        self.assertEqual(res["7.preview_chars"], hostcaps.PREVIEW_CHARS)
        self.assertEqual(res["7.failure_excerpt_chars"], hostcaps.FAILURE_EXCERPT_CHARS)
        cx = _load(CODEX / "manifest.json")["results"]
        self.assertEqual(cx["5.post_tool_use_substitution"], hostcaps.CODEX_SUBSTITUTION)
        self.assertEqual(hostcaps.parse_version(hostcaps.MIN_HOST_VERSION),
                         hostcaps.parse_version(hostcaps.FIXTURE_HOST_VERSION["claude-code"]))


class TestShapeBuilder(unittest.TestCase):

    def test_shape_builder(self):
        """Every PostToolUse Bash fixture: the builder emits exactly its key set."""
        seen = 0
        for name, doc in _payloads(CC).items():
            if doc.get("hook_event_name") != "PostToolUse" or doc.get("tool_name") != "Bash":
                continue
            with self.subTest(fixture=name):
                resp = doc["tool_response"]
                out = hostcaps.build_updated_tool_output(resp, "compressed")
                self.assertIsNotNone(out)
                self.assertEqual(set(out), set(resp))
                self.assertEqual(set(out), hostcaps.BASH_RESPONSE_KEYS)
                self.assertEqual(out["stdout"], "compressed")
                self.assertEqual(resp["stdout"] != "compressed", True)   # not mutated
                seen += 1
        self.assertGreaterEqual(seen, 4)

    def test_builder_fails_closed(self):
        for bad in (None, "text", [], {"stdout": "x"},
                    {"stdout": "x", "stderr": "", "interrupted": False}):
            self.assertIsNone(hostcaps.build_updated_tool_output(bad, "y"), bad)
        ok = {"stdout": "", "stderr": "", "interrupted": False, "isImage": False}
        self.assertIsNone(hostcaps.build_updated_tool_output(ok, None))

    def test_substitution_allowed(self):
        self.assertTrue(hostcaps.substitution_allowed("PostToolUse"))
        self.assertFalse(hostcaps.substitution_allowed(hostcaps.FAILURE_EVENT))
        self.assertFalse(hostcaps.substitution_allowed("Stop"))
        self.assertFalse(hostcaps.substitution_allowed("PostToolUse", "codex"))


class TestFailureRouting(unittest.TestCase):

    def test_failure_routing(self):
        fx = _payloads(CC)
        self.assertEqual(fx["p1_exit1.json"]["hook_event_name"], hostcaps.FAILURE_EVENT)
        self.assertNotIn("tool_response", fx["p1_exit1.json"])
        self.assertIn("error", fx["p1_exit1.json"])
        for name in ("p1_or_true.json", "p1_pipe_tail.json", "p1_set_plus_e.json"):
            with self.subTest(fixture=name):
                doc = fx[name]
                self.assertEqual(doc["hook_event_name"], "PostToolUse")
                self.assertTrue(cmdline.masked_exit(doc["tool_input"]["command"]))
                self.assertIn("FAILED", doc["tool_response"]["stdout"])

    # (command, masked): ported from the prototype's parse_command table
    TABLE = (
        ("pytest -v", False),
        ("pytest -v || true", True),
        ("pytest -v | tail -5", True),
        ("set -o pipefail; pytest -v | tail -5", False),
        ("set +e\npytest -v\necho finished", True),
        ("pytest -v; echo done", True),
        ("cd sub && pytest -q", False),
        ("FOO=1 pytest -q", False),
        ("make test &", True),
        ("bash -c 'pytest -v || true'", True),
        ("bash -c 'pytest -v'", False),
        ("echo 'a || b' && pytest", False),
        ("cargo test 2>&1", False),
        ("git status", False),
        ("", True),
        ("echo hi", True),
    )

    def test_masked_exit_table(self):
        for cmd, want in self.TABLE:
            with self.subTest(cmd=cmd):
                self.assertEqual(cmdline.masked_exit(cmd), want)

    # reviewer false negatives: forms the detector does not model fail closed
    MASKED_FORMS = (
        "pytest > log.txt; cat log.txt",
        "make build && pytest | tail -3 && echo ok",
        "(pytest || true)",
        "$(pytest || true)",
        "`pytest`",
        "! pytest",
        "{ pytest; }",
        "if pytest; then echo ok; fi",
        "while pytest; do :; done",
        "pytest 'unterminated",
    )

    def test_masked_exit_fails_closed(self):
        for cmd in self.MASKED_FORMS:
            with self.subTest(cmd=cmd):
                self.assertTrue(cmdline.masked_exit(cmd))

    def test_split_operators_keeps_quotes(self):
        self.assertEqual(cmdline.split_operators("a 'x|y' | b"),
                         [("", "a 'x|y'"), ("|", "b")])
        self.assertEqual([op for op, _ in cmdline.split_operators("a && b || c; d")],
                         ["", "&&", "||", ";"])

    def test_non_string_command_is_masked(self):
        for bad in (None, 5, ["pytest"]):
            self.assertTrue(cmdline.masked_exit(bad))


class TestSpike(unittest.TestCase):

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-spike-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_plan_covers_seven_groups_and_runs_nothing(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(run_spike.main([]), 0)
        plan = json.loads(out.getvalue())
        self.assertEqual(plan["groups"], [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(len(plan["launch_strategy_matrix"]), 12)

    def test_live_refuses_without_spend_opt_in(self):
        env = {k: v for k, v in os.environ.items() if k != run_spike.SPEND_ENV}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(run_spike.subprocess, "run") as spawn:
            with self.assertRaises(SystemExit) as cm:
                run_spike.run_live("claude-code", str(self.tmp / "o"), "claude",
                                   sys.executable)
        self.assertIn(run_spike.SPEND_ENV, str(cm.exception))
        spawn.assert_not_called()

    def test_mock_host_end_to_end_matches_fixture(self):
        """Plumbing only: a docs-emulating mock host reproduces the fixture."""
        cap = self.tmp / "cap"
        with contextlib.redirect_stdout(io.StringIO()):
            run_spike.run_live("claude-code", str(cap), "unused", sys.executable,
                               mock=str(FIX / "mock_agent.py"))
        self.assertIs(_load(cap / "capture.json")["observed"], False)
        res = run_spike.analyze(cap)
        self.assertEqual(res["1.exit1"], "PostToolUseFailure")
        self.assertIs(res["2.subst_on_success"], True)
        self.assertIs(res["2.subst_on_failure"], False)
        self.assertEqual(run_spike.compare(res, CC), [])

    def test_nightly_reprobe_names_changed_probe(self):
        cap = self.tmp / "cap"
        with contextlib.redirect_stdout(io.StringIO()):
            run_spike.run_live("claude-code", str(cap), "unused", sys.executable,
                               mock=str(FIX / "mock_agent.py"),
                               probes={"1.exit1", "7.preview_chars"})
        fx = self.tmp / "fixture"
        fx.mkdir()
        man = _load(CC / "manifest.json")
        man["results"]["1.exit1"] = "PostToolUse"       # an older host's routing
        (fx / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = run_spike.main(["--compare", str(cap), "--against", str(fx)])
        self.assertEqual(rc, 1)
        self.assertIn("probe 1.exit1 changed", out.getvalue())
        self.assertNotIn("7.preview_chars", out.getvalue())

    def test_recorder_plugin_uses_exec_form_and_plugin_root(self):
        d = run_spike.build_recorder_plugin(self.tmp / "plug", sys.executable)
        hooks = _load(d / "hooks" / "hooks.json")["hooks"]
        self.assertEqual(set(hooks), set(run_spike.RECORDED_EVENTS))
        h = hooks["PostToolUse"][0]["hooks"][0]
        self.assertEqual(h["args"], ["${CLAUDE_PLUGIN_ROOT}/recorder.py"])


if __name__ == "__main__":
    unittest.main()
