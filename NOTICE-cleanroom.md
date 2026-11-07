# Clean-room notice

TokenMe's tool-output compressor (`tokenme/compress/`), its secret redactor
(`tokenme/redact.py`) and the command-line parser they share
(`tokenme/cmdline.py`) were written independently for TokenMe and are
released under TokenMe's own licence.

They contain no code, regular expressions or documentation text from
token-optimizer (PolyForm Noncommercial licence), from the rtk engine or
proxy (Business Source License), or from squeez or caveman. Those products
were studied only for their observable behaviour. Where TokenMe detects their
output or commands so it can leave them alone, the detection patterns were
written from that observed behaviour.

Contributors changing these files must not copy from those products and must
confirm this in the pull request (see `.github/pull_request_template.md`).
How this is checked is described in `PROVENANCE.md`.
