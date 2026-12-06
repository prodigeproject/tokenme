Fixture inputs for tests/test_docs_examples.py. Every fenced `tokenme ...`
example in README.md, docs/, examples/ and skills/ runs with a copy of this
directory as its working directory. Piped examples get `change.diff` (after
`git diff`) or `stdin.txt` (anything else) on stdin.
