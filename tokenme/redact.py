"""Shared secret detector and redactor (P3-3).

One detector for everything TokenMe persists or hands back: the recall
store's secret gate (tokenme.compress), tracker labels and metadata, the
checkpoint block and the doctor support bundle. Classes:

  url_userinfo   scheme://user:password@host
  key_value      password / passwd / secret / token / api key = value
                 (value of at least 8 characters, not a placeholder or a
                 plain dotted identifier such as self.token). The key word
                 is a whole identifier part: DB_PASSWORD, api_token,
                 token.value, accessToken and slackToken count; tiktoken,
                 tokenme, TOKENME_HOME and tokenizer do not. Neither do a
                 grep line "app/tokens.py:12:..." nor an ARN part
                 ":secret:name".
  pem            -----BEGIN ... PRIVATE KEY----- blocks
  cloud_key      AKIA/ASIA, AIza, ghp_/gho_/ghu_/ghs_/ghr_, github_pat_,
                 glpat-, xox?-, sk-/sk-ant-/sk-proj-, sk_live_/rk_live_,
                 npm_, hf_
  jwt            eyJ<b64url>.eyJ<b64url>.<b64url>
  auth_header    Authorization: [Bearer|Basic|Token|...] <credential>,
                 Proxy-Authorization, and a bare "Bearer <credential>"
                 (the credential has a digit or '+/=', or 20+ characters)
  keyed_hex      a run of at least 20 hex characters within a few
                 characters after a credential word (key, token, secret,
                 password, credential, auth, signature, bearer): hex never
                 reaches the entropy threshold (4.0 bits needs 16+ symbols)
  high_entropy   a run of at least 32 base64 or hex characters whose Shannon
                 entropy is at least 4.0 bits per character

Detection errs towards refusing: a hash or a base64 asset can be flagged,
which only costs compression (the fail-closed direction). The patterns are
written from scratch for TokenMe. Stdlib only, Python 3.8+.
"""
from __future__ import annotations

import math
import re
from typing import Iterator, List, Optional, Tuple

ENTROPY_MIN_BITS = 4.0
ENTROPY_MIN_LEN = 32
KEY_VALUE_MIN_LEN = 8
KEYED_HEX_MIN_LEN = 20

_URL_USERINFO = re.compile(
    r"(?i)\b[a-z][a-z0-9+.-]{1,15}://(?P<secret>[^\s/:@'\"<>]{1,128}:[^\s/@'\"<>]{1,256})@[^\s/@]")
_KEY_NAMES = (r"password|passwd|passphrase|pwd|secret|client[_-]?secret|token|access[_-]?token|"
              r"refresh[_-]?token|auth[_-]?token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|"
              r"secret[_-]?key")
# The key word must be a whole identifier part (TM-key-value-boundary): not
# preceded by a letter or digit ("tiktoken"), and followed by an optional
# plural s or digits, then a separator or the end ("tokenme", "TOKENME_HOME"
# and "tokenizer" are not keys). A camelCase part counts too ("slackToken"):
# a capitalised key word right after a lowercase letter or digit.
_KEY_CAMEL = (r"Password|Passwd|Passphrase|Pwd|Secret|ClientSecret|Token|AccessToken|"
              r"RefreshToken|AuthToken|ApiKey|Apikey|AccessKey|PrivateKey|SecretKey")
_KEY_VALUE = re.compile(
    r"(?:(?<![A-Za-z0-9])(?i:" + _KEY_NAMES + r")|(?<=[a-z0-9])(?:" + _KEY_CAMEL + r"))"
    r"(?i:s|\d+)?(?![A-Za-z0-9])(?:[_.-][\w.-]*)?[\"']?\s*"
    r"(?:=>|(?<![:=!<>]):(?![:=])|(?<![:=!<>])=(?![=>~]))\s*"
    r"(?:\"(?P<dq>[^\"\s]{%d,})\"|'(?P<sq>[^'\s]{%d,})'|(?P<bare>[^\s\"'&,;()\[\]{}<>]{%d,}))"
    % (KEY_VALUE_MIN_LEN, KEY_VALUE_MIN_LEN, KEY_VALUE_MIN_LEN))
_PEM = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")
_CLOUD = re.compile(
    r"(?<![A-Za-z0-9])(?:(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])"
    r"|AIza[0-9A-Za-z_-]{35}"
    r"|gh[pousr]_[A-Za-z0-9]{30,}"
    r"|github_pat_[A-Za-z0-9_]{30,}"
    r"|glpat-[A-Za-z0-9_-]{20,}"
    r"|xox[abposr]-[A-Za-z0-9-]{10,}"
    r"|sk-(?:ant-|proj-|live-)?[A-Za-z0-9_-]{24,}"
    r"|(?:sk|rk)_live_[A-Za-z0-9]{16,}"
    r"|npm_[A-Za-z0-9]{36}"
    r"|hf_[A-Za-z0-9]{30,})")
