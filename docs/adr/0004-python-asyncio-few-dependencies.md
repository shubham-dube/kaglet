# ADR-0004: Python, asyncio, few dependencies, no background service

- Status: Accepted
- Date: 2026-12-28

## Decision

- **Python 3.11+.** The remote half must be Python; users have it; it can be tested against a real kernel.
- **`aiohttp`** for HTTP, WebSockets, the browser connection and the local relay: one library for all four.
  Also `click`, `rich`, `watchfiles`, `pathspec`.
- The public Kaggle API is called directly (a handful of JSON calls) instead of depending on `kagglesdk`.
- **No daemon.** Each command connects, works and leaves. State that must outlive a command lives on the runtime
  (jobs). `kaglet dev` is an ordinary foreground process.

## Consequences

Each command pays for connecting. There is no stale service to debug, and no local socket guarding a live session.
