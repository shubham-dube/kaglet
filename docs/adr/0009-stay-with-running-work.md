# ADR-0009: Stay with running work, let go of idle sessions

- Status: Accepted
- Date: 2026-12-28

## Context

Measured on Kaggle, 2026-12-28: after 55 minutes with nobody connected, a session with a running background job was gone,
and so was one with a running cell. Sessions with an open connection were alive, even an idle one. Kaggle counts
connections, not computing.

## Decision

- **While a job really runs,** a background process on the person's PC stays connected to it, like a browser tab left
  open. It saves the log and results, and ends when the job ends.
- **When nothing runs and nothing was saved for 45 minutes,** `dev` closes its connection, so a forgotten terminal does
  not use up Kaggle hours.
- No connection is kept, or activity pretended, for a session that does nothing. The 12-hour limit and the weekly
  hours apply as always.

## Consequences

- For long jobs the PC must stay on and online. For work without a PC, use Kaggle's own batch run: `kaglet save --run`.
- An open `shell`, `ssh` or VS Code keeps a session alive until it is closed. The guide says so.
