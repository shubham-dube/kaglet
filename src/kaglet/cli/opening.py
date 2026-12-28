"""One folder, one session: resume it if it lives, open it if not, and make a new machine ready for work."""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

from ..agent.link import AgentLink
from ..config import FILE, Config, render, slug
from ..errors import KagletError, NotConnected, UsageError
from ..features import inputs, jobs
from ..features.sync import sync
from ..jupyter.url import kernel_in, parse_address
from ..kaggle import browser
from ..kaggle.api import KaggleApi, find_credentials
from ..runtime import discover, open_runtime
from ..state import Lock, Route, all_stores, write_atomic

if TYPE_CHECKING:
    from .app import App


async def use(app: App, address: str) -> Route:
    base, run_id = parse_address(address)
    return _keep(app, await discover(base, run_id, kernel_in(address)))


def _keep(app: App, route: Route) -> Route:
    old = app.store.load()
    if old and old.run_id == route.run_id:
        route.saved_at, route.prepared = old.saved_at, old.prepared
    app.store.save(route)
    return route


async def resume(app: App) -> Route | None:
    """The folder's session, if it still lives. Forgets it if not."""
    saved = app.store.load()
    if saved is None:
        return None
    try:
        return _keep(app, await discover(saved.base_url, saved.run_id, saved.kernel_id))
    except NotConnected:
        app.store.clear()
        return None


async def open_session(app: App, *, notebook: str | None = None, new: bool = False, timeout: float = 600) -> Route:
    config = app.config
    if config.root in (Path.home().resolve(), Path(config.root.anchor)):
        raise UsageError(f"{config.root} is too much for one project.", hint="Make a folder for it and go there first.")
    lock, told = Lock("browser.lock"), False
    while not lock.take():
        if not told:
            app.out.say("Another kaglet command is opening a session; waiting for it…")
            told = True
        await asyncio.sleep(1)
    try:
        if not new and notebook is None and (route := await resume(app)):
            return route
        target = None if new else notebook or config.notebook
        if target is None and not new:
            target = await _create(app, config)
        address, found = await browser.open_session(target, app.out.say, timeout=timeout)
        route = await use(app, address)
        if found and found != config.notebook:
            remember(app, config, found)
        return route
    finally:
        lock.free()


async def prepare(app: App, agent: AgentLink) -> None:
    """Every new session is an empty machine: bring the files, the inputs and the setup. Trouble here is told, not fatal:
    the session itself is fine."""
    config, route = app.config, app.store.load()
    if route is None or not config.exists:
        return
    for other in all_stores():
        there = other.load()
        if other.project != app.store.project and there and there.run_id == route.run_id:
            app.out.warn(f"{other.project} uses the same notebook, so also the same session.")
    try:
        result = await sync(agent, config)
        if result.sent:
            app.out.say(f"Synced {len(result.sent)} file(s) to {config.remote_dir}")
    except KagletError as e:
        app.out.warn(f"Not synced: {e} {e.hint or ''}")
    if route.prepared:
        return
    ready = True
    for handle in config.inputs:
        app.out.say(f"Attaching {handle}…")
        try:
            await inputs.attach(agent, handle)
        except KagletError as e:
            ready = False
            app.out.warn(f"Could not attach {handle}: {e}")
    if config.setup:
        app.out.say(f"Setting up: {config.setup}")
        await agent.call("fs.mkdir", path=config.remote_dir)
        job = await jobs.start(agent, config.setup, cwd=config.remote_dir, env=config.env, name="setup")
        log, said = jobs.Follow(agent, job["id"]), b""
        async for piece in log:
            said = (said + piece)[-2000:]
        if log.exit != 0:
            ready = False
            app.out.warn(f"The setup command failed ({log.exit}):\n{said.decode('utf-8', 'replace').strip()}")
    if ready:
        route.prepared = True
        app.store.save(route)
    else:
        app.out.warn("Run `kaglet up` to try that again.")


async def start(app: App) -> None:
    """What a command does when it needs a session and there is none."""
    app.out.say("This folder has no running session; opening one…")
    route = await open_session(app)
    async with open_runtime(route) as runtime:
        await prepare(app, await runtime.agent(max(app.wait, 60)))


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
    remember(app, config, name)
    return name


def remember(app: App, config: Config, notebook: str) -> None:
    """The folder belongs to the notebook that was opened last."""
    config.notebook = notebook
    path = config.root / FILE
    if not config.exists:
        write_atomic(path, render(config).encode())
        app.out.say(f"Wrote {FILE}")
        return
    lines = path.read_text("utf-8").splitlines()
    lines = [x for x in lines if not re.match(r"(# )?notebook\s*=", x)]
    write_atomic(path, "\n".join([f'notebook = "{notebook}"', *lines, ""]).encode())
    app.out.say(f"{FILE}: this folder now uses {notebook}")


def add_input(config: Config, handle: str) -> bool:
    """Write it into kaglet.toml. False if a person has laid that line out in a way we should not touch."""
    path = config.root / FILE
    text = path.read_text("utf-8")
    config.inputs.append(handle)
    line = f"inputs = {json.dumps(config.inputs)}"
    if re.search(r"^inputs\s*=", text, re.M):
        new, count = re.subn(r"^inputs\s*=\s*\[[^\]\n]*\](?=\s*(#|$))", lambda _: line, text, flags=re.M)
        if not count:
            return False
    elif re.search(r"^\[session\]\s*$", text, re.M):
        new = re.sub(r"^\[session\]\s*$", lambda _: f"[session]\n{line}", text, count=1, flags=re.M)
    else:
        new = f"{text.rstrip()}\n\n[session]\n{line}\n"
    write_atomic(path, new.encode())
    return True
