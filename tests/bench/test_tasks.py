"""Task packs (P2-2): schema, strata, public draw, overlap, isolation, seal.

Pack C is not in this repository (the independent author writes it), so the
pack C checks run on synthetic 48-task packs cloned from the EXAMPLE tasks.
No test spawns a host CLI or makes an API call.
"""
from __future__ import annotations

import copy
import json
import os
import pathlib
import shutil
import tempfile
import unittest

from ._benchsupport import BENCH, ROOT, call, sandboxed, write_json

import sys  # noqa: E402  (after _benchsupport put bench/ on sys.path)

for _sub in ("tasks", "score"):
    if str(BENCH / _sub) not in sys.path:
        sys.path.insert(0, str(BENCH / _sub))

import build_packs  # noqa: E402
import lint_overlap  # noqa: E402
import packlib  # noqa: E402
import public_draw  # noqa: E402
import runner  # noqa: E402

REQUIRED = ("id", "stratum", "prompt", "workspace", "hidden_tests", "reference_solution",
            "bad_solutions", "format_constraints")
STALE_PILOT = ("safe_path", "auth_token", "reuse_slug", "csv_sum", "date_picker")


def _dev():
    return packlib.load(packlib.DEV_PACK)


def _example():
    return packlib.load(packlib.EXAMPLE_PACK)


def synthetic_c(n_public=20):
    """A structurally valid 48-task pack C cloned from the EXAMPLE tasks."""
    ex = _example()
    by_stratum = {t["stratum"]: t for t in ex["tasks"]}
    tasks, k = [], 0
    for s in packlib.STRATA:
        for i in range(packlib.C_PER_STRATUM):
            t = copy.deepcopy(by_stratum[s])
            t["id"] = "c_%s_%02d" % (s, i)
            t["source"] = "public_swebench" if k < n_public else "ia"
            if t["source"] == "public_swebench":
                t["hidden_tests"].append({"kind": "swebench", "name": "official",
                                          "instance_id": "repo__x-%d" % k})
            tasks.append(t)
            k += 1
    pack = dict(ex, pack_id="C", label="SYNTHETIC TEST PACK C", contaminated=False,
                tasks=tasks)
    return pack


def candidates(n=12):
    return {"dataset": "princeton-nlp/SWE-bench_Verified", "revision": "rev-test",
            "candidates": [{"instance_id": "repo__%s-%d" % (s, i), "stratum": s}
                           for s in packlib.STRATA for i in range(n)]}


class SchemaTest(unittest.TestCase):

    def test_schema(self):
        """Every task has the required fields and at least 2 bad solutions."""
        for pack in (_dev(), _example()):
            self.assertEqual(packlib.validate(pack), [], pack["pack_id"])
            for t in pack["tasks"]:
                for key in REQUIRED:
                    self.assertIn(key, t, "%s lacks %s" % (t["id"], key))
                self.assertGreaterEqual(len(t["bad_solutions"]), 2, t["id"])
                self.assertTrue(t["hidden_tests"], t["id"])
                self.assertIn(t["stratum"], packlib.STRATA)

    def test_missing_field_or_one_bad_solution_is_invalid(self):
        pack = _example()
        broken = copy.deepcopy(pack)
        del broken["tasks"][0]["format_constraints"]
        self.assertTrue(any("format_constraints" in e for e in packlib.validate(broken)))
        broken = copy.deepcopy(pack)
        broken["tasks"][0]["bad_solutions"] = broken["tasks"][0]["bad_solutions"][:1]
        self.assertTrue(any("fewer than 2" in e for e in packlib.validate(broken)))

    def test_dev_pack_is_labelled_contaminated(self):
        dev = _dev()
        self.assertEqual(dev["pack_id"], "D")
        self.assertTrue(dev["contaminated"])
        self.assertIn("CONTAMINATED", dev["label"])
        ids = [t["id"] for t in dev["tasks"]]
        self.assertEqual(len(ids), 36)
        self.assertEqual(len(dev["subsets"]["audit10"]), 10)
        self.assertEqual(len(dev["subsets"]["long"]), 6)
        self.assertTrue(set(dev["subsets"]["audit10"]) <= set(ids))

    def test_example_pack_is_labelled_example(self):
        ex = _example()
        self.assertEqual(ex["pack_id"], "EXAMPLE")
        self.assertIn("EXAMPLE", ex["label"])
        for t in ex["tasks"]:
            self.assertEqual(t["source"], "example")
            self.assertTrue(t["prompt"].startswith("EXAMPLE TASK."))

    def test_committed_packs_are_up_to_date(self):
        rc, out, err = call(build_packs.main, ["--check"])
        self.assertEqual(rc, 0, out + err)

    def test_generated_workspaces_match_recorded_digest(self):
        for t in _dev()["tasks"]:
            for g in t["workspace"].get("generated", []):
                import generators
                self.assertEqual(generators.digest(generators.generate(g["generator"], g["seed"])),
                                 g["sha256"], t["id"])


