"""benchmark/recompute.py and benchmark/redact.py (P0-8).

Synthetic tests build run directories in a temp dir and always run. The
real-data tests read the raw run directories under benchmark/; most of them
are gitignored and exist only on the maintainer's machine, so those tests
skip when the directory is absent (they never fall back to other numbers).
"""
from __future__ import annotations

import glob
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BENCH = ROOT / "benchmark"
RECOMPUTE = BENCH / "recompute.py"
REDACT = BENCH / "redact.py"


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rc = _load(RECOMPUTE, "tm_bench_recompute")
rd = _load(REDACT, "tm_bench_redact")


def _child_env():
    """The caller's env minus PYTHON* vars; keeps the CI netdeny dir in force.

    Not `python -I`: that ignores PYTHONPATH, so the netdeny sitecustomize
    would not load in these children (review fix).
    """
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PYTHON")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    netdeny = os.environ.get("TOKENME_NETDENY_DIR")
    if netdeny:
        env["PYTHONPATH"] = netdeny
    return env


def _run(script, *args, cwd=None, env=None):
    # -s: no user site-packages; PYTHONPATH comes only from _child_env()
    return subprocess.run([sys.executable, "-s", str(script)] + [str(a) for a in args],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          cwd=str(cwd or ROOT), env=env or _child_env(), timeout=600)


def _turn(inp, cached, out, reasoning=0):
    return {"type": "turn.completed",
            "usage": {"input_tokens": inp, "cached_input_tokens": cached,
                      "cache_write_input_tokens": 0, "output_tokens": out,
                      "reasoning_output_tokens": reasoning}}


def _cmd(output, code=0):
    return {"type": "item.completed",
            "item": {"id": "i", "type": "command_execution", "command": "ls",
                     "aggregated_output": output, "exit_code": code, "status": "completed"}}


def write_cell(batch, arm, task, events, total=None, run_root="tmp-root-a",
               skill=None, passed=1, result=True):
    d = pathlib.Path(batch, *arm.split("/"), task)
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "usage.jsonl", "w", encoding="utf-8", newline="\n") as fh:
        for ev in events:
            fh.write(ev if isinstance(ev, str) else json.dumps(ev))
            fh.write("\n")
    if result:
        computed = sum(e["usage"]["input_tokens"] + e["usage"]["output_tokens"]
                       for e in events if isinstance(e, dict) and e.get("type") == "turn.completed")
        body = {"arm": arm, "task": task,
                "usage": {"total_tokens": computed if total is None else total},
                "quality": {"run": "C:\\Temp\\%s\\%s\\%s" % (run_root, arm, task),
                            "passed": passed},
                "instructions": {}}
        (d / "result.json").write_text(json.dumps(body), encoding="utf-8")
        os.utime(str(d / "usage.jsonl"), (1_700_000_000, 1_700_000_000))
        os.utime(str(d / "result.json"), (1_700_000_001, 1_700_000_001))
    (d / "score.json").write_text(json.dumps({"passed": passed}), encoding="utf-8")
    if skill:
        (d / "route.json").write_text(json.dumps({"skill_sha256": skill}), encoding="utf-8")
    return d


def write_manifest(batch, arms, tasks):
    pathlib.Path(batch).mkdir(parents=True, exist_ok=True)
    (pathlib.Path(batch) / "manifest.json").write_text(json.dumps(
        {"arms": arms, "tasks": [{"id": t} for t in tasks], "model": "m"}), encoding="utf-8")


def flags_of(entry, name):
    return [f for f in entry["flags"] if f["flag"] == name]


class SyntheticRecomputeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tm-recompute-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "benchmark")
        self.batch = os.path.join(self.root, "suite", "runs_demo")

    def test_parser_sums_turns_and_commands(self):
        cell = write_cell(self.batch, "baseline", "t1", [
            {"type": "thread.started"}, _cmd("abc"), _cmd("12345", code=1),
            _turn(100, 60, 10, 3), "{not json", _turn(50, 10, 5, 1)])
        c = rc.parse_usage(str(cell / "usage.jsonl"))
        self.assertEqual((c["input"], c["cached_input"], c["output"], c["reasoning"]),
                         (150, 70, 15, 4))
        self.assertEqual((c["total"], c["fresh_input"], c["turns"]), (165, 80, 2))
        self.assertEqual((c["commands"], c["command_output_chars"],
                          c["largest_command_output"], c["nonzero_exit_commands"]),
                         (2, 8, 5, 1))
        self.assertEqual(c["malformed_lines"], 1)

    def test_parser_reads_redacted_output_length(self):
        cell = write_cell(self.batch, "baseline", "t1", [
            _cmd("<redacted workspace content: 4321 chars, 9 lines>"), _turn(1, 0, 1)])
        self.assertEqual(rc.parse_usage(str(cell / "usage.jsonl"))["command_output_chars"], 4321)

    def test_totals_deltas_and_policy(self):
        for task, (b, t) in {"a": (1000, 800), "b": (2000, 1900)}.items():
            write_cell(self.batch, "baseline", task, [_turn(b - 100, 0, 100)])
            write_cell(self.batch, "tokenme", task, [_turn(t - 100, 0, 100)], skill="s" + task)
        entry = rc.read_batch(self.batch, self.root)
        self.assertEqual(entry["status"], "complete")
        self.assertEqual(entry["arms"]["baseline"]["total"], 3000)
        self.assertEqual(entry["arms"]["tokenme"]["total"], 2700)
        self.assertEqual(entry["arms"]["tokenme"]["delta_total_pct_vs_normal"], -10.0)
        self.assertIsNone(entry["arms"]["baseline"]["policy_sha256"])
        import hashlib
        self.assertEqual(entry["arms"]["tokenme"]["policy_sha256"],
                         hashlib.sha256(b"a:sa\nb:sb").hexdigest())
        self.assertEqual(entry["flags"], [])

    def test_flags_usage_rewritten_after_result(self):
        cell = write_cell(self.batch, "baseline", "t1", [_turn(10, 0, 1)])
        os.utime(str(cell / "usage.jsonl"), (1_700_000_030, 1_700_000_030))
        entry = rc.read_batch(self.batch, self.root)
        hits = flags_of(entry, "usage_rewritten_after_result")
        self.assertEqual([(f["arm"], f["task"]) for f in hits], [("baseline", "t1")])

    def test_flags_result_total_mismatch(self):
        write_cell(self.batch, "baseline", "t1", [_turn(10, 0, 1)], total=999)
        entry = rc.read_batch(self.batch, self.root)
        self.assertEqual(len(flags_of(entry, "result_total_mismatch")), 1)

    def test_flags_manifest_mixed_and_missing(self):
        write_manifest(self.batch, ["baseline", "tokenme"], ["t1"])
        write_cell(self.batch, "baseline", "t1", [_turn(10, 0, 1)], run_root="root-a")
        write_cell(self.batch, "baseline", "t2", [_turn(10, 0, 1)], run_root="root-b")
        write_cell(self.batch, "tokenme", "t1", [_turn(10, 0, 1)], run_root="root-a")
        entry = rc.read_batch(self.batch, self.root)
        self.assertEqual(len(flags_of(entry, "manifest_cells_mismatch")), 1)
        self.assertEqual(len(flags_of(entry, "mixed_invocation")), 1)
        missing = flags_of(entry, "missing_cells")
        self.assertEqual([(f["arm"], "t2" in f["detail"]) for f in missing], [("tokenme", True)])
        self.assertEqual(entry["status"], "incomplete")

    def test_failed_and_empty_batches(self):
        write_cell(self.batch, "baseline", "t1", [{"type": "turn.failed", "error": {}}])
        entry = rc.read_batch(self.batch, self.root)
        self.assertEqual(entry["arms"]["baseline"]["total"], 0)
        self.assertEqual(len(flags_of(entry, "no_turn_completed")), 1)
        empty = os.path.join(self.root, "suite", "runs_smoke")
        write_manifest(empty, ["baseline"], ["t1"])
        e2 = rc.read_batch(empty, self.root)
        self.assertEqual((e2["status"], e2["n_cells"]), ("empty", 0))
        self.assertIn("manifest.json only", e2["reason"])

    def test_nested_run_keeps_its_own_normal(self):
        write_cell(self.batch, "baseline", "t1", [_turn(90, 0, 10)])
        sub = os.path.join(self.batch, "sub")
        write_manifest(sub, ["baseline", "tokenme"], ["t1"])
        write_cell(sub, "baseline", "t1", [_turn(190, 0, 10)])
        write_cell(sub, "tokenme", "t1", [_turn(90, 0, 10)])
        entry = rc.read_batch(self.batch, self.root)
        self.assertEqual(entry["arms"]["baseline"]["total"], 100)
        self.assertEqual(entry["arms"]["sub/tokenme"]["delta_total_pct_vs_normal"], -50.0)
        self.assertEqual(len(flags_of(entry, "nested_run")), 1)

    def test_census_lists_every_runs_dir_and_carries_missing(self):
        write_cell(self.batch, "baseline", "t1", [_turn(10, 0, 1)])
        write_manifest(os.path.join(self.root, "suite", "runs_smoke"), ["baseline"], ["t1"])
        # a workspace copy that happens to contain a runs* dir is not a batch
        os.makedirs(os.path.join(self.batch, "baseline", "t1", "workspace", "runs_x"))
        previous = {"batches": [{"batch": "suite/runs_gone", "arms": {}, "flags": []}]}
        census = rc.build_census(self.root, previous)
        names = [b["batch"] for b in census["batches"]]
        self.assertEqual(names, ["suite/runs_demo", "suite/runs_gone", "suite/runs_smoke"])
        gone = census["batches"][1]
        self.assertEqual((gone["on_disk"], gone["status"]), (False, "not_on_disk"))
        self.assertIn("owner-machine only", gone["reason"])
        md = rc.render_md(census)
        self.assertIn("`suite/runs_gone` | not_on_disk", md)


