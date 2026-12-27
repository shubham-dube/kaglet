"""The kaglet agent. This file runs inside the kernel on Kaggle, not on your machine.

Rules (AGENTS.md 5): standard library only, Python 3.9+, never print, never touch the user's variables,
never raise into the user's code. See docs/architecture/protocol.md.
"""

import collections
import hashlib
import importlib
import json
import os
import queue
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tarfile
import threading
import time
import uuid

PROTOCOL = 1
VERSION = "@VERSION@"
EPOCH = uuid.uuid4().hex
WINDOW = 64  # stream pieces sent ahead of the client's acknowledgement
CHUNK = 64 * 1024
STREAM_IDLE_LIMIT = 180  # seconds without a word from the client before its streams are closed
HOME = os.environ.get("KAGLET_REMOTE_HOME", "/tmp/kaglet")
WORKING = "/kaggle/working"
META = ".kaglet"

OPS = {}
STREAMS = {}  # request id -> Stream
RESULTS = collections.OrderedDict()  # rid -> Once, so that a repeated request is not carried out twice
CELLS = collections.OrderedDict()  # msg_id -> "running" | "ok" | "error"
LAST_SEEN = {}  # client session -> time
STATE = threading.RLock()
SYNC_LOCK = threading.Lock()
KERNEL = None


class OpError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.data = data


def op(name, inline=False, once=False):
    """inline: runs on the control thread, in order, so must be instant. once: has effects; never repeated."""

    def register(fn):
        OPS[name] = (fn, inline, once)
        return fn

    return register


class Once:
    def __init__(self):
        self.done = threading.Event()
        self.reply = None


class Call:
    """One request and the way back to whoever sent it."""

    def __init__(self, sock, ident, header):
        self.sock = sock
        self.ident = ident
        self.header = header
        self.id = header["msg_id"]
        self.session = header.get("session", "")
        self.seq = 0
        self.lock = threading.Lock()

    def reply(self, content, buffers=()):
        with self.lock:
            content["seq"] = self.seq
            self.seq += 1
            KERNEL.control_thread.io_loop.add_callback(self._send, content, [bytes(b) for b in buffers])

    def _send(self, content, buffers):
        try:
            KERNEL.session.send(
                self.sock,
                "kaglet_reply",
                content,
                parent={"header": self.header},
                ident=self.ident,
                buffers=buffers or None,
            )
        except Exception:  # the client is gone; there is nobody to tell
            pass

    def finish(self, data=None, buffers=()):
        self.reply({"final": True, "ok": True, "data": data}, buffers)

    def fail(self, code, message, data=None):
        self.reply({"final": True, "ok": False, "error": {"code": code, "message": message, "data": data}})


class ShellCall(Call):
    """Used when control messages do not get through: the reply is collected and shown by a shell cell."""

    def __init__(self):
        Call.__init__(self, None, None, {"msg_id": uuid.uuid4().hex, "session": "shell"})
        self.out = None
        self.done = threading.Event()

    def reply(self, content, buffers=()):
        self.out = (content, [bytes(b) for b in buffers])
        self.done.set()


def on_request(sock, ident, parent):
    call = Call(sock, ident, parent["header"])
    LAST_SEEN[call.session] = time.monotonic()
    try:
        content = parent["content"]
        dispatch(call, content, [bytes(b) for b in parent.get("buffers") or []])
    except Exception as e:
        call.fail("bad_request", repr(e))


def dispatch(call, content, buffers):
    name = content.get("op")
    if name not in OPS:
        return call.fail("unknown_op", "This agent does not know %r" % name)
    fn, inline, once = OPS[name]
    args = content.get("args") or {}
    if inline:
        return run(fn, call, args, buffers)
    rid = content.get("rid")
    record = None
    if once and rid:
        with STATE:
            record = RESULTS.get(rid)
            first = record is None
            if first:
                record = RESULTS[rid] = Once()
                while len(RESULTS) > 200:
                    RESULTS.popitem(last=False)
        if not first:

            def repeat():
                record.done.wait()
                call.reply(dict(record.reply))

            return spawn(repeat)
    spawn(lambda: run(fn, call, args, buffers, record))