class StrataTest(unittest.TestCase):

    def test_strata_counts(self):
        """Pack C: exactly 12 per stratum, >= 20 public, and the draw reproduces."""
        pack = synthetic_c()
        self.assertEqual(packlib.check_pack_c(pack)[:1], ["public tasks but no public_draw "
                                                          "record"])
        cand = candidates()
        seed = "escrowed-20261107"
        quotas = {"noisy_tool": 5, "reuse_overbuild": 5, "security_validation": 5,
                  "prose_report": 5}
        record = public_draw.draw(cand, seed, quotas)
        drawn = [i for s in packlib.STRATA for i in record["selected"][s]]
        public = [t for t in pack["tasks"] if t["source"] == "public_swebench"]
        for t, iid in zip(public, drawn):
            t["hidden_tests"][-1]["instance_id"] = iid
        pack["public_draw"] = record
        self.assertEqual(packlib.validate(pack), [])
        self.assertEqual(packlib.check_pack_c(pack, seed, cand), [])
        self.assertEqual(packlib.strata_counts(pack), {s: 12 for s in packlib.STRATA})
        # re-running the draw with the escrowed seed reproduces it; another seed does not
        self.assertEqual(public_draw.draw(cand, seed, quotas), record)
        self.assertTrue(packlib.check_pack_c(pack, "another-seed", cand))

    def test_strata_counts_violations(self):
        pack = synthetic_c()
        pack["tasks"][0]["stratum"] = "prose_report"
        problems = packlib.check_pack_c(pack)
        self.assertTrue(any("noisy_tool has 11" in p for p in problems), problems)
        self.assertTrue(any("prose_report has 13" in p for p in problems), problems)
        few = synthetic_c(n_public=19)
        self.assertTrue(any("19 public-draw" in p for p in packlib.check_pack_c(few)))
        many = synthetic_c(n_public=21)
        self.assertTrue(any("27 IA-written" in p for p in packlib.check_pack_c(many)))

    def test_public_draw_cli_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            cand = write_json(pathlib.Path(tmp) / "cand.json", candidates())
            rc, out, err = call(public_draw.main, ["draw", "--candidates", str(cand),
                                                   "--seed", "s1", "--quota", "noisy_tool=3"])
            self.assertEqual(rc, 0, err)
            record = json.loads(out)
            pack = write_json(pathlib.Path(tmp) / "pack.json", {"public_draw": record})
            rc, out, _ = call(public_draw.main, ["verify", "--candidates", str(cand),
                                                 "--seed", "s1", "--pack", str(pack)])
            self.assertEqual(rc, 0, out)
            rc, out, _ = call(public_draw.main, ["verify", "--candidates", str(cand),
                                                 "--seed", "s2", "--pack", str(pack)])
            self.assertEqual(rc, 1)
            self.assertIn("seed", out)

    def test_descriptive_subset(self):
        pack = synthetic_c()
        a = packlib.descriptive_subset(pack, 7)
        self.assertEqual({s: len(v) for s, v in a.items()}, {s: 6 for s in packlib.STRATA})
        self.assertEqual(a, packlib.descriptive_subset(pack, 7))
        self.assertNotEqual(a, packlib.descriptive_subset(pack, 8))
        rec = json.loads((BENCH / "tasks" / "subset_descriptive.json").read_text("utf-8"))
        self.assertEqual(rec["per_stratum"], 6)
        self.assertIsNone(rec["selected"])           # no pack C yet: nothing recorded


