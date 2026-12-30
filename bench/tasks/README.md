# bench/tasks/: task packs (P2-2)

Dev tooling (Python 3.10+). The runtime package never imports it.

| pack | file | status |
|---|---|---|
| D (dev) | `dev/pack.json` | **Contaminated.** The 30 mechanism tasks (the audit 10-case pack is the `audit10` subset) plus 6 long tasks with generated workspaces (`long`). The router and policies were tuned on these tickets. Tuning and exploratory runs only. |
| C (sealed) | outside this repo; manifest in `heldout_C.sha256` | **Not delivered.** 48 tasks, 12 per stratum, at least 20 from the public draw and at least 28 written by the independent author (IA). |
| EXAMPLE | `example_C/pack.json`, seal `example_C.sha256` | Four tiny tasks, one per stratum, written by the implementing agent to show the format and the seal. Never a result. |

Strata: `noisy_tool`, `reuse_overbuild`, `security_validation`, `prose_report`.

## Files

| file | what it does |
|---|---|
| `schema.json` | the pack schema: every task has `id`, `stratum`, `source`, `prompt`, `workspace`, `hidden_tests`, `reference_solution`, at least 2 `bad_solutions` and `format_constraints` |
| `packlib.py` | load, validate, materialize a workspace, snapshot, seal manifest and check, pack C structure, descriptive subset, IA attestation check |
| `generators.py` | deterministic generators for the long tasks' large workspaces (the pack records each one's sha256) |
| `build_packs.py` | builds `dev/pack.json`, `example_C/pack.json` and `example_C.sha256`; `--check` fails when they are stale |
| `public_draw.py` | stub: the seeded stratified draw from SWE-bench Verified and its verification; it never downloads anything |
| `heldout_C.sha256` | pack C's manifest. Empty until the IA delivers the pack |
| `subset_descriptive.json` | the procedure for the 24-task descriptive subset; no subset until pack C exists |

The IA attestation is `bench/attestations/IA_ATTESTATION.md`, the path
`bench/charter.json` names; it is not duplicated here.

## Sealing pack C

1. The IA writes the pack (one directory with `pack.json`) outside the repo,
   runs `python bench/score/selftest.py --pack <dir>` and
   `python bench/lint_overlap.py --ticket-source <dir>/pack.json`.
2. The IA writes the manifest with `packlib.write_seal(<dir>,
   "bench/tasks/heldout_C.sha256")` and commits only that file, at Phase 2
   start, before the prereg.
3. After the prereg commit the pack is unsealed (copied to the runner host).
   `bench/runner.py` then refuses any run on it unless: the directory
   matches the manifest byte for byte, the charter's IA has signed the
   attestation and is not the maintainer, pack C has 12 tasks per stratum
   with at least 20 public and 28 IA tasks, no default literal shares a
   5-gram with a task prompt, and (for `--agent real`) the scorer self-test
   passes on every task.
4. `public_draw.py verify --seed <escrowed seed>` must reproduce the recorded
   public selection.

If contamination is found after the unseal, the pack is burned and the run
is relabelled exploratory.
