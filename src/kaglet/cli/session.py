"""Getting, looking at, and ending a session."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import click

from .. import __version__
from ..config import FILE, Config, load, parse_notebook, render
from ..errors import KagletError, LinkLost, NotConnected, NotSignedIn, UsageError
from ..features.sync import scan
from ..kaggle import browser
from ..kaggle.api import KaggleApi, find_credentials
from ..runtime import Runtime, discover, open_runtime
from ..state import Route, Store, all_stores, write_atomic
from . import opening
from .app import App, command
from .output import one_line, size
from .watching import watched


@click.command()
@click.argument("notebook", required=False)
@click.option("--accelerator", help="Used when kaglet creates the notebook, e.g. NvidiaTeslaT4.")
@command
async def init(app: App, notebook: str | None, accelerator: str | None) -> None:
    """Make this folder a kaglet project (writes kaglet.toml)."""
    path = app.project.resolve() / FILE
    if path.exists():
        raise UsageError(f"{path} is already there.")
    config = Config(app.project.resolve(), parse_notebook(notebook) if notebook else None, accelerator)
    write_atomic(path, render(config).encode())
    app.out.data = {"file": str(path)}
    app.out.done(f"Wrote {path}\nNext: kaglet up")


@click.command()
@command
async def login(app: App) -> None:
    """Sign in to Kaggle once, in kaglet's own browser window."""
    await browser.sign_in(app.out.say)
    app.out.done("Signed in. Next: kaglet up")
    if find_credentials() is None:
        app.out.say("For quota, save, logs and down, also run `kaggle auth login` or create an API token on Kaggle.")


async def _welcome(app: App, route: Route, wait: float) -> None:
    async with open_runtime(route) as runtime:
        try:
            agent = await runtime.agent(wait)
        except KagletError as e:
            if e.code != "busy":
                raise
            app.out.data = {"run_id": route.run_id, "ready": False}
            app.out.done("Connected. The kernel is busy; kaglet finishes setting up at the first command after that.")
            return
        stats = (await agent.call("stats")).data
        await opening.prepare(app, agent)
    app.out.data = {"run_id": route.run_id, "ready": True, "python": runtime.info["python"], "stats": stats}
    gpus = ", ".join(g["name"] for g in stats["gpus"]) or "no GPU"
    app.out.done(
        f"Connected: Python {runtime.info['python']}, {stats['cpus']} CPUs, {size(stats['memory_total'])}, {gpus}.\n"
        "Next: kaglet sync · kaglet run train.py · kaglet shell"
    )


@click.command()
@click.argument("notebook", required=False)
@click.option("--new", is_flag=True, help="Open a new notebook instead of the project's.")
@click.option("--timeout", default=600.0, show_default=True, help="Seconds to wait for the session.")
@command
async def up(app: App, notebook: str | None, new: bool, timeout: float) -> None:
    """Resume this folder's session, or open one if there is none. Then sync, attach inputs and run the setup."""
    if notebook and new:
        raise UsageError("Give a notebook or --new, not both.")
    route = await opening.open_session(
        app, notebook=parse_notebook(notebook) if notebook else None, new=new, timeout=timeout
    )
    await _welcome(app, route, max(app.wait, 60))


@click.command()
@click.option("--stdin", "from_stdin", is_flag=True, help="Read the address from standard input.")
@command
async def connect(app: App, from_stdin: bool) -> None:
    """Connect with an address copied from Kaggle.

    In the notebook: Run → Kaggle Jupyter Server → copy the VS Code Compatible URL. It is a password; that is why it
    is asked for, and not taken from the command line, where other programs could see it.
    """
    if from_stdin or not sys.stdin.isatty():
        address = sys.stdin.readline()
    elif app.out.as_json:
        raise UsageError("With --json, give the address on standard input: --stdin")
    else:
        address = click.prompt("Address (hidden)", hide_input=True, err=True)
    await _welcome(app, await opening.use(app, address), app.wait)


@click.command()
@click.option("-y", "--yes", is_flag=True, help="Do not ask.")
@command
async def down(app: App, yes: bool) -> None:
    """Stop the Kaggle session. Unsaved files on it are lost."""
    route = app.store.load()
    if route is None:
        raise NotConnected("This folder is not connected to a Kaggle session.")
    try:
        api = KaggleApi()
    except NotSignedIn as e:
        raise NotSignedIn(str(e), hint="Stop it on the website instead (power button), or add a token.") from None
    async with api:
        if not yes:
            if app.out.as_json:
                raise UsageError("With --json, confirm with --yes")
            if not click.confirm(
                f"Stop session {route.run_id}? Files not downloaded or saved are lost, and jobs end.", err=True
            ):
                raise KagletError("Left running.", code="cancelled")
        await api.stop_session(route.run_id)
    app.store.clear()
    app.out.data = {"run_id": route.run_id}
    app.out.done("The session was stopped.")


@click.command()
@command
async def disconnect(app: App) -> None:
    """Forget the saved address. The session keeps running on Kaggle."""
    app.store.clear()
    app.out.done("Forgotten. The session itself keeps running until Kaggle ends it.")


def _age(route: Route) -> str:
    minutes = int(time.time() - route.saved_at) // 60
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"


