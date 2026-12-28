# Overview

**Goal:** work in your own editor, on your own files, and have Kaggle's machine feel like it is yours. Not a batch
submitter: a live connection.

## The idea in one picture

```text
 your machine                                              Kaggle runtime
 ────────────                                              ──────────────
 editor, git, terminal                                     Jupyter server (Kaggle's)
        │                                                        │
   kaglet CLI ── one WebSocket + HTTPS, Kaggle's own proxy ──► Python kernel
        │                                                        ├─ main thread:   your cells
        │     shell channel:   run code                          │
        └──── control channel: everything else ─────────────────►└─ agent threads: files, sync, jobs,
                                                                    terminals, ports, stats
```

Kaggle offers an official way to attach an outside editor to a notebook's Jupyter server (**Run → Kaggle Jupyter
Server**). kaglet connects through it.

A plain Jupyter client can do one thing at a time: while a cell trains, nothing else gets through. kaglet loads a
small **agent** into the kernel once. It answers on Jupyter's _control_ channel, which the kernel serves from its own
thread, so syncing, terminals, downloads and stats keep working **while your cell is running** (ADR-0001).

## Layers

| Layer        | Folder              | Owns                                                                        |
| ------------ | ------------------- | --------------------------------------------------------------------------- |
| Command line | `kaglet/cli`        | Arguments, printing, exit codes. No logic.                                  |
| Features     | `kaglet/features`   | Sync, files, jobs, terminal, ports, notebooks, VS Code, SSH                 |
| Runtime      | `kaglet/runtime.py` | One open session: cells + agent, reconnecting                               |
| Agent        | `kaglet/agent`      | `remote.py` runs on Kaggle; `link.py` talks to it                           |
| Jupyter      | `kaglet/jupyter`    | REST, WebSocket, message framing                                            |
| Kaggle       | `kaglet/kaggle`     | Accounts, the official API, opening a session                               |
| Base         | `config`, `state`, `errors`, `redact` | Project file, private store, failures, hiding secrets     |

Calls only go downwards.

## Getting connected

`kaglet up` tries, in order, and stops at the first that works:

1. **The saved connection**, if it still answers.
2. **The browser**: opens the notebook in a Chrome/Edge window with its own kaglet profile, where you signed in once.
   When Kaggle's page connects to its own Jupyter server, kaglet notes the address. If Kaggle asks something, you
   answer it in that window; kaglet never does (ADR-0002).
3. **Pasting** the address: `kaglet connect`.

## How work flows

- **`sync`** compares hashes, sends only changed files as one archive, checks every hash, then swaps files in. A file
  changed on both sides is a conflict and stops the sync.
- **`run`** syncs, then starts the command as a **job**: a separate process on Kaggle writing to a log on disk. Your
  terminal follows the log. If Wi-Fi drops, kaglet reconnects and continues at the same byte; nothing is lost and
  nothing is run twice.
- **`exec`** and **`notebook`** run in the live kernel, so variables stay. After a drop, output printed while
  away may have a gap; the result does not.
- **`shell`**, **`forward`**, **`ssh`** and **`jupyter`** are streams over the same connection. Nothing is exposed to
  the internet.

## Failure rules

| What happens                      | What kaglet does                                                       |
| --------------------------------- | ---------------------------------------------------------------------- |
| No connection at the start        | Tries for 20 seconds                                                   |
| Connection drops                  | Reconnects with the same Jupyter session id, for up to 10 minutes      |
| Drops while a request is waiting  | Repeats it only if repeating is harmless; otherwise says "unknown"     |
| Kernel restarted                  | The agent is loaded again; jobs keep running because they are detached |
| Session ended                     | Opens and prepares a new one, if the command makes sense there (ADR-0008) |
| Kernel busy, agent not yet loaded | Waits (`--wait`) or says so                                            |
| Server has no control channel     | Falls back to the shell channel: works, but only between cells         |