class OverlapTest(unittest.TestCase):

    def test_tm04_task_prompts_share_no_5gram_with_default_literals(self):
        """bench/lint_overlap.py reports 0 shared 5-grams with the dev and EXAMPLE prompts."""
        for rel in ("bench/tasks/dev/pack.json", "bench/tasks/example_C/pack.json"):
            self.assertIn(rel, lint_overlap.DEFAULT_TICKET_SOURCES)
        rc, out, err = call(lint_overlap.main, ["--json"])
        self.assertEqual(rc, 0, out + err)
        report = json.loads(out)
        self.assertIn("bench/tasks/dev/pack.json", report["ticket_sources"])
        self.assertEqual(report["overlaps"], [])

    def test_overlap_in_a_sealed_pack_prompt_is_found(self):
        policy = lint_overlap.rendered_policies()[0]
        words = lint_overlap.normalise(policy)[:8]
        pack = _example()
        pack["tasks"][0]["prompt"] += " " + " ".join(words)
        lits = {"policy": [policy]}
        found = lint_overlap.find_overlaps(lits, {"pack": [t["prompt"] for t in pack["tasks"]]})
        self.assertTrue(found)


class IsolationTest(unittest.TestCase):

    def test_workspace_isolation(self):
        """Each dev workspace holds exactly its own task's files (stale-pilot fix)."""
        dev = _dev()
        with tempfile.TemporaryDirectory() as tmp:
            for t in dev["tasks"]:
                ws = os.path.join(tmp, t["id"])
                runner.materialize(ws, dev, os.path.dirname(packlib.DEV_PACK), t)
                got = set(packlib.walk_files(ws))
                self.assertEqual(got, set(packlib.workspace_files(t)), t["id"])
                tops = {rel.split("/")[0] for rel in got}
                self.assertFalse(tops & set(STALE_PILOT), (t["id"], tops & set(STALE_PILOT)))
                hidden = [h.get("code", "") for h in t["hidden_tests"]]
                for rel in got:
                    self.assertNotIn("hidden", rel.lower())
                self.assertTrue(all(c not in packlib.workspace_files(t).values()
                                    for c in hidden if c))
                shutil.rmtree(ws)

    def test_pack_wide_template_is_refused(self):
        pack = _example()
        pack["template"] = "benchmark/independent_codex/template"
        self.assertTrue(any("template" in e for e in packlib.validate(pack)))

    def test_unsafe_workspace_path_is_refused(self):
        pack = _example()
        pack["tasks"][0]["workspace"]["files"]["../escape.txt"] = "x"
        self.assertTrue(any("unsafe" in e for e in packlib.validate(pack)))


# --------------------------------------------------------------------------
# Seal
# --------------------------------------------------------------------------

SIGNED = """# Independent author attestation

Status: signed.

I, Ada Example, attest that I am not the TokenMe maintainer.

Signed: Ada Example  Date: 2026-11-07
"""


def _charter(ia="Ada Example", maintainer="Max Maintainer", signed=True):
    doc = json.loads((BENCH / "charter.json").read_text(encoding="utf-8"))
    doc["maintainer"]["name"] = maintainer
    doc["independent_author"]["name"] = ia
    doc["independent_author"]["attestation_signed"] = signed
    return doc


class SealTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self._env = sandboxed(self.tmp)
        self._env.start()
        self.repo = self.tmp / "repo"
        (self.repo / "bench" / "attestations").mkdir(parents=True)
        write_json(self.repo / "bench" / "charter.json", _charter())
        (self.repo / "bench" / "attestations" / "IA_ATTESTATION.md").write_text(
            SIGNED, encoding="utf-8")
        self.pack_dir = self.tmp / "unsealed_C"
        self.pack_dir.mkdir()
        pack = _example()
        pack["label"] = "SEALED TEST PACK (example tasks)"
        self.pack_path = write_json(self.pack_dir / "pack.json", pack)
        self.seal = self.repo / "bench" / "tasks" / "sealed.sha256"
        self.seal.parent.mkdir(parents=True)
        packlib.write_seal(str(self.pack_dir), str(self.seal), ["test seal"])

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def run_mock(self, *extra, root="out"):
        d = {"mode": "exploratory", "host": {"name": "claude-code", "model": "tokenme-mock-1",
                                             "effort": "low"},
             "pack": str(self.pack_path).replace(os.sep, "/"),
             "arms": [{"id": "normal", "family": "control"}],
             "design": {"k": 1, "seed": 3, "workers": 2}}
        dp = write_json(self.tmp / ("design-%s.json" % root), d)
        return call(runner.main, ["--design", str(dp), "--repo", str(self.repo),
                                  "--result-root", str(self.tmp / root), "--quiet",
                                  "--seal", str(self.seal)] + list(extra))

    def test_seal(self):
        """The runner checks the unsealed pack's sha256 manifest and the IA attestation."""
        rc, out, err = self.run_mock()
        self.assertEqual(rc, 0, err)
        data = self.pack_path.read_bytes()
        self.pack_path.write_bytes(data.replace(b"EXAMPLE TASK.", b"EXAMPLE TASK!", 1))
        rc, out, err = self.run_mock(root="out2")
        self.assertEqual(rc, 2)
        self.assertIn("sha256 differs from the seal: pack.json", err)
        self.assertFalse((self.tmp / "out2").exists())

    def test_seal_extra_file_refused(self):
        (self.pack_dir / "extra.txt").write_text("x", encoding="utf-8")
        rc, out, err = self.run_mock()
        self.assertEqual(rc, 2)
        self.assertIn("file not in the seal: extra.txt", err)

    def test_unsigned_attestation_refused(self):
        shutil.copyfile(BENCH / "attestations" / "IA_ATTESTATION.md",
                        self.repo / "bench" / "attestations" / "IA_ATTESTATION.md")
        rc, out, err = self.run_mock()
        self.assertEqual(rc, 2)
        self.assertIn("is not signed", err)
        write_json(self.repo / "bench" / "charter.json", _charter(signed=False))
        rc, out, err = self.run_mock(root="out2")
        self.assertEqual(rc, 2)
        self.assertIn("attestation_signed is false", err)

    def test_ia_must_differ_from_maintainer(self):
        write_json(self.repo / "bench" / "charter.json",
                   _charter(ia="Ada Example", maintainer="ada example"))
        rc, out, err = self.run_mock()
        self.assertEqual(rc, 2)
        self.assertIn("the independent author is the maintainer", err)

    def test_committed_heldout_seal_records_no_pack(self):
        problems = packlib.verify_seal(str(self.pack_dir), packlib.HELDOUT_SEAL)
        self.assertEqual(len(problems), 1)
        self.assertIn("records no pack", problems[0])

    def test_repo_attestation_is_still_unsigned(self):
        charter = json.loads((BENCH / "charter.json").read_text(encoding="utf-8"))
        self.assertTrue(packlib.check_attestation(str(ROOT), charter))

    def test_committed_example_seal_matches(self):
        self.assertEqual(packlib.verify_seal(os.path.dirname(packlib.EXAMPLE_PACK),
                                             packlib.EXAMPLE_SEAL), [])

    def test_overlapping_sealed_prompt_refused(self):
        policy = lint_overlap.rendered_policies()[0]
        words = " ".join(lint_overlap.normalise(policy)[:8])
        pack = json.loads(self.pack_path.read_text(encoding="utf-8"))
        pack["tasks"][0]["prompt"] += " " + words
        write_json(self.pack_path, pack)
        packlib.write_seal(str(self.pack_dir), str(self.seal))
        rc, out, err = self.run_mock()
        self.assertEqual(rc, 2)
        self.assertIn("overlap:", err)


if __name__ == "__main__":
    unittest.main()
