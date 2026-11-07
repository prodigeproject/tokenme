"""Token estimation.

Two backends:
  1. tiktoken  - uses tiktoken (o200k_base or cl100k_base) if installed AND
                 its BPE file is already in tiktoken's cache; TokenMe never
                 lets tiktoken download one (TM-32).
                 Labelled "tiktoken:<encoding>" — model-specific, NOT "exact",
                 because Claude and other providers use proprietary tokenizers
                 that are not identical to any public tiktoken encoding.
  2. heuristic - stdlib only. Labelled "~est". heuristic_tokens_calibrated()
                 is a per-class linear model (prose, code, log, json) fitted
                 against o200k_base on tests/fixtures/tokcal/ by
                 benchmark/calibration/calibrate.py; its held-out error band
                 is in docs/measurement.md (P1-5). It estimates o200k_base,
                 not any provider's billed tokens.

The encoding follows the model name through an anchored table (TM-18); the
default, also for count(), is o200k_base unless TOKENME_ENCODING names
another. Special-token text such as '<|endoftext|>' is counted as plain text.

count() returns (tokens, method) so every consumer can label or check precision.
is_estimate(method) -> True unless tiktoken-, 'given'- or 'provider'-labelled.
"""
from __future__ import annotations

import re
import sys

_ENCODINGS: dict = {}   # cache: enc_name -> encoder object
_TRIED: set = set()
_NOTICE = {"shown": False, "quiet": False}

_CHARS_PER_TOKEN = 4.0
_WORD_RE = re.compile(r"\w+|[^\w\s]")

DEFAULT_ENCODING = "o200k_base"
ENCODING_ENV = "TOKENME_ENCODING"

# Model name -> encoding, first match wins (TM-18). Patterns are anchored at
# the start of the lower-cased name after any "<provider>/" prefix, so a
# name that merely contains "o1" (say "hello1") does not match.
_MODEL_TABLE = (
    (re.compile(r"^(?:chatgpt-)?gpt-4o"), "o200k_base"),
    (re.compile(r"^gpt-4\.[15](?![0-9])"), "o200k_base"),
    (re.compile(r"^gpt-5"), "o200k_base"),
    (re.compile(r"^o[134](?:-|$)"), "o200k_base"),
    (re.compile(r"^(?:gpt-[0-9.]+-)?codex"), "o200k_base"),
    (re.compile(r"^gpt-oss"), "o200k_base"),
    (re.compile(r"^gpt-3\.?5"), "cl100k_base"),
    (re.compile(r"^gpt-4(?:-|$)"), "cl100k_base"),
    (re.compile(r"^text-embedding-(?:3|ada-002)"), "cl100k_base"),
)

# tiktoken's cache key for each encoding we use (see _bpe_cache_path)
_BPE_URLS = {
    "cl100k_base": "https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken",
    "o200k_base": "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken",
}
# tiktoken's published SHA-256 of each BPE file. tiktoken deletes and
# re-downloads a cached file that does not match, so TokenMe checks it first.
_BPE_SHA256 = {
    "cl100k_base": "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7",
    "o200k_base": "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d",
}


def default_encoding() -> str:
    """TOKENME_ENCODING if set, else o200k_base."""
    import os
    return (os.environ.get(ENCODING_ENV) or "").strip() or DEFAULT_ENCODING


def _model_encoding(model: str | None) -> str | None:
    """The encoding the anchored table gives *model*, or None (no match)."""
    if not model:
        return None
    m = str(model).strip().lower().rsplit("/", 1)[-1]
    for rx, enc in _MODEL_TABLE:
        if rx.match(m):
            return enc
    return None


def _enc_for_model(model: str | None) -> str:
    """Encoding name for a model string; unmatched names get the default."""
    return _model_encoding(model) or default_encoding()


