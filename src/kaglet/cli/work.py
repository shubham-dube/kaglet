"""The daily loop: sync, run, exec, notebooks, jobs, stats."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import os
import shlex
import shutil
import signal
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import click
from watchfiles import awatch

from ..agent.link import AgentLink
from ..errors import KagletError, KernelDied, LinkLost, NotConnected, UsageError
from ..features import jobs, notebook
from ..features.sync import Ignore, SyncResult, sync
from ..runtime import Runtime
from . import watching
from .app import App, command, plain
from .gitbash import restore
from .output import one_line, size
from .pulling import bringing_results


async def do_sync(app: App, agent: AgentLink, *, force: bool = False, dry_run: bool = False) -> SyncResult:
    result = await sync(agent, app.config, force=force, dry_run=dry_run)
    app.out.data["sync"] = {k: v for k, v in vars(result).items()}
    if result.skipped:
        app.out.warn(f"Too big, not synced: {', '.join(result.skipped[:5])} (use `kaglet put` or a Kaggle dataset)")
    if result.links:
        app.out.warn(f"Links are not synced: {', '.join(result.links[:5])}")
    if result.kept:
        app.out.warn(f"Deleted here but changed on the runtime, so kept there: {', '.join(result.kept[:5])}")
    return result


def summary(result: SyncResult) -> str:
    if not result.changed:
        return "Already up to date."
    word = "Would send" if result.dry_run else "Sent"
    lines = [f"{word} {len(result.sent)}, deleted {len(result.deleted)} → {result.root}"]
    lines += [f"  + {p}" for p in result.sent[:10]] + [f"  - {p}" for p in result.deleted[:10]]
    more = max(0, len(result.sent) - 10) + max(0, len(result.deleted) - 10)
    return "\n".join(lines + ([f"  … and {more} more"] if more else []))


async def tell_loaded(app: App, agent: AgentLink, result: SyncResult, reload: bool) -> None:
    if reload:
        gone = (await agent.call("mod.evict", root=app.config.remote_dir)).data["modules"]
        app.out.data["reloaded"] = gone
        if gone:
            app.out.say(f"The next import loads the new code: {', '.join(gone[:8])}")
    elif result.loaded:
        app.out.warn(
            f"The kernel still has the old code of: {', '.join(result.loaded[:8])}. "
            "Use --reload, then import again (objects you already made keep the old code)."
        )


@click.command("sync")
@click.option("--force", is_flag=True, help="Replace files that were changed on the runtime.")
@click.option("-n", "--dry-run", is_flag=True, help="Only show what would happen.")
@click.option("--reload", is_flag=True, help="Make the kernel forget old versions of your modules.")
@command
async def sync_(app: App, force: bool, dry_run: bool, reload: bool) -> None:
    """Send changed files to the runtime. Works while a cell is running."""
    async with app.agent(start=True) as agent:
        result = await do_sync(app, agent, force=force, dry_run=dry_run)
        app.out.done(summary(result))
        if not dry_run:
            await tell_loaded(app, agent, result, reload)


QUIET = float(os.environ.get("KAGLET_QUIET", 45 * 60))  # seconds without a save before dev lets go


@click.command()
@click.option("--reload", is_flag=True, help="Make the kernel forget old versions of your modules at each change.")
@command
async def dev(app: App, reload: bool) -> None:
    """Keep the runtime in step with your folder: syncs at every save, until Ctrl+C."""
    if app.out.as_json:
        raise UsageError("dev does not support --json")
    while True:
        try:
            await _dev(app, reload)
            app.out.say(
                f"{time.strftime('%H:%M:%S')}  Nothing saved for {QUIET // 60:.0f} minutes, so kaglet let go of the session; "
                "Kaggle may end it. Your next save connects again."
            )
            await anext(_changes(app))
        except LinkLost:
            app.out.warn("Still no connection to Kaggle; trying again. Ctrl+C stops.")
            await asyncio.sleep(5)
        except NotConnected:
            if not app.may_start:
                raise
            app.out.warn("The Kaggle session has ended. A new one opens at your next save. Ctrl+C stops.")
            await anext(_changes(app))


async def _changes(app: App, stop: asyncio.Event | None = None) -> AsyncIterator[None]:
    """Yields when something that is synced has changed."""
    root = app.config.root
    async for changes in awatch(root, debounce=300, step=50, stop_event=stop):
        ignore = Ignore(app.config)
        paths = [Path(p).relative_to(root).as_posix() for _, p in changes]
        if any(not any(ignore.ignored(part, True) for part in _up(p)) for p in paths):
            yield


async def _dev(app: App, reload: bool) -> None:
    async with app.runtime(start=True) as runtime:

        async def once() -> None:
            try:
                agent = await runtime.agent(app.wait)
                result = await do_sync(app, agent)
                if result.changed:
                    app.out.done(f"{time.strftime('%H:%M:%S')}  {summary(result)}")
                await tell_loaded(app, agent, result, reload and result.changed)
            except (KernelDied, TimeoutError):
                runtime.forget_agent()
                app.out.warn("The kernel restarted; setting up again at the next change.")
            except (LinkLost, NotConnected):
                raise
            except KagletError as e:
                app.out.failure(e)

        await once()
        app.out.say("Watching for changes. Ctrl+C stops.")
        stop, last = asyncio.Event(), time.monotonic()

        async def gone() -> None:
            await runtime.socket.gone.wait()
            stop.set()

        async def quiet() -> None:
            """An open connection keeps a session alive. Nobody working is no reason to use up Kaggle hours."""
            while True:
                await asyncio.sleep(min(60, QUIET))
                if time.monotonic() - last < QUIET:
                    continue
                with contextlib.suppress(KagletError, TimeoutError):
                    found = (await (await runtime.agent()).call("job.list")).data["jobs"]
                    if not any(j["state"] == "running" for j in found) and not await runtime.busy():
                        return stop.set()

        tasks = [asyncio.create_task(gone()), asyncio.create_task(quiet())]
        try:
            async for _ in _changes(app, stop):
                last = time.monotonic()
                await once()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if runtime.socket.gone.is_set():
            await once()  # says why


def _up(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]


# ---------------------------------------------------------------- jobs


async def follow(app: App, agent: AgentLink, id: str, offset: int = 0, *, stop_on_interrupt: bool = True) -> int:
    log = jobs.Follow(agent, id, offset)
    try:
        async with bringing_results(app, agent):
            async for piece in log:
                app.out.raw(piece)
    except asyncio.CancelledError:
        if stop_on_interrupt:
            task = asyncio.current_task()
            if task:
                task.uncancel()
            app.out.say("\nStopping the job…")
            try:
                await agent.call("job.stop", id=id, sig="INT", timeout=15)
            except (KagletError, TimeoutError):
                app.out.warn(f"No connection, so it may still be running. Later: kaglet job stop {id}")
        raise
    app.out.data.update(job=id, state=log.state, exit=log.exit)
    if log.state == "lost":
        raise KagletError(f"Job {id} ended without saying how; it may have run out of memory.", code="job_lost")
    return log.exit if log.exit is not None else 1


def shown_width() -> dict[str, str]:
    return {"COLUMNS": str(shutil.get_terminal_size().columns)}


@click.command(context_settings={"ignore_unknown_options": True, "allow_interspersed_args": False})
@click.option("-d", "--detach", is_flag=True, help="Leave it running and return.")
@click.option("--no-sync", is_flag=True, help="Do not sync first.")
@click.option("--force", is_flag=True, help="Replace files that were changed on the runtime.")
@click.argument("script")
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
@command
async def run(app: App, detach: bool, no_sync: bool, force: bool, script: str, args: tuple[str, ...]) -> int:
    """Sync, then run a script on Kaggle: kaglet run train.py --epochs 3

    It runs as a job, in its own process: the kernel stays free, and a lost connection does not hurt it. Ctrl+C stops
    it. The exit code is the script's own.
    """
    script = script.replace("\\", "/")
    if not (app.config.root / script).is_file():
        raise UsageError(f"No such script in the project: {script}", hint="For other commands use `kaglet sh`.")
    if script.endswith(".ipynb"):
        raise UsageError("That is a notebook.", hint=f"Use `kaglet notebook {script}`.")
    async with app.agent(start=True) as agent:
        if not no_sync:
            result = await do_sync(app, agent, force=force)
            if result.changed:
                app.out.say(f"Synced {len(result.sent)} file(s)")
        program = ["bash"] if script.endswith(".sh") else ["python"]
        cwd = app.config.remote_dir
        env = {"PYTHONPATH": cwd, **shown_width(), **app.config.env}
        job = await jobs.start(agent, [*program, script, *map(restore, args)], cwd=cwd, env=env)
        if detach:
            app.out.data["job"] = job["id"]
            app.out.done(f"Job {job['id']} is running. Follow it: kaglet job logs -f {job['id']}")
            watching.watch(app, job["id"])
            watching.say_watching(app, job["id"])
            return 0
        return await follow(app, agent, job["id"])


@click.command(context_settings={"ignore_unknown_options": True, "allow_interspersed_args": False})
@click.option("-d", "--detach", is_flag=True, help="Leave it running and return.")
@click.argument("command_line", nargs=-1, required=True, type=click.UNPROCESSED)
@command
async def sh(app: App, detach: bool, command_line: tuple[str, ...]) -> int:
    """Run a shell command on Kaggle: kaglet sh nvidia-smi · kaglet sh 'ls | wc -l'

    Use single quotes around anything with $ in it. In double quotes your own terminal fills it in first.
    """
    command_line = tuple(map(restore, command_line))
    text = command_line[0] if len(command_line) == 1 else shlex.join(command_line)
    async with app.agent(start=True) as agent:
        there = (await agent.call("fs.mkdir", path=app.config.remote_dir)).data["path"]
        job = await jobs.start(agent, text, cwd=there, env={**shown_width(), **app.config.env})
        if detach:
            app.out.data["job"] = job["id"]
            app.out.done(f"Job {job['id']} is running. Follow it: kaglet job logs -f {job['id']}")
            watching.watch(app, job["id"])
            watching.say_watching(app, job["id"])
            return 0
        code = await follow(app, agent, job["id"])
        await agent.call("job.remove", id=job["id"])
        return code


@click.group()
def job() -> None:
    """Background work on the runtime."""


@job.command("ls")
@command
async def job_ls(app: App) -> None:
    """List jobs."""
    async with app.agent() as agent:
        found = (await agent.call("job.list")).data["jobs"]
    app.out.data["jobs"] = found
    rows = []
    for j in found:
        state = f"exit {j['exit']}" if j["state"] == "done" else j["state"]
        rows.append(
            [
                j["id"],
                state,
                time.strftime("%H:%M", time.localtime(j["started"])),
                size(j["log_size"]),
                one_line(j["name"]),
            ]
        )
    app.out.table(rows, "id", "state", "started", "log", "command")


@job.command("logs")
@click.argument("id", required=False)
@click.option("-f", "--follow", "follow_", is_flag=True, help="Keep following. Ctrl+C leaves the job running.")
@click.option("--tail", type=int, help="Only the last N kilobytes.")
@command
async def job_logs(app: App, id: str | None, follow_: bool, tail: int | None) -> int:
    """Print a job's output (the latest job, if no id is given)."""
    async with app.agent() as agent:
        id = await jobs.resolve(agent, id)
        offset = -1024 * tail if tail else 0
        if follow_:
            try:
                return await follow(app, agent, id, offset, stop_on_interrupt=False)
            except asyncio.CancelledError:
                watching.watch(app, id)
                app.out.say(f"\nStill running, and still watched in the background. Stop it: kaglet job stop {id}")
                raise
        while True:
            reply = await agent.call("job.read", id=id, offset=offset, length=jobs.PIECE)
            app.out.raw(reply.body)
            offset = reply.data["offset"]
            if len(reply.body) < jobs.PIECE:
                break
        app.out.data.update(job=id, state=reply.data["state"], exit=reply.data["exit"])
    return 0


