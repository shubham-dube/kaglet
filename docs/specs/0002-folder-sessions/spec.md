# Spec 0002: A folder has its session

Go to a folder, type a command, and it runs on Kaggle. Whether a session exists is kaglet's problem.

## Rules

| Situation | What happens |
| --- | --- |
| Project folder, no session | Commands that make sense on an empty machine open one: `run`, `sh`, `exec`, `notebook`, `repl`, `sync`, `dev`, `shell`, `ssh`, `jupyter`, `put`, `input add` |
| Session still running | It is used. Variables and jobs are as you left them |
| Running, but this PC forgot its address | Opening the same notebook joins the same session |
| Session ended | The next such command opens a new one with the same notebook, and prepares it |
| Commands that look at what is there: `ls`, `cat`, `get`, `pull`, `job`, `vars`, `stats`, `status`, … | Never open one: a new machine has nothing to show. Exit code 3 |
| Folder without `kaglet.toml` | Nothing opens by itself, only with `kaglet up` |
| Subfolder | Belongs to the nearest `kaglet.toml` above it |
| Two folders | Two notebooks, two sessions. The same notebook in both: one session, and a warning |
| Two commands at once, no session | One opens it, the others wait |
| Home folder or a drive's root | Refused: too much to send |

**Preparing** a new session: sync, attach `session.inputs`, run `session.setup`. A failure is told, not fatal, and
`kaglet up` tries again.

**Results** (`run.results`) come home every minute while a followed job or notebook runs, and at its end. A file you
changed here is kept. Files over 50 MB wait for `kaglet pull`.

**No internet:** 20 seconds of trying at the start of a command, 10 minutes in the middle of one.