def _bpe_cache_path(enc_name: str) -> str | None:
    """Where tiktoken keeps the BPE file for *enc_name*, or None.

    Follows tiktoken's documented cache lookup: TIKTOKEN_CACHE_DIR, then
    DATA_GYM_CACHE_DIR, then <tmp>/data-gym-cache, keyed by the SHA-1 of the
    blob URL. An empty TIKTOKEN_CACHE_DIR disables tiktoken's cache (every
    load would download), so it maps to None. The URL is only a cache key;
    TokenMe never fetches it.
    """
    url = _BPE_URLS.get(enc_name)
    if url is None:
        return None
    import os
    if "TIKTOKEN_CACHE_DIR" in os.environ:
        cache_dir = os.environ["TIKTOKEN_CACHE_DIR"]
    elif "DATA_GYM_CACHE_DIR" in os.environ:
        cache_dir = os.environ["DATA_GYM_CACHE_DIR"]
    else:
        import tempfile
        cache_dir = os.path.join(tempfile.gettempdir(), "data-gym-cache")
    if not cache_dir:
        return None
    import hashlib
    return os.path.join(cache_dir, hashlib.sha1(url.encode()).hexdigest())


def _bpe_cache_ok(path: str, enc_name: str) -> bool:
    """True if the cached BPE file at *path* has tiktoken's expected hash."""
    want = _BPE_SHA256.get(enc_name)
    if want is None:
        return False
    import hashlib
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
    except OSError:
        return False
    return h.hexdigest() == want


def _load(enc_name: str):
    """Cache-only tiktoken load (TM-32): never triggers a BPE download.

    tiktoken.get_encoding() fetches the BPE file over the network on a cold
    cache. TokenMe only calls it when that file is already cached with
    tiktoken's expected SHA-256 (a corrupt file would be deleted and fetched
    again), and otherwise falls back to the '~est' heuristic. Pre-fetch once, outside
    TokenMe, to get tiktoken counts (docs/LOCAL_DATA.md).
    """
    if enc_name in _ENCODINGS:
        return _ENCODINGS[enc_name]
    if enc_name in _TRIED:
        return None
    _TRIED.add(enc_name)
    _ENCODINGS[enc_name] = None
    try:
        import os
        if enc_name not in _BPE_URLS:
            _notice_unknown(enc_name)
            return None
        cached = _bpe_cache_path(enc_name)
        if cached is None or not os.path.isfile(cached) \
                or not _bpe_cache_ok(cached, enc_name):
            _notice_uncached(enc_name)
            return None
        import tiktoken  # type: ignore
        _ENCODINGS[enc_name] = tiktoken.get_encoding(enc_name)
    except Exception:
        _ENCODINGS[enc_name] = None
    return _ENCODINGS[enc_name]


def _tiktoken_installed() -> bool:
    # a path scan, not an import or importlib (P0-6 import allowlist)
    if sys.modules.get("tiktoken") is not None:
        return True
    import os
    return any(isinstance(p, str) and p and os.path.isdir(os.path.join(p, "tiktoken"))
               for p in sys.path)


def quiet_notice() -> None:
    """Suppress the uncached-BPE notice (hooks print nothing, P0-5)."""
    _NOTICE["quiet"] = True


def _notice_uncached(enc_name: str) -> None:
    """One line on stderr, once per process, when tiktoken is installed but
    *enc_name*'s BPE file is not cached: counts fall back to '~est' (TM-32)."""
    if _NOTICE["shown"] or _NOTICE["quiet"] or not _tiktoken_installed():
        return
    _NOTICE["shown"] = True
    try:
        sys.stderr.write(
            "tokenme: tiktoken is installed but the %s BPE file is not cached; "
            "counting with '~est'. TokenMe never downloads it (docs/LOCAL_DATA.md).\n"
            % enc_name)
    except Exception:
        pass


def _notice_unknown(enc_name: str) -> None:
    """One line on stderr, once per process, when *enc_name* (usually from
    TOKENME_ENCODING) is not an encoding TokenMe knows: counts use '~est'."""
    if _NOTICE["shown"] or _NOTICE["quiet"]:
        return
    _NOTICE["shown"] = True
    try:
        sys.stderr.write(
            "tokenme: unknown encoding %r (%s); known: %s. Counting with '~est'.\n"
            % (enc_name, ENCODING_ENV, ", ".join(sorted(_BPE_URLS))))
    except Exception:
        pass


