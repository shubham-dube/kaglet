# AGENTS.md: rules for people and AI agents working in this repo

`CLAUDE.md` imports this file.

## Source of truth

- **Docs before code.** A feature starts from a spec in `docs/specs/NNNN-slug/spec.md`. Code and spec must not
  disagree: change both together.
- **Decisions live in ADRs** (`docs/adr/`). Do not re-propose something an ADR rejected; write one that supersedes it.
- **Say what is proven.** Anything that depends on Kaggle's servers is marked in `docs/research/evidence.md` as
  proven live, proven on the testbed, or taken from a source. Never promote a claim without the evidence.

## Rules that are never bent

1. **The connection URL is a password.** It, cookies and API tokens never reach logs, errors, `--json` output, the
   project folder or git. Everything printed goes through `kaglet.redact`.
2. **Never run code twice.** A cell or command whose outcome is unknown is reported as unknown, not sent again.
3. **Never lose a person's work.** A sync does not overwrite or delete a remote file that changed on the runtime,
   and a download does not overwrite a different local file, unless the person says `--force`.
4. **Kaggle's own interfaces first** (ADR-0003). No solving or forging CAPTCHAs, no hiding automation, no public
   tunnels, nothing that gets around quotas or session limits.
5. **The agent is standard library only** and supports Python 3.9+. It runs inside the person's kernel: it must not
   print, touch their variables, or raise into their code.

## Conventions

- Python 3.11+, `asyncio`, strict `mypy`, `ruff`. Dependencies are few on purpose; a new one needs a reason in the PR.
- Layers point one way: `cli` → `features` → `runtime` → `agent`/`jupyter`. `kaggle/` never imports `features/`.
- User-facing failures are a `KagletError` with a next step (`hint`). A traceback is a bug.
- Tests: `tests/unit` needs nothing; `tests/integration` runs against the Docker testbed, a copy of Kaggle's pins.
- Conventional Commits.
