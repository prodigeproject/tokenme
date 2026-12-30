"""Replication kit (P4-4): bench/replicate.py, its .sh/.ps1 wrappers, the
chain-preserving ledger redaction in benchmark/redact.py and the
bench/REPLICATIONS.md check. Every run is a MOCK confirmatory run in a temp
git repo; nothing here starts a host CLI or spends money."""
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

from ._benchsupport import GIT, ROOT, call, make_repo, needs_py310, sandboxed, write_json

import analyze  # noqa: E402
import ledger  # noqa: E402
import replicate  # noqa: E402
import runner  # noqa: E402
from _support import find_bash  # noqa: E402

LEAK_PATH = "C:\\Users\\alice\\proj\\work.py"
LEAK_MAIL = "alice@example.com"


def _rechain(root, edit_attempt=None, edit_seq=None):
    """Rewrite a root's ledgers through *edit_attempt* and re-chain both files,
    remapping the events' head anchors (a raw run with that content)."""
    root = pathlib.Path(root)
    pairs, prev, lines = {}, ledger.GENESIS, []
    for r in ledger.read_records(root / ledger.ATTEMPTS):
        old = r["line_sha256"]
        if edit_attempt and r["seq"] == edit_seq:
            edit_attempt(r)
        r["prev_sha256"] = prev
        r["line_sha256"] = ledger.line_hash(r)
        pairs[old], prev = r["line_sha256"], r["line_sha256"]
        lines.append(ledger.canonical(r) + b"\n")
    (root / ledger.ATTEMPTS).write_bytes(b"".join(lines))
    prev, lines = ledger.GENESIS, []
    for e in ledger.read_records(root / ledger.EVENTS):
        if e.get("attempts_head_sha256") in pairs:
            e["attempts_head_sha256"] = pairs[e["attempts_head_sha256"]]
        e["prev_sha256"] = prev
        e["line_sha256"] = ledger.line_hash(e)
        prev = e["line_sha256"]
        lines.append(ledger.canonical(e) + b"\n")
    (root / ledger.EVENTS).write_bytes(b"".join(lines))


def _sha(path):
    return ledger.sha256_text_file(path)


