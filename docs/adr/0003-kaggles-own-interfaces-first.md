# ADR-0003: Kaggle's own interfaces first

- Status: Accepted
- Date: 2026-12-28

## Decision

For each job, use the first that can do it:

1. the **public API** (what the official CLI and SDK use);
2. **inside the runtime** (`kagglehub`, files, processes);
3. the **website, through the person's own browser window**.

Not used: private web endpoints called directly, public tunnels, CAPTCHA solving, disguised automation, rotating
accounts, chaining sessions for more quota, pinging to keep an idle session.

## Consequences

A few website switches (persistence, changing the accelerator of an existing notebook) stay on the website for now.
In return a Kaggle change can break `up`, but not the tool, and the account carries less risk.