@job.command("watch")
@click.argument("id", required=False)
@click.option("--here", is_flag=True, hidden=True)
@command
async def job_watch(app: App, id: str | None, here: bool) -> int:
    """Stay with a running job in the background, so that Kaggle does not end the session under it.

    Kaggle ends a session that nobody is connected to. `run -d` and `sh -d` do this by themselves.
    """
    if here and id:
        return await watching.stay(app, id)
    async with app.agent() as agent:
        id = await jobs.resolve(agent, id)
    watching.watch(app, id)
    watching.say_watching(app, id)
    return 0


@job.command("stop")
@click.argument("id", required=False)
@command
async def job_stop(app: App, id: str | None) -> None:
    """Stop a job: politely, then after five seconds by force."""
    async with app.agent() as agent:
        id = await jobs.resolve(agent, id)
        reply = (await agent.call("job.stop", id=id)).data
    app.out.data = {"job": id, **reply}
    app.out.done(f"Job {id}: exit {reply['exit']}")


@job.command("rm")
@click.argument("ids", nargs=-1, required=True)
@command
async def job_rm(app: App, ids: tuple[str, ...]) -> None:
    """Forget finished jobs and their logs."""
    async with app.agent() as agent:
        for id in ids:
            await agent.call("job.remove", id=await jobs.resolve(agent, id))
    app.out.done("Removed.")


