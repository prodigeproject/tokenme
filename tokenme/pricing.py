"""Dated, cache-aware price table (P1-4).

tokenme/data/price_table.json holds one row per (model, effective_date) with
USD per million tokens for input, cached_input (cache reads), cache_write_5m,
cache_write_1h and output, plus the source_url it came from and a
verification note. cost(usage, model, date) returns (usd or None,
price_source). An unknown model, or usage whose components do not add up,
gives None and a price_source that says why: TokenMe never prints a made-up
price. Every dollar figure is a price-sheet estimate, not an invoice.

Usage shapes accepted by billable():
  - a Claude transcript ledger (provider.parse_claude_transcript_ledger, or
    one of its by_model / main / subagent entries): input_tokens is the
    uncached part when cache_read_input_tokens is present;
  - a Codex ledger (provider.parse_codex_jsonl_ledger): input_tokens
    includes cached_input_tokens and cache_write_input_tokens.

Stdlib only; no network. Updating prices means editing the JSON with a new
dated row, never changing an old one.
"""
from __future__ import annotations

import datetime as _dt
import json
import os

TABLE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "data", "price_table.json")
FIELDS = ("model", "effective_date", "source_url", "input", "cached_input",
          "cache_write_5m", "cache_write_1h", "output")
RATE_FIELDS = ("input", "cached_input", "cache_write_5m", "cache_write_1h", "output")
UNKNOWN = "unknown"

_cache: dict = {}


def load_table(path: str | None = None) -> list:
    """The price rows (cached per path). Raises ValueError on a bad table."""
    path = path or TABLE_PATH
    if path not in _cache:
        with open(path, "rb") as f:
            doc = json.loads(f.read().decode("utf-8-sig"))
        rows = doc.get("prices") if isinstance(doc, dict) else None
        if not isinstance(rows, list):
            raise ValueError(f"{path}: no 'prices' list")
        _cache[path] = rows
    return _cache[path]


def validate_row(row) -> list:
    """Problems with one price row (empty when it is valid)."""
    if not isinstance(row, dict):
        return ["row is not an object"]
    bad = [f"missing {f}" for f in FIELDS if f not in row]
    for f in RATE_FIELDS:
        v = row.get(f)
        if f in row and (isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0):
            bad.append(f"{f} is not a non-negative number")
    try:
        _dt.date.fromisoformat(str(row.get("effective_date")))
    except ValueError:
        bad.append("effective_date is not an ISO date")
    if not str(row.get("model") or "").strip():
        bad.append("model is empty")
    return bad


def normalize_model(model) -> str:
    """Lower-case id without a context suffix like '[1m]' or a provider prefix."""
    m = str(model or "").strip().lower()
    if "[" in m:
        m = m.split("[", 1)[0]
    if "/" in m:
        m = m.rsplit("/", 1)[1]
    return m


def _as_date(date) -> _dt.date:
    if date is None:
        return _dt.date.today()
    if isinstance(date, _dt.datetime):
        return date.date()
    if isinstance(date, _dt.date):
        return date
    return _dt.date.fromisoformat(str(date)[:10])


def lookup(model, date=None, table: list | None = None):
    """(row, note) for *model* on *date*, or (None, reason).

    Matches the exact id, else the longest table id that *model* extends with
    '-' (a dated snapshot such as claude-haiku-4-5-20251001). Uses the latest
    row whose effective_date is on or before *date*; usage older than every
    row uses the earliest row and says so in the note.
    """
    rows = load_table() if table is None else table
    want = normalize_model(model)
    if not want:
        return None, "no model"
    ids = {normalize_model(r.get("model")) for r in rows if isinstance(r, dict)}
    match = want if want in ids else None
    if match is None:
        cands = [i for i in ids if i and want.startswith(i + "-")]
        match = max(cands, key=len) if cands else None
    if match is None:
        return None, f"model {want!r} not in price table"
    day = _as_date(date)
    mine = sorted((r for r in rows if isinstance(r, dict)
                   and normalize_model(r.get("model")) == match),
                  key=lambda r: str(r.get("effective_date")))
    before = [r for r in mine if _as_date(r.get("effective_date")) <= day]
    if before:
        return before[-1], ""
    return mine[0], f"usage {day.isoformat()} predates the price row"


def _int(usage: dict, key: str) -> int | None:
    v = usage.get(key)
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        return None
    return v


def billable(usage) -> dict | None:
    """Token counts per price column, or None when they cannot be derived."""
    if not isinstance(usage, dict):
        return None
    if "cache_read_input_tokens" in usage or "cache_creation_5m_input_tokens" in usage:
        # Claude: input_tokens is already the uncached part (in a ledger's
        # flat view the uncached part is anthropic_input_tokens)
        uncached = _int(usage, "anthropic_input_tokens")
        if uncached is None:
            uncached = _int(usage, "input_tokens")
        parts = {"input": uncached,
                 "cached_input": _int(usage, "cache_read_input_tokens"),
                 "cache_write_5m": _int(usage, "cache_creation_5m_input_tokens"),
                 "cache_write_1h": _int(usage, "cache_creation_1h_input_tokens"),
                 "output": _int(usage, "output_tokens")}
        if parts["cache_write_5m"] is None and parts["cache_write_1h"] is None:
            parts["cache_write_5m"] = _int(usage, "cache_creation_input_tokens")
            parts["cache_write_1h"] = 0
        if any(v is None for v in parts.values()):
            return None
        return parts
    inp, cached = _int(usage, "input_tokens"), _int(usage, "cached_input_tokens")
    write, out = _int(usage, "cache_write_input_tokens"), _int(usage, "output_tokens")
    if inp is None or out is None:
        return None
    cached, write = cached or 0, write or 0
    if cached + write > inp:
        return None          # inconsistent: components exceed the whole
    # Codex: cached and cache-write input are components of input_tokens
    return {"input": inp - cached - write, "cached_input": cached,
            "cache_write_5m": write, "cache_write_1h": 0, "output": out}


def cost(usage, model, date=None, table: list | None = None):
    """(usd or None, price_source) for one usage block of one model."""
    parts = billable(usage)
    if parts is None:
        return None, UNKNOWN + " (usage components missing or inconsistent)"
    row, note = lookup(model, date, table)
    if row is None:
        if not any(parts.values()):
            return 0.0, "no billable tokens"
        return None, UNKNOWN + f" ({note})"
    usd = sum(parts[f] * float(row[f]) for f in RATE_FIELDS) / 1_000_000
    src = f"price_table:{row['model']}@{row['effective_date']}"
    if "NEEDS OWNER VERIFICATION" in str(row.get("verification", "")):
        src += " (unverified)"
    if note:
        src += f" ({note})"
    return usd, src


def ledger_cost(ledger: dict, date=None, table: list | None = None):
    """(usd or None, sources, unknown models) over a Claude ledger's by_model."""
    total, sources, unknown = 0.0, [], []
    for model, usage in sorted((ledger.get("by_model") or {}).items()):
        usd, src = cost(usage, model, date, table)
        if usd is None:
            unknown.append(model)
        else:
            total += usd
        if src not in sources:
            sources.append(src)
    return (None if unknown else total), sources, unknown