def spawn(fn):
    threading.Thread(target=fn, name="kaglet", daemon=True).start()


def run(fn, call, args, buffers, record=None):
    try:
        result = fn(call, buffers, **args)
        if result is LATER:
            return
        data, out = result if isinstance(result, tuple) else (result, ())
        content = {"final": True, "ok": True, "data": data}
    except OpError as e:
        out = ()
        content = {"final": True, "ok": False, "error": {"code": e.code, "message": str(e), "data": e.data}}
    except FileNotFoundError as e:
        out = ()
        content = _failure("not_found", "No such file: %s" % e.filename)
    except PermissionError as e:
        out = ()
        content = _failure("denied", "Not allowed: %s" % e.filename)
    except OSError as e:
        out = ()
        content = _failure("disk_full" if e.errno == 28 else "os_error", str(e))
    except Exception as e:
        out = ()
        content = _failure("agent_error", "%s: %s" % (type(e).__name__, e))
    if record is not None:
        record.reply = dict(content)
        record.done.set()
    call.reply(content, out)


def _failure(code, message):
    return {"final": True, "ok": False, "error": {"code": code, "message": message, "data": None}}


LATER = object()  # the operation replies by itself


# ---------------------------------------------------------------- general


@op("ping", inline=True)
def ping(call, buffers):
    return {
        "protocol": PROTOCOL,
        "version": VERSION,
        "epoch": EPOCH,
        "pid": os.getpid(),
        "python": sys.version.split()[0],
        "kaggle": "KAGGLE_KERNEL_RUN_TYPE" in os.environ,
        "busy": bool(CELLS) and next(reversed(CELLS.values())) == "running",
        "received": sum(len(b) for b in buffers),
    }


@op("cell.status", inline=True)
def cell_status(call, buffers, id):
    return {"state": CELLS.get(id, "unknown")}


def _msg_id():
    parent = KERNEL.get_parent("shell") if hasattr(KERNEL, "get_parent") else {}
    return (parent.get("header") or {}).get("msg_id")


def _before_cell(*_):
    try:
        with STATE:
            CELLS.pop(_msg_id(), None)
            CELLS[_msg_id()] = "running"
            while len(CELLS) > 200:
                CELLS.popitem(last=False)
    except Exception:
        pass


def _after_cell(result=None, *_):
    try:
        with STATE:
            CELLS[_msg_id()] = "ok" if getattr(result, "success", True) else "error"
    except Exception:
        pass


@op("stats")
def stats(call, buffers):
    def cpu():
        with open("/proc/stat") as f:
            v = [int(x) for x in f.readline().split()[1:]]
        return sum(v[:8]), v[3] + v[4]

    out = {"cpus": len(os.sched_getaffinity(0)), "gpus": []}
    total1, idle1 = cpu()
    time.sleep(0.25)
    total2, idle2 = cpu()
    out["cpu_percent"] = round(100.0 * (1 - (idle2 - idle1) / max(1, total2 - total1)), 1)
    mem = {}
    with open("/proc/meminfo") as f:
        for line in f:
            key, value = line.split(":")
            mem[key] = int(value.split()[0]) * 1024
    out["memory_total"] = mem["MemTotal"]
    out["memory_used"] = mem["MemTotal"] - mem.get("MemAvailable", 0)
    where = WORKING if os.path.isdir(WORKING) else os.getcwd()
    disk = shutil.disk_usage(where)
    out["disk_path"], out["disk_total"], out["disk_used"] = where, disk.total, disk.used
    try:
        text = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
        ).stdout.decode()
        for line in text.strip().splitlines():
            name, util, used, total, temp = [x.strip() for x in line.split(",")]
            out["gpus"].append(
                {
                    "name": name,
                    "percent": _num(util),
                    "memory_used": (_num(used) or 0) * 2**20,
                    "memory_total": (_num(total) or 0) * 2**20,
                    "temperature": _num(temp),
                }
            )
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return out


def _num(text):
    try:
        return float(text)
    except ValueError:
        return None