def heuristic_tokens(text: str) -> int:
    """Legacy uncalibrated estimate (v0.1.0): blends a chars/token and a
    token-piece count. Kept for compatibility; count() now falls back to
    heuristic_tokens_calibrated(), whose error band is measured."""
    if not text:
        return 0
    char_est = len(text) / _CHARS_PER_TOKEN
    pieces = _WORD_RE.findall(text)
    piece_est = sum(1 + (len(p) - 1) // 6 for p in pieces)
    return max(1, round((char_est + piece_est) / 2))


# --- calibrated heuristic (P1-5) --------------------------------------------
KINDS = ("prose", "code", "log", "json")
_ALPHA_RE = re.compile(r"[A-Za-z]+")
_LONG_ALPHA_RE = re.compile(r"[A-Za-z]{7,}")
_DIGIT_RE = re.compile(r"[0-9]+")
_PUNCT_RE = re.compile(r"[^\w\s]+")
_INDENT_RE = re.compile(r"[ \t]{2,}")

# BEGIN tokcal (generated by benchmark/calibration/calibrate.py; do not edit)
# Fitted on tests/fixtures/tokcal/fit.jsonl against o200k_base; held-out
# accuracy in benchmark/calibration/heuristic_vs_o200k.json.
_TOKCAL_FEATURES = ("w", "lw", "d", "pc", "pr", "nl", "ind")
_TOKCAL = {
    "prose": {"coef": (1.001946, -0.002244, 1.346964, 0.187967, 0.803058, 0.593379, 1.198372), "lower": 0.925},
    "code": {"coef": (1.120635, 0.053134, 1.467027, 0.268077, 0.39181, 0.471911, 0.603292), "lower": 0.932},
    "log": {"coef": (1.102762, 0.018357, 1.458478, 0.325643, 0.229241, 0.184198, 1.908007), "lower": 0.904},
    "json": {"coef": (0.775837, 0.205355, 1.19722, 0.117392, 0.991084, -1.275654, 2.197158), "lower": 0.847},
    "mixed": {"coef": (1.056, 0.030923, 1.384802, 0.162609, 0.602426, 0.291377, 1.250866), "lower": 0.851},
}
# END tokcal


def _features(text: str) -> dict:
    """Counts the calibrated model is linear in. Shared with calibrate.py.

    w words, lw letters past the 6th in long words, d digit groups of 3,
    pc/pr punctuation chars/runs, nl newlines, ind runs of 2+ blanks,
    na non-ASCII chars.
    """
    puncts = _PUNCT_RE.findall(text)
    return {"w": len(_ALPHA_RE.findall(text)),
            "lw": sum(len(x) - 6 for x in _LONG_ALPHA_RE.findall(text)),
            "d": sum((len(x) + 2) // 3 for x in _DIGIT_RE.findall(text)),
            "pc": sum(map(len, puncts)), "pr": len(puncts),
            "nl": text.count("\n"),
            "ind": len(_INDENT_RE.findall(text)),
            "na": len(text) - len(text.encode("ascii", "ignore"))}


_LOG_LINE_RE = re.compile(
    r"^\s*(?:\d{4}-\d\d-\d\d[T ]\d|\[?\d\d:\d\d:\d\d|#\d+ \[|"
    r"(?:INFO|WARN|WARNING|ERROR|DEBUG|TRACE|FATAL)\b|test \S+ \.\.\. |"
    r"\S+\.py::|E {2,}|npm (?:ERR|WARN)|Traceback|File \")|"
    r"\b(?:PASSED|FAILED|ok|FAIL)\s*(?:\[\s*\d+%\])?$|"
    r"^[-dlrwx]{10} ")
_CODE_LINE_RE = re.compile(
    r"^\s*(?:def |class |import |from \S+ import |return\b|if .*:$|for .*:$|"
    r"elif |else:|try:|except\b|with |@\w|function |const |let |var |"
    r"public |private |#include|fn |pub |[+-]{3} |@@ )|[;{}]\s*$|^\s{4,}\S")


def guess_kind(text: str | None) -> str:
    """Cheap content class of *text*: json, log, code or prose."""
    head = (text or "")[:4000]
    s = head.lstrip()
    if s[:1] in ("{", "[") and '":' in head:
        return "json"
    lines = [ln for ln in head.split("\n") if ln.strip()] or [""]
    n = len(lines)
    if sum(1 for ln in lines if _LOG_LINE_RE.search(ln)) * 3 >= n:
        return "log"
    if sum(1 for ln in lines if _CODE_LINE_RE.search(ln)) * 3 >= n:
        return "code"
    return "prose"


def _calibrated(text: str, kind: str | None):
    """(estimate, lower-bound factor) for *text* under class *kind*."""
    row = _TOKCAL.get(kind or "mixed") or _TOKCAL["mixed"]
    f = _features(text)
    est = sum(c * f[name] for name, c in zip(_TOKCAL_FEATURES, row["coef"]))
    return est, row["lower"]


def heuristic_tokens_calibrated(text: str | None, kind: str | None = None) -> int:
    """Calibrated stdlib estimate of the o200k_base count of *text*.

    *kind* is prose, code, log or json; None or an unknown class uses the
    model fitted on all classes together. Held-out accuracy per class:
    docs/measurement.md. Still '~est': an estimate, not a tokenizer.
    """
    if not text:
        return 0
    est, _ = _calibrated(text, kind)
    return max(1, int(round(est)))


def heuristic_tokens_lower(text: str | None, kind: str | None = None) -> int:
    """Conservative lower bound on the o200k_base count of *text*.

    The calibrated estimate times the smallest true/estimate ratio seen on
    the fitting set for *kind*. A gate that must not over-claim (P3-5) uses
    this; held-out coverage is reported in docs/measurement.md.
    """
    if not text:
        return 0
    est, lower = _calibrated(text, kind)
    return max(1, int(est * lower))


def _encode_len(enc, text: str) -> int:
    # disallowed_special=(): '<|endoftext|>' in user text is text, not an
    # error that silently drops the count to '~est' (TM-18)
    return len(enc.encode(text, disallowed_special=()))


def count_with_encoding(
    text: str | None,
    enc_name: str,
    force_heuristic: bool = False,
    kind: str | None = None,
) -> tuple[int, str]:
    """(tokens, method) with the named tiktoken encoding if its BPE is cached;
    otherwise the calibrated '~est' heuristic for *kind*."""
    if text is None:
        return 0, "~est"
    if not force_heuristic:
        enc = _load(enc_name)
        if enc is not None:
            try:
                return _encode_len(enc, text), "tiktoken:%s" % enc_name
            except Exception:
                pass
    return heuristic_tokens_calibrated(text, kind), "~est"


def count(text: str | None, force_heuristic: bool = False) -> tuple[int, str]:
    """Return (tokens, method) with the default encoding (o200k_base, or
    TOKENME_ENCODING). method is '~est' or 'tiktoken:<enc>' — never 'exact'."""
    return count_with_encoding(text, default_encoding(), force_heuristic)


def count_for_model(
    text: str | None,
    model: str | None = None,
    force_heuristic: bool = False,
) -> tuple[int, str]:
    """Count tokens using the best-fit encoding for a named model.
    Falls back to the calibrated heuristic if tiktoken or its BPE is absent."""
    return count_with_encoding(text, _enc_for_model(model), force_heuristic)


def count_n(text: str | None, force_heuristic: bool = False) -> int:
    return count(text, force_heuristic)[0]


def is_estimate(method: str | None) -> bool:
    """True if the method is a heuristic estimate.

    Not estimates: 'tiktoken:<enc>' counts, 'given' (caller-supplied counts)
    and 'provider' / 'provider:<src>' (provider-reported telemetry).
    """
    if not method:
        return True
    if method == "given" or method == "provider":
        return False
    return not method.startswith(("tiktoken:", "provider:"))
