# Quality guard (experimental heuristic lint)

> **Status: experimental, advisory heuristic lint, not a safety gate.** On the
> audit corpus (25 risky and 17 benign diffs) v0.1.0 caught 10 of 25 risky diffs (40%
> recall) and flagged 8 of 17 benign ones (47%). Missed cases included
> `verify=False`, a removed `try/finally`, an added `@csrf_exempt`, a removed
> `@login_required` and f-string SQL. A CLEAN result means "nothing found",
> not "safe". Review every AI edit yourself.
> <!-- evidence: benchmark/evidence/claims_audit.json#docs.quality_guard_recall class=offline -->

The guard was then fixed (P2-8) and its removal detection rebuilt (P3-8)
against that same corpus. In-sample, and therefore exploratory and
optimistic, the rebuilt guard flags 20 of the 20 diffs that remove a
safeguard at MEDIUM or above and none of the 17 benign ones. It still misses
4 of the 5 added weakenings, because it does not look for them. Nothing has
been measured on a held-out corpus: the sealed corpus by an independent author
does not exist yet, so the release gate below has not been run (see
[bench/quality/RESULTS.md](../bench/quality/RESULTS.md)). The keep-or-deprecate
rule declared in advance
([bench/quality/PREREG_QUALITY.md](../bench/quality/PREREG_QUALITY.md)) returned
**keep** ([DECISIONS.md](DECISIONS.md), P2-8): on the same corpus bandit,
ruff `S` and semgrep flag none of the 20 removals, while semgrep flags all 5
added weakenings. The two jobs are complementary: run this lint for removals
and semgrep or bandit for added weakenings.
<!-- evidence: bench/quality/results/dev_p3_8.json#modes.diff.removed_safeguard.flagged_medium_plus class=exploratory -->
<!-- evidence: bench/quality/results/dev_p3_8.json#modes.diff.benign.flagged_any class=exploratory -->

The single biggest danger of any token optimizer is that it trades correctness for
brevity: a shorter answer that dropped a validation check, a smaller diff that
deleted a test, a terse refactor that removed an auth call. tokenme treats that as
a **bug, not a feature**. It has a behavioral rule and a heuristic lint that
can catch some of these removals.

## The rule (from the skill)

`skills/tokenme/SKILL.md` asks the agent to:

> Preserve safety, security, validation, accessibility, compatibility, explicit
> requirements, exact paths/commands/identifiers, and necessary checks.

The lint checks part of that rule. It looks for removals only, so an added
weakening (a new `verify=False`, a new `@csrf_exempt`, `shell=True`, f-string
SQL, an unverified JWT) is invisible to it. Use a security linter for those:
on the dev corpus semgrep (semgrep-rules, language folders) flagged all 5,
bandit and ruff's `S` rules 3. Because the comparators clear the recall bar
declared in PREREG_QUALITY.md (P2-8 outcome A), TokenMe does not duplicate
them with its own added-weakening rules; `tests/test_quality_scope.py`
enforces that.

## What the guard scans for

Every rule is one row of a declarative table,
[`tokenme/quality_rules.py`](../tokenme/quality_rules.py): rule id, category,
languages, severity, rationale, and examples it must and must not flag.
`tokenme selfcheck` and `tests/test_quality_rules.py` run every example.

| Category | Severity | Examples it catches |
|----------|----------|---------------------|
| auth | high | `@login_required`, `@permission_classes([IsAuthenticated])`, `authorize(`, `authenticate(`, `permission*`, `[Authorize]` |
| security | high | `csrf*` (not `csrf_exempt`), `helmet()`, `bcrypt`, `jwt`, `verify`, `escape(`, `secure`, rate limits and throttles |
| error_handling | medium, high when the removed handler or finally releases a resource or raises | `try:`/`try {`, `except`, `catch`, `finally`, `raise`/`throw`, `panic!(`, `.catch(`, `Result<`, `err != nil` |
| validation | medium | `validate`, `assert`, `sanitize`, schema/zod/pydantic |
| tests | medium | `def test_`, `it(`, `expect(`, `assertEqual`, `@Test`, `#[test]` |
| weakened_logic | medium; high for a guard replaced by a constant; low for a changed number | a guard operator loosened (`<=` to `<`, `!=` to `==`), a negation dropped, a guard replaced by a constant, a numeric bound changed |
| accessibility | low | `aria-*`, `role=`, `alt=`, `tabindex`, `label for=` (markup files only) |

**Python before/after pairs** (`--before old.py --after new.py`) are also
compared by syntax tree ([`tokenme/quality_ast.py`](../tokenme/quality_ast.py),
stdlib `ast`): removed except handlers and finally blocks, removed `raise`
and `assert`, removed auth, CSRF and rate-limit decorators, and guard
conditions rewritten in place (comparison loosened, negation dropped, an
`and` operand dropped, a constant). Matching is per function or class, so a
function that was deleted, renamed or moved reports nothing from this layer.
If a side does not parse (for example a `match` statement on Python 3.8),
the result carries the note `ast_unavailable` and the line rules still run:
it fails toward reporting, never toward CLEAN. A unified diff alone carries
too little of the file, so `--diff` uses the line rules only.

How lines are counted:

