# Decision guide — "I have X problem → tokenme does Y"

Match your symptom to the layer that handles it. One tool, no external installs.

## By symptom

**"My replies are too long / too chatty."**
→ Layer 1. tokenme trims filler, hedging, and decoration but keeps full, readable
sentences — never telegraphic fragments. The skill has three modes, chosen with
`/tokenme lite|full|ultra` (empty means `full`): `lite` keeps only the core rules,
`full` adds the one reference for the task's layer, and `ultra` adds turn
economy and a result-first reply of at most two sentences.

**"The agent over-builds — adds deps, writes 400 lines for a 20-line job."**
→ Layer 2. The ladder (YAGNI → stdlib → native → installed dep → one line →
minimum). It builds the *minimum correct* version and names a lighter option in
one line — it never silently does less than asked.

**"`cat`, `grep`, and test runs flood my context."**
→ Layer 3, no binary required. The skill asks the agent for the smallest output
that answers the question: targeted search, summaries, bounded slices, quiet
flags and focused tests. TokenMe does not filter or compress tool output itself.

**"Context fills up fast and compaction wipes out what the agent was doing."**
→ Layer 4. Ask tokenme to drop a `CHECKPOINT` block (goal, done, open files,
decisions, next step). After a compaction it restores from that block instead of
re-reading everything — no plugin needed.

**"My always-on context (system prompt / memory / skills) feels bloated."**
→ Layer 4 config audit. `tokenme audit` reads the always-loaded context files and
flags duplicates and oversized prompts. Its findings are heuristic and can be
noisy.

**"I can't tell whether any of this is working."**
→ Use the CLI: `tokenme compare` on big tool calls, then `tokenme report` for a
per-session, per-layer breakdown of what you recorded. Unknown raw sizes stay
unknown; they are not counted as savings.

**"I'm worried saving tokens will make the code worse."**
→ Review every AI edit yourself. `git diff | tokenme quality --diff -` is an
experimental heuristic lint that flags some removed validation, error handling,
security, accessibility or test lines; it misses many risky changes and is not a
safety gate (see [quality-guard.md](quality-guard.md)).

**"I want the absolute least setup."**
→ Just drop the skill in. The CLI is optional and dependency-free when you want
real numbers.

## Routing

`tokenme route` (and `router.route_text()`) picks modules from generic
signals only: source-file names and backticked identifiers count as code, a
document name such as `api.md` does not; a "change no files" clause or a
summary/report request with no edit verb selects the read-only mode. Verb
lists cover English, Indonesian, Spanish, Portuguese, German and French.

- **High-stakes work is never brief.** Destructive, security, credential,
  migration and accessibility terms (in the same six languages) force the
  expanded summary, and the rendered policy then always carries the output
  gate, read-only mode included. A bare "token" is not high-stakes; it counts
  only next to auth, secret, credential or session.
- **The sentence budget comes from `summary_policy()`**: brief allows 2
  sentences, expanded 5, and the rendered text says so.
- **`--adaptive` is experimental.** Its net benefit is the number you pass
  with `--expected-saving` (or `observed` in the API). Without one, it is
  derived from `--feedback`: once the route key and its baseline (the same
  key with `tools=0;context=0`) each have 3 outcomes with `--total-tokens`,
  the saving is the difference of their mean totals (`basis:
  paired_feedback`). A route with more quality failures than its baseline is
  skipped whatever it saves. With neither, the decision is `observe` and the
  tool/context modules are dropped.
- **Route feedback** must use a key printed by `tokenme route`
  (`mode=...;code=0|1;tools=0|1;context=0|1;noisy=0|1`); `route-feedback`
  rejects anything else. Bad lines in a feedback file are skipped and counted
  on stderr, never fatal.
- **`TOKENME_EXPERIMENTAL_TASK_MODES=1`** restores router v4's tool-heavy,
  minimal-code and ticket-worded read-only modes, byte-identical to the
  retracted benchmark treatment. They match benchmark ticket phrases, so they
  do not generalise; use the flag only to replicate that arm.
- `bench/lint_overlap.py` fails if a default router or prompt literal shares a
  5-word sequence with a benchmark or held-out ticket.

## By role

- **Solo dev, chat-heavy:** the skill (Layer 1).
- **Solo dev, agentic coding:** the skill (Layers 2-4 matter most).
- **Team / cost-accountable / commercial:** tokenme (MIT) + `tokenme report` for local measurements + `tokenme quality` in CI as a review prompt.
- **Reviewing AI-generated PRs:** Layer 2 to keep diffs minimal; `tokenme quality` as one weak signal next to human review.

## Anti-patterns

- Leading with prose compression on agentic work (smallest lever).
- Compressing code, commands, or error strings (never — iron rule #1).
- Under-building to chase a token count (iron rule #2 — minimum *correct*).
- Sacrificing readability for brevity (iron rule #3).
- Optimizing without a before/after number from the CLI.