@unittest.skipUnless(GIT, "git not installed")
class ReplicateTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = pathlib.Path(cls._tmp.name)
        cls.env = sandboxed(cls.tmp)
        cls.env.start()
        try:
            cls.repo, cls.prereg = make_repo(cls.tmp)
            cls.raw = cls.tmp / "raw" / "c1-cc"
            rc, out, err = call(runner.main, ["--prereg", str(cls.prereg), "--confirmatory",
                                              "--repo", str(cls.repo), "--result-root",
                                              str(cls.raw), "--quiet"])
            assert rc == 0, err
            # a raw run that leaked a user path and an e-mail into its ledger
            _rechain(cls.raw, lambda r: r.update(
                infra_error="see %s, mail %s" % (LEAK_PATH, LEAK_MAIL)), edit_seq=2)
            prompt = sorted(cls.raw.glob("cells/*/attempt-*/prompt.md"))[0]
            prompt.write_text(prompt.read_text(encoding="utf-8")
                              + "\nworkdir %s\n" % LEAK_PATH, encoding="utf-8")
            rc, out, err = call(analyze.main, [str(cls.raw)])
            assert rc == 0, err
            cls.pub = cls.tmp / "pub" / "c1"
            cls.rc, cls.out, cls.err = call(replicate.main, [
                "publish", str(cls.raw), "--out", str(cls.pub), "--repo", str(cls.repo)])
        except BaseException:
            cls.env.stop()
            cls._tmp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        cls._tmp.cleanup()

    def copy_pub(self, name):
        dst = self.tmp / name / "c1"
        shutil.copytree(str(self.pub), str(dst))
        return dst

    def analysis_only(self, results, *extra):
        return call(replicate.main, ["analysis-only", "--results", str(results),
                                     "--repo", str(self.repo)] + list(extra))

    # ---- acceptance 1: analysis-only regenerates report.json, same sha256

    def test_p4_4_publish_self_replicates(self):
        self.assertEqual(self.rc, 0, self.out + self.err)
        self.assertIn("MATCH c1-cc/report.json", self.out)
        self.assertEqual(_sha(self.pub / "c1-cc" / "report.json"),
                         _sha(self.raw / "report.json"))

    def test_p4_4_analysis_only_matches_published_sha(self):
        keep = self.tmp / "regen-1"
        rc, out, err = self.analysis_only(self.pub, "--out", str(keep), "--replicator",
                                          "Sam Analyst", "--role", "SA")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(_sha(keep / "c1-cc" / "report.json"),
                         _sha(self.pub / "c1-cc" / "report.json"))
        self.assertIn("REPLICATION OK", out)
        self.assertIn("- replicator: Sam Analyst", out)

    def test_p4_4_published_manifest_names_repo_relative_prereg(self):
        man = json.loads(next((self.pub / "c1-cc").glob("run-*.json")).read_text("utf-8"))
        self.assertEqual(man["prereg"], "prereg/cc-confirm-test/prereg.json")
        self.assertEqual(man["mode"], "CONFIRMATORY")

    def test_p4_4_review_inside_is_case_insensitive_where_the_fs_is(self):
        base = os.path.join(str(self.tmp), "Repo")
        self.assertTrue(replicate._inside(os.path.join(base, "bench", "x.json"), base))
        self.assertFalse(replicate._inside(base + "2", base))
        if os.name == "nt":
            self.assertTrue(replicate._inside(os.path.join(base.upper(), "x.json"),
                                              base.lower()))

    @unittest.skipUnless(os.name == "nt", "case-insensitive paths (Windows)")
    def test_p4_4_review_publish_with_repo_in_other_case(self):
        """P4-4 review: --repo spelled in another case than the runner recorded
        still yields the repo-relative prereg, so publish self-replicates."""
        out = self.tmp / "pub-case" / "c1"
        rc, o, e = call(replicate.main, ["publish", str(self.raw), "--out", str(out),
                                         "--repo", str(self.repo).lower()])
        self.assertEqual(rc, 0, o + e)
        man = json.loads(next((out / "c1-cc").glob("run-*.json")).read_text("utf-8"))
        self.assertEqual(man["prereg"], "prereg/cc-confirm-test/prereg.json")

    # ---- acceptance 2: the published raw data carries no paths, e-mails or keys

    def test_p4_4_redaction_scan_finds_nothing_published(self):
        import redact
        self.assertTrue(redact.check_paths([str(self.raw)]))       # the raw run leaks
        self.assertEqual(redact.check_paths([str(self.pub)]), [])
        text = "".join(p.read_text(encoding="utf-8") for p in self.pub.rglob("*")
                       if p.is_file())
        self.assertNotIn("alice", text)
        self.assertFalse(list(self.pub.rglob("stderr.log")))
        self.assertFalse(list(self.pub.rglob("workspace")))

    def test_p4_4_rechained_ledger_verifies_and_maps_original(self):
        root = self.pub / "c1-cc"
        self.assertEqual(call(ledger.main, ["verify", str(root)])[0], 0)
        red = json.loads((root / "REDACTION.json").read_text(encoding="utf-8"))
        info = red["ledgers"]["attempts.jsonl"]
        self.assertEqual(info["redacted_seqs"], [2])
        raw = ledger.read_records(self.raw / ledger.ATTEMPTS)
        self.assertEqual(info["original_head_sha256"], raw[-1]["line_sha256"])
        self.assertEqual(info["head_sha256"],
                         ledger.read_records(root / ledger.ATTEMPTS)[-1]["line_sha256"])
        self.assertEqual(info["line_map"][0][0], 2)     # lines before seq 2 are unchanged
        self.assertGreaterEqual(red["replaced"].get("path", 0), 2)

    def test_p4_4_broken_raw_chain_is_not_laundered(self):
        raw = self.tmp / "raw-broken" / "c1-cc"
        shutil.copytree(str(self.raw), str(raw))
        p = raw / ledger.ATTEMPTS
        p.write_bytes(p.read_bytes().replace(b'"attempt":1', b'"attempt":2', 1))
        rc, out, err = call(replicate.main, ["publish", str(raw), "--out",
                                             str(self.tmp / "pub-broken"), "--repo",
                                             str(self.repo)])
        self.assertEqual(rc, 1, out + err)
        self.assertFalse((self.tmp / "pub-broken" / "c1-cc" / ledger.ATTEMPTS).exists())

    def test_p4_4_redactor_refuses_broken_chain(self):
        import redact
        text = (self.raw / ledger.ATTEMPTS).read_text(encoding="utf-8")
        with self.assertRaises(ValueError):
            redact.Redactor().ledger("x/attempts.jsonl", text.replace('"attempt":1',
                                                                     '"attempt":3', 1))

    def test_p4_4_clean_ledger_copied_byte_for_byte(self):
        import redact
        text = (self.pub / "c1-cc" / ledger.ATTEMPTS).read_text(encoding="utf-8")
        red = redact.Redactor()
        self.assertEqual(red.ledger("y/attempts.jsonl", text), text)
        self.assertEqual(red.ledgers, {})

    # ---- failures the replication must catch

    def test_p4_4_tampered_cost_is_a_mismatch(self):
        pub = self.copy_pub("tamper")
        _rechain(pub / "c1-cc", lambda r: r.update(cost_usd=float(r["cost_usd"]) * 3),
                 edit_seq=5)
        rc, out, err = self.analysis_only(pub)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("MISMATCH c1-cc/report.json", out)
        self.assertIn("REPLICATION FAILED", out)

    def test_p4_4_leak_in_published_tree_fails(self):
        pub = self.copy_pub("leak")
        prompt = sorted(pub.glob("c1-cc/cells/*/attempt-*/prompt.md"))[0]
        prompt.write_text("contact %s\n" % LEAK_MAIL, encoding="utf-8")
        rc, out, err = self.analysis_only(pub)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("LEAK c1/c1-cc/cells/", out)
        self.assertIn("- result: FAILED", out)
        self.assertNotIn(LEAK_MAIL, out)                 # samples are never echoed

    def test_p4_4_gates_json_is_recomputed(self):
        import report
        pub = self.copy_pub("gates")
        gates = pub / "gates.json"
        rc, out, err = call(report.main, ["--gates", str(gates), "--report",
                                          str(pub / "c1-cc" / "report.json"), "--prereg",
                                          str(self.prereg), "--repo", str(self.repo)])
        self.assertEqual(rc, 0, out + err)
        rc, out, err = self.analysis_only(pub)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("MATCH gates.json", out)
        doc = json.loads(gates.read_text(encoding="utf-8"))
        doc["policy"]["passed"] = True                   # a hand-edited gate
        gates.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        rc, out, err = self.analysis_only(pub)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("MISMATCH gates.json", out)

    def test_p4_4_missing_prereg_fails(self):
        pub = self.copy_pub("noprereg")
        manp = next((pub / "c1-cc").glob("run-*.json"))
        man = json.loads(manp.read_text(encoding="utf-8"))
        man["prereg"] = "prereg/gone/prereg.json"
        manp.write_text(json.dumps(man), encoding="utf-8")
        rc, out, err = self.analysis_only(pub)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("is not in this checkout", out)

    def test_p4_4_analyze_prereg_override_checks_sha(self):
        other = self.tmp / "other-prereg.json"
        other.write_text("{}\n", encoding="utf-8")
        with self.assertRaises(analyze.AnalysisError):
            analyze.analyze(str(self.pub / "c1-cc"), prereg=str(other))

    def test_p4_4_nothing_published_is_not_evaluable(self):
        empty = self.tmp / "empty-results"
        empty.mkdir(exist_ok=True)
        rc, out, err = self.analysis_only(empty)
        self.assertEqual(rc, 2)
        self.assertIn("NOT EVALUABLE", out)

    # ---- acceptance 3: the SA's entry in REPLICATIONS.md

    def charter(self, sa="Sam Analyst", fallback=False):
        doc = json.loads((ROOT / "bench" / "charter.json").read_text(encoding="utf-8"))
        doc["maintainer"]["name"] = "Mia Maintainer"
        doc["second_analyst"]["name"] = sa
        doc["independence_fallback"]["in_use"] = fallback
        return write_json(self.tmp / ("charter-%s.json" % sa.split()[0]), doc)

    def log_with(self, name, replicator, role="SA", independence="full", sha=None):
        sha = sha or _sha(self.pub / "c1-cc" / "report.json")
        entry = replicate.entry_text([("c1-cc", sha, sha)], None, True, str(self.repo),
                                     replicator, role, independence)
        tpl = (ROOT / "bench" / "REPLICATIONS.md").read_text(encoding="utf-8")
        text = tpl.replace("<!-- entries END -->", entry + "<!-- entries END -->")
        p = self.tmp / name
        p.write_text(text, encoding="utf-8")
        return p

    def check_log(self, log, charter):
        return call(replicate.main, ["check-log", "--log", str(log), "--results",
                                     str(self.pub), "--charter", str(charter),
                                     "--repo", str(self.repo)])

    def test_p4_4_sa_entry_with_matching_sha_passes(self):
        rc, out, err = self.check_log(self.log_with("ok.md", "Sam Analyst"), self.charter())
        self.assertEqual(rc, 0, out + err)

    def test_p4_4_entry_by_maintainer_fails(self):
        rc, out, err = self.check_log(self.log_with("maint.md", "Mia Maintainer"),
                                      self.charter())
        self.assertEqual(rc, 1, out + err)
        self.assertIn("by the maintainer", out)

    def test_p4_4_stale_sha_fails(self):
        rc, out, err = self.check_log(self.log_with("stale.md", "Sam Analyst", sha="0" * 64),
                                      self.charter())
        self.assertEqual(rc, 1, out + err)
        self.assertIn("published now", out)

    def test_p4_4_fallback_needs_reduced_independence(self):
        charter = self.charter(fallback=True)
        rc, out, err = self.check_log(self.log_with("full.md", "Sam Analyst"), charter)
        self.assertEqual(rc, 1, out + err)
        rc, out, err = self.check_log(self.log_with("reduced.md", "Sam Analyst",
                                                    independence="reduced"), charter)
        self.assertEqual(rc, 0, out + err)

    def test_p4_4_external_entry_alone_is_not_evaluable(self):
        rc, out, err = self.check_log(self.log_with("ext.md", "Rita Reviewer", role="external",
                                                    independence="full"), self.charter())
        self.assertEqual(rc, 2, out + err)
        self.assertIn("no entry by the charter's SA", out)

    def test_p4_4_template_log_has_no_entries(self):
        rc, out, err = self.check_log(ROOT / "bench" / "REPLICATIONS.md", self.charter())
        self.assertEqual(rc, 2, out + err)
        self.assertIn("has no entry yet", out)

    # ---- the wrappers

    def wrapper_env(self, python):
        env = dict(os.environ)
        env["PYTHON"] = python
        return env

    @needs_py310
    def test_p4_4_powershell_wrapper(self):
        ps = shutil.which("powershell") or shutil.which("pwsh")
        if not ps:
            self.skipTest("PowerShell not available")
        r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-File", str(ROOT / "bench" / "replicate.ps1"), "--analysis-only",
                            "--results", str(self.pub), "--repo", str(self.repo)],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, env=self.wrapper_env(sys.executable),
                           timeout=300)
        out = r.stdout.decode("utf-8", "replace")
        self.assertEqual(r.returncode, 0, out + r.stderr.decode("utf-8", "replace"))
        self.assertIn("MATCH c1-cc/report.json", out)
        r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-File", str(ROOT / "bench" / "replicate.ps1"), "--bogus"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, env=self.wrapper_env(sys.executable),
                           timeout=120)
        self.assertEqual(r.returncode, 2)

    @needs_py310
    def test_p4_4_sh_wrapper(self):
        bash = find_bash()
        if not bash:
            self.skipTest("bash not available")
        r = subprocess.run([bash, str(ROOT / "bench" / "replicate.sh").replace(os.sep, "/"),
                            "--analysis-only", "--results", str(self.pub), "--repo",
                            str(self.repo)],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE,
                           env=self.wrapper_env(sys.executable.replace(os.sep, "/")),
                           timeout=300)
        out = r.stdout.decode("utf-8", "replace")
        self.assertEqual(r.returncode, 0, out + r.stderr.decode("utf-8", "replace"))
        self.assertIn("MATCH c1-cc/report.json", out)

    def test_p4_4_sh_wrapper_keeps_lf(self):
        self.assertNotIn(b"\r\n", (ROOT / "bench" / "replicate.sh").read_bytes())

    def test_p4_4_review_docs_run_the_wrapper_through_sh(self):
        """P4-4 review: the checkout may record replicate.sh as 100644
        (core.filemode=false), so every documented command runs it as
        `sh bench/replicate.sh`, which needs no executable bit."""
        import re
        for rel in ("bench/README.md", "bench/REPLICATIONS.md", "bench/reviews/CHECKLIST.md",
                    "docs/CHARTER.md", "docs/DECISIONS.md", "bench/replicate.sh",
                    "bench/replicate.py"):
            text = (ROOT / rel).read_text(encoding="utf-8").replace("\n", " ")
            for m in re.finditer(r"(\S*)\s*bench/replicate\.sh\s+--", text):
                with self.subTest(file=rel, at=m.start()):
                    self.assertTrue(m.group(1).endswith("sh"), m.group(0))


class LiveTest(unittest.TestCase):

    def test_p4_4_live_refuses_without_spend_flag(self):
        with tempfile.TemporaryDirectory() as tmp, sandboxed(tmp):
            os.environ.pop("TOKENME_BENCH_ALLOW_SPEND", None)
            with mock.patch("subprocess.call") as spawn:
                rc, out, err = call(replicate.main, [
                    "live", "--prereg", "p.json", "--binary", "claude",
                    "--result-root", os.path.join(tmp, "live")])
            self.assertEqual(rc, 2)
            self.assertIn("TOKENME_BENCH_ALLOW_SPEND=1", err)
            spawn.assert_not_called()

    def test_p4_4_live_argv_runs_the_real_agent_under_the_prereg(self):
        args = replicate.main.__globals__["argparse"].Namespace(
            prereg="p.json", binary="claude", result_root="out", runner_args=["--workers", "2"])
        argv = replicate.live_argv(args, python="py")
        self.assertEqual(argv[2:], ["--prereg", "p.json", "--agent", "real", "--binary",
                                    "claude", "--result-root", "out", "--workers", "2"])
        self.assertTrue(argv[1].endswith("runner.py"))


if __name__ == "__main__":
    unittest.main()
