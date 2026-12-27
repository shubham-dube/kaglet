# The agent protocol (version 1)

Carried in ordinary Jupyter messages on the **control** channel of the kernel's WebSocket.

**Request** `kaglet_request`, content `{"v": 1, "op": "fs.read", "args": {...}}`, optional binary buffers.

**Reply** `kaglet_reply`, matched by `parent_header.msg_id`, optional binary buffers:

| Content                                                         | Meaning                          |
| --------------------------------------------------------------- | -------------------------------- |
| `{"seq": n, "data": ...}`                                       | One piece of a stream            |
| `{"seq": n, "final": true, "ok": true, "data": ...}`            | Finished                         |
| `{"seq": n, "final": true, "ok": false, "error": {code, message}}` | Failed; `code` is stable       |

`seq` counts from 0 without gaps, so a lost piece is noticed.

**Flow control.** A stream pauses after 64 unacknowledged pieces. The client sends `flow.ack {id, seq}` as it
consumes them, so a slow reader never fills memory on either side.

**Why control replies and not `iopub`.** Jupyter servers drop `iopub` data above a rate limit (1 MB/s by default).
Control has no limit, and a reply goes only to the client that asked.

**Loading.** The agent's source is sent once as a silent cell and lives in `sys.modules["_kaglet_agent"]`; nothing is
added to the user's namespace. `ping` returns its version and a random `epoch`. A different version is replaced; the same
version is left alone, because another kaglet command may be using it. A new epoch means the kernel restarted.

**Threads.** The control thread only hands work over: each operation runs in its own thread, and replies are queued
back to the control thread's event loop, because ZeroMQ sockets may be used from one thread only.

**Shell fallback.** If `ping` gets no answer on control, the same requests are run through `execute_request` and the
replies return as a `display_data` with type `application/vnd.kaglet+json` (buffers in base64). No streaming.

## Operations

| Group   | Operations                                                                     |
| ------- | ------------------------------------------------------------------------------ |
| General | `ping`, `stats`, `vars`, `cell.status`, `flow.ack`, `stream.cancel`            |
| Files   | `fs.list`, `fs.stat`, `fs.read`, `fs.write`, `fs.commit`, `fs.abort`, `fs.remove`, `fs.mkdir`, `fs.move` |
| Sync    | `sync.plan`, `sync.apply`, `mod.evict`                            |
| Jobs    | `job.start`, `job.list`, `job.read` (waits up to a few seconds for more), `job.stop`, `job.remove`                |
| Streams | `term.open`, `term.resize`, `tcp.open`, `stream.write`, `stream.eof`           |
| Kaggle  | `input.attach`                                                                 |
