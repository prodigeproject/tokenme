# Independent author attestation (template, unsigned)

Status: **not signed**. Fill in and sign before the independent author (IA)
starts writing. Until then `bench/charter.json` keeps
`"attestation_signed": false` and no run may be labelled confirmatory.

I, `<INDEPENDENT_AUTHOR_NAME>`, attest that:

1. I am not the TokenMe maintainer (`<MAINTAINER_NAME>`) and I do not report
   to them.
2. Before and while writing the sealed task pack, the held-out corpora and the
   router tickets, I have not read and will not read `tokenme/router.py`,
   `tokenme/prompt.py`, the TokenMe policy text or the `compress/` source, and
   no one has described their contents to me.
3. I have not seen the earlier benchmark tickets in
   `benchmark/audit_10_case/tasks.py` or `benchmark/provider_total/`, or I
   list here which ones I saw: `<NONE | LIST>`.
4. I deliver the sealed pack as an encrypted or hashed archive, and I publish
   its sha256 before any TokenMe arm runs on it: `<SHA256>`.

Signed: `<SIGNATURE>`  Date: `<YYYY-MM-DD>`

If the fallback in `docs/CHARTER.md` is used instead (a separate agent
session with no repository access), replace this page with a disclosure of
that session, and label every result "reduced independence".
