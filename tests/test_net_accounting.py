"""P3-6: net per session with host-capped counterfactuals and overheads."""
from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
for _p in (str(ROOT), str(ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from _support import sandbox_env  # noqa: E402
from tokenme import cli, estimate, hostcaps, provider, tracker  # noqa: E402


def heur(text):
    return estimate.count(text, force_heuristic=True)


def ledger_state(requests, sidechain=0):
    lines = []
    for i in range(requests + sidechain):
        lines.append(json.dumps({"type": "assistant", "isSidechain": i >= requests,
                                 "message": {"id": "msg_%d" % i, "role": "assistant",
                                             "model": "claude-test",
                                             "usage": {"input_tokens": 10, "output_tokens": 5,
                                                       "cache_read_input_tokens": 0,
                                                       "cache_creation_input_tokens": 0}}}))
    state = provider.new_claude_state()
    provider.ingest_claude_bytes(state, ("\n".join(lines) + "\n").encode("utf-8"))
    return state


class _Base(unittest.TestCase):

    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="tokenme-net-"))
        self.addCleanup(shutil.rmtree, str(self.base), True)
        p = mock.patch.dict(os.environ, sandbox_env(self.base), clear=True)
        p.start()
        self.addCleanup(p.stop)

    def confirmed(self, raw, kept, marker, sid="s", tid="t1"):
        return tracker.record(kind="tool_call", layer=3, raw_tokens=raw, kept_tokens=kept,
                              method="~est", session=sid,
                              metadata={"transform_id": tid, "marker_tokens": marker,
                                        "confirmed_by": "containment"})

    def cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()


class TestNet(_Base):

    def test_net_negative(self):
        # 23 tokens saved before the marker, a 26-token marker: net -3
        self.confirmed(raw=100, kept=103, marker=26)
        net = tracker.net_session(tracker.load_session("s"))
        self.assertEqual(net["confirmed_savings"], 23)
        self.assertEqual(net["marker_overhead"], 26)
        self.assertEqual(net["net"], -3)
        self.assertTrue(net["complete"])
        rc, out, _ = self.cli(["report", "--session", "s", "--net"])
        self.assertEqual(rc, 0)
        self.assertIn("net               : -3 tok", out)
        self.assertIn("not a cost saving", out)
        rc, out, _ = self.cli(["report", "--session", "s", "--net", "--json"])
        self.assertEqual(json.loads(out)["net"]["s"]["net"], -3)

    def test_host_cap_success(self):
        text = "".join("line %05d of a long successful build log\n" % i for i in range(1300))
        self.assertGreater(len(text), 50000)
        text = text[:50000]
        m = tracker.transform_measure(text, "short summary\n", counter=heur)
        self.assertEqual(m["counterfactual"], "host_capped")
        self.assertEqual(m["counterfactual_chars"], hostcaps.PREVIEW_CHARS)
        self.assertEqual(m["raw"], heur(text[:hostcaps.PREVIEW_CHARS])[0])
        self.assertLess(m["raw"], heur(text)[0])
        inline = text[:hostcaps.INLINE_CAP_CHARS]
        self.assertEqual(tracker.host_capped(inline)[1], "raw")

    def test_host_cap_failure(self):
        text = "x" * 20000 + "y" * 20000
        cf, label = tracker.host_capped(text, hostcaps.FAILURE_EVENT)
        self.assertEqual(label, "host_capped")
        self.assertEqual(len(cf), hostcaps.FAILURE_EXCERPT_CHARS)
        self.assertTrue(cf.startswith("x") and cf.endswith("y"))
        m = tracker.transform_measure(text, "kept\n", hostcaps.FAILURE_EVENT, counter=heur)
        self.assertEqual(m["counterfactual_chars"], hostcaps.FAILURE_EXCERPT_CHARS)

    def test_policy_overhead(self):
        tracker.record(kind="policy_injection", raw_tokens=0, kept_tokens=150, layer=4,
                       metric="context_lifecycle_delta", method="given", session="s",
                       metadata={"policy": "C2", "event": "SessionStart"})
        events = tracker.load_session("s")
        with_ledger = tracker.net_session(events, ledger_state(12, sidechain=3))
        self.assertEqual(with_ledger["policy_overhead"]["tokens"], 1800)
        self.assertEqual(with_ledger["policy_overhead"]["method"], "provider")
        self.assertEqual(with_ledger["net"], -1800)
        without = tracker.net_session(events, None)
        self.assertIsNone(without["policy_overhead"]["tokens"])
        self.assertEqual(without["policy_overhead"]["method"], "unknown")
        self.assertFalse(without["complete"])
        rc, out, _ = self.cli(["report", "--session", "s", "--net"])
        self.assertIn("policy overhead   : unknown", out)
        self.assertIn("known parts only", out)
        # no injection at all is a real zero, not unknown
        self.assertEqual(tracker.net_session([], None)["policy_overhead"]["method"],
                         "no_injection")

    def test_no_mixed_metrics(self):
        self.confirmed(raw=100, kept=60, marker=5)
        tracker.record(kind="response", layer=1, raw_tokens=50, kept_tokens=40, session="s")
        tracker.record_provider_usage({"total_tokens": 99999, "input_tokens": 90000,
                                       "source": "provider:test"}, session="s")
        events = tracker.load_session("s")
        agg = tracker.aggregate(events)
        self.assertTrue(agg["mixed_metrics"])
        self.assertIsNone(agg["saved_tokens"])           # still refused across metrics
        net = tracker.net_session(events)
        self.assertEqual(net["net"], 40)                 # only the confirmed rewrite
        blob = json.dumps(net).lower()
        for word in ("usd", "provider_cost", "total_tokens", "99999"):
            self.assertNotIn(word, blob)                 # no money, no provider totals
        rc, out, _ = self.cli(["report", "--session", "s", "--net", "--json"])
        doc = json.loads(out)
        self.assertEqual(doc["sessions"]["s"]["provider_usage"]["total_tokens"], 99999)
        self.assertEqual(doc["net"]["s"]["net"], 40)

    def test_pending_and_unconfirmed_never_count(self):
        tracker.record(kind="tool_call", layer=3, label="Bash", status="transform_pending",
                       raw_tokens=1000, kept_tokens=10, session="s",
                       metadata={"transform_id": "p1"})
        tracker.record(kind="tool_call", layer=3, label="Bash", status="transform_unconfirmed",
                       session="s", metadata={"transform_id": "u1"})
        events = tracker.load_session("s")
        self.assertTrue(all(e["raw"] is None and e["kept"] is None for e in events))
        agg = tracker.aggregate(events)
        self.assertEqual((agg["measured_events"], agg["unknown_raw_events"]), (0, 0))
        self.assertEqual(agg["transform_pending_events"], 1)
        self.assertEqual(tracker.net_session(events)["net"], 0)
        with self.assertRaises(ValueError):
            tracker.record(kind="tool_call", status="measured", session="s")


if __name__ == "__main__":
    unittest.main()
