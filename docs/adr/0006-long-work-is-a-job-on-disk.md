# ADR-0006: Long work is a job on disk, not a cell

- Status: Accepted
- Date: 2026-12-28

## Context

On the testbed a reconnect lost a line of cell output on one kernel version. Training for hours over home Wi-Fi will
drop.

## Decision

`kaglet run` and `kaglet sh` start a detached process whose output goes to a file under `/tmp/kaglet/jobs/<id>/`. The
terminal follows the file from a byte offset. The exit code is a file too, written by a small wrapper, so it survives a
kernel restart.

## Consequences

- Following can stop and continue anywhere with nothing lost or repeated.
- Ctrl+C stops the job; `--detach`, or closing the laptop, leaves it running.
- A script does not share variables with the kernel. Use `exec` for that.
- Jobs end with the session. Results must be saved under `/kaggle/working` and downloaded.
