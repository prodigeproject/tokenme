"""P3-1: compressor contract v2 and pack_segments budgeting (TM-17, TM-16).

A plugin's claims are verified, not trusted: a liar is rejected and the
original segment kept, a lossy result needs a recall that returns the
original bytes, and a structural "lossless" result that elides lines needs
one too. pack_segments counts separators, applies the budget to every
non-pinned segment (budget 0 admits only pinned ones) and keeps input order.
"""
from __future__ import annotations

import hashlib
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
for _p in (str(ROOT), str(ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from _support import regression  # noqa: E402
from tokenme import context, estimate  # noqa: E402

SECURITY = "if not authorize(user):\n    raise Forbidden('admin only')"
FACTS = "\n".join("important fact number %d: the value is %d" % (i, i * 7) for i in range(200))


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _count(text, model=None):
    fn = getattr(estimate, "count_for_model", None)
    return fn(text, model=model)[0] if fn else estimate.count(text)[0]


def _plugin(name, make, decompress=None):
    if decompress is None:
        return context.FunctionCompressor(name, make)
    return context.FunctionCompressor(name, make, decompress=decompress)


class TestContract(unittest.TestCase):

    def tearDown(self):
        context.clear_compressors()
        if hasattr(context, "clear_recall"):
            context.clear_recall()

    @regression("TM-17")
    def test_tm17_liar_plugin_is_rejected_and_pinned_text_kept(self):
        liar = _plugin("liar", lambda seg: context.CompressionResult(
            text="ok", method="liar", lossless=True, original_sha256=_sha(seg.text)))
        packed = context.pack_segments(
            [context.ContextSegment("sec", SECURITY, security=True)], compressor=liar)
        self.assertEqual(packed.text, SECURITY)
        self.assertFalse(packed.compression[0]["accepted"])
        self.assertEqual(packed.compression[0]["reason"], "unverified_lossless")

    @regression("TM-17")
    def test_tm17_marker_only_elision_is_not_lossless(self):
        # review finding: every line replaced by one marker whose count adds up
        n = len(FACTS.split("\n"))
        drop = _plugin("drop", lambda seg: context.CompressionResult(
            text="[tokenme: %d lines elided]" % n, method="drop", lossless=True,
            original_sha256=_sha(seg.text)))
        packed = context.pack_segments([context.ContextSegment("s", FACTS)], compressor=drop)
        self.assertEqual(packed.text, FACTS)
        self.assertFalse(packed.compression[0]["accepted"])
        self.assertEqual(packed.compression[0]["reason"], "unverified_lossless")

    def test_marker_elision_with_verified_recall_is_accepted(self):
        lines = FACTS.split("\n")
        store = {"h1": FACTS}
        keep = "\n".join(lines[:3] + ["[tokenme: %d lines elided]" % (len(lines) - 3)])
        drop = _plugin("drop", lambda seg: context.CompressionResult(
            text=keep, method="drop", lossless=True, recovery_handle="h1",
            original_sha256=_sha(seg.text)))
        packed = context.pack_segments([context.ContextSegment("s", FACTS)], compressor=drop,
                                       recall=store.get)
        info = packed.compression[0]
        self.assertTrue(info["accepted"], info)
        self.assertEqual(info["verified"], "structure+recall")
        self.assertEqual(packed.text, keep)
        # a recall that returns other bytes is not proof
        packed = context.pack_segments([context.ContextSegment("s", FACTS)], compressor=drop,
                                       recall=lambda h: "something else")
        self.assertEqual(packed.compression[0]["reason"], "unverified_lossless")
        # and pinned context is never elided this way
        packed = context.pack_segments([context.ContextSegment("s", FACTS, error=True)],
                                       compressor=drop, recall=store.get,
                                       allow_pinned_transform=True)
        self.assertEqual(packed.compression[0]["reason"], "pinned")
        self.assertEqual(packed.text, FACTS)

    def test_structure_without_elision_is_verified(self):
        same = _plugin("same", lambda seg: context.CompressionResult(
            text=seg.text, method="same", lossless=True, original_sha256=_sha(seg.text)))
        packed = context.pack_segments([context.ContextSegment("s", FACTS)], compressor=same)
        # verified, but no saving: rejected by the net-win gate, not the proof
        self.assertEqual(packed.compression[0]["reason"], "net_win")

    def test_missing_and_wrong_hash(self):
        nohash = _plugin("nohash", lambda seg: context.CompressionResult(
            text="x", method="nohash", lossless=True))
        packed = context.pack_segments([context.ContextSegment("s", FACTS)], compressor=nohash)
        self.assertEqual(packed.compression[0]["reason"], "missing_hash")
        wrong = _plugin("wrong", lambda seg: context.CompressionResult(
            text="x", method="wrong", lossless=True, original_sha256=_sha("other")))
        packed = context.pack_segments([context.ContextSegment("s", FACTS)], compressor=wrong)
        self.assertEqual(packed.compression[0]["reason"], "hash_mismatch")
        self.assertEqual(packed.text, FACTS)

    def test_lossy_fake_handle_rejected_valid_recall_accepted(self):
        lossy = _plugin("lossy", lambda seg: context.CompressionResult(
            text="summary of 200 facts", method="lossy", lossless=False, reversible=True,
            recovery_handle="r1", original_sha256=_sha(seg.text)))
        seg = context.ContextSegment("s", FACTS)
        packed = context.pack_segments([seg], compressor=lossy, allow_lossy=True)
        self.assertEqual(packed.compression[0]["reason"], "unverified_recovery")
        packed = context.pack_segments([seg], compressor=lossy, allow_lossy=True,
                                       recall=lambda h: "not it")
        self.assertEqual(packed.compression[0]["reason"], "unverified_recovery")
        packed = context.pack_segments([seg], compressor=lossy, allow_lossy=True,
                                       recall={"r1": FACTS.encode("utf-8")}.get)
        info = packed.compression[0]
        self.assertTrue(info["accepted"], info)
        self.assertEqual((info["verified"], info["recovery_handle"]), ("recall", "r1"))
        self.assertEqual(packed.text, "summary of 200 facts")
        # the registered host recall is used when none is passed
        context.register_recall({"r1": FACTS}.get)
        packed = context.pack_segments([seg], compressor=lossy, allow_lossy=True)
        self.assertTrue(packed.compression[0]["accepted"])
        # lossy stays off by default
        packed = context.pack_segments([seg], compressor=lossy)
        self.assertEqual(packed.compression[0]["reason"], "lossy_disabled")

    def test_pinned_roundtrip_needs_opt_in(self):
        text = SECURITY + "\n" + FACTS
        short = "S:" + str(len(text))
        rt = _plugin("rt", lambda seg: context.CompressionResult(
            text=short, method="rt", lossless=True, original_sha256=_sha(seg.text)),
            decompress=lambda res: text)
        seg = context.ContextSegment("sec", text, security=True)
        packed = context.pack_segments([seg], compressor=rt)
        self.assertEqual(packed.compression[0]["reason"], "pinned")
        self.assertEqual(packed.text, text)
        packed = context.pack_segments([seg], compressor=rt, allow_pinned_transform=True)
        self.assertTrue(packed.compression[0]["accepted"])
        self.assertEqual(packed.compression[0]["verified"], "roundtrip")

    def test_net_win_counts_tokens_of_final_text(self):
        # saves only a few tokens on 100+ raw tokens: under max(24, 10%)
        raw = " ".join("w%d" % i for i in range(60))
        out = raw[:-12]
        small = _plugin("small", lambda seg: context.CompressionResult(
            text=out, method="small", lossless=True, original_sha256=_sha(seg.text)),
            decompress=lambda res: raw)
        n_raw, n_out = _count(raw), _count(out)
        self.assertGreaterEqual(n_raw, 100)
        self.assertLess(n_raw - n_out, max(24, n_raw // 10))
        packed = context.pack_segments([context.ContextSegment("s", raw)], compressor=small)
        self.assertEqual(packed.compression[0]["reason"], "net_win")
        self.assertEqual(packed.text, raw)


class TestBudget(unittest.TestCase):

    # not tagged: v0.1.0 already behaved this way (regression_proof: vacuous)
    def test_tm16_budget_zero_admits_only_pinned(self):
        packed = context.pack_segments(
            [context.ContextSegment("a", "plain text"),
             context.ContextSegment("e", ""),
             context.ContextSegment("sec", "security evidence", security=True)],
            budget_tokens=0)
        self.assertEqual([s.id for s in packed.segments], ["sec"])

    @regression("TM-16")
    def test_tm16_oversized_first_segment_dropped_without_pinned_basis(self):
        big = " ".join("tok%d" % i for i in range(400))
        self.assertGreater(_count(big), 500)
        packed = context.pack_segments([context.ContextSegment("big", big)], budget_tokens=10)
        self.assertEqual(packed.segments, ())
        self.assertNotIn("budget_exceeded_by_pinned_context", packed.basis)

    @regression("TM-16")
    def test_tm16_separators_counted(self):
        segs = [context.ContextSegment("s%d" % i, "x") for i in range(50)]
        packed = context.pack_segments(segs, budget_tokens=50)
        self.assertEqual(packed.estimated_tokens, _count(packed.text))
        self.assertLessEqual(packed.estimated_tokens, 50)

    @regression("TM-16")
    def test_tm16_input_order_kept(self):
        segs = [context.ContextSegment("t%d" % i, "turn %d" % i, recency=float(i))
                for i in (1, 2, 3)]
        packed = context.pack_segments(segs)
        self.assertEqual([s.id for s in packed.segments], ["t1", "t2", "t3"])
        self.assertEqual(packed.text, "turn 1\n\nturn 2\n\nturn 3")

    def test_pinned_overflow_basis_only_when_pinned(self):
        big = " ".join("tok%d" % i for i in range(400))
        packed = context.pack_segments([context.ContextSegment("e", big, error=True)],
                                       budget_tokens=10)
        self.assertEqual([s.id for s in packed.segments], ["e"])
        self.assertIn("budget_exceeded_by_pinned_context", packed.basis)


if __name__ == "__main__":
    unittest.main()
