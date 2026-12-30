# Reference sessions (P1-4 test_matches_print_json)

Empty on purpose: capturing them needs paid `claude -p` runs, which this
repository's agents may not start. To fill it, the owner runs 20 short
sessions with the pinned Claude Code (see `hostcaps.MIN_HOST_VERSION`):

    claude -p "<task>" --output-format json > NN.print.json

and copies the session transcript (`~/.claude/projects/<project>/<session_id>.jsonl`,
plus its `<session_id>/subagents/` folder if any) next to it as `NN.jsonl`
after removing message content (keep `type`, `isSidechain`, `message.id`,
`message.role`, `message.model`, `message.usage`). `tests/test_provider_claude.py`
then checks that the ledger totals equal each `usage` block exactly and
skips while this folder holds no pairs.
