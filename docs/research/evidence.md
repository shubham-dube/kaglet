# What we know about Kaggle, and how sure we are

**Testbed** = Docker image with Kaggle's published pins (Python 3.13, `jupyter_server==2.12.5`) and ipykernel 6.17.1
and 7.4. **Source** = read in published code or docs. **Reported** = `rnt`'s live tests on its author's account,
December 2026. **Live** = seen by us on Kaggle.

| Claim                                                                                     | Level    | Where                                     |
| ----------------------------------------------------------------------------------------- | -------- | ----------------------------------------- |
| Run → Kaggle Jupyter Server gives a "VS Code Compatible URL"                              | Source   | Kaggle announcement 567740                |
| Its form is `https://<x>.jupyter-proxy.kaggle.net/k/<run>/<token>/proxy`                  | Reported | `rnt`                                     |
| Kernel list, interrupt (204), restart (200), WebSocket with Kaggle's `Origin` work        | Reported | `rnt`, session 386308209                  |
| `/api/contents` is read-only; `/files/` downloads up to 30 MiB, also when busy            | Reported | `rnt`                                     |
| Kaggle pins `jupyter_server==2.12.5`, Python 3.13                                         | Source   | Kaggle/docker-python                      |
| A handler on the control channel answers while a cell runs (5–9 ms)                       | Testbed  | spike, both ipykernels                    |
| Binary frames work both ways on control (1 MB up, 4 MB down, < 0.1 s locally)             | Testbed  | spike                                     |
| Reconnecting with the same `session_id` continues a running cell; a line may be lost      | Testbed  | spike: ipykernel 6.17.1 lost 1 of 6 lines |
| **Kaggle's proxy passes our control messages through**                                    | **Live** | Session 389445011, 2026-12-28: `doctor`, and stats, jobs, status during a running cell |
| Binary data both ways through Kaggle's proxy                                              | Live     | 12 MB up in 25–27 s, down in 17–31 s, same bytes; round trip about 200 ms |
| Cutting the connection during a cell: the cell finishes, a line of output may be lost     | Live     | 15 of 16 lines; kaglet says so            |
| Killing the client during a job loses nothing                                             | Live     | 12 of 12 lines                            |
| Sync, conflict refusal, `run`, `notebook`, `forward`, `jupyter`, terminal with Ctrl+C     | Live     | Same session                              |
| `ssh`: the server can be installed, and Windows' own client connects                      | Live     | Same session, internet on                 |
| `interrupt` stops a cell and keeps variables; `restart` during a cell clears them (7 s)    | Live     | Same session                              |
| A job survives a kernel restart and a real internet outage                                | Live     | 40 of 40 lines                            |
| `input add` attaches a dataset and a competition to a running session                     | Live     | uciml/iris, titanic                       |
| The public API has `CreateKernelSession` ("interactive session"), `CancelKernelSession`   | Source   | `kagglesdk` 0.1.40; not in the official CLI. kaglet uses only Cancel |
| Without any connection a session is ended within 55 min, also with a running job or cell  | Live     | Two sessions, 2026-12-28; an idle one within 43 min |
| With an open connection it lives on, even idle                                            | Live     | `dev` without a save for 61 min, variables intact; followed job, 70 min |
| A detached job finishes with only its background watcher connected                       | Live     | 59 min; log and result came home by themselves, exit 0 |
| `up` signs in by itself, presses Start, and joins a session that still runs               | Live     | 15 s to rejoin, 40–65 s for a new one     |
| Several CPU sessions at once                                                              | Live     | 4                                         |
| No public API returns the Jupyter address                                                 | Source   | `kagglesdk` 0.1.40, all services searched |
| `kagglehub` attaches datasets, models and competitions from inside a session              | Source   | `kagglehub` 1.0.4, `kaggle_cache_resolver.py` |
| Interactive GPU: 1 session; hard limit 12 h; idle limit about 40–60 min                   | Reported | `rnt`                                     |
| Kaggle's terms on remote access                                                           | Unknown  | The page did not load for our tools; read it yourself |

**What passes on the testbed, with both ipykernels** (`tests/run.sh`): cells, sync, files, jobs and terminals through
cut connections; ports; `ssh` with Windows' own client; `up` with a real Chrome against a pretend Kaggle website.
**Not confirmed on Kaggle yet:** `down`, `quota`, `save`, `logs` and `output`,
which need an API token; and `shell` or `repl` typed by hand in a Windows console.

**A trap we found on the testbed:** ipykernel announces "busy" and "idle" for control messages too, and
`jupyter_server` 2.12.5 believes them. After any control message, `GET /api/kernels` says `idle` even while a cell
runs. kaglet therefore asks the kernel itself (or its agent), never that flag.

**A second trap:** Jupyter accepts the WebSocket before its channels exist and silently drops messages that arrive in
between. Sending right after connecting hung in about one run of ten. kaglet greets the kernel until something answers.

**A third, seen only on Kaggle:** when an upload fills the line, replies can take longer than any short limit. kaglet no
longer decides by time alone whether its agent is there or the kernel is busy.
