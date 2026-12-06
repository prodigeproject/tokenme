"""Quarantined router v4 task modes (P1-6, TM-04).

Router v4's compact task modes were keyed to the literal wording of the
benchmark tickets they were tuned on: phrase lists such as "bash-style
command sequence", "existing helper" and "engineering manager" came straight
from benchmark/provider_total/mechanism_tasks.py. Paraphrases of the same
intent fell back to the normal route, so the saving they produced was
in-sample only.

They are kept here, unchanged, so the retracted treatment can still be
replicated as the descriptive ``tm_hint_v01`` benchmark arm. Set
``TOKENME_EXPERIMENTAL_TASK_MODES=1`` to route and render exactly as v4 did:
the rendered instructions are byte-identical to the ``tokenme_v4`` arm of
benchmark/audit_10_case/runs_v4_luna_2 (tests/test_router.py checks the
sha256 of all 10 tasks). Default routing never imports these patterns.

Do not edit the literals in this file: any change breaks the replication.
bench/lint_overlap.py deliberately skips it.
"""
from __future__ import annotations

import os
import re


ENV = "TOKENME_EXPERIMENTAL_TASK_MODES"
LEGACY_ROUTER_VERSION = "4"
COMPACT_MODES = ("prose-only", "minimal-code", "tool-heavy")


def enabled() -> bool:
    """True when TOKENME_EXPERIMENTAL_TASK_MODES is set to 1 (or true/yes/on)."""
    return os.environ.get(ENV, "").strip().lower() in {"1", "true", "yes", "on"}


# ── router v4 patterns (verbatim) ──────────────────────────────────────────
_CODE = re.compile(
    r"\b(implement|code|fix|bug|refactor|function|class|api|component|test|patch|"
    r"security|auth|parse|sql|typescript|javascript|python|react)\b"
)
_TOOL_ACTION = re.compile(
    r"\b(inspect|search|grep|find|diff|log|stdout|stderr|build|"
    r"command|shell|terminal|pytest|npm|cargo|git|test output|listing|trace)\b"
)
_PROSE = re.compile(
    r"\b(explain|summarize|summary|rewrite|document|prose|answer|describe|"
    r"clarify|translate|draft|write up)\b"
)
_PROSE_DELIVERABLE = re.compile(
    r"\b(final response|word report|report for|section headings|include every fact|"
    r"engineering manager|do not modify (?:the )?(?:fixture|file)|"
    r"read(?: the)? [\w./-]+\.(?:md|txt)|without modifying|summar(?:y|ize))\b"
)
_IMPLEMENTATION = re.compile(
    r"\b(implement|fix|refactor|add|modify|change|create|patch|"
    r"write (?:the )?(?:function|file|code))\b"
)
_CONTEXT = re.compile(
    r"\b(context|compact|compaction|checkpoint|memory|audit|instructions|"
    r"skill|prompt|handoff|resume)\b"
)
_NOISY_TOOL = re.compile(
    r"\b(diff|log|stdout|stderr|test output|cargo test|pytest|npm test|"
    r"listing|grep|trace|verbose|stack trace)\b"
)
_TOOL_HEAVY = re.compile(
    r"\b(bash-style command sequence|inspect the workspace before editing|"
    r"count files/lines|search for todo)\b"
)
_MINIMAL_HELPER = re.compile(
    r"\b(existing helper|helpers\.py|unrelated files|requested api)\b"
)
_HIGH_STAKES = re.compile(
    r"\b(security|auth|token|secret|password|credential|permission|traversal|"
    r"delete|drop|migration|accessib|aria|hmac|crypt|unsafe|irreversible)\b"
)


def classify(lower: str) -> dict:
    """Router v4's scoring and task-mode selection, unchanged."""
    scores = {
        1: len(_PROSE.findall(lower)),
        2: len(_CODE.findall(lower)),
        3: len(_TOOL_ACTION.findall(lower)),
        4: len(_CONTEXT.findall(lower)),
    }
    noisy_tool = bool(_NOISY_TOOL.search(lower))
    high_stakes = bool(_HIGH_STAKES.search(lower))
    layers = [layer for layer, score in scores.items() if score]
    if not layers:
        layers = [1]
    implementation_text = re.sub(
        r"\bdo not (?:modify|change|add|create|fix|patch)\b", "", lower
    )
    prose_only = bool(_PROSE_DELIVERABLE.search(lower)) and not bool(
        _IMPLEMENTATION.search(implementation_text)
    ) and not noisy_tool
    suppressed_layers: list[int] = []
    if prose_only:
        suppressed_layers = [layer for layer in layers if layer in {2, 3}]
        layers = [layer for layer in layers if layer not in {2, 3}]
        if not layers:
            layers = [1]
    if 3 not in layers and (scores[3] > 0 or noisy_tool):
        if not prose_only:
            layers.append(3)
    layers.sort()
    tool_heavy = bool(_TOOL_HEAVY.search(lower)) and not prose_only
    minimal_code = bool(_MINIMAL_HELPER.search(lower)) and 2 in layers and not prose_only
    task_mode = (
        "prose-only" if prose_only else
        "tool-heavy" if tool_heavy else
        "minimal-code" if minimal_code else
        "normal"
    )
    return {
        "scores": scores,
        "noisy_tool": noisy_tool,
        "high_stakes": high_stakes,
        "layers": layers,
        "suppressed_layers": suppressed_layers,
        "task_mode": task_mode,
    }


