# Security

## What is secret

| Secret                     | What it gives away                          | Where it is kept                              |
| -------------------------- | ------------------------------------------- | --------------------------------------------- |
| Connection URL             | Full control of the running session          | Private store, encrypted (Windows) / `0600`   |
| Kaggle API token           | Your account through the API                | Where the official CLI keeps it; we only read |
| Browser profile            | Your signed-in account                      | `<home>/browser`, never read by kaglet        |

The private store is `%LOCALAPPDATA%\kaglet` or `~/.config/kaglet`. On Windows files are encrypted with DPAPI for the
current user; elsewhere files are `0600` in a `0700` folder. Writes are atomic.

`kaglet.redact` cleans everything printed or logged: connection URLs, bearer tokens, JWTs, cookies.

## Trust boundaries

- **The runtime is not fully trusted.** Notebooks run other people's code. Paths coming from it are checked before
  anything is written locally: no absolute paths, no `..`, no reserved Windows names, no writing through links.
- **Only Kaggle gets the connection.** The address must be `https` on `*.jupyter-proxy.kaggle.net` (or loopback, for
  tests). Redirects are not followed.
- **Local ports listen on 127.0.0.1 only.** The VS Code relay also needs a random token, and checks the `Host` header
  so a web page you visit cannot reach it.
- **The kaglet browser window** is controlled over a debugging port on loopback, only while `kaglet up`/`login` runs.
  kaglet looks at WebSocket addresses on `kaggle.com` pages and nothing else. It does not copy cookies.
- **`kaglet ssh`** makes its own key pair, readable only by you, and the server listens on loopback only. kaglet reads
  the server's host key over its own connection and pins it, so ssh refuses any other server.

## Being a good guest

kaglet uses your own account, on your own quota, at the pace of a person. It does not solve CAPTCHAs, hide that it is
automation, open public tunnels, chain sessions to stretch quota, or keep an idle session alive. Kaggle's terms still
apply to what you run, and Kaggle can change its site at any time.