def _headline_fixture(root, base_scale=1.0):
    """A fake runs_v4_luna_2 with the arms the C01 recipe reads."""
    batch = os.path.join(root, "audit_10_case", "runs_v4_luna_2")
    for i, case in enumerate(rc.CASE_ORDER):
        write_cell(batch, "baseline", case, [_turn(int((1000 + i) * base_scale), 0, 100)])
        write_cell(batch, "tokenme_v4", case, [_turn(900 + i, 0, 90)], skill="x")
    return batch


CLAIMS_TEMPLATE = (
    "| ID | Claim | Location | Verdict | Recomputed value | CI or test | Source | Policy |\n"
    "|---|---|---|---|---|---|---|---|\n"
    "| C01 | table: Normal {base} total, TokenMe {treat} total | x | **reproduced** (a) | ok "
    "| exact | `benchmark/audit_10_case/runs_v4_luna_2` | `{sha}` |\n"
    "| C20 | no deps | x | **reproduced** (a) | ok | test | `tokenme` | n/a |\n"
    "| C02 | restated row | x | **restated** (a) | 1,234 | - | `benchmark/nowhere` | n/a |\n")


class SyntheticCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tm-recompute-check-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "benchmark")
        _headline_fixture(self.root)
        entry = rc.read_batch(os.path.join(self.root, "audit_10_case", "runs_v4_luna_2"),
                              self.root)
        self.arms = entry["arms"]
        self.claims = os.path.join(self.tmp, "CLAIMS.md")

    def _check(self, text, census=None):
        with open(self.claims, "w", encoding="utf-8") as fh:
            fh.write(text)

        class Out:
            buf = []

            def write(self, s):
                self.buf.append(s)
        out = Out()
        out.buf = []
        code = rc.check_claims(self.claims, self.root, census, None, out=out)
        return code, "".join(out.buf)

    def _text(self, base=None, sha=None):
        return CLAIMS_TEMPLATE.format(
            base="{:,}".format(self.arms["baseline"]["total"] if base is None else base),
            treat="{:,}".format(self.arms["tokenme_v4"]["total"]),
            sha=sha or self.arms["tokenme_v4"]["policy_sha256"])

    def test_check_passes_on_exact_numbers(self):
        code, out = self._check(self._text())
        self.assertEqual(code, 0, out)
        self.assertIn("OK   C01", out)
        self.assertIn("SKIP C20", out)
        self.assertNotIn("C02", out)  # only reproduced rows are checked

    def test_check_fails_on_off_by_one_total(self):
        code, out = self._check(self._text(base=self.arms["baseline"]["total"] + 1))
        self.assertEqual(code, 1)
        self.assertIn("FAIL C01", out)

    def test_check_fails_on_wrong_policy_sha(self):
        code, out = self._check(self._text(sha="0" * 64))
        self.assertEqual(code, 1)
        self.assertIn("policy sha256", out)

    def test_check_fails_without_recipe(self):
        text = self._text().replace("| C20 | no deps | x | **reproduced** (a) | ok | test | "
                                    "`tokenme` |",
                                    "| C20 | no deps | x | **reproduced** (a) | ok | test | "
                                    "`benchmark/audit_10_case/runs_v4_luna_2` |")
        code, out = self._check(text)
        self.assertEqual(code, 1)
        self.assertIn("no recompute recipe", out)

    def test_check_uses_census_when_raw_absent_and_detects_stale(self):
        census = rc.build_census(self.root)
        path = os.path.join(self.tmp, "RUN_HISTORY.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(census, fh)
        code, out = self._check(self._text(), census=path)
        self.assertEqual(code, 0, out)
        self.assertIn("from raw", out)
        # stale: the raw changes after the census was written
        cell = os.path.join(self.root, "audit_10_case", "runs_v4_luna_2", "tokenme_v4",
                            "pony_dedupe", "usage.jsonl")
        with open(cell, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(_turn(0, 0, 0)) + "\n")
        code, out = self._check(self._text(), census=path)
        self.assertEqual(code, 1)
        self.assertIn("stale", out)
        # raw gone: the committed census is the source
        shutil.rmtree(os.path.join(self.root, "audit_10_case"))
        code, out = self._check(self._text(), census=path)
        self.assertEqual(code, 0, out)
        self.assertIn("from census", out)


SECRETS = {
    "win": "C:\\Users\\alice\\project\\secret.txt",
    "win_fwd": "D:/Users/bob/notes.md",
    "home": "/home/carol/.ssh/id_rsa",
    "mac": "/Users/dave/Library/x",
    "email": "erin.smith@corp.example.org",
    "sk": "sk-proj-ABCDEFGHIJKLMNOPQRSTUV123456",
    "akia": "AKIAABCDEFGHIJKLMNOP",
    "ghp": "ghp_" + "a1B2c3D4e5" * 4,
}


class ChildNetdenyTest(unittest.TestCase):
    def test_children_load_netdeny_sitecustomize(self):
        tmp = tempfile.mkdtemp(prefix="tm-netdeny-")
        self.addCleanup(shutil.rmtree, tmp, True)
        marker = os.path.join(tmp, "loaded.txt")
        with open(os.path.join(tmp, "sitecustomize.py"), "w", encoding="utf-8") as fh:
            fh.write("open(%r, 'w').close()\n" % marker)
        env = dict(os.environ, TOKENME_NETDENY_DIR=tmp)
        orig = os.environ.copy()
        try:
            os.environ["TOKENME_NETDENY_DIR"] = tmp
            child = _child_env()
        finally:
            os.environ.clear()
            os.environ.update(orig)
        self.assertEqual(child["PYTHONPATH"], tmp)
        del env
        proc = _run(REDACT, "--check", os.path.join(tmp, "sitecustomize.py"), env=child)
        self.assertIn(proc.returncode, (0, 1), proc.stderr)
        self.assertTrue(os.path.isfile(marker), "netdeny sitecustomize not loaded")


class RedactPathShapesTest(unittest.TestCase):
    """Review fix (P0-8): path shapes --check used to let through."""

    LEAKY = {
        "unc": "\\\\corp-fs\\home$\\dicky\\proj\\x.py",
        "encoded": "C%3A%5CUsers%5CPc%5Cx",
        "encoded_posix": "file%3A%2F%2F%2FUsers%2Fdave%2Fx",
        "tilde": "~/Documents/notes.txt",
        "tilde_win": "~\\Desktop\\a.txt",
    }

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tm-redact-shapes-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _write(self, name, value):
        d = os.path.join(self.tmp, "in_" + name)
        os.makedirs(d)
        with open(os.path.join(d, "usage.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"a": value}) + "\n")
        with open(os.path.join(d, "notes.md"), "w", encoding="utf-8") as fh:
            fh.write("see " + value + "\n")
        return d

    def test_check_flags_and_redaction_removes_each_shape(self):
        for name, value in self.LEAKY.items():
            d = self._write(name, value)
            leaks = rd.check_paths([d])
            self.assertEqual(len({rel for rel, _, _, _ in leaks}), 2, (name, leaks))
            out = os.path.join(self.tmp, "out_" + name)
            rd.redact_paths([d], out)
            self.assertEqual(rd.check_paths([out]), [], name)

    def test_cli_check_exits_1_on_unc_path(self):
        d = self._write("cli", self.LEAKY["unc"])
        proc = _run(REDACT, "--check", d)
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertNotIn(b"dicky", proc.stdout)

    def test_no_false_positive_on_json_escapes_and_markers(self):
        for text in ("a\\nb", "regex \\d+\\s", "<abs>/x.py", "~est", "x ~ y",
                     "<workspace>/work.py", "100%2 done"):
            self.assertEqual(rd.scan_line(json.dumps({"t": text}), True), [], text)


class SyntheticRedactTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tm-redact-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.run_dir = os.path.join(self.tmp, "runs_demo")
        blob = " ".join(SECRETS.values())
        events = [
            {"type": "item.completed", "item": {"id": "a", "type": "agent_message",
                                                "text": "see " + blob}},
            {"type": "item.completed", "item": {
                "id": "b", "type": "command_execution",
                "command": "type C:\\Users\\alice\\AppData\\Local\\Temp\\tokenme-provider-total-"
                           "ab12\\baseline\\t1\\work.py",
                "aggregated_output": "workspace secret line\n" + blob + "\n",
                "exit_code": 0, "status": "completed"}},
            "raw line with " + SECRETS["home"],
            _turn(100, 40, 7, 2),
        ]
        write_cell(self.run_dir, "baseline", "t1", events)
        pathlib.Path(self.run_dir, "baseline", "t1", "prompt.md").write_text(
            "Workspace: " + SECRETS["win"] + "\nmail " + SECRETS["email"] + "\n",
            encoding="utf-8")
        ws = pathlib.Path(self.run_dir, "baseline", "t1", "workspace")
        ws.mkdir()
        (ws / "copied.txt").write_text(blob, encoding="utf-8")

    def test_redaction_removes_every_leak(self):
        self.assertGreater(len(rd.check_paths([self.run_dir])), 0)
        out = os.path.join(self.tmp, "out")
        files, counts = rd.redact_paths([self.run_dir], out)
        self.assertGreaterEqual(files, 3)
        self.assertEqual(rd.check_paths([out]), [])
        text = ""
        for p in glob.glob(os.path.join(out, "**", "*"), recursive=True):
            if os.path.isfile(p):
                text += pathlib.Path(p).read_text(encoding="utf-8")
        for name, value in SECRETS.items():
            self.assertNotIn(value, text, name)
        self.assertNotIn("workspace secret line", text)
        self.assertNotIn("alice", text)
        self.assertIn("<workspace>/work.py", text)
        self.assertFalse(glob.glob(os.path.join(out, "**", "copied.txt"), recursive=True))

    def test_redaction_keeps_usage_and_is_idempotent(self):
        out1 = os.path.join(self.tmp, "o1")
        out2 = os.path.join(self.tmp, "o2")
        rd.redact_paths([self.run_dir], out1)
        rd.redact_paths([os.path.join(out1, "runs_demo")], out2)
        u0 = rc.parse_usage(os.path.join(self.run_dir, "baseline", "t1", "usage.jsonl"))
        p1 = os.path.join(out1, "runs_demo", "baseline", "t1", "usage.jsonl")
        p2 = os.path.join(out2, "runs_demo", "baseline", "t1", "usage.jsonl")
        self.assertEqual(rc.parse_usage(p1), u0)
        self.assertEqual(pathlib.Path(p1).read_bytes(), pathlib.Path(p2).read_bytes())

    def test_redact_cli_check_exit_codes(self):
        proc = _run(REDACT, "--check", self.run_dir)
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn(b"alice", proc.stdout)  # leak samples are never echoed
        out = os.path.join(self.tmp, "cli-out")
        proc = _run(REDACT, "--out", out, "--scrub", "carol", self.run_dir)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(_run(REDACT, "--check", out).returncode, 0)
        self.assertEqual(_run(REDACT, self.run_dir).returncode, 2)


# --------------------------------------------------------------------------
# Real run directories (owner-machine only unless tracked)
# --------------------------------------------------------------------------

AUDIT = BENCH / "audit_10_case"
NORMAL_CENSUS = [736393, 741877, 751664, 761557, 772077, 784541, 789457, 796310,
                 805587, 836810, 844236]
AUDIT_NORMAL_BATCHES = ("runs_active_v3", "runs_before_after_final", "runs_latest_all_final",
                        "runs_latest_all_v2", "runs_latest_all_v3", "runs_latest_six_v3",
                        "runs_luna", "runs_v2_guard_v1", "runs_v4_luna_1", "runs_v4_luna_2",
                        "runs_v4_prefix_luna_1")


def _need(*names):
    missing = [n for n in names if not (AUDIT / n).is_dir()]
    return unittest.skipIf(missing, "raw run dirs not on this disk (owner-machine only): %s"
                           % ", ".join(missing))


def _batch(name):
    return rc.read_batch(str(AUDIT / name), str(BENCH))


class RealRunsTest(unittest.TestCase):
    @_need("runs_v4_luna_2")
    def test_headline(self):
        arms = _batch("runs_v4_luna_2")["arms"]
        self.assertEqual(arms["baseline"]["total"], 784541)
        self.assertEqual(arms["tokenme_v4"]["total"], 660517)
        self.assertEqual(arms["tokenme_v4"]["delta_total_pct_vs_normal"], -15.81)

    @_need("runs_luna")
    def test_luna_integrity(self):
        entry = _batch("runs_luna")
        self.assertEqual(entry["arms"]["baseline"]["total"], 836810)
        self.assertEqual(entry["arms"]["tokenme"]["total"], 751435)
        rewritten = {(f["arm"], f["task"]) for f in flags_of(entry, "usage_rewritten_after_result")}
        self.assertIn(("baseline", "rtk_routes"), rewritten)
        self.assertEqual({t for _, t in rewritten}, {"rtk_routes"})
        self.assertTrue(flags_of(entry, "result_total_mismatch"))

    @_need(*AUDIT_NORMAL_BATCHES)
    def test_normal_census(self):
        census = rc.build_census(str(BENCH))
        totals = []
        for b in census["batches"]:
            arm = b["arms"].get("baseline")
            if (b["batch"].startswith("audit_10_case/") and arm and arm["cells"] == 10
                    and b["status"] == "complete"):
                totals.append(arm["total"])
        self.assertEqual(sorted(totals), NORMAL_CENSUS)

    @_need("runs_v4_luna_2")
    def test_split_invocation_flags(self):
        entry = _batch("runs_v4_luna_2")
        self.assertTrue(flags_of(entry, "mixed_invocation"))
        self.assertTrue(flags_of(entry, "manifest_cells_mismatch"))

    def test_census_cli_counts_every_runs_dir(self):
        expected = sorted(
            os.path.relpath(p, str(BENCH)).replace(os.sep, "/")
            for p in glob.glob(str(BENCH / "**" / "runs*"), recursive=True)
            if os.path.isdir(p) and not any(
                part in ("workspace", "template") for part in pathlib.Path(p).parts)
            and not any(part.startswith("runs") for part in
                        pathlib.Path(os.path.relpath(p, str(BENCH))).parts[:-1]))
        with tempfile.TemporaryDirectory(prefix="tm-history-") as out:
            proc = _run(RECOMPUTE, "--all", "--out", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(pathlib.Path(out, "RUN_HISTORY.json").read_text(encoding="utf-8"))
            self.assertTrue(pathlib.Path(out, "RUN_HISTORY.md").is_file())
        on_disk = sorted(b["batch"] for b in data["batches"] if b["on_disk"])
        self.assertEqual(on_disk, expected)
        self.assertEqual(len(data["batches"]), data["n_batches"])

    def test_committed_census_covers_disk_and_is_current(self):
        committed = json.loads((BENCH / "history" / "RUN_HISTORY.json")
                               .read_text(encoding="utf-8"))
        by = {b["batch"]: b for b in committed["batches"]}
        fresh = rc.build_census(str(BENCH))
        for b in fresh["batches"]:
            with self.subTest(batch=b["batch"]):
                self.assertIn(b["batch"], by, "run dir missing from the committed census")
                self.assertEqual(rc._strip_for_compare(by[b["batch"]]),
                                 rc._strip_for_compare(b),
                                 "stale: rerun recompute.py --all --out benchmark/history")
        self.assertEqual(rd.check_paths([str(BENCH / "history")]), [])

    def test_check_claims_cli(self):
        proc = _run(RECOMPUTE, "--check", ROOT / "CLAIMS.md")
        self.assertEqual(proc.returncode, 0, proc.stdout.decode("utf-8", "replace"))
        self.assertIn(b"0 failed", proc.stdout)

    def test_redaction(self):
        """Every on-disk usage.jsonl, redacted, has no path, e-mail or key left."""
        srcs = [str(p) for p in (AUDIT, BENCH / "provider_total", BENCH / "independent_codex")
                if p.is_dir()]
        with tempfile.TemporaryDirectory(prefix="tm-redacted-") as out:
            n, _ = rd.redact_paths(srcs, out, include=("usage.jsonl",))
            if not n:
                self.skipTest("no usage.jsonl on this disk")
            self.assertEqual(rd.check_paths([out]), [])
            import re
            spec = [re.compile(r"[A-Za-z]:(?:\\\\|\\|/)+Users", re.I), re.compile(r"/home/"),
                    rd.EMAIL, re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{16,}"),
                    re.compile(r"AKIA[0-9A-Z]{16}"), re.compile(r"ghp_[A-Za-z0-9]{20,}")]
            hits = 0
            for p in glob.glob(os.path.join(out, "**", "usage.jsonl"), recursive=True):
                text = pathlib.Path(p).read_text(encoding="utf-8")
                hits += sum(len(rx.findall(text)) for rx in spec)
            self.assertEqual(hits, 0)


if __name__ == "__main__":
    unittest.main()
