"""tokenme command-line interface.

Subcommands:
  count    <file|->                estimate tokens of a file or stdin
  compare  --raw F --kept F [..]   record + show tokens saved (raw vs kept)
  record   --kind .. [--raw F]     log one tracking event (used by hooks)
  report   [--session ID] [--json] [--net]  per-session usage report (--net: savings minus overheads)
  provider-usage FILE [--format F] parse provider usage (Codex JSONL or a Claude transcript)
  ledger   [--session|--transcript|--since] [--cost]  host-observed Claude Code usage
  route    --text/--file          select modules and output adapter
  route-feedback                  store route outcome for closed-loop fallback
  sessions [--compact]             list tracked sessions (--compact folds spill files)
  purge    --older-than DAYS       delete old session files (--dry-run lists only)
  quality  --diff F | --before A --after B [--fail-on SEV] [--schema N]
                                   experimental heuristic lint for removed safeguards
  audit    [paths ...]             Layer-4 config audit of context/memory files
  checkpoint --goal G [options]    generate a compaction-survival CHECKPOINT block
  print-hooks --host H --shell S   print a hook settings snippet (never writes one;
                                   --compress is refused until the P3-4 gate passed)
  print-agents-md --policy ID      print an AGENTS.md policy block (never writes one)
  unhook   SETTINGS [--check]      print SETTINGS without TokenMe hooks (rollback;
                                   never writes one)
  doctor   [--json] [--bundle]     read-only install / hook-wiring check
  compress --command C [--exit-code N] [--level safe|digest] [--stats]
                                   fail-closed output compressor (stdin -> stdout)
  recall   ID [--lines A:B] | --gc | --purge       print an elided output, byte-exact
  selfcheck                        run built-in assertions

All storage is local under ~/.tokenme (override with TOKENME_HOME).

Exit codes (see docs/exit-codes.md):
  0  ok
  1  quality risk at or above --fail-on (quality), or a FAIL check (doctor)
  2  usage or input error (bad arguments, unreadable file, invalid value)
  3  internal error (traceback only with --debug or TOKENME_DEBUG=1), or a
     recall entry that fails its sha256 check (recall)
"""
from __future__ import annotations

import argparse
import errno
import json
import os
import sys

from . import __version__, estimate, quality, tracker, provider, router
from . import _io, layer4, quality_rules

EXIT_OK, EXIT_RISK, EXIT_USAGE, EXIT_INTERNAL = 0, 1, 2, 3


def _err(msg: str) -> None:
    print(f"tokenme: error: {msg}", file=sys.stderr)


def _read(path: str) -> str:
    text, codec, replaced = _io.read_input(path)
    if replaced:
        name = "stdin" if path == "-" else path
        print(f"tokenme: warning: {name}: invalid {codec} bytes replaced "
              f"with U+FFFD", file=sys.stderr)
    return text


def _session(value):
    """--session value -> safe session id (None keeps the env/day default).

    Prints a one-line notice when the id had to be hashed (TM-11).
    """
    if not value:
        return None
    sid = tracker.safe_session_id(value)
    if sid != value:
        why = ("is a reserved Windows device name"
               if tracker._SAFE_SID.fullmatch(value) else
               "is not [A-Za-z0-9_-]{1,64}")
        print(f"tokenme: notice: session id {value!r} {why}; stored as {sid}",
              file=sys.stderr)
    return sid


# ── count ────────────────────────────────────────────────────────────────────
def cmd_count(args):
    text = _read(args.file)
    n, method = estimate.count(text, force_heuristic=args.heuristic)
    print(f"{n} tokens ({method})")


# ── compare ──────────────────────────────────────────────────────────────────
def cmd_compare(args):
    raw = _read(args.raw)
    kept = _read(args.kept)
    rn, rm = estimate.count(raw, force_heuristic=args.heuristic)
    kn, km = estimate.count(kept, force_heuristic=args.heuristic)
    saved = rn - kn
    pct = round(100 * saved / rn, 1) if rn else 0.0
    method = "~est" if (estimate.is_estimate(rm) or estimate.is_estimate(km)) else rm
    sid = None
    if not args.no_record:
        sid = _session(args.session) or tracker.current_session_id()
        tracker.record(kind="tool_call", raw_tokens=rn, kept_tokens=kn,
                       layer=args.layer, label=args.label,
                       session=sid, method=method, metric=args.metric)
    print(f"raw:   {rn:>8} tokens")
    print(f"kept:  {kn:>8} tokens")
    label = "saved" if saved >= 0 else "added"
    amount = saved if saved >= 0 else -saved
    signed_pct = pct if saved >= 0 else -pct
    print(f"{label + ':':<6} {amount:>8} tokens  ({signed_pct}%, {method})")
    if sid is not None:
        note ="  [day-bucket: set TOKENME_SESSION for per-session tracking]" \
               if tracker.is_day_bucket(sid) else ""
        print(f"recorded -> session {sid}{note}")


# ── record ───────────────────────────────────────────────────────────────────
def cmd_record(args):
    has_raw = bool(args.raw) or args.raw_tokens is not None
    has_kept = bool(args.kept) or args.kept_tokens is not None
    if has_raw and not has_kept:
        # a raw size alone would read as a 100% saving (TM-12)
        raise ValueError("--raw/--raw-tokens needs --kept or --kept-tokens "
                         "(a saving cannot be measured without the kept size)")
    raw_text = _read(args.raw) if args.raw else None
    kept_text = _read(args.kept) if args.kept else None
    ev = tracker.record(
        kind=args.kind, raw_text=raw_text, kept_text=kept_text,
        raw_tokens=args.raw_tokens, kept_tokens=args.kept_tokens,
        layer=args.layer, label=args.label, session=_session(args.session),
        metric=args.metric)
    if not args.quiet:
        print(json.dumps(ev, ensure_ascii=False))


# ── report ───────────────────────────────────────────────────────────────────
def _bar(pct: float, width: int = 24) -> str:
    fill = int(round(width * max(0, min(pct, 100)) / 100))
    return "#" * fill + "." * (width - fill)