@op("vars")
def variables(call, buffers):
    shell = KERNEL.shell
    hidden = set(getattr(shell, "user_ns_hidden", {}))
    out = []
    for name, value in list(shell.user_ns.items()):
        kind = type(value).__name__
        if (
            name.startswith("_")
            or name in hidden
            or kind in ("module", "function", "type", "builtin_function_or_method")
        ):
            continue
        item = {"name": name, "type": kind, "info": ""}
        try:
            shape = getattr(value, "shape", None)
            if shape is not None:
                item["info"] = "x".join(str(n) for n in tuple(shape))
                if getattr(value, "dtype", None) is not None:
                    item["info"] += " " + str(value.dtype)
            elif isinstance(value, (bool, int, float, complex, type(None))):
                item["info"] = repr(value)[:80]
            elif isinstance(value, str):
                item["info"] = repr(value[:77]) + ("..." if len(value) > 77 else "")
            elif isinstance(value, (list, tuple, dict, set, frozenset, bytes)):
                item["info"] = "%d items" % len(value)
        except Exception:
            pass
        out.append(item)
    return {"vars": sorted(out, key=lambda v: v["name"].lower())}


# ---------------------------------------------------------------- files


def full(path):
    base = WORKING if os.path.isdir(WORKING) else os.getcwd()
    return os.path.normpath(os.path.join(base, os.path.expanduser(path or ".")))


def sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def describe(path, name):
    st = os.lstat(path)
    link = os.path.islink(path)
    if link and os.path.exists(path):
        st = os.stat(path)
    kind = "dir" if os.path.isdir(path) else "file" if os.path.isfile(path) else "other"
    return {"path": name, "type": kind, "size": st.st_size, "mtime_ns": st.st_mtime_ns, "link": link}


@op("fs.stat")
def fs_stat(call, buffers, path, sha=False):
    where = full(path)
    out = describe(where, where)
    if sha and out["type"] == "file":
        out["sha256"] = sha_file(where)
    return out


@op("fs.list")
def fs_list(call, buffers, path=".", recursive=False, limit=20000):
    where = full(path)
    if not os.path.isdir(where):
        return {
            "root": os.path.dirname(where),
            "entries": [describe(where, os.path.basename(where))],
            "cut": False,
            "single": True,
        }
    entries, cut = [], False
    stack = [""]
    while stack and not cut:
        rel = stack.pop()
        with os.scandir(os.path.join(where, rel)) as it:
            for entry in sorted(it, key=lambda e: e.name):
                name = os.path.join(rel, entry.name)
                if len(entries) >= limit:
                    cut = True
                    break
                try:
                    item = describe(entry.path, name)
                except OSError:
                    continue
                entries.append(item)
                if recursive and item["type"] == "dir" and not item["link"]:
                    stack.append(name)
    entries.sort(key=lambda e: e["path"])
    return {"root": where, "entries": entries, "cut": cut}


@op("fs.read")
def fs_read(call, buffers, path, offset=0, length=CHUNK, mtime_ns=None):
    where = full(path)
    with open(where, "rb") as f:
        st = os.fstat(f.fileno())
        if mtime_ns is not None and st.st_mtime_ns != mtime_ns:
            raise OpError("changed", "The file changed while it was being read: %s" % where)
        f.seek(offset)
        data = f.read(length)
    return {"size": st.st_size, "mtime_ns": st.st_mtime_ns}, [data]


def part_path(path, id):
    if not id.isalnum():
        raise OpError("bad_request", "Bad upload id")
    return os.path.join(os.path.dirname(path), ".kaglet-%s.part" % id)


@op("fs.write")
def fs_write(call, buffers, path, id, offset):
    part = part_path(full(path), id)
    os.makedirs(os.path.dirname(part), exist_ok=True)
    fd = os.open(part, os.O_WRONLY | os.O_CREAT, 0o644)
    try:
        view, at = memoryview(buffers[0]), offset
        while view:
            n = os.pwrite(fd, view, at)
            view, at = view[n:], at + n
    finally:
        os.close(fd)
    return {}


