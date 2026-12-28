# Spec 0001: The live runtime

Everything needed to work on a Kaggle session from a local folder.

## Commands

| Command | Does |
| --- | --- |
| `init` | Writes `kaglet.toml` |
| `login` | Opens the kaglet browser window to sign in to Kaggle |
| `up` / `connect` / `down` | Get a session / paste an address / stop the session (asks first) |
| `status`, `doctor` | What is connected; what is wrong and how to fix it |
| `sync`, `dev` | Send changes once / on every save |
| `run`, `sh`, `job` | Scripts and commands as jobs: follow, list, logs, stop |
| `exec`, `repl`, `notebook`, `vars` | Work in the live kernel |
| `interrupt`, `restart` | Control the kernel |
| `shell` | A real terminal on the runtime |
| `ls`, `cat`, `get`, `put`, `rm` | Files, any size, resumable |
| `stats` | CPU, memory, disk, GPU; `--watch` |
| `forward` | A port on the runtime, on your machine (TensorBoard, Gradio) |
| `jupyter`, `ssh` | VS Code notebooks; VS Code Remote-SSH |
| `input add`, `input ls` | Attach datasets, models, competitions |
| `quota`, `save`, `logs`, `output` | Kaggle API: hours left, save a version, batch log and files |

## Rules

- Every command works while a cell is running, except `exec`, `repl`, `notebook` and the first connection.
- `--json` prints exactly one JSON object on stdout; `{"ok": false, "error": {code, message, hint}}` on failure.
- Exit codes: 0 fine · 1 failed · 2 wrong usage · 3 not connected · 4 not signed in · 5 not found · 6 conflict or busy ·
  7 Kaggle or runtime failed · 130 Ctrl+C. `run` and `sh` return the command's own code.

## Done when

- Unit tests pass on Windows and Linux; integration tests pass on both ipykernels.
- The [live check](../../guides/live-check.md) passes on a real session. Done on 2026-12-28, except the commands that need an API token.