def cmd_report(args):
    if args.session:
        # legacy file of that exact name (read-only) plus its safe-id file
        sids = tracker.session_files(args.session) or [args.session]
    else:
        sids = sorted(set(tracker.list_sessions())
                      | {sid for sid, _ in tracker.list_ledgers()})
    host_usage = {}
    for sid in sids:
        state = tracker.load_ledger_state(sid)
        if state is not None:
            host_usage[sid] = provider.claude_ledger_from_state(state)
    if not sids:
        print("No sessions tracked yet. Run `tokenme compare ...` or enable hooks.")
        return
    all_events, per = tracker.EventList(), []
    for sid in sids:
        ev = tracker.load_session(sid)
        all_events.extend(ev)
        all_events.corrupt_lines += ev.corrupt_lines
        per.append((sid, tracker.aggregate(ev)))
    total = tracker.aggregate(all_events)
    if total["corrupt_lines"]:
        print(f"tokenme: warning: skipped {total['corrupt_lines']} corrupt "
              f"line(s) in session files", file=sys.stderr)
    _print_compress_notices()
    net = {}
    if getattr(args, "net", False):
        for sid in sids:
            net[sid] = tracker.net_session(tracker.load_session(sid),
                                           tracker.load_ledger_state(sid))

    if args.json:
        doc = {"total": total, "sessions": dict(per), "host_usage": host_usage}
        if net:
            doc["net"] = net
        print(json.dumps(doc, ensure_ascii=False, indent=2))
        return

    print("=" * 60)
    print("tokenme usage report")
    print("=" * 60)
    for sid, agg in per:
        bucket = "  [day-bucket]" if tracker.is_day_bucket(sid) else ""
        print(f"\nsession: {sid}{bucket}")
        cov = agg.get("coverage_pct", 0.0)
        print(f"  events        : {agg['events']} "
              f"({agg['measured_events']} measured, "
              f"{agg['unknown_raw_events']} unknown raw, {cov}% coverage)")
        if agg["unknown_kept_events"]:
            print(f"  unknown kept  : {agg['unknown_kept_events']} events "
                  f"(raw only; excluded from savings)")
        if agg["corrupt_lines"]:
            print(f"  corrupt_lines : {agg['corrupt_lines']} (skipped)")
        if agg.get("failure_events"):
            print(f"  failed tools  : {agg['failure_events']} events (record-only)")
        if agg.get("unrecognized_shape_events"):
            print(f"  unrecognized  : {agg['unrecognized_shape_events']} tool results "
                  f"of an unknown shape (keys only; not counted)")
        print(f"  tokens kept   : {agg['kept_tokens']:,}")
        if agg["mixed_metrics"]:
            print("  net delta      : not combined (multiple metric types)")
        elif agg["raw_tokens_where_known"]:
            pct = agg["saved_pct_where_known"]
            direction = "saved" if agg["saved_tokens"] >= 0 else "added"
            amount = abs(agg["saved_tokens"])
            print(f"  tokens {direction:<5}: {amount:,}  "
                  f"({pct}% net over measured events, {agg['method']})")
            if pct >= 0:
                print(f"  [{_bar(pct)}] {pct}%")
            else:
                print(f"  regression    : {agg['regression_events']} events, "
                      f"{agg['regressed_tokens']:,} tokens added")
        if agg["by_layer"]:
            print("  by layer:")
            for layer in sorted(k for k in agg["by_layer"] if k is not None):
                s = agg["by_layer"][layer]
                lname = {1: "prose", 2: "code", 3: "tool output", 4: "lifecycle"}.get(layer, "?")
                print(f"    L{layer} {lname}: saved {s['saved']:,} tok "
                      f"over {s['events']} events")
        if agg["by_metric"]:
            print("  by metric:")
            for metric, summary in sorted(agg["by_metric"].items()):
                pct = summary["net_saved_pct"]
                delta = summary["net_saved"]
                detail = "unknown raw" if pct is None else f"{delta:+,} tok ({pct:+.1f}%)"
                print(f"    {metric}: {detail}; {summary['measured_events']}/"
                      f"{summary['events']} measured")
        if agg.get("provider_usage"):
            pu = agg["provider_usage"]
            print("  provider telemetry:")
            print(f"    total {pu['total_tokens']:,}; fresh input "
                  f"{pu['fresh_input_tokens']:,}; turns {pu['turns']:,}; "
                  f"output {pu['output_tokens']:,}")
        led = host_usage.get(sid)
        if led:
            print("  host-observed usage (provider:claude-transcript; "
                  "not a TokenMe saving):")
            _print_claude_ledger(led, indent="    ")
        if sid in net:
            _print_net(net[sid])
    print("\n" + "-" * 60)
    tcov = total.get("coverage_pct", 0.0)
    if not total["measured_events"]:
        print("TOTAL  net delta: unknown (no raw counterfactuals)")
    elif total["mixed_metrics"]:
        print("TOTAL  net delta: not combined across metric types")
    else:
        print(f"TOTAL  net saved: {total['saved_tokens'] or 0:,}  "
              f"({total['saved_pct_where_known'] or 0.0}%, {total['method']})")
    print(f"       kept:  {total['kept_tokens']:,}")
    print(f"       measurement coverage: {tcov}% of events")
    if total["corrupt_lines"]:
        print(f"       corrupt_lines: {total['corrupt_lines']} (skipped)")
    print("-" * 60)
    print("% saved is over MEASURED events only — see coverage for full picture.")
    if tcov < 50:
        print("Coverage is low. Enable hooks or use `tokenme compare` on tool calls.")


def _print_net(n: dict) -> None:
    """The --net block of one session (P3-6)."""
    pol = n["policy_overhead"]
    if pol["tokens"] is None:
        pol_txt = (f"unknown ({pol.get('per_request', 0):,} tok per request; "
                   f"no provider ledger for the request count)")
    elif pol["method"] == "provider":
        req = pol["requests"]
        pol_txt = (f"-{pol['tokens']:,} tok (provider ledger: {req['main']} main, "
                   f"{req['sidechain']} subagent requests)")
    else:
        pol_txt = "0 (no policy injected)"
    t = n["transforms"]
    print(f"  net ({n['label']}; {n['method']}):")
    print(f"    confirmed savings : +{n['confirmed_savings']:,} tok over "
          f"{n['confirmed_transforms']} confirmed rewrites "
          f"({t['pending']} pending, {t['unconfirmed']} unconfirmed: not counted)")
    print(f"    marker overhead   : -{n['marker_overhead']:,} tok")
    print(f"    recall cost       : -{n['recall_cost']:,} tok "
          f"({n['recall_events']} recalls)")
    print(f"    policy overhead   : {pol_txt}")
    sign = "+" if n["net"] >= 0 else ""
    tail = "" if n["complete"] else "  (known parts only)"
    print(f"    net               : {sign}{n['net']:,} tok{tail}")


def _print_compress_notices() -> None:
    """Auto-demotion notices of the compression harm proxy, each shown once."""
    try:
        from .compress import policy_state
        for note in policy_state.pop_notices():
            print(f"tokenme: notice: {note}", file=sys.stderr)
    except Exception:       # noqa: BLE001 - a report must not fail on this
        pass


# ── sessions ─────────────────────────────────────────────────────────────────
def cmd_sessions(args):
    if getattr(args, "compact", False):
        for it in tracker.compact_spills():
            if it["compacted"]:
                print(f"compacted {it['spill_files']} spill file(s), "
                      f"{it['events']} event(s) into {it['session']}",
                      file=sys.stderr)
            elif it.get("skipped_files"):
                print(f"tokenme: warning: {it['session']}: "
                      f"{it['skipped_files']} spill file(s) in use elsewhere, "
                      f"left for later; {it['events']} event(s) folded in",
                      file=sys.stderr)
            else:
                print(f"tokenme: warning: {it['session']} is locked; "
                      f"{it['spill_files']} spill file(s) left for later",
                      file=sys.stderr)
    for sid in tracker.list_sessions():
        agg = tracker.aggregate(tracker.load_session(sid))
        cov = agg.get("coverage_pct", 0.0)
        bkt = " [day]" if tracker.is_day_bucket(sid) else ""
        if not agg["measured_events"]:
            delta = "unknown raw"
        elif agg["mixed_metrics"]:
            delta = "mixed metrics"
        else:
            delta = f"net {agg['saved_tokens'] or 0:>8,} tok"
        bad = f"  {agg['corrupt_lines']} corrupt" if agg["corrupt_lines"] else ""
        print(f"{sid:40}{bkt}  {agg['events']:>4} ev  "
              f"{cov:>5.1f}% cov  {delta}{bad}")


# ── purge ────────────────────────────────────────────────────────────────────
def cmd_purge(args):
    days = args.older_than
    if days is None:
        days = tracker.load_config().get("retention_days")
        if days is None:
            raise ValueError("provide --older-than DAYS "
                             "(or set retention_days in config.json)")
    # --session matches a legacy file of that exact name and its safe-id file
    items = tracker.purge(days, session=args.session or None,
                          dry_run=args.dry_run)
    if args.json:
        print(json.dumps({"dry_run": args.dry_run, "older_than_days": days,
                          "files": items}, ensure_ascii=False, indent=2))
        return
    verb = "would remove" if args.dry_run else "removed"
    for it in items:
        print(f"{verb}: {os.path.basename(it['path'])}  ({it['age_days']} days, "
              f"{it['bytes']:,} bytes)")
    print(f"{len(items)} session file(s) {verb} (older than {days} days)")


# ── provider usage ────────────────────────────────────────────────────────────
PROVIDER_FORMATS = ("auto", "codex-jsonl", "claude-jsonl")