@click.command()
@command
async def status(app: App) -> None:
    """Is there a session for this folder, and what is it doing?"""
    out, notebook = app.out, app.config.notebook
    out.data = {"folder": str(app.config.root), "notebook": notebook, "run_id": None, "kernel": None, "jobs": None}
    out.done(f"{app.config.root}{f' · {notebook}' if notebook else ''}")
    async with app.runtime() as runtime:
        route = runtime.route
        out.data.update(run_id=route.run_id, kernel="busy", connected_since=route.saved_at)
        try:
            agent = await runtime.agent()
        except KagletError as e:
            if e.code != "busy":
                raise
            out.done(f"Session {route.run_id}: kernel busy, connected for {_age(route)}")
            out.done("kaglet is not loaded in this kernel yet; it will be when the cell ends.")
            return
        out.data["kernel"] = "busy" if await runtime.busy() else "idle"
        out.done(f"Session {route.run_id}: kernel {out.data['kernel']}, connected for {_age(route)}")
        jobs = [j for j in (await agent.call("job.list")).data["jobs"] if j["state"] == "running"]
        out.data["jobs"] = jobs
        out.done(f"{len(jobs)} job(s) running")
        for job in jobs:
            job["watched"] = watched(job["id"])
            out.done(f"  {job['id']}  {one_line(job['name'])}")
            if not job["watched"]:
                out.warn(f"  Nobody stays with it, and Kaggle ends such sessions. Fix: kaglet job watch {job['id']}")


@click.command()
@command
async def sessions(app: App) -> None:
    """Every folder on this machine that has a running session."""

    async def look(store: Store) -> list[str] | None:
        route = store.load()
        if route is None:
            return None
        try:
            await discover(route.base_url, route.run_id, route.kernel_id)
        except LinkLost:
            return [store.project, route.run_id, _age(route), "no answer"]
        except NotConnected:
            store.clear()
            return None
        notebook = load(Path(store.project)).notebook if Path(store.project).is_dir() else None
        return [store.project, route.run_id, _age(route), notebook or ""]

    found = [r for r in await asyncio.gather(*(look(s) for s in all_stores())) if r]
    app.out.data["sessions"] = [dict(zip(("folder", "run_id", "connected", "notebook"), r, strict=True)) for r in found]
    if found:
        app.out.table(found, "folder", "session", "connected", "notebook")
    else:
        app.out.done("No folder has a running session.")


@click.command()
@command
async def doctor(app: App) -> int:
    """Check every part, and say what to do about the ones that fail."""
    rows: list[list[str]] = []
    checks: list[dict[str, object]] = []

    def note(name: str, ok: bool | None, text: str) -> None:
        """ok=None: not there, and that is fine."""
        rows.append(["--" if ok is None else "ok" if ok else "NO", name, text])
        checks.append({"name": name, "ok": ok, "detail": text})

    note("kaglet", True, f"{__version__}, Python {sys.version.split()[0]}")
    try:
        found = scan(app.config)
        note("project", True, f"{app.config.root}: {len(found.files)} files, {size(found.total)}")
    except KagletError as e:
        note("project", False, str(e))
    program = browser.find_browser()
    note("browser", program is not None, Path(program).name if program else "Chrome or Edge not found; use connect")
    try:
        async with KaggleApi() as api:
            note("Kaggle API", True, f"signed in as {await api.username()}")
    except KagletError as e:
        if find_credentials() is None:
            note("Kaggle API", None, f"No token. Only quota, save, logs, output and down need one. {e.hint or ''}")
        else:
            note("Kaggle API", False, f"{e} {e.hint or ''}")
    try:
        async with app.runtime() as runtime:
            agent = await runtime.agent(app.wait)
            note("session", True, f"{runtime.route.run_id}, kernel {'busy' if await runtime.busy() else 'idle'}")
            note("agent", True, f"version {runtime.info['version']}, Python {runtime.info['python']}")
            text = "yes" if agent.streaming else "Kaggle's server does not pass control messages; one thing at a time"
            note("works while busy", agent.streaming, text)
            loop = asyncio.get_running_loop()
            times = []
            for _ in range(5):
                begin = loop.time()
                await agent.call("ping")
                times.append(loop.time() - begin)
            note("round trip", True, f"{sorted(times)[2] * 1000:.0f} ms")
            block = bytes(2**19)
            begin = loop.time()
            got = (await agent.call("ping", [block])).data["received"]
            note("binary data", got == len(block), f"{size(len(block) / (loop.time() - begin))}/s up, one piece")
    except NotConnected:
        note("session", None, "None is running for this folder. `kaglet up` opens one.")
    except KagletError as e:
        note("session", False, f"{e} {e.hint or ''}")
    app.out.data = {"checks": checks}
    app.out.table(rows, "", "check", "")
    return 0 if all(c["ok"] is not False for c in checks) else 1


async def restart_kernel(runtime: Runtime) -> None:
    await runtime.restart()
    await runtime.agent(30)


@click.command()
@click.option("-y", "--yes", is_flag=True, help="Do not ask.")
@command
async def restart(app: App, yes: bool) -> None:
    """Restart the kernel. Variables are lost; files and jobs stay."""
    if not yes and not app.out.as_json and sys.stdin.isatty():
        click.confirm("Restart the kernel? All variables are lost.", abort=True, err=True)
    async with app.runtime() as runtime:
        await restart_kernel(runtime)
    app.out.done("Restarted.")


@click.command()
@command
async def interrupt(app: App) -> None:
    """Stop the cell that is running. Variables stay."""
    async with app.runtime() as runtime:
        await runtime.interrupt()
    app.out.done("Interrupted.")


COMMANDS = [init, login, up, connect, down, disconnect, status, sessions, doctor, restart, interrupt]