_JWT = re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
# Authorization / Proxy-Authorization header (curl -H, request dumps, HTTP
# logs); the scheme word is optional
_AUTH_HEADER = re.compile(
    r"(?i)\b(?:proxy-)?authorization[\"']?\s*[:=]\s*[\"']?"
    r"(?:(?:bearer|basic|token|digest|negotiate|apikey|key)\s+)?"
    r"(?P<secret>[^\s\"',;]{%d,})" % KEY_VALUE_MIN_LEN)
_BEARER = re.compile(r"(?i)\bbearer\s+(?P<secret>[A-Za-z0-9._~+/-]{%d,}=*)" % KEY_VALUE_MIN_LEN)
# a hex run shortly after a credential word: "deploy key 4e31...", "token: 9f2a..."
_KEYED_HEX = re.compile(
    r"(?i)(?<![A-Za-z])(?:key|keys|token|tokens|secret|secrets|passw(?:or)?d|pwd|credentials?|"
    r"auth|signature|sig|bearer|apikey)(?![A-Za-z])[^\n0-9a-fA-F]{0,24}?"
    r"(?<![0-9A-Za-z])(?P<secret>[0-9a-fA-F]{%d,})(?![0-9A-Za-z])" % KEYED_HEX_MIN_LEN)
_B64_RUN = re.compile(r"[A-Za-z0-9+/=_-]{%d,}" % ENTROPY_MIN_LEN)
_PLACEHOLDER = re.compile(r"^(?:\$\{?[\w.]+\}?|<[^>]*>|\*+|x+|X+|\.+|%\(?\w+\)?s?|\{\{.*\}\}|"
                          r"changeme|redacted|placeholder|none|null|true|false)$", re.I)
# bare values that are code, not literals: self.token, crate::x::y, a->b,
# get_api_key (an underscore name); a call is caught by the '(' after it
_CODE_VALUE = re.compile(r"^[A-Za-z_]\w*(?:(?:\.|::|->)[A-Za-z_]\w*)+(?:\.|::)?$|^[a-z]+(?:_[a-z0-9]+)+$")
# a slug whose parts are all letters or all digits: build-cache-1793639866-20124
_SLUG = re.compile(r"^(?:[A-Za-z]+|\d+)(?:[-_.](?:[A-Za-z]+|\d+))+$")
_PLACEHOLDER_PASSWORD = re.compile(r"(?i)^(?:pass(?:word|wd)?|pwd|secret|changeme|example|test|"
                                   r"user(?:name)?|\*+|x+|<[^>]*>|\$\{?\w+\}?|\.+)$")
_WORDY = re.compile(r"[a-z]{3,}")
# a grep/rg line prefix after "path:": the value starts "<line>:" or "<line>-"
_GREP_LINE = re.compile(r"^\d+[:-]")
_ARN_TAIL = re.compile(r"^[A-Za-z0-9/_+=.@-]+$")
_PATH_SEG = re.compile(r"^[a-z][a-z0-9_.-]*$")


def _entropy(s: str) -> float:
    """Shannon entropy of *s* in bits per character."""
    if not s:
        return 0.0
    counts: dict = {}
    for ch in s:
        counts[ch] = counts.get(ch, 0) + 1
    n = float(len(s))
    total = 0.0
    for c in counts.values():
        p = c / n
        total -= p * math.log2(p)
    return total


def _high_entropy_runs(text: str) -> Iterator[Tuple[int, int]]:
    for m in _B64_RUN.finditer(text):
        run = m.group(0).strip("=")
        if len(run) < ENTROPY_MIN_LEN:
            continue
        segs = run.split("/")
        if len(segs) > 1 and sum(1 for s in segs if _PATH_SEG.match(s)) * 2 >= len(segs):
            pieces = segs      # a path such as target/debug/deps/app-0123abcd: judge each part
        else:
            pieces = [run]
        for piece in pieces:
            if _SLUG.match(piece) or sum(len(w) for w in _WORDY.findall(piece)) * 10 >= len(piece) * 4:
                continue   # mostly lowercase words: an identifier, slug or path
            if (len(piece) >= ENTROPY_MIN_LEN and re.search(r"\d", piece)
                    and re.search(r"[A-Za-z]", piece) and _entropy(piece) >= ENTROPY_MIN_BITS):
                yield m.start(), m.end()
                break


