"""Freeze and lock of the confirmatory run (P4-1).

Everything runs in temp git repos with the MOCK agent; no host CLI is
spawned and no API is called. The real freeze (bench/prereg/c1.json) needs
the pilot, pack C, the charter and tag v0.5.0-rc1, none of which exist yet,
so on this checkout it is only checked to refuse.
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import tempfile
import unittest

from ._benchsupport import (ARMS4, GIT, ROOT, call, git, make_repo, pack, sandboxed,
                            write_json)

import ledger  # noqa: E402
import prereg  # noqa: E402
import runner  # noqa: E402

SEAL = "bench/tasks/heldout_C.sha256"
DRAFT = "bench/prereg/PREREG-C1.draft.md"
CODEX_ARMS = [{"id": "normal", "family": "control"},
              {"id": "normal_b", "family": "aa"},
              {"id": "tm_c1", "family": "decision", "injection": {"kind": "policy", "id": "C1"},
               "neutral": "tm_n1"},
              {"id": "tm_n1", "family": "neutral", "injection": {"kind": "policy", "id": "N1"}}]


def _run(run_id, host, arms, pack_path):
    return {"run_id": run_id,
            "host": {"name": host, "model": "tokenme-mock-1", "effort": "low",
                     "cli_version": "mock", "binary_sha256": "mock"},
            "pack": str(pack_path).replace(os.sep, "/"), "arms": arms,
            "design": {"k": 1, "seed": 7, "workers": 2, "bootstrap_B": 1000},
            "sizing": {"n": 3, "k": 1, "source": "test fixture"}}


class PreregSchemaTest(unittest.TestCase):

    def test_c1_design_is_a_complete_template(self):
        spec = json.loads((ROOT / "bench" / "prereg" / "c1.json").read_text(encoding="utf-8"))
        hosts = {r["host"]["name"] for r in spec["runs"]}
        self.assertEqual(hosts, {"claude-code", "codex"})
        for key in ("budget", "decision_rules", "seal", "pack_dir"):
            self.assertIn(key, spec)
        self.assertEqual(spec["decision_rules"]["holm_family_max"],
                         {"claude-code": 3, "codex": 1})
        # nothing is filled in yet: the freeze must refuse on PENDING alone
        self.assertTrue(prereg.pending_paths(spec))
        self.assertNotIn("$._comment", prereg.pending_paths(spec))

    def test_decision_rules_in_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = sandboxed(tmp)
            env.start()
            try:
                p = write_json(pathlib.Path(tmp) / "pack.json", pack(3))
                d = dict(_run("run-1", "claude-code", ARMS4, p), mode="confirmatory")
                doc = prereg.build(d, str(ROOT))
            finally:
                env.stop()
        self.assertEqual(prereg.validate(doc), [])
        self.assertEqual(doc["decision_rules"]["ni_lower_bound_above_pp"], -7.5)
        self.assertEqual(doc["decision_rules"]["stratum_solve_floor_pp"], -15.0)
        self.assertEqual(doc["sizing"]["k"], 1)
        bad = dict(doc, decision_rules={"reference_arm": "normal"})
        self.assertTrue(any("decision_rules" in e for e in prereg.validate(bad)))

    def test_compressor_files_are_in_the_plugin_bundle(self):
        files = prereg.plugin_files(str(ROOT))
        self.assertIn("tokenme/compress/policy_state.py", files)
        self.assertIn("tokenme/compress/gates.py", files)
        self.assertTrue(any(f.startswith("tokenme/compress/kinds/") for f in files))


@unittest.skipUnless(GIT, "git not installed")
class RealCheckoutRefusesTest(unittest.TestCase):

    def test_real_freeze_refuses_until_inputs_exist(self):
        rc, out, err = call(prereg.main, ["freeze", "--design",
                                          str(ROOT / "bench" / "prereg" / "c1.json"),
                                          "--check-only"])
        self.assertEqual(rc, 1, out + err)
        self.assertIn("PENDING", out)
        self.assertIn("v0.5.0-rc1", out)


@unittest.skipUnless(GIT, "git not installed")
class ConfirmatoryLockTest(unittest.TestCase):
    """A one-byte change to the policy text, a compressor threshold or
    bench/analyze.py after the prereg commit makes the runner exit 2."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.env = sandboxed(self.tmp)
        self.env.start()
        self.repo, self.prereg = make_repo(self.tmp)

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def confirm(self, out="out"):
        return call(runner.main, ["--prereg", str(self.prereg), "--confirmatory",
                                  "--repo", str(self.repo), "--result-root",
                                  str(self.tmp / out), "--quiet"])

    def _flip_byte(self, rel, old, new):
        p = self.repo / rel
        text = p.read_text(encoding="utf-8")
        self.assertIn(old, text)
        p.write_text(text.replace(old, new, 1), encoding="utf-8")
        git(self.repo, "commit", "-qam", "one byte after the prereg")

    def test_clean_run_passes_then_policy_byte_refuses(self):
        rc, out, err = self.confirm()
        self.assertEqual(rc, 0, err)
        self._flip_byte("tokenme/policy.py", "Do exactly what", "Do exactly whay")
        rc, out, err = self.confirm("out2")
        self.assertEqual(rc, 2)
        # the policy text ships in tokenme/policy.py, part of the plugin bundle
        self.assertIn("plugin bundle changed", err)

    def test_compressor_threshold_byte_refuses(self):
        self._flip_byte("tokenme/compress/policy_state.py", "ACCEPT_FACTOR = 1.3",
                        "ACCEPT_FACTOR = 1.4")
        rc, out, err = self.confirm()
        self.assertEqual(rc, 2)
        self.assertIn("plugin bundle changed", err)
        self.assertFalse((self.tmp / "out" / ledger.ATTEMPTS).exists())

    def test_analysis_byte_refuses(self):
        self._flip_byte("bench/analyze.py", "def ", "def  ")
        rc, out, err = self.confirm()
        self.assertEqual(rc, 2)
        self.assertIn("prereg mismatch: bench/analyze.py", err)

    def test_manifest_records_the_prereg_commit(self):
        rc, out, err = self.confirm()
        self.assertEqual(rc, 0, err)
        man = json.loads((self.tmp / "out" / "run-cc-confirm-test.json").read_text("utf-8"))
        head = git(self.repo, "rev-parse", "HEAD").stdout.decode().strip()
        self.assertEqual(man["repo_head"], head)
        self.assertEqual(man["prereg_commit"], head)        # make_repo commits it last
        self.assertTrue(man["prereg_commit_utc"].endswith("Z"))