# ---------------------------------------------------------------- the live kernel


class Screen:
    """Shows cell output in a terminal; pictures are saved and named."""

    def __init__(self, app: App):
        self.app, self.folder = app, app.config.root / "outputs" / "figures"

    def __call__(self, output: dict[str, Any]) -> None:
        out = self.app.out
        if out.as_json:
            out.data.setdefault("outputs", []).append(output)
            return
        kind = output["output_type"]
        if kind == "stream":
            target = sys.stderr if output["name"] == "stderr" else sys.stdout
            target.write(output["text"])
            target.flush()
        elif kind == "error":
            print("\n".join(output["traceback"] or [f"{output['ename']}: {output['evalue']}"]), file=sys.stderr)
        else:
            data = output["data"]
            for mime, end in (("image/png", "png"), ("image/jpeg", "jpg")):
                if mime in data:
                    self.folder.mkdir(parents=True, exist_ok=True)
                    path = self.folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10**6:06}.{end}"
                    path.write_bytes(base64.b64decode(data[mime]))
                    print(f"[picture saved: {path}]")
                    return
            print(data.get("text/plain", ""))


async def ask(prompt: str, password: bool) -> str:
    return str(
        await asyncio.to_thread(
            click.prompt, prompt, hide_input=password, default="", show_default=False, prompt_suffix=""
        )
    )