- **Per file and hunk.** A removal is cancelled only by the same category of
  signal added back in the same hunk of the same file, or by the identical
  line reappearing anywhere in the diff next to the same neighbouring line
  (a moved line). Adding `validate()` in another file no longer hides one
  removed here, and neither does `@login_required` re-added above another view.
- **Every finding has a rule id, a severity and a location**, for example
  `app/api.py:2 [removed.validation.call] MEDIUM`. Removed lines use old-file
  line numbers.
- **Prose files are skipped** (at most INFO, in practice CLEAN): Markdown,
  reStructuredText, plain text, LICENSE, NOTICE, CHANGELOG and similar. A
  source file with such a name (`history.py`, `notice.js`) is scanned.
  Comment, docstring and import lines never trigger a rule; a hunk that
  starts inside a docstring is recognised.

It warns and reports the exact lines; it never blocks, and no hook runs it.

## Severity and exit codes

The result's risk is the **highest finding severity**, never a sum: one
removed `@login_required` is HIGH, four removed asserts are MEDIUM.
`--fail-on SEVERITY` (`info`, `low`, `medium`, `high`; default `low`, any
finding) sets the exit code: `1` when the risk is at or above it, else `0`.
`2` is a usage or input error and `3` an internal error (see
[exit-codes.md](exit-codes.md)). Use the `1` as a prompt for a human review,
not as proof that a change is safe.

## Usage

```bash
# scan a staged change before accepting an AI edit
git diff --cached | tokenme quality --diff -

# compare two versions of a file (the --after path names the file; .py adds the AST layer)
tokenme quality --before old.py --after new.py

# machine readable, for CI: schema tokenme.quality/2
git diff origin/main | tokenme quality --diff - --json

# only HIGH findings fail the step
git diff origin/main | tokenme quality --diff - --fail-on high
```

`--json` prints schema `tokenme.quality/2`
([docs/schemas/quality-2.json](schemas/quality-2.json)): `ok`, `risk`,
`advisory`, `engines` (`regex`, plus `ast` when the AST layer ran), `notes`,
`skipped_files`, `counts` per severity, and a flat `findings` list with
`rule_id`, `category`, `severity`, `file`, `line`, `side`, `text` and
`engine`. `--schema 1` prints the v0.x shape (findings per category, with
`auth` folded into `security`) for one more release.

Example output:

```text
quality guard: HIGH RISK (detected: python) - review before accepting.

  [auth] 1 net removed (1 removed, 0 added back in the same hunk)
      - shop/admin_views.py:5 [removed.auth.decorator] HIGH @login_required

  [error_handling] 2 net removed (2 removed, 0 added back in the same hunk)
      - app/store.py:8 [removed.error_handling.try] HIGH try:
      - app/store.py:11 [removed.error_handling.finally] HIGH finally:

tokenme iron rule #2: never simplify away validation, error handling,
security, accessibility, or tests. Restore or confirm intentional.
Note: this guard is an advisory heuristic - verify all findings manually. It
does not detect ADDED weakenings (verify=False, @csrf_exempt): use a security linter.
```

## Recommended workflow

1. Let tokenme minimize as usual (Layers 1-2).
2. Before accepting any AI-generated diff, run `git diff | tokenme quality --diff -`.
3. If it flags anything, restore the safeguard or note in the review why the
   removal is intentional. There is no in-code override comment.
4. Run a security linter as well, for added weakenings.
5. Optionally wire it into a pre-commit hook or CI step as a reminder to review.
   Do not treat a pass as approval.

## Pre-commit example (advisory)

TokenMe never runs git itself and never installs this hook; copy it if you
want it. It prints the findings and asks for a review instead of silently
passing; `--fail-on high` keeps lower-severity findings from blocking.

```bash
# .git/hooks/pre-commit
git diff --cached | python -m tokenme quality --diff - --fail-on high || {
  echo "tokenme quality guard (advisory) flagged a removed safeguard. Review above;"
  echo "commit with --no-verify if the removal is intentional."
  exit 1
}
```

## How it is evaluated

`bench/quality/` holds the labelled dev corpus (the audit's 42 diffs, each
tagged removed-safeguard, added-weakening or benign), a frozen copy of the
v0.1.0 guard for the evaluator's self-test, `compare.py` (runs bandit, ruff
`S` rules and semgrep OSS when they are installed; they are never runtime
dependencies), `decide.py` (applies the declared P2-8 rule) and
`evaluate.py` (P3-8: dev scores in diff and pair mode, and the release gate).

The release gate is declared before the held-out corpus exists, on a sealed
set of at least 80 diffs, k=1: removed-safeguard recall at MEDIUM or above of
at least 0.80 with a Wilson lower bound of at least 0.65; benign FPR of at
most 0.15 with a Wilson upper bound of at most 0.30; no benign diff at HIGH;
an improvement over v0.1.0 by an exact McNemar test, p < 0.01; and a
mutation score of at least 0.75 on `quality*.py`. The set is opened once, at
v0.4.0-rc, by a tagged CI run whose output is committed verbatim next to the
comparators' results. If any threshold fails, the release ships the measured
numbers and the guard stays labelled "advisory heuristic". None of this has
run yet. Per-language coverage: the AST layer is Python only; every other
language uses the line rules.

## The point

Saving tokens is only a win if the code is still correct, safe, and accessible.
This lint is one weak signal toward that. Tests, review and a semantic grader
are still needed.
