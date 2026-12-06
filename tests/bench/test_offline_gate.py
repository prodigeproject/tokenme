"""P3-4: the offline held-out corpus tooling and its pre-declared gate.

The seeded corpus (bench/offline/corpus_heldout, built from the h2h seed in
bench/_cleanroom/h2h) exercises the tooling. It is not the confirmatory
batch, so the gate on it must come out 'not_evaluable' and the runtime
build flag must stay passed=false.
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _benchsupport import GIT, ROOT, sandboxed  # noqa: E402

OFFLINE = ROOT / "bench" / "offline"


def _load(name):
    """bench/offline/<name>.py under a unique module name: bench/score/score.py
    is imported elsewhere as `score`, so these must not take that name."""
    import importlib.util
    if str(OFFLINE) not in sys.path:
        sys.path.append(str(OFFLINE))       # for their own `import corpus`
    spec = importlib.util.spec_from_file_location("offline_" + name, str(OFFLINE / (name + ".py")))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


corpus = _load("corpus")
sys.modules.setdefault("corpus", corpus)
score = _load("score")
summarize = _load("summarize")

SEED_PRESENT = (ROOT / "bench" / "_cleanroom" / "h2h" / "corpus" / "manifest.json").is_file()


def _mini_corpus(tmp):
    """A 3-item corpus in *tmp*: pytest pass (reachable), a failure, a read."""
    d = pathlib.Path(tmp) / "mini"
    d.mkdir()
    lines = ["tests/test_a.py::test_%02d PASSED" % i for i in range(40)]
    items = [
        ("pass", "pytest -v", 0, "\n".join(lines + ["40 passed in 0.10s"]) + "\n",
         [r"40 passed"]),
        ("fail", "pytest", 1, "F\nFAILED tests/test_a.py::test_x - assert 1 == 2\n1 failed\n",
         [r"test_x", r"1 failed"]),
        ("read", "cat notes.txt", 0, "alpha\nbeta\n", [r"beta"]),
    ]
    man = {"corpus": "mini", "status": "test", "prereg_seed": 1, "items": []}
    for iid, cmd, code, text, facts in items:
        (d / (iid + ".txt")).write_text(text, encoding="utf-8", newline="\n")
        it = {"id": iid, "file": iid + ".txt", "command": cmd, "kind": "test", "tool": "Bash",
              "shell": "bash", "exit": code, "source_repo": "x", "facts": facts}
        it.update(corpus.labels(it, text))
        it["sha256"] = corpus.sha256_file(str(d / (iid + ".txt")))
        man["items"].append(it)
    (d / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    return d


class TestScorer(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = sandboxed(self.tmp)
        p.start()
        self.addCleanup(p.stop)

    def test_selftest_raw_and_empty_arm(self):
        d = _mini_corpus(self.tmp)
        res = score.score(str(d), arms=("raw",), extra_arms={"empty": lambda i, t: ""})
        s = summarize.summarize(res)["arms"]["all"]
        self.assertEqual(s["raw"]["fact_recall_pct"], 100.0)
        self.assertEqual(s["raw"]["saved_pct"], 0.0)
        self.assertEqual(s["empty"]["fact_recall_pct"], 0.0)

    def test_tokenme_arm_byte_identical_over_3_runs(self):
        d = _mini_corpus(self.tmp)
        res = score.score(str(d), arms=("raw", "tokenme"))
        self.assertEqual(res["determinism"]["runs"], 3)
        self.assertTrue(res["determinism"]["identical"], res["determinism"])
        tm = [r for r in res["rows"] if r["arm"] == "tokenme"]
        self.assertEqual(len(tm), 3)

    def test_length_matched_controls_spend_the_tokenme_budget(self):
        text = "\n".join("line %03d %s" % (i, "x" * 30) for i in range(100)) + "\n"
        for mode in ("head", "tail", "headtail"):
            out = score.length_matched(text, 500, mode)
            self.assertLessEqual(len(out), 500)
            self.assertGreater(len(out), 400)
        both = score.length_matched(text, 500, "headtail")
        self.assertIn("line 000", both)
        self.assertIn("line 099", both)
        self.assertEqual(score.length_matched("short\n", 500, "head"), "short\n")

    def test_rtk_arm_needs_a_pinned_binary(self):
        with mock.patch.dict(os.environ, {"TOKENME_RTK_BIN": "", "TOKENME_RTK_SHA256": ""}):
            self.assertIsNone(score.rtk_binary()[0])
        self.assertEqual(score.rtk_filter("pytest -v"), "pytest")
        self.assertIsNone(score.rtk_filter("git log -n 3"))


@unittest.skipUnless(SEED_PRESENT, "bench/_cleanroom/h2h seed not present")
class TestSeedCorpus(unittest.TestCase):

    def test_seal_verifies_and_manifest_is_current(self):
        self.assertEqual(corpus.verify_seal(), [])
        build_seed = _load("build_seed")
        current = pathlib.Path(corpus.HELDOUT_DIR, "manifest.json").read_text(encoding="utf-8")
        self.assertEqual(build_seed.dump(build_seed.build()), current)

    def test_reachability_labels(self):
        man = corpus.load()
        self.assertTrue(man["items"])
        for item in man["items"]:
            text = corpus.item_text(corpus.HELDOUT_DIR, item)
            rule = corpus.reachable_rule(item, text)
            self.assertEqual(item["reachable"], rule, item["id"])
            self.assertEqual(item["reachable"], corpus.labels(item, text)["reachable"], item["id"])
            self.assertEqual(item["chars"], len(text), item["id"])
            for key in ("host_event", "exit", "chars", "kind"):
                self.assertIn(key, item)
        by_id = {i["id"]: i for i in man["items"]}
        self.assertTrue(by_id["pytest_fail_masked"]["reachable"])       # masked exit
        self.assertFalse(by_id["pytest_fail_verbose"]["reachable"])     # failure event
        self.assertFalse(by_id["read_runner_rs"]["reachable"])          # a read
        self.assertFalse(by_id["service_log"]["reachable"])             # above the cap

    def test_seed_is_not_a_confirmatory_batch(self):
        cov = corpus.coverage(corpus.load())
        self.assertFalse(cov["ok"])
        self.assertFalse(cov["checks"]["independent_author"])

    def test_report_has_per_kind_medians_and_both_splits(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with sandboxed(tmp):
            res = score.score(arms=("raw", "tail-20", "head-60", "lm-headtail", "tokenme"))
        summ = summarize.summarize(res)
        self.assertEqual(set(summ["arms"]), {"reachable", "all"})
        rows = [r for r in res["rows"] if r["arm"] == "tokenme" and r["kind"] != "prose"]
        for scope, sel in (("all", rows), ("reachable", [r for r in rows if r["reachable"]])):
            counts = {}
            for r in sel:
                counts[r["kind"]] = counts.get(r["kind"], 0) + 1
            want = {k for k, n in counts.items() if n >= 3}
            self.assertEqual(set(summ["arms"][scope]["tokenme"]["per_kind_median_pct"]), want)
        self.assertEqual(summ["gate"]["verdict"], "not_evaluable")
        self.assertTrue(res["determinism"]["identical"])
        md = summarize.to_markdown(summ)
        self.assertIn("reachable items", md)
        self.assertIn("all items", md)


def _rows(n, tm_saved=40, ctrl_saved=40, ctrl_lossy_every=2, raw=100, net_neg=False):
    rows = []
    for i in range(n):
        rid = "i%03d" % i
        out = raw - tm_saved if not (net_neg and i == 0) else raw + 1
        rows.append({"arm": "tokenme", "id": rid, "kind": "test", "reachable": True,
                     "raw_tok": raw, "out_tok": out, "saved": raw - out,
                     "saved_pct": 100.0 * (raw - out) / raw, "facts": 2, "facts_kept": 2,
                     "lossy": False, "fact_safe_saved": raw - out, "net_negative": out > raw})
        for c in summarize.CONTROLS:
            lossy = i % ctrl_lossy_every == 0
            rows.append({"arm": c, "id": rid, "kind": "test", "reachable": True,
                         "raw_tok": raw, "out_tok": raw - ctrl_saved, "saved": ctrl_saved,
                         "saved_pct": float(ctrl_saved), "facts": 2,
                         "facts_kept": 1 if lossy else 2, "lossy": lossy,
                         "fact_safe_saved": 0 if lossy else ctrl_saved, "net_negative": False})
    return rows


def _result(rows, ok=True):
    return {"rows": rows, "coverage": {"ok": ok, "checks": {"items>=60": ok}},
            "seal_problems": [], "token_method": ["tiktoken:o200k_base"],
            "determinism": {"identical": True}, "prereg_seed": corpus.PREREG_SEED}


class TestGate(unittest.TestCase):

    def test_pass_on_a_synthetic_confirmatory_batch(self):
        g = summarize.gate(_result(_rows(40)), _rows(40))
        self.assertEqual(g["verdict"], "pass", g)
        self.assertEqual(g["best_control"], "lm-head")
        self.assertLess(g["wilcoxon"]["p_greater"], 0.05)

    def test_net_negative_item_fails(self):
        rows = _rows(40, net_neg=True)
        g = summarize.gate(_result(rows), rows)
        self.assertEqual(g["verdict"], "fail")
        self.assertFalse(g["conditions"]["b_0_net_negative"])

    def test_rule_of_three_needs_40_items(self):
        rows = _rows(39)
        g = summarize.gate(_result(rows), rows)
        self.assertFalse(g["conditions"]["a_rule_of_three_bound"])

    def test_no_better_than_control_fails_d(self):
        rows = _rows(40, ctrl_lossy_every=10 ** 6)        # control never lossy
        g = summarize.gate(_result(rows), rows)
        self.assertFalse(g["conditions"]["d_beats_best_control_p_lt_0_05"])

    def test_under_15pct_fails_c(self):
        rows = _rows(40, tm_saved=10, ctrl_saved=10)
        g = summarize.gate(_result(rows), rows)
        self.assertFalse(g["conditions"]["c_saving_ge_15pct"])

    def test_non_confirmatory_corpus_is_never_a_pass(self):
        rows = _rows(40)
        g = summarize.gate(_result(rows, ok=False), rows)
        self.assertEqual(g["verdict"], "not_evaluable")
        res = _result(rows)
        res["token_method"] = ["~est"]
        self.assertEqual(summarize.gate(res, rows)["verdict"], "not_evaluable")

    def test_runtime_build_flag_is_not_passed(self):
        from tokenme.compress import policy_state
        self.assertFalse(policy_state.offline_gate_passed())
        self.assertFalse(policy_state.offline_gate(os.devnull)["passed"])


@unittest.skipUnless(GIT, "git not installed")
class TestFactsBeforeCompressor(unittest.TestCase):

    def _repo(self, tmp):
        repo = pathlib.Path(tmp) / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        return repo

    def _commit(self, repo, rel, text):
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", rel], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-qm", rel], check=True)

    def test_facts_before_compressor(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with sandboxed(tmp):
            good = self._repo(tmp)
            self._commit(good, "c/manifest.json", "{}")
            self._commit(good, "results/x.json", "{}")
            r = corpus.facts_commit_order(str(good), ["c/manifest.json"], ["results"])
            self.assertEqual(r["status"], "ok", r)
            bad = pathlib.Path(tmp) / "bad"
            bad.mkdir()
            subprocess.run(["git", "init", "-q", str(bad)], check=True)
            self._commit(bad, "results/x.json", "{}")
            self._commit(bad, "c/manifest.json", "{}")
            r = corpus.facts_commit_order(str(bad), ["c/manifest.json"], ["results"])
            self.assertEqual(r["status"], "violated", r)
            none = pathlib.Path(tmp) / "none"
            none.mkdir()
            subprocess.run(["git", "init", "-q", str(none)], check=True)
            self._commit(none, "other.txt", "x")
            r = corpus.facts_commit_order(str(none), ["c/manifest.json"], ["results"])
            self.assertEqual(r["status"], "not_committed")

    def test_facts_before_compressor_in_this_repository(self):
        r = corpus.facts_commit_order(
            str(ROOT), ["bench/offline/corpus_heldout/manifest.json",
                        "bench/offline/corpus_heldout.sha256"], ["bench/offline/results"])
        if r["status"] in ("not_committed", "no_git"):
            self.skipTest("not executed: the held-out corpus is not committed yet (%s)"
                          % r["status"])
        manifest = json.loads((ROOT / "bench/offline/corpus_heldout/manifest.json")
                              .read_text(encoding="utf-8"))
        if r["status"] != "ok":
            # Only the auditor's seed may be out of order: it says itself it was
            # not sealed before compressor work, and the gate must stay shut.
            self.assertTrue(str(manifest.get("status", "")).startswith("SEED"), r)
            flag = json.loads((ROOT / "tokenme/data/offline_gate.json").read_text(encoding="utf-8"))
            self.assertFalse(flag["passed"], flag)
        else:
            self.assertEqual(r["status"], "ok", r)

    def test_write_flag_refuses_pass_out_of_order(self):
        summary = {"gate": {"verdict": "pass", "n": 40}}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "gate.json")
            bad = {"status": "violated", "facts_commit": "a", "first_scoring_commit": "a"}
            flag = summarize.write_flag(summary, {}, path=path, order=bad)
            self.assertFalse(flag["passed"])
            self.assertIn("pass refused", flag["reason"])
            ok = {"status": "ok", "facts_commit": "a", "first_scoring_commit": "b"}
            self.assertTrue(summarize.write_flag(summary, {}, path=path, order=ok)["passed"])


if __name__ == "__main__":
    unittest.main()


class CaptureHelperTest(unittest.TestCase):
    """bench/offline/capture.py drafts a batch for the independent author and
    never writes facts, the IA role or the seal."""

    def setUp(self):
        self.cap = _load("capture")
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-cap-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _plan(self, rows):
        p = self.tmp / "plan.tsv"
        p.write_text("# id\trepo\tcwd\tshell\tkind\tcommand\n" + "\n".join(
            "\t".join(r) for r in rows) + "\n", encoding="utf-8")
        return str(p)

    def test_run_drafts_items_without_facts(self):
        calls = []

        def runner(argv, cwd, stdout, stderr, timeout):
            calls.append((argv, cwd))
            return subprocess.CompletedProcess(argv, 1, b"FAILED tests/test_a.py::test_x\n1 failed\n")

        plan = self._plan([("a1", "repo-a", str(self.tmp), "bash", "test", "pytest -q"),
                           ("a2", "repo-b", str(self.tmp), "powershell", "test", "pytest -q")])
        import contextlib
        import io
        with mock.patch.object(self.cap.shutil, "which", side_effect=lambda n: "/bin/" + n),                 contextlib.redirect_stdout(io.StringIO()):
            man = self.cap.run(plan, str(self.tmp / "out"), runner=runner)
        self.assertEqual(man["author_role"], "IA-draft")
        self.assertEqual([i["facts"] for i in man["items"]], [[], []])
        self.assertEqual([i["exit"] for i in man["items"]], [1, 1])
        self.assertEqual(calls[0][0][1:], ["-c", "pytest -q"])
        self.assertIn("-NoProfile", calls[1][0])
        self.assertTrue((self.tmp / "out" / "items" / "a1.txt").exists())
        self.assertFalse((self.tmp / "out" / "corpus_heldout.sha256").exists())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.cap.check(str(self.tmp / "out")), 1)

    def test_plan_errors(self):
        for rows in ([("a", "r", ".", "zsh", "k", "x")], [("a", "r", ".", "bash", "k")],
                     [("a", "r", ".", "bash", "k", "x"), ("a", "r", ".", "bash", "k", "y")],
                     [("a b", "r", ".", "bash", "k", "x")]):
            with self.subTest(rows=rows):
                with self.assertRaises(ValueError):
                    self.cap.read_plan(self._plan(rows))
