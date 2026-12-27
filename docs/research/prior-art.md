# Prior art

## The official CLI (`kaggle` 2.2.6)

Good at datasets, competitions, and running a notebook as a **batch**: push, wait, read the log, download output. It
has no live session: no way to run a line, sync a file or open a terminal. Every change is a new version and a cold
start.

**We take:** its credentials (no second key to set up), and its API for quota, saving versions, logs and output.
**We don't repeat:** datasets, models and competitions management. Use `kaggle` for those.

## `rnt` 0.4.0b1 (Ashutosh Kumar, MIT)

A careful live client with excellent research on Kaggle's internals. No code was copied; its findings are credited in
[evidence.md](evidence.md).

| `rnt`                                                      | kaglet                                                          |
| ---------------------------------------------------------- | --------------------------------------------------------------- |
| Everything but HTTP downloads waits for the running cell   | Agent on the control channel: everything works during a cell    |
| Sync up to 20 MiB (5 MiB per file), base64                 | Binary chunks; limits are a setting (default 200 MiB)           |
| Pull up to 30 MiB                                          | Any size, resumable                                             |
| A drop during a cell loses the result                      | Same session is resumed; jobs lose nothing                      |
| No terminal, background jobs, ports or stats               | All four                                                        |
| Paste a URL for every session                              | The browser window supplies it; pasting still works             |
| Inputs through undocumented web calls that can wipe others | `kagglehub` inside the runtime, which only adds                 |
| 27 undocumented web endpoints with copied cookies          | None; the public API, and no cookies leave the browser          |
| `input()` not supported                                    | Supported                                                       |
| 17,000 lines                                               | A fraction of it                                                |

**Kept from `rnt`'s lessons:** never repeat an uncertain run; only delete remote files we put there; loaded modules go
stale after a sync and must be handled out loud; secrets must not leak through errors.
