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
| **Kaggle's proxy passes our control messages through**                                    | **Unproven** | [live check](../guides/live-check.md) step 3 |
| The public API has `CreateKernelSession` ("interactive session"), `CancelKernelSession`   | Source   | `kagglesdk` 0.1.40; not in the official CLI. kaglet uses only Cancel |
| Closing the browser window leaves the session running                                     | Unproven | live check step 7                         |
| No public API returns the Jupyter address                                                 | Source   | `kagglesdk` 0.1.40, all services searched |
| `kagglehub` attaches datasets, models and competitions from inside a session              | Source   | `kagglehub` 1.0.4, `kaggle_cache_resolver.py` |
| Interactive GPU: 1 session; hard limit 12 h; idle limit about 40–60 min                   | Reported | `rnt`                                     |
| Kaggle's terms on remote access                                                           | Unknown  | The page did not load for our tools; read it yourself |

**What passes on the testbed, with both ipykernels** (`tests/run.sh`): cells, sync, files, jobs and terminals through
cut connections; ports; `ssh` with Windows' own client; `up` with a real Chrome against a pretend Kaggle website.
**Never tried anywhere:** `input add`, `login` on the real site, and `shell` or `repl` typed by hand in a Windows console.

**A trap we found on the testbed:** ipykernel announces "busy" and "idle" for control messages too, and
`jupyter_server` 2.12.5 believes them. After any control message, `GET /api/kernels` says `idle` even while a cell
runs. kaglet therefore asks the kernel itself (or its agent), never that flag.

**A second trap:** Jupyter accepts the WebSocket before its channels exist and silently drops messages that arrive in
between. Sending right after connecting hung in about one run of ten. kaglet greets the kernel until something answers.
