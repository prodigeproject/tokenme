"""Deterministic, feedback-aware routing for TokenMe reference modules.

The router is deliberately conservative: it never removes the core safety
contract, and it only loads the tool-output module when the task contains an
explicit inspection/execution/output signal.  A coding task by itself is not
enough to pay for layer 3.

Default routing uses generic, structural signals only (P1-6). Router v4's
benchmark-tuned task modes are reproducible behind
TOKENME_EXPERIMENTAL_TASK_MODES=1 (see tokenme/_experimental.py).
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Iterable


ROUTER_VERSION = "5"
MODULES = {
    1: "layer1-prose",
    2: "layer2-code",
    3: "layer3-tools",
    4: "layer4-context",
}
TASK_MODES = ("normal", "prose-only", "tool-heavy", "minimal-code")

# Router v5 (P1-6, TM-04, TM-29). Keep these patterns narrow and generic:
# generic words such as ``file`` and ``repo`` are common in every coding ticket
# and are not evidence that a tool-output policy will pay for itself, and no
# default pattern may quote a benchmark ticket (bench/lint_overlap.py checks
# this). Router v4's ticket-literal tool-heavy and minimal-code modes live in
# tokenme/_experimental.py behind TOKENME_EXPERIMENTAL_TASK_MODES=1.
#
# Verb lists cover English plus Indonesian, Spanish, Portuguese, German and
# French; matching is on lowercased text, and \b is Unicode-aware.
_CODE = re.compile(
    r"\b(?:implement\w*|code|fix|bug|refactor\w*|function|class|api|component|tests?|"
    r"patch|security|auth|parse|sql|typescript|javascript|python|react|"
    # id
    r"perbaiki|memperbaiki|fungsi|kelas|tes|uji|refaktor\w*|"
    # es / pt
    r"corrig\w*|corrij\w*|arregl\w*|conserte|consertar|funci[oó]n|fun[cç][aã]o|"
    r"prueba|pruebas|teste|testes|refator\w*|"
    # de / fr
    r"behebe\w*|korrigier\w*|funktion|impl[eé]ment\w*|fonction|refactoris\w*)\b"
)
_TOOL_ACTION = re.compile(
    r"\b(inspect|search|grep|find|diff|log|stdout|stderr|build|"
    r"command|shell|terminal|pytest|npm|cargo|git|test output|listing|trace)\b"
)
_PROSE = re.compile(
    r"\b(?:explain|summarize|summarise|summary|rewrite|document|prose|answer|describe|"
    r"clarify|translate|draft|write up|"
    r"jelaskan|ringkas\w*|uraikan|"
    r"explica|explicar|explique|expliquer|describ[ae]|descreva|resum\w*|"
    r"erkl[äa]re\w*|beschreib\w*|zusammenfass\w*|d[ée]cri\w*|r[ée]sum\w*|r[ée]dige\w*)\b"
)
# A read-only deliverable is recognised from its structure, not its wording:
# a "change no files" clause or a summary/report request, with no
# implementation verb outside a negation and no noisy-tool signal. In
# English the negated edit must name files/code/anything (or have no
# object): "do not change the public API" is a constraint on an edit, not a
# read-only task.
_NEGATED = re.compile(
    r"\b(?:do not|don't|dont|never|without) (?:modify\w*|change\w*|edit\w*|touch\w*|"
    r"add|create|fix|patch)\b|"
    r"\b(?:jangan|tanpa) (?:tambah\w*|menambah\w*|perbaiki|memperbaiki)\b"
)
_READ_ONLY = re.compile(
    r"\b(?:(?:do not|don't|dont|never) (?:modify|change|edit|touch) (?:any |the |a |these |"
    r"those |this |that )?(?:files?|fixtures?|code|anything|repo\w*|workspace|source\w*)\b|"
    r"without (?:modifying|changing|editing|touching)\b|"
    r"leave (?:\w+ ){0,3}(?:untouched|as it is|unchanged)|read-only|"
    r"(?:jangan|tanpa|tidak boleh) (?:meng?ubah|ubah|edit|mengedit|sentuh|menyentuh)|"
    r"(?:no|sin) (?:modifiques|modificar|modifique|cambies|cambiar|edites|editar|toques|tocar)|"
    r"(?:não|nao|sem) (?:modifique|modificar|altere|alterar|edite|editar|mude|mudar)|"
    r"ohne\b[^.;]{0,40}?\bzu (?:ändern|verändern|bearbeiten)|"
    r"nicht (?:ändern|verändern|bearbeiten)|keine (?:änderungen|dateien ändern)|"
    r"ne (?:modifiez|modifie|changez|change|touchez|touche) pas|"
    r"sans (?:modifier|changer|toucher|éditer))"
)
_DELIVERABLE = re.compile(
    r"\b(?:summar(?:y|ize|ise)|report|overview|status update|"
    r"ringkas\w*|laporan|resumen|resum[eo]|informe|relat[oó]rio|"
    r"zusammenfassung|bericht|rapport|r[ée]sum[ée])\b"
)
_IMPLEMENTATION = re.compile(
    r"\b(?:implement\w*|fix|refactor\w*|add|modify|change|create|patch|rename|"
    r"write (?:the |a |an )?(?:function|file|code|migration|test)|"
    r"perbaiki|memperbaiki|tambahkan|ubah|ganti|terapkan|"
    r"corrig\w*|corrij\w*|arregl\w*|añad\w*|agreg\w*|modific\w*|cambi\w*|"
    r"adicione|adicionar|altere|alterar|crie|criar|"
    r"behebe\w*|füge\w*|hinzufüg\w*|änder\w*|erstell\w*|"
    r"impl[eé]ment\w*|ajout\w*|modifi\w*|cr[ée]e[rz]?)\b"
)
_CONTEXT = re.compile(
    r"\b(context|compact|compaction|checkpoint|memory|audit|instructions|"
    r"skill|prompt|handoff|resume)\b"
)
_NOISY_TOOL = re.compile(
    r"\b(diff|log|stdout|stderr|test output|cargo test|pytest|npm test|"
    r"listing|grep|trace|verbose|stack trace)\b"
)
# Structural code signals: a source-file path, or a backticked identifier
# that looks like code (call parens, snake_case, a dotted name).
_PATH = re.compile(r"[\w./\\-]*\w\.[a-z][a-z0-9]{0,4}\b")
_CODE_PATH = re.compile(
    r"\.(?:py|pyi|js|jsx|mjs|ts|tsx|go|rs|java|kt|rb|php|c|cc|cpp|h|hpp|cs|swift|"
    r"scala|sh|ps1|sql|vue|svelte)$"
)
_CODE_SPAN = re.compile(r"`[a-z_][\w.]*(?:\(\))?`")
# A destructive, security or accessibility term forces the expanded summary.
# A bare "token" does not (token counting is this tool's job); it counts only
# next to an auth/secret/credential/session word, or as a named credential
# ("access token", "API token", "personal access token") (TM-29).
_HIGH_STAKES = re.compile(
    r"\b(?:security|secure|securely|auth|authn|authz|authenticat\w*|authoriz\w*|"
    r"oauth|jwt|secrets?|passwords?|passwd|credentials?|permissions?|privilege\w*|"
    r"traversal|delete\w*|deletion|drop|drops|dropping|truncate\w*|wipe\w*|purge\w*|"
    r"destroy\w*|rm -rf|force[- ]push\w*|migration\w*|accessib\w*|aria|a11y|hmac|"
    r"\w*crypt\w*|unsafe|irreversib\w*|vulnerab\w*|exploit\w*|injection|xss|csrf|"
    r"production|redact\w*|sanitiz\w*|api[- ]?keys?|private[- ]keys?|ssh[- ]keys?|"
    r"signing[- ]keys?|certificates?|tls|ssl|cookies?|"
    r"(?:access|api|refresh|bearer|id|csrf|personal access|github|gitlab|npm|pypi|"
    r"deploy|session)[- _]?tokens?|"
    # id
    r"hapus|menghapus|dihapus|keamanan|kata sandi|sandi|rahasia|kredensial|"
    r"hak akses|produksi|migrasi|enkripsi|dekripsi|otentikasi|autentikasi|"
    r"kerentanan|timpa|menimpa|"
    # es
    r"borrar|borra|borre|eliminar|elimina|elimine|seguridad|contraseñas?|"
    r"credencial\w*|secretos?|permisos?|producci[oó]n|migraci[oó]n|cifrad\w*|"
    r"autenticaci[oó]n|vulnerabilidad\w*|sobrescrib\w*|"
    # pt
    r"apagar|apague|excluir|exclua|deletar|remover|remova\w*|"
    r"seguran[cç]a|senhas?|segredos?|"
    r"permiss[oõ]\w*|produ[cç][aã]o|migra[cç][aã]o|criptograf\w*|"
    r"autentica[cç][aã]o|sobrescrev\w*|"
    # de
    r"l[öo]sch\w*|entfern\w*|sicherheit\w*|passw[öo]rt\w*|kennw[öo]rt\w*|"
    r"zugangsdaten|"
    r"geheimnis\w*|berechtigung\w*|produktion\w*|verschl[üu]ssel\w*|"
    r"authentifizier\w*|[üu]berschreib\w*|"
    # fr
    r"supprim\w*|effac\w*|s[ée]curit[ée]|mots? de passe|identifiants|autorisations?|"
    r"chiffr\w*|authentifi\w*|[ée]cras\w*|vuln[ée]rab\w*)\b"
)
_TOKEN = re.compile(r"\btokens?\b")
_TOKEN_CONTEXT = re.compile(
    r"\b(?:auth\w*|oauth|bearer|secrets?|credentials?|sessions?|leak\w*|revok\w*|"
    r"keychain|vault)\b")


def experimental_task_modes() -> bool:
    """True when TOKENME_EXPERIMENTAL_TASK_MODES=1 selects router v4 behaviour."""
    from . import _experimental
    return _experimental.enabled()


def is_high_stakes(text: str) -> bool:
    """Destructive, security or accessibility work, in any supported language."""
    lower = (text or "").lower()
    if _HIGH_STAKES.search(lower):
        return True
    return bool(_TOKEN.search(lower) and _TOKEN_CONTEXT.search(lower))


def _classify(lower: str) -> dict:
    """Default (router v5) scoring and task-mode selection."""
    # File names are a structural signal, not words: "api.md" is a document,
    # not an API task, and "upload.py" is code in any language.
    words = _PATH.sub(" ", lower)
    code_paths = sum(1 for m in _PATH.finditer(lower) if _CODE_PATH.search(m.group(0)))
    scores = {
        1: len(_PROSE.findall(words)),
        2: len(_CODE.findall(words)) + code_paths + len(_CODE_SPAN.findall(lower)),
        3: len(_TOOL_ACTION.findall(words)),
        4: len(_CONTEXT.findall(words)),
    }
    noisy_tool = bool(_NOISY_TOOL.search(words))
    layers = [layer for layer, score in scores.items() if score]
    if not layers:
        layers = [1]
    # A read-only report request often names domain words such as "API" or
    # "security"; those describe the subject, not a request for code or noisy
    # command output. Suppress the code/tool deltas unless the ticket also has
    # an implementation verb outside a negation, or a noisy-output signal.
    read_only = bool(_READ_ONLY.search(words))
    implementation = bool(_IMPLEMENTATION.search(
        _NEGATED.sub(" ", _READ_ONLY.sub(" ", words))))
    prose_only = (read_only or bool(_DELIVERABLE.search(words))) and \
        not implementation and not noisy_tool
    suppressed_layers: list[int] = []
    if prose_only:
        suppressed_layers = [layer for layer in layers if layer in {2, 3}]
        layers = [layer for layer in layers if layer not in {2, 3}] or [1]
    # Explicit tool actions, not generic repository words, justify layer 3.
    if 3 not in layers and (scores[3] > 0 or noisy_tool) and not prose_only:
        layers.append(3)
    layers.sort()
    return {
        "scores": scores,
        "noisy_tool": noisy_tool,
        "high_stakes": is_high_stakes(lower),
        "layers": layers,
        "suppressed_layers": suppressed_layers,
        "task_mode": "prose-only" if prose_only else "normal",
    }


# o200k_base budgets of the compiled prompt strings, computed at import from
# the rendered text (TM-19). tokenme/data/prompt_tokens.json holds tiktoken
# counts keyed by each string's SHA-256 (benchmark/calibration/calibrate.py
# writes it), so import never loads tiktoken. A string edited since then
# falls back to the calibrated '~est' prose estimate and the basis says so.
# These are decision labels, not provider telemetry.
def _rendered_strings() -> dict[str, str]:
    from . import prompt
    out = {"core": prompt.render_instructions({"modules": []}).strip()}
    for name in MODULES.values():
        out[name] = prompt.COMPILED_MODULES[name]
    return out


def _compute_budgets() -> tuple[dict[str, int], str]:
    import hashlib
    try:
        table = json.loads((Path(__file__).resolve().parent / "data" /
                            "prompt_tokens.json").read_text(encoding="utf-8"))
        known = table.get("strings") or {}
    except (OSError, ValueError, AttributeError):
        known = {}
    budgets: dict[str, int] = {}
    exact = True
    for name, text in _rendered_strings().items():
        row = known.get(name) or {}
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if row.get("sha256") == digest and isinstance(row.get("tokens"), int):
            budgets[name] = row["tokens"]
        else:
            from . import estimate
            budgets[name] = estimate.heuristic_tokens_calibrated(text, "prose")
            exact = False
    return budgets, ("tiktoken:o200k_base" if exact else "~est")


_BUDGETS, BUDGET_BASIS = _compute_budgets()
CORE_BUDGET_TOKENS = _BUDGETS.pop("core")
MODULE_BUDGET_TOKENS = _BUDGETS


def _feedback_key(
    scores: dict[int, int],
    noisy_tool: bool,
    task_mode: str = "normal",
    layers: list[int] | None = None,
) -> str:
    effective = set(layers) if layers is not None else {
        layer for layer, score in scores.items() if score
    }
    return (f"mode={task_mode};code={int(2 in effective)};"
            f"tools={int(3 in effective)};context={int(4 in effective)};"
            f"noisy={int(noisy_tool)}")


def _empty_feedback() -> dict:
    return {
        "samples": 0,
        "quality_failures": 0,
        "retries": 0,
        "turns": 0,
        "total_tokens": 0,
    }


ROUTE_KEY_RE = re.compile(
    r"mode=(?:normal|prose-only|tool-heavy|minimal-code);code=[01];tools=[01];"
    r"context=[01];noisy=[01]"
)
OUTCOMES = ("success", "retry", "quality-fail", "error")


def valid_route_key(key: object) -> bool:
    """True for a key in the grammar `route` prints (mode=...;code=0|1;...)."""
    return isinstance(key, str) and ROUTE_KEY_RE.fullmatch(key) is not None


def _count(value: object) -> int | None:
    """A non-negative count from a feedback field, or None if it is not one."""
    if value is None:
        return 0
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float):
        return max(0, int(value)) if value == value and abs(value) != float("inf") else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _coerce_feedback(entry: object) -> tuple[dict | None, str]:
    """Normalise one feedback entry, or return (None, reason) to skip it."""
    if not isinstance(entry, dict):
        return None, "not_an_object"
    key = entry.get("route_key")
    if not valid_route_key(key):
        return None, "bad_route_key"
    outcome = entry.get("outcome", "success")
    if outcome not in OUTCOMES:
        return None, "bad_outcome"
    quality_ok = entry.get("quality_ok")
    if quality_ok is not None and not isinstance(quality_ok, bool):
        return None, "bad_quality_ok"
    out = {"route_key": key, "outcome": outcome, "quality_ok": quality_ok}
    for field in ("retries", "turns", "total_tokens"):
        value = _count(entry.get(field))
        if value is None:
            return None, "bad_" + field
        out[field] = value
    return out, ""


def _skip(stats: dict | None, reason: str) -> None:
    if stats is None:
        return
    stats["skipped"] = stats.get("skipped", 0) + 1
    reasons = stats.setdefault("reasons", {})
    reasons[reason] = reasons.get(reason, 0) + 1


def summarize_feedback(entries: Iterable[dict], stats: dict | None = None) -> dict[str, dict]:
    """Aggregate local route outcomes by route key.

    Feedback is advisory and only becomes active after three observations.  A
    single noisy session must not permanently disable a route. An entry with
    an unknown route key, outcome or a non-numeric count is skipped, never
    raised (TM-22); pass ``stats`` (a dict) to receive ``used``, ``skipped``
    and per-reason counts.
    """
    out: dict[str, dict] = {}
    if stats is not None:
        stats.setdefault("used", 0)
        stats.setdefault("skipped", 0)
        stats.setdefault("reasons", {})
    for raw in entries:
        entry, reason = _coerce_feedback(raw)
        if entry is None:
            _skip(stats, reason)
            continue
        if stats is not None:
            stats["used"] += 1
        summary = out.setdefault(entry["route_key"], _empty_feedback())
        summary["samples"] += 1
        if entry["outcome"] in {"quality-fail", "error"} or entry["quality_ok"] is False:
            summary["quality_failures"] += 1
        summary["retries"] += entry["retries"]
        summary["turns"] += entry["turns"]
        summary["total_tokens"] += entry["total_tokens"]
    for summary in out.values():
        n = summary["samples"] or 1
        summary["quality_failure_rate"] = round(summary["quality_failures"] / n, 3)
        summary["retry_rate"] = round(summary["retries"] / n, 3)
        summary["mean_turns"] = round(summary["turns"] / n, 3)
        summary["mean_total_tokens"] = round(summary["total_tokens"] / n, 3)
    return out


def _apply_feedback(route: dict, feedback: dict | None) -> dict:
    if not feedback:
        route["feedback_action"] = "none"
        return route
    summary = feedback.get(route["route_key"], {})
    route["feedback"] = summary
    samples = int(summary.get("samples", 0) or 0)
    quality_failures = int(summary.get("quality_failures", 0) or 0)
    retry_rate = float(summary.get("retry_rate", 0) or 0)
    if samples < 3:
        route["feedback_action"] = "observe_until_3_samples"
        return route
    # A route that causes repeated retries or a quality failure is downgraded
    # to native output.  Layer 2/code and the core invariants remain intact.
    if 3 in route["layers"] and (quality_failures > 0 or retry_rate >= 0.5):
        route["layers"] = [layer for layer in route["layers"] if layer != 3]
        route["modules"] = [MODULES[layer] for layer in route["layers"]]
        route["tool_adapter"] = "native-output"
        route["fallback"] = "layer3-disabled-after-feedback"
        route["estimated_module_tokens"] = sum(
            MODULE_BUDGET_TOKENS[name] for name in route["modules"])
        route["confidence"] = {
            str(layer): route["confidence"].get(str(layer), 0)
            for layer in route["layers"]
        }
        route["core_only"] = not route["modules"]
        route["reason"] = "feedback disabled layer3 after retries or quality failure"
        route["feedback_action"] = "downgrade-layer3"
    else:
        route["feedback_action"] = "keep-route"
    return route


def route_text(text: str, feedback: dict | None = None) -> dict:
    """Return a selective route and optional closed-loop adjustment.

    ``feedback`` is the output of :func:`summarize_feedback`.  It is optional so
    routing stays deterministic for hosts that do not persist outcomes yet.
    """
    text = text or ""
    lower = text.lower()
    experimental = experimental_task_modes()
    if experimental:
        from . import _experimental
        found = _experimental.classify(lower)
    else:
        found = _classify(lower)
    scores = found["scores"]
    noisy_tool = found["noisy_tool"]
    high_stakes = found["high_stakes"]
    layers = found["layers"]
    suppressed_layers = found["suppressed_layers"]
    task_mode = found["task_mode"]
    prose_only = task_mode == "prose-only"
    route_key = _feedback_key(scores, noisy_tool, task_mode, layers)
    modules = [MODULES[layer] for layer in layers]
    route = {
        "router_version": ROUTER_VERSION,
        "layers": layers,
        "modules": modules,
        "scores": {str(layer): score for layer, score in scores.items()},
        "task_mode": task_mode,
        "suppressed_layers": suppressed_layers,
        "confidence": {
            str(layer): round(min(1.0, scores[layer] / 2), 2)
            for layer in layers
        },
        "tool_adapter": "rtk-eligible" if noisy_tool and 3 in layers else "native-output",
        "summary_mode": "expanded" if high_stakes else "brief",
        "high_stakes": high_stakes,
        "experimental_task_modes": experimental,
        "route_key": route_key,
        "core_budget_tokens": CORE_BUDGET_TOKENS,
        "budget_basis": BUDGET_BASIS,
        "estimated_module_tokens": sum(MODULE_BUDGET_TOKENS[name] for name in modules),
        "fallback": "native-output",
        "core_only": not modules,
        "reason": (
            "read-only prose deliverable; suppress code/tool deltas"
            if prose_only else
            "explicit tool signal; load layer3"
            if 3 in layers else
            "no explicit tool-output signal; keep native-output"
        ),
    }
    # The host may use this as a telemetry label. The actual prompt renderer
    # is compiled and only emits selected deltas; it never injects all refs.
    route["instruction_mode"] = "compact" if 4 in layers else "micro"
    try:
        from .prompt import instruction_chars
        route["compiled_instruction_chars"] = instruction_chars(route)
    except Exception:
        route["compiled_instruction_chars"] = None
    route = _apply_feedback(route, feedback)
    try:
        from .prompt import instruction_chars
        route["compiled_instruction_chars"] = instruction_chars(route)
    except Exception:
        route["compiled_instruction_chars"] = None
    return route


def simulate_net_benefit(
    *,
    expected_saving_tokens: int | None,
    policy_overhead_tokens: int = 0,
    extra_turn_tokens: int = 0,
    retry_tokens: int = 0,
    recovery_tokens: int = 0,
    latency_penalty_tokens: int = 0,
) -> dict:
    """Simulate whether a route pays for its own overhead.

    The function is deliberately token-unit based: a gateway can translate
    latency or dollars into a local policy budget, while TokenMe remains
    provider-neutral.  Unknown expected savings stay ``unknown`` rather than
    being converted into a fabricated zero saving.
    """
    costs = {
        "policy_overhead_tokens": max(0, int(policy_overhead_tokens)),
        "extra_turn_tokens": max(0, int(extra_turn_tokens)),
        "retry_tokens": max(0, int(retry_tokens)),
        "recovery_tokens": max(0, int(recovery_tokens)),
        "latency_penalty_tokens": max(0, int(latency_penalty_tokens)),
    }
    overhead = sum(costs.values())
    if expected_saving_tokens is None:
        return {
            "basis": "unknown",
            "expected_saving_tokens": None,
            "overhead_tokens": overhead,
            "net_tokens": None,
            "decision": "observe",
            **costs,
        }
    expected = max(0, int(expected_saving_tokens))
    net = expected - overhead
    return {
        "basis": "host_observation_or_simulation",
        "expected_saving_tokens": expected,
        "overhead_tokens": overhead,
        "net_tokens": net,
        "decision": "apply" if net > 0 else "skip",
        **costs,
    }


PAIRED_MIN_SAMPLES = 3


def baseline_key(route_key: str) -> str:
    """The same route with the optional tool/context deltas off: the arm a
    route with those deltas is compared against."""
    return re.sub(r"context=1", "context=0", re.sub(r"tools=1", "tools=0", route_key))


def paired_saving(route_key: str, feedback: dict | None,
                  min_samples: int = PAIRED_MIN_SAMPLES) -> dict | None:
    """Saving of a route's optional deltas measured from recorded feedback
    (TM-20): mean total tokens of the baseline key minus those of the route
    key. Both keys need ``min_samples`` outcomes; a route with no optional
    delta, or too little data, returns None. Totals are whole-task counts,
    so they already include the policy overhead and any retries."""
    if not feedback:
        return None
    base = baseline_key(route_key)
    if base == route_key:
        return None
    arm, ref = feedback.get(route_key) or {}, feedback.get(base) or {}
    n_arm, n_ref = int(arm.get("samples", 0) or 0), int(ref.get("samples", 0) or 0)
    if n_arm < min_samples or n_ref < min_samples:
        return None
    arm_mean = float(arm.get("mean_total_tokens", 0) or 0)
    ref_mean = float(ref.get("mean_total_tokens", 0) or 0)
    if arm_mean <= 0 or ref_mean <= 0:
        return None                      # outcomes recorded without token totals
    return {
        "baseline_key": base,
        "samples": {"route": n_arm, "baseline": n_ref},
        "route_mean_total_tokens": round(arm_mean, 3),
        "baseline_mean_total_tokens": round(ref_mean, 3),
        "net_tokens": int(round(ref_mean - arm_mean)),
        "quality_worse": float(arm.get("quality_failure_rate", 0) or 0)
                         > float(ref.get("quality_failure_rate", 0) or 0),
    }


def adaptive_route(
    text: str,
    feedback: dict | None = None,
    *,
    expected_saving_tokens: int | None = None,
    observed: dict | None = None,
    policy_overhead_tokens: int | None = None,
) -> dict:
    """Route with an explicit net-benefit decision (experimental, TM-20).

    ``observed`` may contain host telemetry keys matching
    :func:`simulate_net_benefit`.  With no observation the route remains
    usable, but the decision is ``observe`` and the tool/context modules are
    dropped.  If a known negative net benefit is supplied, optional
    code/tool/context deltas are removed while the core and prose safety
    policy remain.  A caller-supplied expected saving wins; without one, the
    saving comes from paired route feedback (:func:`paired_saving`) once
    both the route and its baseline have enough recorded outcomes, which
    closes the loop: ``route-feedback`` entries change later decisions.
    """
    route = route_text(text, feedback=feedback)
    observed = observed or {}
    expected = observed.get("expected_saving_tokens", expected_saving_tokens)
    paired = None
    if expected is None:
        paired = paired_saving(route["route_key"], feedback)
    if policy_overhead_tokens is None:
        # This is a local estimate used for a decision label, not provider
        # telemetry.  Hosts with exact counts should pass their own value.
        try:
            from . import estimate, prompt
            rendered = prompt.render_instructions(route)
            policy_overhead_tokens = estimate.count(rendered)[0]
            route["policy_overhead_basis"] = "inferred"
        except Exception:
            policy_overhead_tokens = CORE_BUDGET_TOKENS + route.get(
                "estimated_module_tokens", 0)
            route["policy_overhead_basis"] = "label"
    if paired is not None:
        # The paired totals are already net of overhead and retries: add the
        # overhead back so simulate_net_benefit nets it out once.
        expected = max(0, paired["net_tokens"] + int(policy_overhead_tokens))
    net = simulate_net_benefit(
        expected_saving_tokens=expected,
        policy_overhead_tokens=policy_overhead_tokens,
        extra_turn_tokens=observed.get("extra_turn_tokens", 0),
        retry_tokens=observed.get("retry_tokens", 0),
        recovery_tokens=observed.get("recovery_tokens", 0),
        latency_penalty_tokens=observed.get("latency_penalty_tokens", 0),
    )
    if paired is not None:
        net["basis"] = "paired_feedback"
        net["paired"] = paired
        # signed: a paired loss stays a loss (expected_saving_tokens clips at 0)
        net["net_tokens"] = paired["net_tokens"] - (
            net["overhead_tokens"] - net["policy_overhead_tokens"])
        net["decision"] = "apply" if net["net_tokens"] > 0 else "skip"
        if paired["quality_worse"]:
            net["decision"] = "skip"     # a saving never buys more quality failures
    route["net_benefit"] = net
    route["adaptive_action"] = net["decision"]
    if net["decision"] == "observe" and any(layer in {3, 4} for layer in route["layers"]):
        # Unknown economics are not permission to inject a potentially
        # trajectory-changing tool/context policy.  Keep the code contract
        # for implementation work, retain prose safety when present, and let
        # the host activate the optional delta after observing a paired run.
        route["layers"] = [layer for layer in route["layers"] if layer not in {3, 4}] or [1]
        route["modules"] = [MODULES[layer] for layer in route["layers"]]
        route["suppressed_layers"] = sorted(set(route.get("suppressed_layers", [])) | {3, 4})
        route["confidence"] = {
            str(layer): route.get("confidence", {}).get(str(layer), 0)
            for layer in route["layers"]
        }
        route["estimated_module_tokens"] = sum(
            MODULE_BUDGET_TOKENS[name] for name in route["modules"])
        route["tool_adapter"] = "native-output"
        route["fallback"] = "observe-without-optional-deltas"
        route["reason"] = "net benefit unknown; observe without tool/context delta"
        try:
            from .prompt import instruction_chars
            route["compiled_instruction_chars"] = instruction_chars(route)
        except Exception:
            pass
    if net["decision"] == "skip" and any(layer in {3, 4} for layer in route["layers"]):
        # Drop the expensive tool/context deltas first, but retain the code
        # contract for implementation work.  If a host explicitly routes only
        # tools, fall back to the prose safety core.
        route["layers"] = [layer for layer in route["layers"] if layer not in {3, 4}] or [1]
        route["modules"] = [MODULES[layer] for layer in route["layers"]]
        route["suppressed_layers"] = sorted(set(route.get("suppressed_layers", [])) | {3, 4})
        route["confidence"] = {
            str(layer): route.get("confidence", {}).get(str(layer), 0)
            for layer in route["layers"]
        }
        route["estimated_module_tokens"] = sum(
            MODULE_BUDGET_TOKENS[name] for name in route["modules"])
        route["tool_adapter"] = "native-output"
        route["fallback"] = "net-benefit-skip-optional-deltas"
        route["core_only"] = False
        route["reason"] = "net benefit negative; kept core/prose safety policy"
        try:
            from .prompt import instruction_chars
            route["compiled_instruction_chars"] = instruction_chars(route)
        except Exception:
            pass
    return route


def feedback_path(path: str | os.PathLike[str] | None = None) -> Path:
    if path:
        return Path(path).expanduser()
    configured = os.environ.get("TOKENME_ROUTING_FEEDBACK")
    if configured:
        return Path(configured).expanduser()
    base = os.environ.get("TOKENME_HOME")
    home = Path(base).expanduser() if base else Path.home() / ".tokenme"
    return home / "routing_feedback.jsonl"


def load_feedback(
    path: str | os.PathLike[str] | None = None,
    *,
    stats: dict | None = None,
) -> dict[str, dict]:
    """Read and aggregate local route feedback.

    Lines that are not JSON objects, and entries that summarize_feedback()
    rejects, are skipped and counted in ``stats`` (TM-22); nothing raises.
    """
    p = feedback_path(path)
    if stats is not None:
        stats.update({"lines": 0, "used": 0, "skipped": 0, "reasons": {}})
    if not p.exists():
        return {}
    entries = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        if stats is not None:
            stats["lines"] += 1
        try:
            item = json.loads(line)
        except ValueError:
            _skip(stats, "not_json")
            continue
        entries.append(item)
    return summarize_feedback(entries, stats)


def record_feedback(
    route_key: str,
    outcome: str = "success",
    turns: int = 0,
    retries: int = 0,
    quality_ok: bool | None = None,
    total_tokens: int | None = None,
    path: str | os.PathLike[str] | None = None,
    label: str = "",
) -> dict:
    """Append one local route outcome for future downgrade decisions."""
    if outcome not in OUTCOMES:
        raise ValueError(f"unsupported route outcome: {outcome}")
    if not valid_route_key(route_key):
        raise ValueError(
            f"invalid route key {route_key!r}: copy it from `tokenme route` output, "
            "e.g. mode=normal;code=1;tools=0;context=0;noisy=0")
    p = feedback_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    event = {
        "ts": time.time(),
        "route_key": route_key,
        "outcome": outcome,
        "turns": max(0, int(turns)),
        "retries": max(0, int(retries)),
        "quality_ok": quality_ok,
        "total_tokens": max(0, int(total_tokens or 0)),
        "label": label[:200],
    }
    with p.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False) + "\n")
    return event