def cmd_provider_usage(args):
    if args.format not in PROVIDER_FORMATS:
        raise ValueError(f"unsupported provider format: {args.format}")
    text = _read(args.file)
    fmt = args.format
    if fmt == "auto":
        fmt = provider.detect_format(text)
        if fmt == "unknown":
            fmt = "codex-jsonl"     # its "no turns parsed" warning explains
    if fmt == "claude-jsonl":
        usage = provider.parse_claude_transcript_ledger(text)
    else:
        usage = provider.parse_codex_jsonl(text)
    ledger = usage.get("ledger", {})
    for warning in ledger.get("warnings", []):
        print(f"tokenme: warning: {warning}", file=sys.stderr)
    if ledger.get("consistency") == "inconsistent":
        print("tokenme: warning: inconsistent provider usage: "
              + "; ".join(ledger.get("flags", [])), file=sys.stderr)
    if args.record:
        tracker.record_provider_usage(
            usage, label=args.label or args.file, session=_session(args.session))
    if args.json:
        print(json.dumps(usage, ensure_ascii=False, indent=2))
        return
    if fmt == "claude-jsonl":
        _print_claude_ledger(usage)
        return
    print(f"turns:                  {usage['turns']:,}")
    print(f"input tokens:           {usage['input_tokens']:,}")
    print(f"  cached input:         {usage['cached_input_tokens']:,}")
    print(f"  uncached input:       {usage['uncached_input_tokens']:,}")
    print(f"  cache write input:    {usage['cache_write_input_tokens']:,}")
    print(f"output tokens:          {usage['output_tokens']:,}")
    print(f"  reasoning output:     {usage['reasoning_output_tokens']:,}")
    print(f"fresh input (uncached + write): {usage['fresh_input_tokens']:,}")
    print(f"total (input + output): {usage['total_tokens']:,}")
    if usage.get("ledger"):
        ledger = usage["ledger"]
        print(f"evidence basis:         {ledger['basis']}")
        if ledger.get("unknown"):
            print("unknown fields:          " + ", ".join(ledger["unknown"]))
        print(f"consistency:            {ledger.get('consistency', 'ok')}")


def _fmt_count(value, known: bool) -> str:
    return f"{value:,}" if known else "unknown"


def _print_claude_ledger(led: dict, indent: str = "", cost: bool = False,
                         date=None) -> None:
    """Human view of a Claude transcript ledger (provider:claude-transcript)."""
    info = led.get("ledger", {})
    known = info.get("basis") != "unknown"
    t = led["totals"]
    print(f"{indent}source: {led['source']} (parser v{led['parser_version']}), "
          f"basis {info.get('basis')}")
    print(f"{indent}messages: {led['messages']:,} unique message.id "
          f"({led['duplicate_entries']:,} streamed duplicates folded)")
    rows = (("input (uncached)", "input_tokens"),
            ("cache write 5m", "cache_creation_5m_input_tokens"),
            ("cache write 1h", "cache_creation_1h_input_tokens"),
            ("cache read", "cache_read_input_tokens"),
            ("output", "output_tokens"))
    for label, key in rows:
        print(f"{indent}  {label:<17}: {_fmt_count(t[key], known)}")
    print(f"{indent}  {'total':<17}: {_fmt_count(t['total_tokens'], known)}")
    sub = led.get("subagent") or {}
    if sub.get("messages"):
        print(f"{indent}  of which subagent: {sub['messages']:,} messages, "
              f"{sub['total_tokens']:,} tokens")
    for model, m in (led.get("by_model") or {}).items():
        print(f"{indent}  model {model}: {m['messages']:,} messages, "
              f"{m['total_tokens']:,} tokens")
    if info.get("unknown") and known:
        print(f"{indent}unknown fields: " + ", ".join(info["unknown"]))
    if led.get("malformed_lines") or led.get("truncated_final_line"):
        print(f"{indent}malformed lines: {led['malformed_lines']}"
              + ("; truncated final line ledgered"
                 if led.get("truncated_final_line") else ""))
    if info.get("consistency") == "inconsistent":
        print(f"{indent}consistency: inconsistent ({'; '.join(info.get('flags', []))})")
    if cost:
        from . import pricing
        usd, sources, unknown = pricing.ledger_cost(led, date)
        if usd is None:
            print(f"{indent}price-sheet estimate: unknown "
                  f"(no price for {', '.join(unknown) or 'this usage'})")
        else:
            print(f"{indent}price-sheet estimate: ${usd:.6f} (not an invoice; "
                  f"{'; '.join(sources)})")


# ── ledger (P1-4) ─────────────────────────────────────────────────────────────
def _since_seconds(value: str) -> float:
    import re
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhdw])\s*", value or "")
    if not m:
        raise ValueError(f"--since {value!r}: use a number and s, m, h, d or w "
                         f"(e.g. 7d)")
    return float(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400,
                                "w": 604800}[m.group(2)]


def _ledger_for_transcript(path: str) -> dict:
    with open(path, "rb") as f:
        data = f.read()
    subs = []
    for p in provider.subagent_paths(path):
        with open(p, "rb") as f:
            subs.append(("subagents/" + os.path.basename(p), f.read()))
    return provider.parse_claude_transcript_ledger(data, subagent_files=subs)


def _mtime_date(path: str):
    import datetime
    try:
        return datetime.date.fromtimestamp(os.path.getmtime(path))
    except OSError:
        return None


def cmd_ledger(args):
    import datetime
    import time
    items = []          # (name, ledger, date)
    if args.transcript:
        led = _ledger_for_transcript(args.transcript)
        items.append((args.transcript, led, _mtime_date(args.transcript)))
    else:
        if args.session:
            sid = _session(args.session) or args.session
            if tracker.load_ledger_state(sid) is None:
                raise ValueError(f"no ledger for session {args.session!r} "
                                 f"(the Stop hook writes one; or use --transcript)")
            names = [(sid, None)]
        else:
            cutoff = time.time() - _since_seconds(args.since) if args.since else None
            names = [(sid, mt) for sid, mt in tracker.list_ledgers()
                     if cutoff is None or mt >= cutoff]
        for sid, mt in names:
            state = tracker.load_ledger_state(sid)
            if state is None:
                continue
            day = datetime.date.fromtimestamp(mt) if mt is not None else None
            items.append((sid, provider.claude_ledger_from_state(state), day))
    if args.json:
        out = {}
        for name, led, day in items:
            if args.cost:
                from . import pricing
                usd, sources, unknown = pricing.ledger_cost(led, day)
                led = dict(led, cost={"usd": usd, "price_source": sources,
                                      "unknown_models": unknown,
                                      "note": "price-sheet estimate, not an invoice"})
            out[name] = led
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return
    if not items:
        print("No host-usage ledgers yet. The Stop hook writes one per session; "
              "or run `tokenme ledger --transcript PATH`.")
        return
    for name, led, day in items:
        print(f"ledger: {name}")
        _print_claude_ledger(led, indent="  ", cost=args.cost, date=day)
    print("Host-observed usage (provider:*), never a TokenMe saving.")


def cmd_route(args):
    text = _read(args.file) if args.file else args.text
    feedback = None
    if args.feedback:
        stats: dict = {}
        feedback = router.load_feedback(args.feedback, stats=stats)
        if stats.get("skipped"):
            print(f"tokenme: note: skipped {stats['skipped']} malformed route-feedback "
                  f"line(s) in {args.feedback}", file=sys.stderr)
    if args.adaptive or args.expected_saving is not None:
        result = router.adaptive_route(
            text,
            feedback=feedback,
            expected_saving_tokens=args.expected_saving,
            policy_overhead_tokens=args.policy_overhead,
        )
    else:
        result = router.route_text(text, feedback=feedback)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    print(f"layers: {','.join(map(str, result['layers']))}")
    print(f"modules: {', '.join(result['modules'])}")
    print(f"tool adapter: {result['tool_adapter']}")
    print(f"route key: {result['route_key']}")
    print(f"estimated module tokens: {result['estimated_module_tokens']}")
    if result.get("net_benefit"):
        print(f"adaptive action: {result['adaptive_action']} "
              f"(net {result['net_benefit'].get('net_tokens', 'unknown')})")
    if result.get("feedback_action") not in (None, "none"):
        print(f"feedback action: {result['feedback_action']}")