@op("fs.commit", once=True)
def fs_commit(call, buffers, path, id, sha256, size):
    where = full(path)
    part = part_path(where, id)
    if size == 0:
        os.makedirs(os.path.dirname(part), exist_ok=True)
        open(part, "wb").close()
    if os.path.getsize(part) != size or sha_file(part) != sha256:
        os.unlink(part)
        raise OpError("corrupt", "The upload arrived damaged; nothing was changed")
    os.replace(part, where)
    return {"path": where}


@op("fs.abort")
def fs_abort(call, buffers, path, id):
    try:
        os.unlink(part_path(full(path), id))
    except OSError:
        pass
    return {}


@op("fs.remove", once=True)
def fs_remove(call, buffers, path, recursive=False):
    where = full(path)
    if where in ("/", "/kaggle", WORKING, "/kaggle/input", os.path.expanduser("~")):
        raise OpError("denied", "Refusing to remove %s" % where)
    if os.path.isdir(where) and not os.path.islink(where):
        if recursive:
            shutil.rmtree(where)
        else:
            os.rmdir(where)
    else:
        os.unlink(where)
    return {"path": where}


@op("fs.mkdir")
def fs_mkdir(call, buffers, path):
    os.makedirs(full(path), exist_ok=True)
    return {"path": full(path)}


@op("fs.move", once=True)
def fs_move(call, buffers, source, target):
    if os.path.exists(full(target)):
        raise OpError("exists", "Already there: %s" % full(target))
    os.rename(full(source), full(target))
    return {"path": full(target)}


# ---------------------------------------------------------------- sync


def manifest_path(root):
    return os.path.join(root, META, "manifest.json")


def read_manifest(root):
    """What we put there, and what we were putting there if the last sync was cut short."""
    try:
        with open(manifest_path(root)) as f:
            value = json.load(f)
        return dict(value["files"]), dict(value.get("going") or {})
    except (OSError, ValueError, KeyError, TypeError):
        return {}, {}


