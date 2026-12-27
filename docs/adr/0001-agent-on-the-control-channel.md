# ADR-0001: An agent in the kernel, answering on the control channel

- Status: Accepted
- Date: 2026-12-28

## Context

Kaggle gives us one Jupyter kernel and a read-only file API. The normal way in is to run code on the _shell_ channel,
which waits for the running cell. "Like working on my own machine" is impossible if a two-hour cell blocks everything.

## Options

1. **Shell channel only** (`rnt`). Simple; blocked while busy.
2. **A second kernel** as a side door. Kaggle's proxy may not allow it, and it cannot see the first kernel's variables.
3. **A tunnel** (ngrok, zrok) to an SSH server. Exposes the machine publicly; people report bans.
4. **An agent on the control channel.** ipykernel ≥ 6 serves it from its own thread.

## Decision

Option 4, with option 1 as the automatic fallback. Replies also go over control, because `iopub` is rate limited.

## Consequences

- One connection carries everything. Nothing new is exposed.
- We rely on `kernel.control_handlers`, which is stable from ipykernel 6.0 to 7.4 but not a documented extension
  point. The testbed runs both ends of that range.
- The agent shares Python's lock with the user's code. Its work is small or releases the lock.
- Whether Kaggle's proxy passes custom control messages is unproven until the live check. The fallback covers it.
