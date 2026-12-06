# Brief for the independent author of the P3-4 batch

TokenMe can shrink the output of shell commands before an AI coding
assistant reads it. It may only do this by default if it passes an offline
test on command outputs that its developers never saw. Your job is to
build that test set.

You capture real command outputs and write down, by hand, the facts an
assistant would need from each one. You do this before anyone runs TokenMe
on them. TokenMe is then scored on whether those facts survive. The facts
must come from you, not from TokenMe, or the test proves nothing.

## Who can do this

You qualify if all of these hold:

- You have not written or reviewed code in `tokenme/compress/`, and you
  have not read its benchmark outputs.
- You are not the TokenMe developer, and not an AI assistant working for
  them.
- You do not run TokenMe on your captures before your facts are committed.

You need Python 3.10 or newer, git, and a clone of this repository. Plan
for about one working day.

## What to deliver

At least 60 captured outputs. Together they must meet all of these:

| requirement | minimum |
|---|---|
| items | 60 |
| items an assistant would actually see inline (see below) | 40 |
| source repositories, none of them TokenMe or its benchmark fixtures | 8 |
| kinds (`test`, `vcs`, `search`, `error`, `log`, `fs`, `read`, `prose`) | 8 |
| items run in Windows PowerShell | 1 or more |
| visible items whose exit status is hidden, such as `cmd \|\| true` | 1 or more |

**Seen inline** means the command exits 0, or its failure is hidden by the
shell, as in `pytest || true` or a pipe without `pipefail`. Claude Code
handles a plain failing command on a separate path, so those items count
toward the 60 but not toward the 40.

**Pick ordinary work.** Use commands a developer really runs: test suites
(passing and failing), `git log`, `git diff`, `git status`, `grep` or
`rg`, linters and type checkers, build logs, `ls -l`, and file reads.
Include some large outputs, over 30,000 characters.

**Use repositories you may share:** public repositories whose licence
allows it, or your own. Never capture real secrets, customer data or
private code. If an output holds anything sensitive, drop that item.

## Steps

**1. Write a plan file.** It is tab-separated, one command per line:

```
# id <TAB> source_repo <TAB> cwd <TAB> shell <TAB> kind <TAB> command
req_pytest_ok	psf/requests	/src/requests	bash	test	python -m pytest -q
req_log	psf/requests	/src/requests	bash	vcs	git log -n 40
```

`shell` is `bash` or `powershell`.

**2. Capture the outputs.**

```
python bench/offline/capture.py run PLAN.tsv OUT
python bench/offline/capture.py check OUT
```

This runs each command and writes `OUT/items/<id>.txt` plus
`OUT/manifest.json`, with an empty `facts` list for every item. `check`
shows which requirements are met and which items still have no facts. The
script never runs TokenMe.

**3. Write the facts by hand.** Open each item file and fill in its
`facts` list in `manifest.json`. A fact is something an assistant must
still see to do its job, such as:

- the name of each failing test;
- an assertion's expected and actual values;
- a panic or error location (`file:line`);
- summary counts (`3 failed, 120 passed`);
- commit hashes and subjects;
- changed paths;
- a matched line's path and line number.

Write each fact as a Python regular expression that matches the raw
output, and escape special characters, for example `test_api\.py:42`.
Aim for 3 to 10 facts per item. Leave out decoration such as progress
bars, timings and banners.

**4. Seal and commit, before any scoring.** Copy the batch into
`bench/offline/corpus_heldout/`. Set `"author_role": "IA"` at the top of
`manifest.json`, then run:

```python
import corpus
corpus.write_seal()
```

Run that from inside `bench/offline/`. Commit the manifest, the item files
and `corpus_heldout.sha256` in one commit. The test
`test_facts_before_compressor` checks in git that this commit comes before
any scoring output. If an item file cannot be committed for licence
reasons, keep it outside the repository and reference it by path and
sha256, the way the seed corpus does.

**5. Hand it over.** Send the commit hash to the maintainer. Scoring with
`score.py` and `summarize.py --write-flag` runs after that, by the steps in
[README.md](README.md). Do not change facts after you see any score. A
change after unsealing needs a fresh sealed batch of at least 15 items,
and opened items never count as confirmation again.

## Questions you can ask the maintainer

You can ask about the file format, the requirements, or a capture that
fails. Do not ask what TokenMe keeps or drops, and do not look at any
TokenMe output for your items until the seal is committed.