def cmd_route_feedback(args):
    event = router.record_feedback(
        route_key=args.route_key,
        outcome=args.outcome,
        turns=args.turns,
        retries=args.retries,
        quality_ok=args.quality_ok,
        total_tokens=args.total_tokens,
        path=args.path,
        label=args.label,
    )
    if args.json:
        print(json.dumps(event, ensure_ascii=False, indent=2))
    else:
        print(f"recorded route feedback: {event['route_key']} ({event['outcome']})")


# ── quality ──────────────────────────────────────────────────────────────────
def cmd_quality(args):
    if args.diff:
        result = quality.scan_diff(_read(args.diff))
    elif args.before and args.after:
        label = next((p for p in (args.after, args.before) if p != "-"), None)
        result = quality.scan_before_after(_read(args.before), _read(args.after), path=label)
    else:
        _err("provide --diff F, or both --before A and --after B")
        return EXIT_USAGE
    # exit 1 only at or above --fail-on (default: any finding)
    rank = quality_rules.SEVERITY_RANK
    fails = not result["ok"] and rank[result["risk"]] >= rank[args.fail_on]
    rc = EXIT_RISK if fails else EXIT_OK
    lang = result.get("language")
    lang_note = f" (detected: {lang})" if lang else ""
    if args.json:
        doc = quality.document(result, schema=args.schema)
        print(json.dumps(doc, ensure_ascii=False, indent=2))
        return rc
    skipped = result.get("skipped_files") or []
    skip_note = f"; {len(skipped)} prose file(s) not scanned" if skipped else ""
    for note in result.get("notes") or []:
        if note == "ast_unavailable":
            print("note: ast_unavailable - a Python file did not parse; line rules only")
    if result["ok"]:
        print(f"quality guard: CLEAN{lang_note}{skip_note} (advisory: nothing found, "
              f"not proof of safety)")
        return rc
    print(f"quality guard: {result['risk'].upper()} RISK{lang_note}{skip_note} "
          f"- review before accepting.")
    for name, f in result["findings"].items():
        print(f"\n  [{name}] {f['net_removed']} net removed "
              f"({f['removed']} removed, {f['added_back']} added back in the same hunk)")
        for it in result.get("items", []):
            if it["category"] != name:
                continue
            where = f"{it['file'] or '<diff>'}:{it['line']}"
            print(f"      - {where} [{it['rule_id']}] {it['severity'].upper()} {it['text']}")
    print("\ntokenme iron rule #2: never simplify away validation, error handling,")
    print("security, accessibility, or tests. Restore or confirm intentional.")
    print("Note: this guard is an advisory heuristic - verify all findings manually. It")
    print("does not detect ADDED weakenings (verify=False, @csrf_exempt): use a security linter.")
    if not fails:
        print(f"(highest severity {result['risk']} is below --fail-on {args.fail_on}: exit 0)")
    return rc


# ── audit (Layer 4) ──────────────────────────────────────────────────────────
def cmd_audit(args):
    paths = args.paths or _default_audit_paths()
    if not paths:
        print("No paths to audit. Pass file paths, or set up a default agent config.")
        return
    result = layer4.config_audit(paths)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    print(layer4.format_audit_report(result))


def _default_audit_paths() -> list[str]:
    """Best-effort list of common agent config locations."""
    import os
    home = os.path.expanduser("~")
    candidates = [
        f"{home}/.claude/CLAUDE.md",
        f"{home}/.claude/memory.md",
        ".kiro/steering",
        "CLAUDE.md",
        ".cursorrules",
        ".github/copilot-instructions.md",
    ]
    from pathlib import Path
    found = []
    for c in candidates:
        p = Path(c)
        if p.is_file():
            found.append(str(p))
        elif p.is_dir():
            found.extend(str(f) for f in p.glob("*.md"))
    return found


# ── checkpoint (Layer 4) ─────────────────────────────────────────────────────
def cmd_checkpoint(args):
    block = layer4.generate_checkpoint(
        goal=args.goal,
        done=args.done or [],
        files=args.files or [],
        decisions=args.decisions or [],
        next_step=args.next_step or "",
    )
    print(block)
    n, m = estimate.count(block)
    print(f"\n(~{n} tokens, {m})")


# ── print-hooks ──────────────────────────────────────────────────────────────
# (event, matcher or None, entry.py mode). Every entry only records, so all
# are async. The same entries ship in hooks/hooks.json for the plugin (P1-2).
TOOL_MATCHER = "Bash|Read|Grep|Glob|WebFetch|mcp__.*"
HOOK_ENTRIES = (
    ("PostToolUse", TOOL_MATCHER, "record"),
    ("PostToolUse", "Write|Edit|MultiEdit|NotebookEdit", "response"),
    ("Stop", None, "response"),
)
# Opt-in extras. Claude Code sends a failed tool call on its own event
# (P1-3); it is docs-derived and not yet observed on the pinned host
# (docs/host-conformance.md), and an event name the host does not know could
# invalidate the settings file, so it is not in the default snippet or the
# plugin hooks.json. Codex can report token usage per model request (P1-4).
FAILURE_ENTRY = ("PostToolUseFailure", TOOL_MATCHER, "record")
CODEX_USAGE_ENTRY = ("PostModelRequest", None, "record")
# Opt-in policy injection (P1-7, --policy). These run synchronously (the
# host must wait for the context) and print nothing unless TOKENME_POLICY is
# set. Claude Code filters SessionStart by source; Codex gets no matcher.
POLICY_SOURCES = "startup|resume|clear|compact"
POLICY_ENTRIES = (
    ("SessionStart", POLICY_SOURCES, "session-start"),
    ("SubagentStart", None, "subagent-start"),
)
# Opt-in Bash output compression (P3-5, --compress): Bash moves from the
# async record entry to a synchronous post-tool-use entry (the host must wait
# for updatedToolOutput), and PostToolBatch confirms each rewrite. Exposed
# only when the P3-4 offline gate passed (tokenme/data/offline_gate.json).
COMPRESS_RECORD_MATCHER = "Read|Grep|Glob|WebFetch|mcp__.*"
COMPRESS_ENTRIES = (
    ("PostToolUse", "Bash", "post-tool-use"),
    ("PostToolUseFailure", TOOL_MATCHER, "record"),
    ("PostToolBatch", None, "post-tool-batch"),
)
# Opt-in failing-output compression (--compress-pre, with --compress): a
# synchronous PreToolUse entry that rewrites plain test runs and compiler /
# linter checks (pytest, cargo test, go test, jest, npm test, tsc, eslint, mypy,
# ruff ...) to
# the wrapper (tokenme/compress/prewrap.py); it does nothing unless
# TOKENME_COMPRESS_PRE=1 at run time.
PRE_ENTRY = ("PreToolUse", "Bash", "pre-tool-use")
# Opt-in compaction continuity (P3-7, --continuity). PreCompact must finish
# writing the checkpoint before SessionStart(compact) reads it, so both run
# synchronously; both do nothing unless TOKENME_CONTINUITY=1. Claude Code
# only: Codex's compact events are docs-listed but not probed (P1-1 group 5).
CONTINUITY_ENTRIES = (
    ("PreCompact", "manual|auto", "pre-compact"),
    ("SessionStart", "compact", "session-start"),
)
SYNC_MODES = ("session-start", "subagent-start", "post-tool-use", "pre-compact",
              "pre-tool-use")
HOOK_TIMEOUT = 5
HOOK_SCRIPT = "entry.py"
# launchers / aliases that resolve differently per machine (TM-02)
_LAUNCHER_NAMES = {"py", "py.exe", "pyw", "pyw.exe"}


def _default_hooks_dir() -> str:
    """tokenme/hooks/ beside this module: a checkout, a plugin root or a wheel."""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "hooks")


