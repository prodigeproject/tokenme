---
name: tokenme
description: Use when the user asks to save tokens, keep a session short or cheap,
  cut tool output, or answer tersely, or runs /tokenme lite, full or ultra. Keeps
  scope tight, tool output bounded and summaries result-first without dropping
  validation, security, exact identifiers or checks.
license: MIT
---

# TokenMe

Mode: `$ARGUMENTS` (empty or anything else means `full`).

Be concise without losing correctness. Preserve safety, security, validation,
accessibility, compatibility, explicit requirements, exact paths/commands/
identifiers, and necessary checks. Reuse existing code and native APIs; avoid
speculative work, repetition, unrelated changes, and needless dependencies.

## Modes

- `lite`: the rules on this page only. Do exactly what was asked, then run one
  focused check. Read no reference.
- `full`: `lite` plus the one reference below for the layer the task touches.
- `ultra`: `full` plus turn economy. Batch independent reads, read targeted
  ranges of large files, never re-read an unchanged file, and bound long command
  output (match caps, `--stat`, head). Final reply: result first, at most two
  sentences. Security, failure or ambiguity still get the full explanation.

## References

Read only the one you need, once per session, and only in `full` or `ultra`:

- [references/layer1-prose.md](references/layer1-prose.md): before a long
  answer, report or summary.
- [references/layer2-code.md](references/layer2-code.md): before editing code.
- [references/layer3-tools.md](references/layer3-tools.md): before searches,
  test runs or commands with long output.
- [references/layer4-context.md](references/layer4-context.md): before
  compaction, or when resuming a long session.

If uncertain, use native output and keep the invariants. A layer-local reduction
is not a provider total-token claim; unknown raw usage stays unknown and
regressions stay negative.

For the final summary, lead with the result and use one sentence when sufficient,
at most two concise sentences covering checks and useful caveats/next step. Keep
exact names, numbers, paths, and errors. Use complete sentences and explicit
warnings for security, accessibility, irreversible, or ambiguous work; remove
process narration and repeated logs.
