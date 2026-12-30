"""Pre-registration (P2-1): bench/prereg.py and bench/prereg.schema.json."""
from __future__ import annotations

import hashlib
import json
import pathlib
import tempfile
import unittest

from ._benchsupport import GIT, ROOT, call, design, git, make_repo, pack, sandboxed, write_json

import prereg  # noqa: E402


class PreregBuildTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.env = sandboxed(self.tmp)
        self.env.start()
        self.pack = write_json(self.tmp / "pack.json", pack(4))

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def test_records_every_field_and_validates(self):
        doc = prereg.build(design(self.pack, run_id="run-1", mode="confirmatory"), str(ROOT))
        self.assertEqual(prereg.validate(doc), [])
        self.assertEqual(doc["pack"]["sha256"],
                         hashlib.sha256(self.pack.read_bytes()).hexdigest())
        self.assertEqual(doc["pack"]["n_tasks"], 4)
        self.assertEqual(doc["design"]["n"], 4)
        from tokenme import policy
        c2 = [a for a in doc["arms"] if a["id"] == "tm_c2"][0]
        self.assertEqual(c2["rendered_sha256"],
                         hashlib.sha256(policy.text("C2").encode("utf-8")).hexdigest())
        normal = [a for a in doc["arms"] if a["id"] == "normal"][0]
        self.assertEqual(normal["rendered_sha256"], hashlib.sha256(b"").hexdigest())
        self.assertIn("bench/analyze.py", doc["analysis_scripts"])
        self.assertGreater(doc["tokenme"]["plugin_files"], 5)
        self.assertEqual(len(doc["tokenme"]["plugin_bundle_sha256"]), 64)
        self.assertEqual(doc["families"], {"decision": ["tm_c2"], "attribution": ["tm_c2"],
                                           "descriptive": []})
        self.assertGreaterEqual(len(doc["cut_order"]), 4)       # from bench/charter.json
        self.assertEqual(doc["budget"]["cap_usd"], 800)         # charter per-host cap
        for key in ("os", "shell", "container_image_digest"):
            self.assertTrue(doc["environment"][key])
        for key in ("stop", "exclusion", "retry"):
            self.assertTrue(doc["rules"][key])

    def test_schema_rejects_missing_and_extra(self):
        doc = prereg.build(design(self.pack, run_id="run-1"), str(ROOT))
        bad = dict(doc)
        del bad["budget"]
        bad["surprise"] = 1
        errs = prereg.validate(bad)
        self.assertTrue(any("budget" in e for e in errs), errs)
        self.assertTrue(any("surprise" in e for e in errs), errs)

    def test_write_once_and_markdown(self):
        doc = prereg.build(design(self.pack, run_id="run-1"), str(ROOT))
        out = self.tmp / "out"
        sha = prereg.write(doc, str(out))
        self.assertEqual(sha, hashlib.sha256((out / "prereg.json").read_bytes()).hexdigest())
        md = (out / "PREREG-run-1.md").read_text(encoding="utf-8")
        for needle in ("TokenMe SHA", "Plugin bundle", "binary sha256", "Pack", "Budget cap",
                       "Cut order", "tm_c2"):
            self.assertIn(needle, md)
        with self.assertRaises(FileExistsError):
            prereg.write(doc, str(out))

    def test_cli_write(self):
        d = write_json(self.tmp / "design.json", design(self.pack, run_id="cli1"))
        rc, out, err = call(prereg.main, ["write", "--design", str(d),
                                          "--out", str(self.tmp / "o")])
        self.assertEqual(rc, 0, err)
        doc = json.loads((self.tmp / "o" / "prereg.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["run_id"], "cli1")


@unittest.skipUnless(GIT, "git not installed")
class PreregCheckTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.env = sandboxed(self.tmp)
        self.env.start()
        self.repo, self.prereg = make_repo(self.tmp)

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def test_clean_repo_passes(self):
        self.assertEqual(prereg.check(str(self.prereg), str(self.repo)), [])

    def test_pack_change_is_a_mismatch(self):
        p = self.repo / "packs" / "dev.json"
        p.write_text(p.read_text(encoding="utf-8") + " ", encoding="utf-8")
        git(self.repo, "commit", "-qam", "edit pack")
        problems = prereg.check(str(self.prereg), str(self.repo))
        self.assertTrue(any("task pack" in p for p in problems), problems)

    def test_uncommitted_prereg_refused(self):
        doc = json.loads(self.prereg.read_text(encoding="utf-8"))
        doc["run_id"] = "other"
        out = self.repo / "prereg" / "other"
        prereg.write(doc, str(out))
        problems = prereg.check(str(out / "prereg.json"), str(self.repo))
        self.assertTrue(any("dirty tree" in p for p in problems), problems)
        self.assertTrue(any("not committed" in p for p in problems), problems)

    def test_prereg_commit_not_ancestor(self):
        git(self.repo, "checkout", "-q", "-b", "side")
        (self.repo / "side.txt").write_text("x", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "side")
        side = git(self.repo, "rev-parse", "HEAD").stdout.decode().strip()
        git(self.repo, "checkout", "-q", "-")
        problems = prereg.check(str(self.prereg), str(self.repo), prereg_commit=side)
        self.assertTrue(any("not an ancestor" in p for p in problems), problems)

    def test_prereg_edited_after_commit_is_hash_mismatch(self):
        first = git(self.repo, "rev-parse", "HEAD").stdout.decode().strip()
        doc = json.loads(self.prereg.read_text(encoding="utf-8"))
        doc["design"]["k"] = 5
        self.prereg.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n",
                               encoding="utf-8")
        git(self.repo, "commit", "-qam", "change k after the fact")
        problems = prereg.check(str(self.prereg), str(self.repo), prereg_commit=first)
        self.assertTrue(any("prereg hash mismatch" in p for p in problems), problems)


if __name__ == "__main__":
    unittest.main()