def write_json(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = "%s.%s.tmp" % (path, uuid.uuid4().hex[:8])
    with open(temp, "w") as f:
        json.dump(value, f)
    os.replace(temp, path)


def inside(root, rel):
    """The place for a synced file, refusing anything that would land outside the project."""
    parts = rel.split("/")
    if not rel or rel.startswith("/") or "\\" in rel or "\0" in rel or ".." in parts or parts[0] == META:
        raise OpError("bad_path", "Bad path: %r" % rel)
    where = os.path.join(root, *parts)
    parent = os.path.realpath(os.path.dirname(where))
    real = os.path.realpath(root)
    if parent != real and not parent.startswith(real + os.sep):
        raise OpError("bad_path", "%s leads outside the project through a link" % rel)
    return where


def remote_sha(where):
    try:
        return sha_file(where) if os.path.isfile(where) else ("dir" if os.path.isdir(where) else None)
    except FileNotFoundError:
        return None


def compare(root, files, force):
    known, going = read_manifest(root)
    plan = {"upload": [], "conflicts": [], "delete": [], "kept": [], "same": 0}
    for rel, sha in files.items():
        there = remote_sha(inside(root, rel))
        if there == sha:
            plan["same"] += 1
        elif there == "dir" or (there and there not in (known.get(rel), going.get(rel)) and not force):
            plan["conflicts"].append(rel)
        else:
            plan["upload"].append(rel)
    for rel, sha in dict(going, **known).items():
        if rel in files:
            continue
        there = remote_sha(inside(root, rel))
        ours = there is not None and there in (sha, going.get(rel))
        if ours or (force and there not in (None, "dir")):
            plan["delete"].append(rel)
        elif there is not None:
            plan["kept"].append(rel)
    return plan


@op("sync.plan")
def sync_plan(call, buffers, root, files, force=False):
    root = full(root)
    with SYNC_LOCK:
        plan = compare(root, files, force)
    plan["root"] = root
    return plan


@op("sync.apply", once=True)
def sync_apply(call, buffers, root, files, bundle=None, force=False):
    root = full(root)
    with SYNC_LOCK:
        plan = compare(root, files, force)
        if plan["conflicts"]:
            raise OpError("conflict", "Files changed on the runtime", {"paths": plan["conflicts"]})
        stage = os.path.join(root, META, "stage-" + uuid.uuid4().hex[:8])
        os.makedirs(stage)
        try:
            ready = {}
            if bundle:
                with tarfile.open(full(bundle)) as tar:
                    for i, member in enumerate(tar):
                        if member.name not in files or not member.isfile():
                            raise OpError("bad_bundle", "Unexpected entry %r" % member.name)
                        temp = os.path.join(stage, str(i))
                        with open(temp, "wb") as out:
                            shutil.copyfileobj(tar.extractfile(member), out, 1 << 20)
                        if sha_file(temp) != files[member.name]:
                            raise OpError("corrupt", "%s arrived damaged; nothing was changed" % member.name)
                        os.chmod(temp, 0o755 if member.mode & 0o100 else 0o644)
                        ready[member.name] = temp
            missing = [rel for rel in plan["upload"] if rel not in ready]
            if missing:
                raise OpError("changed", "The runtime changed during the sync", {"paths": missing})
            known, _ = read_manifest(root)
            # Written before the files, so that a crash half way never makes our own files look like someone else's.
            write_json(manifest_path(root), {"files": known, "going": {r: files[r] for r in ready}})
            for rel, temp in ready.items():
                where = inside(root, rel)
                os.makedirs(os.path.dirname(where), exist_ok=True)
                os.replace(temp, where)
                forget_bytecode(where)
            for rel in plan["delete"]:
                where = inside(root, rel)
                os.unlink(where)
                forget_bytecode(where)
                prune(os.path.dirname(where), root)
            write_json(manifest_path(root), {"files": files})
        finally:
            shutil.rmtree(stage, ignore_errors=True)
            if bundle:
                try:
                    os.unlink(full(bundle))
                except OSError:
                    pass
    importlib.invalidate_caches()
    if root not in sys.path:
        sys.path.insert(0, root)
    changed = {inside(root, rel) for rel in list(ready) + plan["delete"]}
    loaded = sorted(name for name, path in project_modules(root) if path in changed)
    return {"root": root, "sent": sorted(ready), "deleted": plan["delete"], "kept": plan["kept"], "loaded": loaded}


def forget_bytecode(where):
    # Python trusts bytecode by whole-second time and size, so a quick edit of the same length would be missed.
    folder, name = os.path.split(where)
    if name.endswith(".py"):
        cache = os.path.join(folder, "__pycache__")
        try:
            for entry in os.listdir(cache):
                if entry.startswith(name[:-3] + ".") and entry.endswith(".pyc"):
                    os.unlink(os.path.join(cache, entry))
        except OSError:
            pass


def prune(folder, root):
    while folder != root and folder.startswith(root + os.sep):
        if os.path.isdir(os.path.join(folder, "__pycache__")) and os.listdir(folder) == ["__pycache__"]:
            shutil.rmtree(os.path.join(folder, "__pycache__"), ignore_errors=True)
        try:
            os.rmdir(folder)
        except OSError:
            return
        folder = os.path.dirname(folder)


def project_modules(root):
    out = []
    for name, module in list(sys.modules.items()):
        path = getattr(module, "__file__", None)
        if name != "__main__" and isinstance(path, str) and os.path.abspath(path).startswith(root + os.sep):
            out.append((name, os.path.abspath(path)))
    return out


@op("mod.evict", once=True)
def mod_evict(call, buffers, root):
    names = sorted(name for name, _ in project_modules(full(root)))
    for name in names:
        sys.modules.pop(name, None)
    importlib.invalidate_caches()
    return {"modules": names}


# ---------------------------------------------------------------- jobs

WRAPPER = 'trap : TERM INT; "$@"; c=$?; echo $c > "$KAGLET_JOB/exit.tmp"; mv "$KAGLET_JOB/exit.tmp" "$KAGLET_JOB/exit"'


# The kernel ignores Ctrl+C between cells, and children inherit that; bash cannot undo it, so Python does.
LAUNCH = "import os,signal,sys;signal.signal(signal.SIGINT,signal.SIG_DFL);%sos.execvp(sys.argv[1],sys.argv[1:])"


def launcher(setup=""):
    return [sys.executable, "-S", "-c", LAUNCH % setup]


def job_dir(id):
    if not id.replace("-", "").isalnum():
        raise OpError("bad_request", "Bad job id")
    return os.path.join(HOME, "jobs", id)


def job_meta(id):
    try:
        with open(os.path.join(job_dir(id), "meta.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        raise OpError("not_found", "No such job: %s" % id)


def born(pid):
    """Start time of a live process, so that a reused pid is not mistaken for it. None if dead."""
    try:
        with open("/proc/%d/stat" % pid) as f:
            fields = f.read().rsplit(")", 1)[1].split()
        return None if fields[0] in "ZX" else fields[19]
    except (OSError, IndexError):
        return None


def job_state(meta):
    try:
        with open(os.path.join(job_dir(meta["id"]), "exit")) as f:
            return "done", int(f.read())
    except (OSError, ValueError):
        pass
    if meta.get("pid") and born(meta["pid"]) == meta["born"]:
        return "running", None
    try:  # it may have ended between the two looks
        with open(os.path.join(job_dir(meta["id"]), "exit")) as f:
            return "done", int(f.read())
    except (OSError, ValueError):
        return "lost", None


@op("job.start", once=True)
def job_start(call, buffers, id, command, cwd=None, env=None, name=None):
    folder = job_dir(id)
    if os.path.exists(folder):
        return dict(job_meta(id))
    cwd = full(cwd)
    if not os.path.isdir(cwd):
        raise OpError("not_found", "No such folder on the runtime: %s" % cwd)
    os.makedirs(folder)
    argv = ["bash", "-c", command] if isinstance(command, str) else list(command)
    with open(os.path.join(folder, "log"), "ab") as log:
        process = subprocess.Popen(
            launcher() + ["bash", "-c", WRAPPER, "kaglet"] + argv,
            cwd=cwd,
            env=child_env(dict(env or {}, KAGLET_JOB=folder)),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    meta = {
        "id": id,
        "name": name or (command if isinstance(command, str) else " ".join(command)),
        "cwd": cwd,
        "pid": process.pid,
        "born": born(process.pid),
        "started": time.time(),
    }
    write_json(os.path.join(folder, "meta.json"), meta)
    spawn(process.wait)
    return meta


def child_env(extra):
    env = dict(os.environ)
    if env.get("MPLBACKEND", "").startswith("module://"):
        env["MPLBACKEND"] = "Agg"  # the notebook backend does not exist outside a notebook
    env.pop("JPY_PARENT_PID", None)
    env["PYTHONUNBUFFERED"] = "1"
    env.update(extra)
    return env


@op("job.read")
def job_read(call, buffers, id, offset=0, length=CHUNK, wait=0):
    meta = job_meta(id)
    path = os.path.join(job_dir(id), "log")
    until = time.monotonic() + min(wait, 30)
    while True:
        state, code = job_state(meta)  # before reading, so that "done" means the log is complete
        size = os.path.getsize(path)
        if size > offset or state != "running" or time.monotonic() >= until:
            break
        time.sleep(0.05)
    if offset < 0:
        offset = max(0, size + offset)
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read(length)
    at = offset + len(data)
    return {"state": state, "exit": code, "offset": at, "end": state != "running" and at >= size}, [data]


@op("job.list")
def job_list(call, buffers):
    out = []
    folder = os.path.join(HOME, "jobs")
    for id in os.listdir(folder) if os.path.isdir(folder) else []:
        try:
            meta = job_meta(id)
        except OpError:
            continue
        meta["state"], meta["exit"] = job_state(meta)
        meta["log_size"] = os.path.getsize(os.path.join(job_dir(id), "log"))
        out.append(meta)
    return {"jobs": sorted(out, key=lambda m: m["started"])}


@op("job.stop", once=True)
def job_stop(call, buffers, id, grace=5, sig="TERM"):
    meta = job_meta(id)
    if job_state(meta)[0] == "running":
        try:
            os.killpg(meta["pid"], signal.SIGINT if sig == "INT" else signal.SIGTERM)
        except ProcessLookupError:
            pass
        until = time.monotonic() + grace
        while job_state(meta)[0] == "running" and time.monotonic() < until:
            time.sleep(0.05)
        if job_state(meta)[0] == "running":
            try:
                os.killpg(meta["pid"], signal.SIGKILL)
            except ProcessLookupError:
                pass
            sig = "KILL"
        if job_state(meta)[0] != "done":  # killed, or stopped before its wrapper was ready to write this
            with open(os.path.join(job_dir(id), "exit"), "w") as f:
                f.write({"INT": "130", "KILL": "137"}.get(sig, "143"))
    state, code = job_state(meta)
    return {"state": state, "exit": code}


@op("job.remove", once=True)
def job_remove(call, buffers, id):
    if job_state(job_meta(id))[0] == "running":
        raise OpError("busy", "The job is still running: %s" % id)
    shutil.rmtree(job_dir(id))
    return {}


# ---------------------------------------------------------------- streams: terminals and ports


class Stream:
    """Two-way bytes. `write` and `close` are given by the kind of stream."""

    def __init__(self, call, write, eof, close):
        self.call, self._write, self._eof, self._close = call, write, eof, close
        self.credit = threading.Semaphore(WINDOW)
        self.acked = 0
        self.closed = threading.Event()
        self.todo = queue.Queue()
        self.fd = None
        with STATE:
            STREAMS[call.id] = self
        spawn(self._writer)

    def _writer(self):
        while True:
            item = self.todo.get()
            if item is None:
                return
            call, data = item
            try:
                self._eof() if data is None else self._write(data)
                call.finish({})
            except (OSError, ValueError) as e:
                call.fail("closed", str(e))

    def emit(self, data):
        while not self.credit.acquire(timeout=1):
            if self.closed.is_set():
                raise OSError("closed")
        self.call.reply({"data": None}, [data])

    def close(self):
        with STATE:
            if self.closed.is_set():
                return
            self.closed.set()
            STREAMS.pop(self.call.id, None)
        self.todo.put(None)
        try:
            self._close()
        except OSError:
            pass


def get_stream(id):
    stream = STREAMS.get(id)
    if stream is None:
        raise OpError("closed", "That stream is closed")
    return stream


@op("flow.ack", inline=True)
def flow_ack(call, buffers, id, seq):
    stream = STREAMS.get(id)
    if stream is not None:
        for _ in range(max(0, seq + 1 - stream.acked)):
            stream.credit.release()
        stream.acked = max(stream.acked, seq + 1)
    return {}


@op("stream.write", inline=True)
def stream_write(call, buffers, id):
    get_stream(id).todo.put((call, buffers[0]))
    return LATER


@op("stream.eof", inline=True)
def stream_eof(call, buffers, id):
    get_stream(id).todo.put((call, None))
    return LATER


@op("stream.cancel", inline=True)
def stream_cancel(call, buffers, id):
    stream = STREAMS.get(id)
    if stream is not None:
        spawn(stream.close)
    return {}


CTTY = "import fcntl,termios;os.setsid();fcntl.ioctl(0,termios.TIOCSCTTY,0);"


@op("term.open")
def term_open(call, buffers, command=None, cwd=None, cols=80, rows=24, term="xterm-256color"):
    import pty

    folder = full(cwd)
    if not os.path.isdir(folder):
        folder = full(".")
    master, slave = pty.openpty()
    set_size(master, cols, rows)
    process = subprocess.Popen(
        launcher(CTTY) + (command or ["bash", "-i"]),
        stdin=slave,
        stdout=slave,
        stderr=slave,
        cwd=folder,
        env=child_env({"TERM": term}),
    )
    os.close(slave)

    def write(data):
        while data:
            data = data[os.write(master, data) :]

    def close():
        try:
            os.killpg(process.pid, signal.SIGHUP)
        except OSError:
            process.kill()

    stream = Stream(call, write, lambda: write(b"\x04"), close)
    stream.fd = master
    try:
        while True:
            data = os.read(master, CHUNK)
            if not data:
                break
            stream.emit(data)
    except OSError:  # Linux reports the end of a terminal as an error
        pass
    stream.close()
    try:
        code = process.wait(10)
    except subprocess.TimeoutExpired:
        process.kill()
        code = process.wait()
    os.close(master)
    return {"exit": code}


def set_size(fd, cols, rows):
    import fcntl
    import termios

    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


@op("term.resize", inline=True)
def term_resize(call, buffers, id, cols, rows):
    set_size(get_stream(id).fd, cols, rows)
    return {}


@op("tcp.open")
def tcp_open(call, buffers, port, host="127.0.0.1"):
    try:
        sock = socket.create_connection((host, port), timeout=10)
    except OSError as e:
        raise OpError("refused", "Nothing answers on port %d of the runtime (%s)" % (port, e))
    sock.settimeout(None)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def close():
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    stream = Stream(call, sock.sendall, lambda: sock.shutdown(socket.SHUT_WR), close)
    call.reply({"data": "open"})
    stream.acked = 1  # the "open" piece used no credit
    try:
        while True:
            data = sock.recv(CHUNK)
            if not data:
                break
            stream.emit(data)
    except OSError:
        pass
    stream.close()
    sock.close()
    return {}


def reaper():
    while True:
        time.sleep(30)
        now = time.monotonic()
        for stream in list(STREAMS.values()):
            if now - LAST_SEEN.get(stream.call.session, 0) > STREAM_IDLE_LIMIT:
                stream.close()


# ---------------------------------------------------------------- Kaggle

ATTACH = {
    "dataset": "dataset_download",
    "competition": "competition_download",
    "model": "model_download",
    "notebook": "notebook_output_download",
}


@op("input.attach", once=True)
def input_attach(call, buffers, kind, handle, timeout=600):
    if kind not in ATTACH:
        raise OpError("bad_request", "Unknown kind of input: %s" % kind)
    code = "import sys, kagglehub; print('KAGLET:' + getattr(kagglehub, sys.argv[1])(sys.argv[2]))"
    try:
        done = subprocess.run(
            [sys.executable, "-c", code, ATTACH[kind], handle],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise OpError("timeout", "Kaggle did not attach %s in %d seconds" % (handle, timeout))
    text = done.stdout.decode("utf-8", "replace").strip()
    for line in text.splitlines():
        if line.startswith("KAGLET:"):
            return {"path": line[7:]}
    raise OpError("attach_failed", text.splitlines()[-1] if text else "kagglehub said nothing")


# ---------------------------------------------------------------- start


def shell_call(request):
    """Fallback for servers that do not pass control messages: called from a shell cell."""
    import base64

    from IPython.display import publish_display_data

    call = ShellCall()
    dispatch(call, request, [base64.b64decode(b) for b in request.get("buffers", [])])
    call.done.wait()
    content, buffers = call.out
    content["buffers"] = [base64.b64encode(b).decode() for b in buffers]
    publish_display_data({"application/vnd.kaglet+json": content})


def install():
    global KERNEL
    from IPython import get_ipython

    shell = get_ipython()
    old = sys.modules.get("_kaglet_agent")
    if old is not None:
        for name, hook in (("pre_run_cell", old._before_cell), ("post_run_cell", old._after_cell)):
            try:
                shell.events.unregister(name, hook)
            except ValueError:
                pass
    KERNEL = shell.kernel
    KERNEL.control_handlers["kaglet_request"] = on_request
    shell.events.register("pre_run_cell", _before_cell)
    shell.events.register("post_run_cell", _after_cell)
    spawn(reaper)


def running(version):
    """Two kaglet commands may start together; the second must not wipe the first one's terminals and ports."""
    old = sys.modules.get("_kaglet_agent")
    return old is not None and old.VERSION == version


if __name__ == "_kaglet_agent" and not running(VERSION):
    install()
    sys.modules["_kaglet_agent"] = type(sys)("_kaglet_agent")
    sys.modules["_kaglet_agent"].__dict__.update(globals())