def asker(app: App) -> Any:
    return ask if sys.stdin.isatty() and not app.out.as_json else None


@contextlib.asynccontextmanager
async def ctrl_c_interrupts(runtime: Runtime) -> Any:
    """First Ctrl+C stops the cell and keeps the connection; a second one gives up."""
    loop, pressed = asyncio.get_running_loop(), 0
    main, tasks = asyncio.current_task(), set()

    def handle(*_: Any) -> None:
        nonlocal pressed
        pressed += 1
        if pressed == 1:
            tasks.add(asyncio.ensure_future(runtime.interrupt()))
        elif main:
            main.cancel()

    old = signal.signal(signal.SIGINT, lambda *_: loop.call_soon_threadsafe(handle))
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, old)


GAP = "The connection dropped for a moment; some output may be missing above."


@click.command("exec")
@click.argument("code", required=False)
@click.option("--sync", "sync_first", is_flag=True, help="Sync first, and import the new code.")
@click.option("--force", is_flag=True, help="With --sync: replace files changed on the runtime.")
@command
async def exec_(app: App, code: str | None, sync_first: bool, force: bool) -> int:
    """Run code in the live kernel; variables stay: kaglet exec "df.head()"

    Without CODE, reads standard input.
    """
    if code is None:
        if sys.stdin.isatty():
            raise UsageError("Give some code, or pipe it in.")
        code = sys.stdin.read()
    async with app.runtime(start=True) as runtime:
        if sync_first:
            agent = await runtime.agent(app.wait)
            await tell_loaded(app, agent, await do_sync(app, agent, force=force), True)
        async with ctrl_c_interrupts(runtime):
            result = await runtime.execute(code, Screen(app), asker(app))
        if result.gap:
            app.out.warn(GAP)
        app.out.data["status"] = result.status
        return 0 if result.ok else 1


