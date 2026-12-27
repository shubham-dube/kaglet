# ADR-0005: One-way sync that refuses to destroy

- Status: Accepted
- Date: 2026-12-28

## Context

Your folder and git are the truth, but people also edit in Kaggle's editor, and code writes files.

## Decision

- Sync goes **local → runtime**. The runtime keeps a manifest of what kaglet put there, with hashes.
- Only files in that manifest may be deleted. Anything else on the runtime is left alone.
- If a file's remote content is neither what we last put there nor what we are about to put there, it is a
  **conflict**: nothing is changed, and the person picks `kaglet get` or `sync --force`.
- Which files: git's rules (`.gitignore`), plus `.kagletignore`, plus built-in ones. Secrets files are never sent.
- Python keeps old code in memory. After a sync, changed modules that are loaded are named; `--reload` drops **all**
  project modules so the next import is consistent. Reloading single modules leaves mixed classes behind.

## Consequences

No merging and no automatic pull. `kaglet get` brings files back, and refuses to overwrite different local ones.
