"""Getting, looking at, and ending a session."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import click

from .. import __version__
from ..config import FILE, Config, parse_notebook, render, slug
from ..errors import KagletError, NotConnected, NotSignedIn, UsageError
from ..features.sync import scan
from ..jupyter.url import kernel_in, parse_address
from ..kaggle import browser
from ..kaggle.api import KaggleApi, find_credentials
from ..runtime import Runtime, discover, open_runtime
from ..state import Route, write_atomic
from .app import App, command
from .output import one_line, size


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


async def _use(app: App, address: str) -> Route:
    base, run_id = parse_address(address)
    route = await discover(base, run_id, kernel_in(address))
    app.store.save(route)
    return route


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
    """Open a Kaggle session and connect this folder to it."""
    config = app.config
    saved = app.store.load()
    if saved and not new and not notebook:
        try:
            route = await discover(saved.base_url, saved.run_id, saved.kernel_id)
            app.store.save(route)
            return await _welcome(app, route, app.wait)
        except NotConnected:
            app.store.clear()
            app.out.say("The last session has ended; opening a new one.")
    target = None if new else parse_notebook(notebook) if notebook else config.notebook
    if target is None and not new:
        target = await _create(app, config)
    address, found = await browser.open_session(target, app.out.say, timeout=timeout)
    route = await _use(app, address)
    if found and found != config.notebook:
        _remember(app, config, found)
    await _welcome(app, route, max(app.wait, 60))


async def _create(app: App, config: Config) -> str | None:
    """With an API token, make the project's notebook with the right settings. Without one, Kaggle's own new page."""
    if find_credentials() is None:
        return None
    title = f"{slug(config.root.name)}-{time.strftime('%m%d%H%M')}"
    book = {"cells": [], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}
    async with KaggleApi() as api:
        name = f"{await api.username()}/{slug(title)}"
        app.out.say(f"Creating a private notebook, {name}…")
        await api.save(
            name, book, run=False, title=title, accelerator=config.accelerator, internet=config.internet, new=True
        )
    _remember(app, config, name)
    return name


def _remember(app: App, config: Config, notebook: str) -> None:
    if not config.exists:
        config.notebook = notebook
        write_atomic(config.root / FILE, render(config).encode())
        app.out.say(f"Wrote {FILE}")
    elif config.notebook is None:
        path = config.root / FILE
        lines = [x for x in path.read_text("utf-8").splitlines() if not x.startswith("# notebook = ")]
        write_atomic(path, "\n".join([f'notebook = "{notebook}"', *lines, ""]).encode())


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
    await _welcome(app, await _use(app, address), app.wait)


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


@click.command()
@command
async def status(app: App) -> None:
    """Is there a session, and what is it doing?"""
    async with app.runtime() as runtime:
        out = app.out
        out.data = {"run_id": runtime.route.run_id, "kernel": "busy", "jobs": None}
        try:
            agent = await runtime.agent()
        except KagletError as e:
            if e.code != "busy":
                raise
            out.done(f"Session {runtime.route.run_id}: kernel busy")
            out.done("kaglet is not loaded in this kernel yet; it will be when the cell ends.")
            return
        out.data["kernel"] = "busy" if await runtime.busy() else "idle"
        out.done(f"Session {runtime.route.run_id}: kernel {out.data['kernel']}")
        jobs = [j for j in (await agent.call("job.list")).data["jobs"] if j["state"] == "running"]
        out.data["jobs"] = jobs
        out.done(f"{len(jobs)} job(s) running")
        for job in jobs:
            out.done(f"  {job['id']}  {one_line(job['name'])}")


@click.command()
@command
async def doctor(app: App) -> int:
    """Check every part, and say what to do about the ones that fail."""
    rows: list[list[str]] = []
    checks: list[dict[str, object]] = []

    def note(name: str, ok: bool, text: str) -> None:
        rows.append(["ok" if ok else "NO", name, text])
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
    except KagletError as e:
        note("session", False, f"{e} {e.hint or ''}")
    app.out.data = {"checks": checks}
    app.out.table(rows, "", "check", "")
    return 0 if all(c["ok"] for c in checks) else 1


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


COMMANDS = [init, login, up, connect, down, disconnect, status, doctor, restart, interrupt]
