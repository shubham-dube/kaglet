# ADR-0002: The address comes from the user's own browser window

- Status: Accepted
- Date: 2026-12-28

## Context

No public API returns the Jupyter address. Starting a session on the website includes an invisible CAPTCHA.

## Options

1. **Paste it by hand** every session.
2. **Call Kaggle's private web API** with copied cookies. Breaks silently, handles the account's cookies, and would
   need a forged CAPTCHA token.
3. **Playwright.** A 150 MB download; Google sign-in often refuses it.
4. **The installed Chrome or Edge**, with a separate kaglet profile, watched over its debugging port.

## Decision

Option 4, falling back to option 1. The person signs in and answers any question from Kaggle. kaglet opens the
notebook, may press "Start session", and reads the address the page itself connects to. It does not read cookies,
change the browser's identity, or act when Kaggle shows a challenge.

## Consequences

- No extra download, and no cookies leave the browser.
- Watching the network is steadier than reading the page. The button is found by its label; if that changes, the
  person presses it and the rest still works.
- Needs a desktop. On a server, use `kaglet connect`.