@unittest.skipUnless(GIT, "git not installed")
class TimelineTest(unittest.TestCase):
    """The prereg commit precedes the run and is an ancestor of its commit."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.env = sandboxed(self.tmp)
        self.env.start()
        self.repo, self.prereg = make_repo(self.tmp)
        self.root = self.tmp / "out"
        rc, out, err = call(runner.main, ["--prereg", str(self.prereg), "--confirmatory",
                                          "--repo", str(self.repo), "--result-root",
                                          str(self.root), "--quiet"])
        self.assertEqual(rc, 0, err)
        self.man_path = self.root / "run-cc-confirm-test.json"

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def _edit_manifest(self, **kw):
        man = json.loads(self.man_path.read_text(encoding="utf-8"))
        man.update(kw)
        self.man_path.write_text(json.dumps(man), encoding="utf-8")

    def test_ok(self):
        self.assertEqual(prereg.timeline_problems(str(self.root), str(self.repo)), [])
        rc, out, err = call(ledger.main, ["verify", str(self.root)])
        self.assertEqual(rc, 0, out + err)

    def test_first_attempt_before_prereg_commit_breaks_verify(self):
        self._edit_manifest(prereg_commit_utc="2999-01-01T00:00:00Z")
        rc, out, err = call(ledger.main, ["verify", str(self.root)])
        self.assertEqual(rc, 1)
        self.assertIn("not after the prereg commit", out)

    def _verify(self):
        rc, out, err = call(ledger.main, ["verify", str(self.root)])
        return rc, out + err

    def test_p41_review_verify_fails_closed_on_manifest_tampering(self):
        """P4-1 review: a corrupt, deleted or mode-flipped manifest, or an
        unparseable prereg_commit_utc, breaks verify instead of skipping it."""
        text = self.man_path.read_text(encoding="utf-8")
        man = json.loads(text)
        cases = {
            "corrupt": json.dumps(dict(man, prereg_commit_utc="2999-01-01T00:00:00Z"))
            + "garbage",
            "mode": json.dumps(dict(man, mode="confirmatory",
                                    prereg_commit_utc="2999-01-01T00:00:00Z")),
            "notz": json.dumps(dict(man, prereg_commit_utc="not-a-time")),
            "delete": None}
        for name, data in cases.items():
            with self.subTest(case=name):
                if data is None:
                    self.man_path.unlink()
                else:
                    self.man_path.write_text(data, encoding="utf-8")
                rc, out = self._verify()
                self.assertEqual(rc, 1, out)
                self.assertIn("BROKEN", out)
                self.man_path.write_text(text, encoding="utf-8")
        self.assertEqual(self._verify()[0], 0)

    def test_p41_review_timeline_reports_bad_manifest(self):
        text = self.man_path.read_text(encoding="utf-8")
        self.man_path.write_text(text + "garbage", encoding="utf-8")
        problems = prereg.timeline_problems(str(self.root), str(self.repo))
        self.assertTrue(any("unreadable run manifest" in p for p in problems), problems)
        self.man_path.write_text(text, encoding="utf-8")
        self._edit_manifest(prereg_commit_utc="not-a-time")
        problems = prereg.timeline_problems(str(self.root), str(self.repo))
        self.assertTrue(any("does not match the prereg commit time" in p for p in problems),
                        problems)

    def test_p41_review_verify_uses_earliest_attempt(self):
        """Attempts are appended as they finish (thread pool): verify checks
        the earliest start, not the first record."""
        rows = [r for r in ledger.read_records(str(self.root / ledger.ATTEMPTS))
                if r.get("kind") == "attempt"]
        self.assertGreaterEqual(len(rows), 2)
        for name in (ledger.ATTEMPTS, ledger.EVENTS):
            os.replace(str(self.root / name), str(self.root / (name + ".orig")))
        led = ledger.Ledger(str(self.root / ledger.ATTEMPTS))
        for i, r in enumerate(rows):
            r = {k: v for k, v in r.items() if k not in ("seq", "prev_sha256", "line_sha256")}
            # record 1 started after the prereg commit, record 2 before it
            r["started_utc"] = "2020-01-01T00:00:00Z" if i == 1 else "2030-01-01T00:00:00Z"
            led.append(r)
        self._edit_manifest(prereg_commit_utc="2025-01-01T00:00:00Z")
        rc, out = self._verify()
        self.assertEqual(rc, 1, out)
        self.assertIn("earliest attempt started 2020-01-01", out)

    def test_prereg_commit_not_ancestor_of_run_commit(self):
        git(self.repo, "checkout", "-q", "-b", "side", "HEAD~1")
        (self.repo / "side.txt").write_text("x", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "side")
        side = git(self.repo, "rev-parse", "HEAD").stdout.decode().strip()
        self._edit_manifest(repo_head=side)
        problems = prereg.timeline_problems(str(self.root), str(self.repo))
        self.assertTrue(any("not an ancestor of the run commit" in p for p in problems),
                        problems)

    def test_parse_utc_offsets(self):
        a = prereg.parse_utc("2026-11-07T10:00:00+01:00")
        b = prereg.parse_utc("2026-11-07T09:00:00.5Z")
        self.assertLess(a, b)


@unittest.skipUnless(GIT, "git not installed")
class FreezeTest(unittest.TestCase):
    """`prereg.py freeze` writes both hosts' preregs only from a clean,
    fully specified tree with a single-commit seal, while pack C is still
    sealed; the runner checks the unsealed pack against the seal after the
    prereg commit (P4-1)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.env = sandboxed(self.tmp)
        self.env.start()
        self.repo, _ = make_repo(self.tmp)
        charter = json.loads((self.repo / "bench" / "charter.json").read_text("utf-8"))
        charter["status"] = "signed"
        write_json(self.repo / "bench" / "charter.json", charter)
        # pack C stays with the independent author (sealed) until after the
        # prereg commit; it is unsealed into pack_dir, outside the repository
        self.ia_dir = self.tmp / "ia" / "packC"
        write_json(self.ia_dir / "pack.json", pack(3))
        self.pack_dir = self.tmp / "packC"
        (self.repo / "bench" / "tasks").mkdir(parents=True, exist_ok=True)
        import packlib
        packlib.write_seal(str(self.ia_dir), str(self.repo / SEAL), header=("test seal",))
        draft = self.repo / DRAFT
        draft.parent.mkdir(parents=True, exist_ok=True)
        draft.write_text("# draft\n\n%s\n\nC2 frozen at sha256 abc\n\n%s\n"
                         % (prereg.P39_BEGIN, prereg.P39_END), encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "seal pack C (phase 2)")
        git(self.repo, "tag", "v0.5.0-rc1")
        self.spec = {"out": "bench/prereg/c1", "index": "bench/prereg/PREREG-C1.md",
                     "seal": SEAL, "pack_dir": str(self.pack_dir),
                     "budget": {"cap_usd": 100, "est_cell_usd": 0.5},
                     "runs": [_run("c1-cc", "claude-code", ARMS4, self.pack_dir / "pack.json"),
                              _run("c1-cx", "codex", CODEX_ARMS,
                                   self.pack_dir / "pack.json")]}

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def test_freeze_writes_both_hosts_then_confirmatory_runs(self):
        written = prereg.freeze(self.spec, str(self.repo))
        self.assertEqual([w[0] for w in written], ["c1-cc", "c1-cx"])
        for run_id, doc, sha in written:
            self.assertEqual(prereg.validate(doc), [])
            self.assertEqual(doc["freeze"]["tag"], "v0.5.0-rc1")
            self.assertIn("decision_rules", doc)
        index = (self.repo / "bench" / "prereg" / "PREREG-C1.md").read_text("utf-8")
        self.assertIn("c1-cc", index)
        self.assertIn("c1-cx", index)
        self.assertIn("Decision rules", index)
        # the freeze itself leaves the tree dirty: a second freeze refuses
        with self.assertRaises(ValueError):
            prereg.freeze(self.spec, str(self.repo))
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "prereg c1")
        pj = self.repo / "bench" / "prereg" / "c1" / "c1-cc" / "prereg.json"
        root = self.tmp / "res"
        # still sealed: the runner refuses
        rc, out, err = self.confirm(pj, root)
        self.assertEqual(rc, 2)
        self.assertIn("not unsealed yet", err)
        self.unseal()
        rc, out, err = self.confirm(pj, root)
        self.assertEqual(rc, 0, err)
        self.assertEqual(prereg.timeline_problems(str(root), str(self.repo)), [])
        # write-once: the committed prereg is not rewritten
        problems = prereg.freeze_problems(self.spec, str(self.repo))
        self.assertTrue(any("already exists" in p for p in problems), problems)

    def confirm(self, pj, root):
        return call(runner.main, ["--prereg", str(pj), "--confirmatory", "--repo",
                                  str(self.repo), "--result-root", str(root), "--quiet"])

    def unseal(self):
        shutil.copytree(str(self.ia_dir), str(self.pack_dir))

    def test_p41_review_freeze_before_unseal_documented_order(self):
        """P4-1 review: the documented order works (freeze, commit, then
        unseal pack C), and a pack unsealed before the freeze is refused."""
        rc, out, err = call(prereg.main, ["freeze", "--design",
                                          str(write_json(self.tmp / "d.json", self.spec)),
                                          "--repo", str(self.repo), "--check-only"])
        self.assertEqual(rc, 0, out + err)
        self.unseal()
        problems = prereg.freeze_problems(self.spec, str(self.repo))
        self.assertTrue(any("already unsealed" in p for p in problems), problems)

    def test_p41_review_sealed_prereg_records_the_seal(self):
        written = prereg.freeze(self.spec, str(self.repo))
        doc = written[0][1]
        import packlib
        self.assertEqual(doc["pack"]["sha256"],
                         packlib.sha256_bytes((self.ia_dir / "pack.json").read_bytes()))
        self.assertEqual(doc["pack"]["n_tasks"], 3)
        self.assertEqual(doc["freeze"]["seal"], SEAL)
        self.assertEqual(prereg.validate(doc), [])

    def test_p41_review_sizing_n_required_and_pack_in_seal(self):
        spec = json.loads(json.dumps(self.spec))
        del spec["runs"][0]["sizing"]["n"]
        spec["runs"][1]["pack"] = str(self.pack_dir / "other.json")
        problems = prereg.freeze_problems(spec, str(self.repo))
        self.assertTrue(any("c1-cc: sizing.n" in p for p in problems), problems)
        self.assertTrue(any("c1-cx: pack" in p and "not in the seal" in p for p in problems),
                        problems)

    def test_dirty_tree_refuses(self):
        (self.repo / "stray.txt").write_text("x", encoding="utf-8")
        problems = prereg.freeze_problems(self.spec, str(self.repo))
        self.assertTrue(any("dirty tree" in p for p in problems), problems)
        rc, out, err = call(prereg.main, ["freeze", "--design",
                                          str(write_json(self.tmp / "d.json", self.spec)),
                                          "--repo", str(self.repo)])
        self.assertEqual(rc, 1)
        self.assertIn("dirty tree", err)
        self.assertFalse((self.repo / "bench" / "prereg" / "c1").exists())

    def test_pending_refuses(self):
        spec = json.loads(json.dumps(self.spec))
        spec["runs"][0]["design"]["k"] = "PENDING: pilot"
        problems = prereg.freeze_problems(spec, str(self.repo))
        self.assertIn("design still PENDING at $.runs[0].design.k", problems)

    def test_one_host_only_refuses(self):
        spec = dict(self.spec, runs=self.spec["runs"][:1])
        problems = prereg.freeze_problems(spec, str(self.repo))
        self.assertTrue(any("no run for host codex" in p for p in problems), problems)

    def test_seal_touched_twice_refuses(self):
        seal = self.repo / SEAL
        seal.write_text(seal.read_text(encoding="utf-8") + "# re-seal\n", encoding="utf-8")
        git(self.repo, "commit", "-qam", "touch the seal again")
        problems = prereg.freeze_problems(self.spec, str(self.repo))
        self.assertTrue(any("touched by 2 commits" in p for p in problems), problems)

    def test_unsealed_pack_mismatch_refuses(self):
        """The unsealed pack is checked against the seal when the run starts."""
        prereg.freeze(self.spec, str(self.repo))
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "prereg c1")
        self.unseal()
        p = self.pack_dir / "pack.json"
        p.write_text(p.read_text(encoding="utf-8") + " ", encoding="utf-8")
        pj = self.repo / "bench" / "prereg" / "c1" / "c1-cc" / "prereg.json"
        problems = prereg.check(str(pj), str(self.repo), require_binary=False)
        self.assertTrue(any(p.startswith("pack C: sha256 differs") for p in problems),
                        problems)
        rc, out, err = self.confirm(pj, self.tmp / "res")
        self.assertEqual(rc, 2)
        self.assertIn("pack C: sha256 differs", err)

    def test_missing_tag_and_pending_p39_block_refuse(self):
        git(self.repo, "tag", "-d", "v0.5.0-rc1")
        draft = self.repo / DRAFT
        draft.write_text("# draft\n\n%s\nPENDING\n%s\n" % (prereg.P39_BEGIN, prereg.P39_END),
                         encoding="utf-8")
        git(self.repo, "commit", "-qam", "draft back to pending")
        problems = prereg.freeze_problems(self.spec, str(self.repo))
        self.assertTrue(any("tag v0.5.0-rc1 does not exist" in p for p in problems), problems)
        self.assertTrue(any("P3-9 freeze block is still PENDING" in p for p in problems),
                        problems)

    def test_template_charter_refuses(self):
        shutil.copyfile(str(ROOT / "bench" / "charter.json"),
                        str(self.repo / "bench" / "charter.json"))
        git(self.repo, "commit", "-qam", "template charter")
        problems = prereg.freeze_problems(self.spec, str(self.repo))
        self.assertTrue(any("charter is still a template" in p for p in problems), problems)


if __name__ == "__main__":
    unittest.main()
