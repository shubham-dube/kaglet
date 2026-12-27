# ADR-0007: VS Code and SSH go through the same connection

- Status: Accepted
- Date: 2026-12-28

## Decision

- **Notebooks in VS Code:** `kaglet jupyter` serves `http://127.0.0.1:<port>/?token=…` and relays to Kaggle, so VS Code
  keeps one address while Kaggle's changes each session.
- **Full VS Code (Remote-SSH):** `kaglet ssh` installs an SSH server in the runtime listening on loopback only, with
  a key made for this purpose, and connects through a `ProxyCommand` over our own connection.

## Consequences

No port is opened to the internet. SSH needs internet switched on in the notebook, to install the server.
Kaggle's documentation offers the Jupyter route, and says nothing we could find about SSH; it is opt-in.
