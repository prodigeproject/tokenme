"""Compiled, low-overhead TokenMe instructions.

The filesystem skill is useful for humans and hosts that load references on
demand. A provider prompt should receive only the invariant core plus the
selected delta; injecting the full Markdown manual on every turn can cost more
than the policy saves.
"""
from __future__ import annotations


# policy.INVARIANT_PHRASES must stay in this core, in SKILL.md, its references
# and every policy v2 candidate (drift test, tests/test_policy.py, P1-7).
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


# Default-mode hint for a read-only deliverable (P1-6). It is written in
# generic terms: router v4's hints quoted benchmark-ticket wording and now
# live, unchanged, in tokenme/_experimental.py.
READ_ONLY_TASK = (
    "Read-only task: do not edit files; read only what the task needs. Keep the "
    "requested structure and length, every stated fact and exact figure; invent nothing."
)

# Summary budgets are templates: the sentence count is rendered from
# summary_policy()["max_sentences"], so the text and the policy agree (TM-21).
SUMMARY_MODES = {
    "brief": (
        "Summary: final response one sentence when sufficient, at most {max_sentences} "
        "concise sentences with result and check; mention useful path/caveat; no "
        "narration or repetition."
    ),
    "expanded": (
        "Summary: final response at most {max_sentences} complete sentences; state "
        "result, critical safeguard or warning, and check; retain exact errors/numbers; "
        "omit exhaustive case lists."
    ),
}

EXPANDED_GATE = (
    "Output gate: keep the answer understandable; do not omit required "
    "numbers, paths, errors, warnings, or unresolved next actions."
)


BOUNDED_TOOL_GUARD = (
    "Bounded inspection: never emit an unbounded recursive search, log dump, or full diff. "
    "Exclude generated and large log files. For rg/grep/find, cap matches (for example "
    "--max-count 50 or Select-Object -First 80); for Get-Content, use -TotalCount 120; "
    "start git diff with --stat and inspect only the target file or hunk. If output is "
    "already sufficient, stop; do not rerun a broad command or print the same output."
)


def bounded_tool_guard() -> str:
    """Return a small, provider-neutral guard against runaway tool output.

    This is an instruction contract rather than a transport-level truncator:
    hosts that need a hard byte/token ceiling must enforce it around the tool
    adapter. The guard is kept separately so a legacy TokenMe policy can be
    benchmarked with the fix without silently changing the historical source.
    """
    return BOUNDED_TOOL_GUARD


def _trajectory_hint(route: dict) -> str:
    """Return the task-mode hint for a default-mode route.

    Only the read-only mode has one. The tool-heavy and minimal-code hints
    exist only behind TOKENME_EXPERIMENTAL_TASK_MODES (tokenme/_experimental.py).
    Router v4 also returned the bounded-tool advisory for a route with layer 3
    suppressed, but render_instructions never reached that branch (TM-20).
    """
    if route.get("task_mode") == "prose-only":
        return READ_ONLY_TASK
    return ""


def summary_policy(
    route: dict,
    *,
    state: str = "completed",
    quality_ok: bool | None = None,
    requested_detail: bool = False,
) -> dict:
    """Select an output budget without blindly truncating the answer.

    The policy is advisory: it asks the model for a concise, readable result,
    while high-stakes, failed, or unresolved work receives room for evidence.
    A host quality callback can promote a brief answer to expanded mode.
    """
    state = (state or "completed").lower()
    high_stakes = route.get("summary_mode") == "expanded" or route.get("high_stakes") is True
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


def _legacy(route: dict) -> bool:
    flag = route.get("experimental_task_modes")
    if isinstance(flag, bool):
        return flag
    from . import _experimental
    return _experimental.enabled()


def render_instructions(route: dict, *, header: bool = False) -> str:
    """Render only the selected policy, without the full Markdown references.

    Every default-mode rendering starts with COMPILED_CORE and states the
    sentence budget from summary_policy(); an expanded summary always gets
    EXPANDED_GATE, the read-only mode included (TM-21). A route made with
    TOKENME_EXPERIMENTAL_TASK_MODES=1 renders exactly as prompt v4 did.
    """
    if _legacy(route):
        from . import _experimental
        return _experimental.render_instructions(route, header=header)
    modules = route.get("modules") or []
    parts = [COMPILED_CORE]
    parts.extend(COMPILED_MODULES[name] for name in modules if name in COMPILED_MODULES)
    hint = _trajectory_hint(route)
    if hint:
        parts.append(hint)
    policy = summary_policy(
        route,
        state=route.get("task_state", "completed"),
        quality_ok=route.get("quality_ok"),
        requested_detail=bool(route.get("requested_detail")),
    )
    parts.append(SUMMARY_MODES[policy["mode"]].format(max_sentences=policy["max_sentences"]))
    if policy["mode"] == "expanded":
        parts.append(EXPANDED_GATE)
    else:
        parts.append("Output: concise.")
    text = " ".join(parts)
    if header:
        return "\n## TokenMe compiled policy\n" + text + "\n"
    return "\n" + text + "\n"


def instruction_chars(route: dict) -> int:
    return len(render_instructions(route))