@click.command("notebook")
@click.argument("path", type=click.Path(path_type=Path))
@click.option("--cells", help="Only these, counted from 1: 3, 2-5, 4- or 1,3-4")
@click.option("--inplace", is_flag=True, help="Write outputs into the notebook itself.")
@click.option("-k", "--keep-going", is_flag=True, help="Do not stop at the first error.")
@click.option("--no-sync", is_flag=True, help="Do not sync first.")
@command
async def notebook_(app: App, path: Path, cells: str | None, inplace: bool, keep_going: bool, no_sync: bool) -> int:
    """Run a local notebook in the live kernel and save its outputs."""
    out = path if inplace else path.with_name(f"{path.stem}.executed.ipynb")
    notebook.choose(cells, len(notebook.load(path)["cells"]))  # complain before connecting

    def on_cell(number: int, code: str) -> None:
        app.out.say(f"[{number}] {code.strip().splitlines()[0][:80]}")

    async with app.runtime(start=True) as runtime:
        if not no_sync:
            agent = await runtime.agent(app.wait)
            await tell_loaded(app, agent, await do_sync(app, agent), True)
        async with bringing_results(app, await runtime.agent(app.wait)), ctrl_c_interrupts(runtime):
            failed = await notebook.run(
                runtime,
                path,
                out,
                cells=cells,
                keep_going=keep_going,
                on_cell=on_cell,
                on_output=Screen(app),
                on_input=asker(app),
            )
    app.out.data.update(file=str(out), failed=failed)
    app.out.done(f"{'Done' if not failed else f'{failed} cell(s) failed'}. Saved {out}")
    return 1 if failed else 0


@click.command()
@command
async def repl(app: App) -> None:
    """Python in the live kernel, line by line. Ctrl+C stops a line; exit or Ctrl+Z/Ctrl+D leaves."""
    import codeop

    if app.out.as_json:
        raise UsageError("repl does not support --json")
    async with app.runtime(start=True) as runtime:
        await runtime.agent(app.wait)
        lines: list[str] = []
        while True:
            try:
                line = await asyncio.to_thread(input, "... " if lines else ">>> ")
            except EOFError:
                print()
                return
            if not lines and line.strip() in ("exit", "quit", "exit()", "quit()"):
                return
            lines.append(line)
            code = "\n".join(lines)
            if not code.lstrip().startswith(("%", "!")):
                try:
                    if codeop.compile_command(code, symbol="single") is None and (line.strip() or len(lines) == 1):
                        continue
                except (SyntaxError, ValueError, OverflowError):
                    pass  # the kernel explains it better
            lines = []
            if code.strip():
                async with ctrl_c_interrupts(runtime):
                    result = await runtime.execute(code, Screen(app), ask)
                if result.gap:
                    app.out.warn(GAP)


@click.command("vars")
@command
async def vars_(app: App) -> None:
    """What is in the kernel's memory. Works while a cell is running."""
    async with app.agent() as agent:
        found = (await agent.call("vars")).data["vars"]
    app.out.data["vars"] = found
    app.out.table([[v["name"], v["type"], v["info"]] for v in found], "name", "type", "")


@click.command()
@click.option("-w", "--watch", is_flag=True, help="Refresh until Ctrl+C.")
@command
async def stats(app: App, watch: bool) -> None:
    """CPU, memory, disk and GPU of the runtime. Works while a cell is running."""
    if watch and app.out.as_json:
        raise UsageError("--watch does not support --json")
    async with app.agent() as agent:
        while True:
            now = (await agent.call("stats")).data
            app.out.data["stats"] = now
            rows = [
                ["CPU", f"{now['cpu_percent']:.0f}%", f"{now['cpus']} cores"],
                ["Memory", _share(now["memory_used"], now["memory_total"]), _of(now, "memory")],
                ["Disk", _share(now["disk_used"], now["disk_total"]), _of(now, "disk")],
            ]
            for i, gpu in enumerate(now["gpus"]):
                heat = f"{gpu['name']}, {gpu['temperature'] or 0:.0f}°C"
                rows.append([f"GPU {i}", f"{gpu['percent'] or 0:.0f}%", heat])
                rows.append(["  memory", _share(gpu["memory_used"], gpu["memory_total"]), _of(gpu, "memory")])
            if watch:
                app.out.console.clear()
            app.out.table(rows, "", "used", "")
            if not watch:
                return
            await asyncio.sleep(2)


def _share(used: float, total: float) -> str:
    return f"{100 * used / total:.0f}%" if total else "-"


def _of(item: dict[str, Any], what: str) -> str:
    return f"{size(item[what + '_used'])} of {size(item[what + '_total'])}"


COMMANDS = [sync_, dev, run, sh, job, exec_, notebook_, repl, vars_, stats]
__all__ = ["COMMANDS", "plain"]