def _key_value_spans(text: str) -> Iterator[Tuple[int, int]]:
    for m in _KEY_VALUE.finditer(text):
        name = "dq" if m.group("dq") is not None else ("sq" if m.group("sq") is not None else "bare")
        value = m.group(name)
        if _PLACEHOLDER.match(value):
            continue
        sep = text[m.start():m.start(name)].rstrip()[-1:]
        if _GREP_LINE.match(value) and sep == ":":
            continue  # grep/rg "app/tokens.py:12:..." is a path and a line number
        line_head = text[text.rfind("\n", 0, m.start()) + 1:m.start()]
        if (sep == ":" and line_head.endswith(":") and _ARN_TAIL.match(value)
                and re.search(r"(?<![A-Za-z0-9])arn:aws[a-z-]*:", line_head)):
            continue  # an ARN part "...:secret:prod-db-AbCdEf" names a resource
        if name == "bare" and (_CODE_VALUE.match(value) or text[m.end(name):m.end(name) + 1] == "("):
            continue  # token = self.token, password=get_password()
        yield m.start(name), m.end(name)


def _auth_spans(text: str) -> Iterator[Tuple[int, int]]:
    for m in _AUTH_HEADER.finditer(text):
        value = m.group("secret")
        if not _PLACEHOLDER.match(value) and not _PLACEHOLDER_PASSWORD.match(value):
            yield m.start("secret"), m.end("secret")
    for m in _BEARER.finditer(text):
        value = m.group("secret")
        # "Bearer authentication" is prose; a credential has a digit, '+/='
        # or is long
        if _PLACEHOLDER.match(value) or not (re.search(r"[\d+/=]", value) or len(value) >= 20):
            continue
        yield m.start("secret"), m.end("secret")


def find(text) -> List[Tuple[str, int, int]]:
    """[(class, start, end)] of every secret-shaped span in *text*, in order."""
    if not isinstance(text, str) or not text:
        return []
    out: List[Tuple[str, int, int]] = []
    for m in _URL_USERINFO.finditer(text):
        password = m.group("secret").split(":", 1)[1]
        if not _PLACEHOLDER_PASSWORD.match(password):   # postgresql://user:password@host
            out.append(("url_userinfo", m.start("secret"), m.end("secret")))
    for a, b in _key_value_spans(text):
        out.append(("key_value", a, b))
    for m in _PEM.finditer(text):
        out.append(("pem", m.start(), m.end()))
    for m in _CLOUD.finditer(text):
        out.append(("cloud_key", m.start(), m.end()))
    for m in _JWT.finditer(text):
        out.append(("jwt", m.start(), m.end()))
    for a, b in _auth_spans(text):
        out.append(("auth_header", a, b))
    for m in _KEYED_HEX.finditer(text):
        out.append(("keyed_hex", m.start("secret"), m.end("secret")))
    for a, b in _high_entropy_runs(text):
        out.append(("high_entropy", a, b))
    out.sort(key=lambda t: (t[1], -t[2]))
    return out


def first_kind(text) -> Optional[str]:
    """The class of the first secret found in *text*, or None."""
    hits = find(text)
    return hits[0][0] if hits else None


def has_secret(text) -> bool:
    return bool(find(text))


def scrub(text, repl: str = "<redacted:%s>") -> str:
    """*text* with every secret-shaped span replaced by '<redacted:class>'.
    A PEM header also redacts the rest of its block up to the END line."""
    if not isinstance(text, str) or not text:
        return text
    hits = find(text)
    if not hits:
        return text
    pieces: List[str] = []
    pos = 0
    for cls, a, b in hits:
        if a < pos:
            continue  # overlaps a span already replaced
        if cls == "pem":
            end = text.find("-----END", b)
            if end != -1:
                close = text.find("-----", end + 8)
                b = close + 5 if close != -1 else len(text)
            else:
                b = len(text)
        pieces.append(text[pos:a])
        pieces.append(repl % cls if "%s" in repl else repl)
        pos = b
    pieces.append(text[pos:])
    return "".join(pieces)


def scrub_obj(obj, _depth: int = 0):
    """Deep copy of a JSON-shaped *obj* with every string scrubbed."""
    if _depth > 20:
        return obj
    if isinstance(obj, str):
        return scrub(obj)
    if isinstance(obj, dict):
        return {(scrub(k) if isinstance(k, str) else k): scrub_obj(v, _depth + 1)
                for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [scrub_obj(v, _depth + 1) for v in obj]
    return obj