def check_interpreter(path: str) -> str:
    """Return *path* as an absolute interpreter path, or raise ValueError.

    Rejects relative/bare names (python3), the `py` launcher, WindowsApps
    store aliases, and paths that do not exist.
    """
    if not path or not os.path.isabs(path):
        raise ValueError(f"--python must be an absolute interpreter path, "
                         f"not {path!r}")
    path = os.path.abspath(path)   # no resolve(): keeps a venv's own python
    if "windowsapps" in path.lower().replace("/", "\\").split("\\"):
        raise ValueError(f"{path}: WindowsApps aliases are not stable "
                         f"interpreters; pass --python with a real install")
    if os.path.basename(path).lower() in _LAUNCHER_NAMES:
        raise ValueError(f"{path}: the py launcher picks a version per machine; "
                         f"pass --python with the interpreter itself")
    if not os.path.isfile(path):
        raise ValueError(f"{path}: interpreter not found")
    return path


def _bash_quote(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


# PowerShell ends a single-quoted string on any of these, not just U+0027
_PS_QUOTES = ("'", "\u2018", "\u2019", "\u201a", "\u201b")


def _ps_quote(s: str) -> str:
    for q in _PS_QUOTES:
        s = s.replace(q, q + q)   # doubling is the escape for each of them
    return "'" + s + "'"


def hook_command(host: str, shell: str, python: str, script: str,
                 mode: str | None = None) -> str:
    """One hook command line whose wrapper always exits 0."""
    # -S skips site (about half of interpreter startup); the hooks need only
    # the stdlib and put the checkout on sys.path themselves
    arg = f" {mode}" if mode else ""     # mode is a fixed word (record/response)
    if shell == "bash":
        # forward slashes work in Git Bash and are a no-op on POSIX
        py, sc = python.replace("\\", "/"), script.replace("\\", "/")
        return f"{_bash_quote(py)} -S {_bash_quote(sc)}{arg} || true"
    inner = f"& {_ps_quote(python)} -S {_ps_quote(script)}{arg}; exit 0"
    if host == "claude-code":
        return inner          # run by the host with "shell": "powershell"
    # hosts without a shell field: spawn PowerShell explicitly
    return f'powershell -NoProfile -NonInteractive -Command "{inner}"'


def hook_entries(host: str, usage: bool = False, failure: bool = False,
                 policy: bool = False, compress_version: str | None = None,
                 continuity: bool = False, compress_pre: bool = False) -> tuple:
    """(event, matcher, mode) entries for *host*, plus the opt-in extras."""
    if compress_version and host == "claude-code":
        base = tuple((e, COMPRESS_RECORD_MATCHER if mode == "record" else m, mode)
                     for e, m, mode in HOOK_ENTRIES)
        entries = COMPRESS_ENTRIES + ((PRE_ENTRY,) if compress_pre else ())
        comp = tuple((e, m, mode + " " + compress_version
                      if mode in ("post-tool-use", "pre-tool-use") else mode)
                     for e, m, mode in entries)
        return (base + comp + hook_entries(host, usage, False, policy, None,
                                           continuity)[len(HOOK_ENTRIES):])
    if continuity and host == "claude-code":
        # the policy SessionStart entry already covers source=compact
        cont = CONTINUITY_ENTRIES[:1] if policy else CONTINUITY_ENTRIES
        return hook_entries(host, usage, failure, policy) + cont
    extra: tuple = ()
    if failure and host == "claude-code":
        extra += (FAILURE_ENTRY,)
    if usage and host == "codex":
        extra += (CODEX_USAGE_ENTRY,)
    if policy:
        extra += tuple((e, m if host == "claude-code" else None, mode)
                       for e, m, mode in POLICY_ENTRIES)
    return HOOK_ENTRIES + extra


def hook_config(host: str, shell: str, python: str,
                hooks_dir: str | None = None, usage: bool = False,
                failure: bool = False, policy: bool = False,
                compress_version: str | None = None,
                continuity: bool = False, compress_pre: bool = False) -> dict:
    """Settings snippet {"hooks": {...}} for *host*; never written to disk."""
    hooks_dir = os.path.abspath(hooks_dir or _default_hooks_dir())
    events: dict = {}
    for event, matcher, mode in hook_entries(host, usage, failure, policy,
                                             compress_version, continuity, compress_pre):
        handler: dict = {
            "type": "command",
            "command": hook_command(host, shell, python,
                                    os.path.join(hooks_dir, HOOK_SCRIPT), mode),
            "timeout": HOOK_TIMEOUT,
        }
        if host == "claude-code":
            if mode.split()[0] not in SYNC_MODES:
                handler["async"] = True     # record-only entries
            if shell == "powershell":
                handler["shell"] = "powershell"
        group: dict = {}
        if matcher is not None:
            group["matcher"] = matcher
        group["hooks"] = [handler]
        events.setdefault(event, []).append(group)
    return {"hooks": events}


def cmd_print_hooks(args):
    python = check_interpreter(args.python or sys.executable)
    hooks_dir = os.path.abspath(args.hooks_dir or _default_hooks_dir())
    if not os.path.isfile(os.path.join(hooks_dir, HOOK_SCRIPT)):
        raise ValueError(f"{hooks_dir}: missing {HOOK_SCRIPT} "
                         f"(pass --hooks-dir with the tokenme/hooks folder)")
    if args.usage and args.host != "codex":
        raise ValueError("--usage is for --host codex (Claude Code usage comes "
                         "from the transcript on Stop)")
    if args.failure_event and args.host != "claude-code":
        raise ValueError("--failure-event is for --host claude-code")
    if args.continuity and args.host != "claude-code":
        raise ValueError("--continuity is for --host claude-code (Codex's "
                         "PreCompact and SessionStart compact source are not "
                         "probed yet; docs/host-conformance.md)")
    # gate-driven defaults (P4-3): a feature whose confirmatory gate passed is
    # in the snippet without its flag; every other one needs the flag
    from . import defaults
    policy = args.policy or defaults.policy_enabled
    continuity = args.continuity or (defaults.continuity_enabled
                                     and args.host == "claude-code")
    if args.compress_pre and not args.compress:
        raise ValueError("--compress-pre needs --compress")
    version = None
    if args.compress:
        version = _compress_hook_version(args)
        if version is None:
            return EXIT_USAGE
    elif (defaults.compress_enabled and args.host == "claude-code"
          and args.host_version):
        version = _compress_hook_version(args)
        if version is None:
            return EXIT_USAGE
    print(json.dumps(hook_config(args.host, args.shell, python, hooks_dir,
                                 usage=args.usage, failure=args.failure_event,
                                 policy=policy, compress_version=version,
                                 continuity=continuity,
                                 compress_pre=bool(args.compress_pre and version)),
                     indent=2))
    where = ("the \"hooks\" key of your Claude Code settings.json"
             if args.host == "claude-code" else "your Codex hooks config")
    print(f"tokenme: notice: nothing was written; merge this into {where}. "
          f"Set TOKENME_DISABLE=1 to turn all hooks off.", file=sys.stderr)
    if policy and defaults.policy_enabled:
        print(f"tokenme: notice: policy {defaults.policy_candidate} is on by default "
              "(its confirmatory gate passed); TOKENME_POLICY=off turns it off.",
              file=sys.stderr)
    elif args.policy:
        print("tokenme: notice: the policy hooks inject nothing until "
              "TOKENME_POLICY is set to one of "
              f"{'|'.join(_policy_ids())} (default: off).", file=sys.stderr)
    if args.continuity and not defaults.continuity_enabled:
        print("tokenme: notice: the continuity hooks do nothing until "
              "TOKENME_CONTINUITY=1 (default: off). PreCompact is docs-derived "
              "and not yet observed on the pinned host.", file=sys.stderr)
    if args.compress_pre and version:
        from .compress import prewrap
        print("tokenme: notice: the PreToolUse wrapper does nothing until "
              "TOKENME_COMPRESS_PRE=1. It never approves a command: your permission "
              "rules see the wrapped command line. To keep an existing allow rule "
              "working, add its wrapped form to permissions.allow yourself, e.g.:",
              file=sys.stderr)
        print(json.dumps(prewrap.allow_rules(python, os.path.join(hooks_dir, HOOK_SCRIPT)),
                         indent=2), file=sys.stderr)
    if defaults.compress_enabled and args.host == "claude-code" and version is None:
        print("tokenme: notice: Bash output compression passed its gate but is "
              "pinned to a host version; add --host-version X.Y.Z to include it.",
              file=sys.stderr)
    return EXIT_OK


def _compress_hook_version(args):
    """The checked host version for --compress, or None after an error (P3-5)."""
    from . import hostcaps
    from .compress import policy_state
    if args.host == "codex":
        _err("--compress is not available for Codex: its PostToolUse hook cannot "
             "replace tool output (it can only block with feedback), so a "
             "compressed result would never reach the model. Use `tokenme "
             "compress` in a pipe instead.")
        return None
    gate = policy_state.offline_gate()
    if not gate["passed"]:
        _err("--compress is not exposed: the P3-4 offline held-out gate has not "
             f"passed ({gate.get('reason', 'no reason recorded')}). The compressor "
             "stays CLI-only and experimental (`tokenme compress`).")
        return None
    import re
    version = args.host_version or ""
    if (not re.fullmatch(r"\d+\.\d+\.\d+", version)
            or hostcaps.version_ok(version) is not True):
        _err(f"--compress needs --host-version X.Y.Z at or above "
             f"{hostcaps.MIN_HOST_VERSION} (the Claude Code version the hook "
             f"contract is pinned to; see docs/host-conformance.md)")
        return None
    return version


def _policy_ids() -> tuple:
    from . import policy
    return policy.POLICY_IDS


def cmd_print_agents_md(args):
    """Print (never write) an AGENTS.md block: the opt-in fallback for a host
    whose SessionStart context does not reach the conversation (P1-7)."""
    from . import policy
    pid = args.policy.upper()
    print(policy.agents_md_block(pid))
    n, method = policy.token_count(pid)
    print(f"tokenme: notice: nothing was written; paste this into AGENTS.md "
          f"yourself. It costs {n} tokens ({method}) in every session and is "
          f"not covered by TOKENME_POLICY or TOKENME_DISABLE.", file=sys.stderr)
    return EXIT_OK


# ── unhook (rollback, P4-3) ──────────────────────────────────────────────────
def cmd_unhook(args):
    """Print SETTINGS without its TokenMe hook entries (docs/ROLLBACK.md).
    Never writes: the user redirects the output and replaces the file."""
    from . import doctor
    try:
        with open(args.settings, "rb") as f:
            doc = json.loads(f.read().decode("utf-8-sig"))
    except FileNotFoundError:
        _err(f"{args.settings}: not found")
        return EXIT_USAGE
    except (OSError, ValueError) as exc:
        _err(f"{args.settings}: not a JSON settings file ({exc})")
        return EXIT_USAGE
    if not isinstance(doc, dict):
        _err(f"{args.settings}: not a JSON object")
        return EXIT_USAGE
    if args.check:
        n = doctor.active_entries(doc)
        print(f"{n} active TokenMe hook entr{'y' if n == 1 else 'ies'} in {args.settings}")
        return EXIT_RISK if n else EXIT_OK
    out, removed, disabled = doctor.unhook(doc, disable_plugin=args.disable_plugin)
    # ASCII JSON (non-ASCII as \u escapes, the same document): it survives
    # any pipe or console code page, and PowerShell 5.1 can write it with
    # `Out-File -Encoding ascii`, which adds no BOM (docs/ROLLBACK.md)
    print(json.dumps(out, indent=2, ensure_ascii=True))
    print(f"tokenme: notice: nothing was written; {removed} TokenMe hook "
          f"handler(s) removed{f', {disabled} plugin(s) disabled' if disabled else ''} "
          f"in the printed copy of {args.settings}.", file=sys.stderr)
    return EXIT_OK


# ── doctor ───────────────────────────────────────────────────────────────────
def cmd_doctor(args):
    from . import doctor
    report = doctor.run(settings=args.settings or (), plugin_root=args.plugin_root,
                        host_version=args.host_version, project=args.project)
    if args.bundle:
        path = doctor.write_bundle(report)
        print(f"tokenme: support bundle written to {path} (redacted; nothing "
              f"was uploaded)", file=sys.stderr)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(doctor.format_report(report))
    return EXIT_RISK if report["fail"] else EXIT_OK


# ── compress / recall (P3-2, P3-3) ───────────────────────────────────────────
def _stdout_bytes(data: bytes) -> None:
    sys.stdout.flush()
    buf = getattr(sys.stdout, "buffer", None)
    if buf is None:   # an in-process caller replaced stdout with a text stream
        sys.stdout.write(data.decode("utf-8", "surrogateescape").encode(
            "utf-8", "replace").decode("utf-8"))
        return
    buf.write(data)
    buf.flush()


def cmd_compress(args):
    from . import compress as tc
    if args.input and args.input != "-":
        with open(args.input, "rb") as fh:
            raw = fh.read()
    else:
        stdin = getattr(sys.stdin, "buffer", sys.stdin)
        raw = stdin.read()
        if isinstance(raw, str):
            raw = raw.encode("utf-8", "surrogateescape")
    kinds = [k for k in (args.kinds or "").split(",") if k] or None
    data, res = tc.compress_bytes(raw, args.command or "", args.exit_code,
                                  host_event=args.host_event, host_cap_chars=args.host_cap_chars,
                                  kinds=kinds, persist=not args.no_persist,
                                  level=args.level)
    _stdout_bytes(data)
    if args.stats:
        print(json.dumps(res.as_dict(), sort_keys=True), file=sys.stderr)
    return EXIT_OK


def cmd_recall(args):
    from .compress import recall
    if args.purge:
        try:
            res = recall.purge()
        except recall.RecallError as exc:
            _err(str(exc))
            return EXIT_USAGE
        print(f"tokenme: recall store purged ({res['removed']} files removed)", file=sys.stderr)
        return EXIT_OK
    if args.gc:
        try:
            res = recall.gc()
        except recall.RecallError as exc:
            _err(str(exc))
            return EXIT_USAGE
        print(f"tokenme: recall gc removed {res['removed']}; {res['entries']} entries, "
              f"{res['bytes']} bytes kept", file=sys.stderr)
        return EXIT_OK
    if not args.id:
        _err("give a recall id, --gc or --purge (see 'tokenme recall --help')")
        return EXIT_USAGE
    try:
        data = recall.read(args.id, args.lines)
    except recall.RecallError as exc:
        _err(str(exc))
        return exc.exit_code
    _stdout_bytes(data)
    return EXIT_OK


# ── selfcheck ────────────────────────────────────────────────────────────────
def cmd_selfcheck(args):
    from .selfcheck import run
    # a failed built-in assertion is a tokenme bug (3), never a quality risk (1)
    return EXIT_INTERNAL if run() else EXIT_OK


# ── parser ───────────────────────────────────────────────────────────────────
class _Parser(argparse.ArgumentParser):
    """ArgumentParser whose errors are one 'tokenme: error: ...' line, exit 2.

    Subparsers inherit this class through add_subparsers().
    """

    def error(self, message):
        _err(f"{message} (see '{self.prog} --help')")
        sys.exit(EXIT_USAGE)


def build_parser():
    p = _Parser(
        prog="tokenme",
        description="token tracking, savings, quality guard, and Layer-4 tooling",
        epilog="exit codes: 0 ok, 1 quality risk found, 2 usage/input error, "
               "3 internal error")
    p.add_argument("--version", action="version", version=f"tokenme {__version__}")
    p.add_argument("--debug", action="store_true",
                   help="show a traceback on internal errors (exit 3)")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("count", help="estimate tokens of a file or stdin")
    c.add_argument("file"); c.add_argument("--heuristic", action="store_true")
    c.set_defaults(func=cmd_count)

    c = sub.add_parser("compare", help="show + record tokens saved (raw vs kept)")
    c.add_argument("--raw", required=True); c.add_argument("--kept", required=True)
    c.add_argument("--layer", type=int); c.add_argument("--label", default="")
    c.add_argument("--metric", choices=tracker.METRIC_TYPES)
    c.add_argument("--session"); c.add_argument("--heuristic", action="store_true")
    c.add_argument("--no-record", action="store_true")
    c.set_defaults(func=cmd_compare)

    c = sub.add_parser("record", help="log one tracking event")
    c.add_argument("--kind", default="tool_call")
    c.add_argument("--raw"); c.add_argument("--kept")
    c.add_argument("--raw-tokens", type=int); c.add_argument("--kept-tokens", type=int)
    c.add_argument("--layer", type=int); c.add_argument("--label", default="")
    c.add_argument("--metric", choices=tracker.METRIC_TYPES)
    c.add_argument("--session"); c.add_argument("--quiet", action="store_true")
    c.set_defaults(func=cmd_record)

    c = sub.add_parser("report", help="per-session usage report")
    c.add_argument("--session"); c.add_argument("--json", action="store_true")
    c.add_argument("--net", action="store_true",
                   help="net per session: confirmed rewrite savings minus marker, "
                        "recall and policy overheads (an inferred token delta, "
                        "not a cost)")
    c.set_defaults(func=cmd_report)

    c = sub.add_parser("sessions", help="list tracked sessions")
    c.add_argument("--compact", action="store_true",
                   help="fold spill files (written on lock timeout) into "
                        "their session file first")
    c.set_defaults(func=cmd_sessions)

    c = sub.add_parser("purge", help="delete session files older than N days")
    c.add_argument("--older-than", type=float, metavar="DAYS",
                   help="age by last write (default: retention_days in config.json)")
    c.add_argument("--session", help="limit to one session")
    c.add_argument("--dry-run", action="store_true",
                   help="list what would be removed; delete nothing")
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=cmd_purge)

    c = sub.add_parser("provider-usage", help="read provider-reported usage")
    c.add_argument("file", help="provider event stream, or - for stdin")
    c.add_argument("--format", choices=PROVIDER_FORMATS, default="codex-jsonl",
                   help="codex-jsonl (default), claude-jsonl (a Claude Code "
                        "transcript), or auto to detect")
    c.add_argument("--json", action="store_true")
    c.add_argument("--record", action="store_true")
    c.add_argument("--session"); c.add_argument("--label", default="")
    c.set_defaults(func=cmd_provider_usage)

    c = sub.add_parser("ledger", help="host-observed usage from Claude Code "
                                      "transcripts (read-only)")
    which = c.add_mutually_exclusive_group()
    which.add_argument("--session", help="the ledger the Stop hook kept for ID")
    which.add_argument("--transcript", metavar="PATH",
                       help="parse a Claude Code transcript .jsonl directly")
    which.add_argument("--since", metavar="AGE",
                       help="ledgers updated within AGE, e.g. 7d, 12h")
    c.add_argument("--json", action="store_true")
    c.add_argument("--cost", action="store_true",
                   help="add a dated price-sheet estimate (not an invoice)")
    c.set_defaults(func=cmd_ledger)

    c = sub.add_parser("route", help="select TokenMe modules for a task")
    source = c.add_mutually_exclusive_group(required=True)
    source.add_argument("--text")
    source.add_argument("--file")
    c.add_argument("--feedback", help="optional route feedback JSONL")
    c.add_argument("--adaptive", action="store_true",
                   help="experimental: add a net-benefit decision. Without "
                        "--expected-saving the decision is 'observe' and the "
                        "tool/context modules are dropped; recorded feedback "
                        "does not supply the saving")
    c.add_argument("--expected-saving", type=int,
                   help="host-observed saving tokens for the simulation")
    c.add_argument("--policy-overhead", type=int,
                   help="host-counted policy overhead tokens")
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=cmd_route)

    c = sub.add_parser("route-feedback", help="record closed-loop route outcome")
    c.add_argument("--route-key", required=True)
    c.add_argument("--outcome", choices=("success", "retry", "quality-fail", "error"),
                   default="success")
    c.add_argument("--turns", type=int, default=0)
    c.add_argument("--retries", type=int, default=0)
    quality_group = c.add_mutually_exclusive_group()
    quality_group.add_argument("--quality-ok", dest="quality_ok", action="store_true")
    quality_group.add_argument("--quality-fail", dest="quality_ok", action="store_false")
    c.set_defaults(quality_ok=None)
    c.add_argument("--total-tokens", type=int, default=0)
    c.add_argument("--path")
    c.add_argument("--label", default="")
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=cmd_route_feedback)

    c = sub.add_parser(
        "quality", help="experimental heuristic lint for removed safeguards",
        description="Experimental heuristic lint, not a safety gate. Flags removed "
                    "validation, error-handling, security, accessibility and test lines "
                    "that are not added back in the same file and hunk, with file:line, "
                    "a rule id and a severity (the result is the highest one). Python "
                    "--before/--after pairs are also compared by syntax tree. Prose "
                    "files are skipped. Added weakenings (verify=False, @csrf_exempt) "
                    "are not detected. CLEAN means nothing was found, not that the "
                    "change is safe.")
    c.add_argument("--diff"); c.add_argument("--before"); c.add_argument("--after")
    c.add_argument("--json", action="store_true")
    c.add_argument("--schema", type=int, choices=(1, 2), default=2,
                   help="JSON shape: 2 (tokenme.quality/2, default) or 1 (v0.x, "
                        "kept for one release)")
    c.add_argument("--fail-on", dest="fail_on", default="low",
                   choices=("info", "low", "medium", "high"),
                   help="exit 1 only when the highest severity is at least this "
                        "(default: low, any finding)")
    c.set_defaults(func=cmd_quality)

    c = sub.add_parser("audit", help="Layer-4 config audit of agent context files")
    c.add_argument("paths", nargs="*", help="files to audit (default: auto-detect)")
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=cmd_audit)

    c = sub.add_parser("checkpoint", help="generate a compaction-survival CHECKPOINT block")
    c.add_argument("--goal", required=True)
    c.add_argument("--done", nargs="*")
    c.add_argument("--files", nargs="*")
    c.add_argument("--decisions", nargs="*")
    c.add_argument("--next-step", default="")
    c.set_defaults(func=cmd_checkpoint)

    c = sub.add_parser("print-hooks",
                       help="print a hook settings snippet (never writes one)")
    c.add_argument("--host", choices=("claude-code", "codex"), default="claude-code")
    c.add_argument("--shell", choices=("bash", "powershell"),
                   default="powershell" if os.name == "nt" else "bash")
    c.add_argument("--python", metavar="PATH",
                   help="absolute interpreter path (default: this interpreter)")
    c.add_argument("--hooks-dir", metavar="DIR",
                   help="folder holding entry.py (default: this install's "
                        "tokenme/hooks/)")
    c.add_argument("--usage", action="store_true",
                   help="codex only: also record token usage on PostModelRequest")
    c.add_argument("--failure-event", action="store_true",
                   help="claude-code only: also record failed tool calls "
                        "(PostToolUseFailure; not yet verified on the pinned host)")
    c.add_argument("--policy", action="store_true",
                   help="also add SessionStart/SubagentStart entries that inject "
                        "the policy named by TOKENME_POLICY (off while it is unset)")
    c.add_argument("--continuity", action="store_true",
                   help="claude-code only: also add PreCompact and SessionStart "
                        "(compact) entries that checkpoint and restore session "
                        "facts across a compaction (off while TOKENME_CONTINUITY "
                        "is unset)")
    c.add_argument("--compress", action="store_true",
                   help="claude-code only, experimental: rewrite Bash success output "
                        "(TOKENME_COMPRESS=bash; refused until the offline gate passed)")
    c.add_argument("--compress-pre", action="store_true",
                   help="with --compress: also add a PreToolUse entry that runs plain "
                        "test runs and compiler/linter checks through a wrapper, so failing "
                        "output is compressed too (TOKENME_COMPRESS_PRE=1; never "
                        "approves a command)")
    c.add_argument("--host-version", metavar="X.Y.Z",
                   help="with --compress: the Claude Code version in use")
    c.set_defaults(func=cmd_print_hooks)

    c = sub.add_parser("unhook",
                       help="print a settings file without its TokenMe hooks "
                            "(rollback; never writes one)",
                       description="Rollback helper (docs/ROLLBACK.md): prints SETTINGS "
                                   "with every TokenMe hook handler removed. Redirect "
                                   "the output and replace the file yourself.")
    c.add_argument("settings", help="a Claude Code settings.json or Codex hooks.json")
    c.add_argument("--disable-plugin", action="store_true",
                   help="also set enabledPlugins tokenme@* to false in the copy")
    c.add_argument("--check", action="store_true",
                   help="print how many TokenMe entries are active; exit 1 when any")
    c.set_defaults(func=cmd_unhook)

    c = sub.add_parser("print-agents-md",
                       help="print an AGENTS.md policy block (never writes one)",
                       description="Opt-in fallback for hosts whose SessionStart "
                                   "context does not reach the conversation. "
                                   "Prints the block; never edits AGENTS.md.")
    c.add_argument("--policy", required=True, type=str.upper,
                   choices=_policy_ids(),
                   help="C1|C2|C3 candidates, N1|N2|N3 length-matched neutral controls")
    c.set_defaults(func=cmd_print_agents_md)

    c = sub.add_parser(
        "doctor", help="read-only check of the install and hook wiring",
        description="Read-only: checks the interpreter, TOKENME_HOME, the BPE "
                    "cache, hook configs (schema, legacy v0.1.0 entries, double "
                    "registration), other optimizers, the host version and the "
                    "ledger. Never edits a settings file. Exit 0 when nothing "
                    "FAILs, 1 on any FAIL.")
    c.add_argument("--json", action="store_true")
    c.add_argument("--bundle", action="store_true",
                   help="also write a redacted support bundle to "
                        "$TOKENME_HOME/support/ (never uploaded)")
    c.add_argument("--settings", action="append", metavar="FILE",
                   help="extra hook settings file to check (repeatable)")
    c.add_argument("--plugin-root", metavar="DIR",
                   help="a TokenMe plugin loaded with --plugin-dir")
    c.add_argument("--host-version", metavar="X.Y.Z",
                   help="Claude Code version (default: found on disk)")
    c.add_argument("--project", metavar="DIR",
                   help="project whose .claude/ settings to read (default: cwd)")
    c.set_defaults(func=cmd_doctor)

    c = sub.add_parser(
        "compress", help="compress one command's output (raw on stdin, result on stdout)",
        description="Fail-closed compressor: prints the raw bytes unchanged unless a kind "
                    "recognises the WHOLE output and every gate passes (structure, anchors, "
                    "secrets, net token win). Elided lines are recoverable with "
                    "'tokenme recall <id>'. Exit 0 either way.")
    c.add_argument("--command", default="", help="the command line that produced the output")
    c.add_argument("--exit-code", type=int, default=None,
                   help="its exit status; unknown means failure mode")
    c.add_argument("--host-event", default=None,
                   help="hook event the output came from, e.g. PostToolUse (implies exit 0 "
                        "unless the command can mask its status)")
    c.add_argument("--host-cap-chars", type=int, default=None,
                   help="host inline output cap; a longer result is not applied")
    c.add_argument("--kinds", default=None,
                   help="edit the enabled kinds, e.g. 'log,generic' or '-json' or 'all'")
    c.add_argument("--level", choices=("safe", "digest"), default=None,
                   help="digest (default; or TOKENME_COMPRESS_LEVEL) rewrites git log, grep, "
                        "ls -l, pytest, cargo test and git diff into a compact summary, "
                        "recoverable with 'tokenme recall'; safe elides proven noise only")
    c.add_argument("--input", default=None, help="read the raw output from a file, not stdin")
    c.add_argument("--no-persist", action="store_true",
                   help="never write the recall store (lossy results stay raw)")
    c.add_argument("--stats", action="store_true", help="print a JSON decision record on stderr")
    c.set_defaults(func=cmd_compress)

    c = sub.add_parser(
        "recall", help="print an output the compressor stored, byte-exact",
        description="Exit 2 for an invalid or unknown id, 3 when the stored entry fails its "
                    "sha256 check (nothing is printed).")
    c.add_argument("id", nargs="?", help="recall id: 16-64 lowercase hex characters")
    c.add_argument("--lines", metavar="A:B", help="1-based inclusive line slice")
    c.add_argument("--gc", action="store_true",
                   help="remove expired entries and stray temp files; enforce the size cap")
    c.add_argument("--purge", action="store_true", help="delete every recall entry")
    c.set_defaults(func=cmd_recall)

    c = sub.add_parser("selfcheck", help="run built-in assertions")
    c.set_defaults(func=cmd_selfcheck)

    # accept --debug after the subcommand too; SUPPRESS keeps a top-level
    # `tokenme --debug cmd` from being reset to False by the subparser
    for subparser in sub.choices.values():
        subparser.add_argument("--debug", action="store_true",
                               default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    return p


def _traceback_if(debug: bool) -> None:
    if debug:
        import traceback
        traceback.print_exc()


def _describe_oserror(exc: OSError) -> str:
    if getattr(exc, "filename", None) and exc.strerror:
        return f"{exc.filename}: {exc.strerror}"
    return str(exc) or type(exc).__name__


def _closed_stdout(exc: OSError) -> bool:
    """True if *exc* came from writing to a stdout whose reader went away.

    `tokenme report | head -1`: POSIX raises EPIPE (BrokenPipeError), Windows
    raises a bare EINVAL. On Windows the pipe itself is asked whether its
    reader is gone, so an unrelated EINVAL is still reported.
    """
    if isinstance(exc, BrokenPipeError):
        return True
    if (os.name != "nt" or getattr(exc, "filename", None)
            or exc.errno != errno.EINVAL):
        return False
    try:
        # CPython's own Win32 wrappers (_winapi), not ctypes: P0-6 forbids
        # ctypes in the runtime package
        import _winapi
        import msvcrt
        handle = msvcrt.get_osfhandle(sys.__stdout__.fileno())
        get_type = getattr(_winapi, "GetFileType", None)
        if get_type is not None and get_type(handle) != 3:   # FILE_TYPE_PIPE
            return False
        # a zero-byte write sends nothing to a live pipe and fails with
        # ERROR_BROKEN_PIPE (109) / ERROR_NO_DATA (232) once the reader closed
        _winapi.WriteFile(handle, b"")
        return False
    except OSError as probe:
        return getattr(probe, "winerror", None) in (109, 232)
    except (ValueError, AttributeError, ImportError, TypeError):
        return False


def _silence_stdout() -> None:
    # the reader is gone: drop what is still buffered so the interpreter's
    # exit flush does not print "Exception ignored ... Errno 22/32"
    try:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    except OSError:
        pass


def main(argv=None):
    """Run the CLI and return its exit code (see module docstring)."""
    _io.configure_stdio()
    args = build_parser().parse_args(argv)
    debug = args.debug or os.environ.get("TOKENME_DEBUG") == "1"
    try:
        rc = args.func(args)
        sys.stdout.flush()   # surface a closed pipe here, not at exit
    except KeyboardInterrupt:
        return 130
    except OSError as exc:
        if _closed_stdout(exc):
            _silence_stdout()
            return EXIT_OK   # downstream stopped reading: not an error
        _traceback_if(debug)
        _err(_describe_oserror(exc))
        return EXIT_USAGE
    except ValueError as exc:
        _traceback_if(debug)
        _err(str(exc) or type(exc).__name__)
        return EXIT_USAGE
    except Exception as exc:  # noqa: BLE001 - last-resort contract boundary
        # traceback first, then the documented one-line error in both modes
        _traceback_if(debug)
        hint = "" if debug else " (rerun with --debug for a traceback)"
        _err(f"internal error: {type(exc).__name__}: {exc}{hint}")
        return EXIT_INTERNAL
    return rc or EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
