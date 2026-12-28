# ADR-0008: Commands open the session they need

- Status: Accepted
- Date: 2026-12-28

## Context

Kaggle ends sessions often: after some idle time, and after about 12 hours. If every end means remembering `up`,
`sync`, attaching data and installing packages, the runtime does not feel like your own machine.

## Decision

A command that makes sense on an empty machine opens the folder's session if there is none, and prepares it. Commands
that look at existing state never do. It needs a `kaglet.toml`, so a mistyped command in some other folder uses no
quota. `auto_up = false`, or `--no-up`, turns it off.

## Consequences

- Opening shows a browser window for a moment; in scripts use `--no-up` to fail instead.
- A new session is a new machine. We say so by preparing it visibly, not by pretending that variables survived.
- `dev` does not reopen a session until you save something, so a forgotten terminal does not eat quota.