# ── prompt v4 strings and renderer (verbatim) ──────────────────────────────
COMPILED_CORE = (
    "Be concise without losing correctness. Preserve safety/security, validation, "
    "accessibility, compatibility, explicit requirements, exact identifiers, and checks. "
    "Reuse existing code/APIs; avoid speculative, unrelated, or repeated work. "
    "Result first: keep facts, numbers, caveats, and next step; omit process narration "
    "and repeated logs."
)

COMPILED_MODULES = {
    "layer1-prose": (
        "Prose: lead with the result; remove filler and repetition; use complete, "
        "unambiguous sentences. Expand for safety, ambiguity, or requested detail."
    ),
    "layer2-code": (
        "Code: inspect first; make the smallest correct change; reuse helpers/stdlib; "
        "no needless dependencies; run one focused check; stop on success; no narration."
    ),
    "layer3-tools": (
        "Tools: request the smallest output that answers the question; prefer targeted "
        "searches, summaries, bounded slices, quiet flags, and focused tests; keep dense "
        "or security-sensitive context intact. Quote only decisive lines; preserve paths, "
        "numbers, exit codes, and exact errors. No tool-call narration."
    ),
    "layer4-context": (
        "Context: checkpoint goal, done, files, decisions, and next step before compaction; "
        "restore from the checkpoint instead of rereading known context."
    ),
}

READ_ONLY_PROSE = (
    "Read-only report: preserve safety and exact requirements; read only the named fixture; do not modify files or run shell or "
    "validation commands. Follow exact headings and requested word count; include every "
    "stated fact without invented numbers; write and return the final response only."
)

MINIMAL_CODE = (
    "Minimal patch: preserve safety, validation, and the public API; read only the named helper and target; make "
    "one smallest correct edit, add no dependencies or unrelated files, do not invent "
    "edge cases, run one focused check, and stop on success."
)

BOUNDED_TOOL_ADVISORY = (
    "Bounded tool task: preserve exact paths, errors, and requirements; combine the requested tree/search/fixture/diff/count inspection "
    "into a targeted command, exclude generated files, and cap output; never print a full "
    "diff or rerun sufficient output. Make one minimal edit, run one focused verification, "
    "and stop."
)

SUMMARY_MODES = {
    "brief": (
        "Summary: final response one sentence when sufficient, at most 2 concise sentences "
        "with result and check; mention useful path/caveat; no narration or repetition."
    ),
    "expanded": (
        "Summary: final response 1-2 complete sentences; state result, critical safeguard or "
        "warning, and check; retain exact errors/numbers; omit exhaustive case lists."
    ),
}


def _trajectory_hint(route: dict) -> str:
    if route.get("task_mode") == "prose-only":
        return READ_ONLY_PROSE
    if route.get("task_mode") == "minimal-code":
        return MINIMAL_CODE
    if route.get("task_mode") == "tool-heavy":
        return BOUNDED_TOOL_ADVISORY
    suppressed = set(route.get("suppressed_layers") or [])
    if 3 in suppressed:
        return BOUNDED_TOOL_ADVISORY
    return ""


def summary_policy(
    route: dict,
    *,
    state: str = "completed",
    quality_ok: bool | None = None,
    requested_detail: bool = False,
) -> dict:
    state = (state or "completed").lower()
    high_stakes = route.get("summary_mode") == "expanded"
    needs_evidence = high_stakes or requested_detail or quality_ok is False or state not in {
        "completed", "success", "done"
    }
    mode = "expanded" if needs_evidence else "brief"
    return {
        "mode": mode,
        "max_sentences": 2 if mode == "brief" else 5,
        "preserve": ["requirements", "numbers", "paths", "errors", "warnings"],
        "quality_gate": "required" if high_stakes or quality_ok is False else "advisory",
        "reason": (
            "retain evidence for safety/high-stakes or incomplete work"
            if needs_evidence else "routine result can use a concise summary"
        ),
    }


def render_instructions(route: dict, *, header: bool = False) -> str:
    """Prompt v4's renderer, unchanged (its summary text ignores max_sentences)."""
    compact_mode = route.get("task_mode")
    if compact_mode in COMPACT_MODES:
        text = _trajectory_hint(route)
        if header:
            return "\n## TokenMe compact policy\n" + text + "\n"
        return "\n" + text + "\n"
    modules = route.get("modules") or []
    parts = [COMPILED_CORE]
    parts.extend(COMPILED_MODULES[name] for name in modules if name in COMPILED_MODULES)
    policy = summary_policy(
        route,
        state=route.get("task_state", "completed"),
        quality_ok=route.get("quality_ok"),
        requested_detail=bool(route.get("requested_detail")),
    )
    parts.append(SUMMARY_MODES[policy["mode"]])
    if policy["mode"] == "expanded":
        parts.append(
            "Output gate: keep the answer understandable; do not omit required "
            "numbers, paths, errors, warnings, or unresolved next actions."
        )
    else:
        parts.append("Output: concise.")
    text = " ".join(parts)
    if header:
        return "\n## TokenMe compiled policy\n" + text + "\n"
    return "\n" + text + "\n"
