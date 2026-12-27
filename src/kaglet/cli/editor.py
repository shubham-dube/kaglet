"""Terminals, ports, and VS Code."""

from __future__ import annotations

import asyncio
import os
import secrets
import shutil
import subprocess
import sys

import click
from aiohttp import web

from ..errors import NotConnected, UsageError
from ..features import console, ports, ssh
from ..features.relay import Relay
from .app import App, command


@click.command()
@command
async def shell(app: App) -> int:
    """A real terminal on the runtime. Works while a cell is running."""
    if app.out.as_json:
        raise UsageError("shell does not support --json")
    async with app.agent() as agent:
        return await console.shell(agent, app.config.remote_dir)


@click.command()
@click.argument("ports_", metavar="PORT[:LOCAL]...", nargs=-1, required=True)
@command
async def forward(app: App, ports_: tuple[str, ...]) -> None:
    """Open a port of the runtime on your machine: kaglet forward 6006"""
    pairs = [ports.parse(p) for p in ports_]
    async with app.agent() as agent:
        if not agent.streaming:
            agent.stream("tcp.open")  # explains why not
        servers = [await ports.listen(agent, remote, local) for remote, local in pairs]
        for remote, local in pairs:
            app.out.done(f"http://127.0.0.1:{local} → port {remote} on Kaggle")
        app.out.say("Ctrl+C stops.")
        try:
            while True:  # notice a lost session even when nobody uses the port
                await asyncio.sleep(30)
                await agent.call("ping")
        finally:
            for server in servers:
                server.close()


@click.command()
@click.option("--port", default=8899, show_default=True)
@command
async def jupyter(app: App, port: int) -> None:
    """Give VS Code (or any Jupyter client) an address for the live kernel.

    In VS Code: Select Kernel → Existing Jupyter Server → paste. The address stays the same for this run, even when
    `kaglet up` moves to a new session.
    """
    if app.store.load() is None:
        raise NotConnected("This folder is not connected to a Kaggle session.")
    token = secrets.token_urlsafe(24)
    runner = web.AppRunner(Relay(app.store, token).app(), access_log=None)
    await runner.setup()
    try:
        try:
            await web.TCPSite(runner, "127.0.0.1", port).start()
        except OSError:
            raise UsageError(f"Port {port} is taken.", hint="Pick another with --port.") from None
        # Printed as it is: this token opens only this local relay, and copying it is the point.
        print(f"http://127.0.0.1:{port}/?token={token}", flush=True)
        app.out.say("In VS Code: Select Kernel → Existing Jupyter Server → paste this. Ctrl+C stops.")
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


@click.command("ssh", context_settings={"ignore_unknown_options": True, "allow_interspersed_args": False})
@click.option("--install", is_flag=True, help="Add the host to ~/.ssh/config, for VS Code Remote-SSH.")
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
@command
async def ssh_(app: App, install: bool, args: tuple[str, ...]) -> int:
    """SSH into the runtime, through kaglet's own connection. Nothing is opened to the internet.

    `kaglet ssh --install` prepares VS Code: then choose Remote-SSH → Connect to Host → kaggle-<project>.
    """
    path = ssh.write_config(app.config)
    async with app.agent() as agent:
        if not agent.streaming:
            agent.stream("tcp.open")
        await agent.call("fs.mkdir", path=app.config.remote_dir)
        app.out.say("Preparing the SSH server on the runtime (about a minute the first time)…")
        await ssh.start_server(agent, app.config)
    name = ssh.host_name(app.config)
    app.out.data = {"host": name, "config": str(path)}
    if install:
        ssh.include(path)
        app.out.done(f"Ready. In VS Code: Remote-SSH → Connect to Host → {name}, open {app.config.remote_dir}")
        app.out.done("Run this again after each new session.")
        return 0
    program = shutil.which("ssh")
    if program is None:
        raise UsageError("OpenSSH is not installed on this machine.")
    if app.out.as_json:
        return 0
    return subprocess.call([program, "-F", str(path), name, *args])  # noqa: ASYNC221


@click.command("ssh-proxy", hidden=True)
@command
async def ssh_proxy(app: App) -> None:
    """ProxyCommand for ssh: joins its input and output to the SSH server on the runtime."""
    if sys.platform == "win32":
        import msvcrt

        msvcrt.setmode(0, os.O_BINARY)
        msvcrt.setmode(1, os.O_BINARY)
    async with app.agent() as agent:
        incoming = console.feed(lambda: os.read(0, 65536))

        async def write(data: bytes) -> None:
            while data:
                data = data[os.write(1, data) :]

        await ports.pump(agent.stream("tcp.open", port=ssh.PORT), lambda: console.take(incoming), write)


COMMANDS = [shell, forward, jupyter, ssh_, ssh_proxy]
