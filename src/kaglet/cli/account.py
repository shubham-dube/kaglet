"""Inputs, quota and saved versions."""

from __future__ import annotations

import asyncio
from pathlib import Path

import click

from ..config import parse_notebook
from ..errors import RemoteError, UsageError
from ..features import files, inputs, notebook
from ..kaggle.api import KaggleApi
from ..state import replace_file
from .app import App, command
from .opening import add_input


@click.group("input")
def input_() -> None:
    """Datasets, models and competitions on the runtime."""


@input_.command("add")
@click.argument("handles", nargs=-1, required=True)
@click.option("--kind", type=click.Choice(["dataset", "competition", "model", "notebook"]))
@click.option("--save", "save_", is_flag=True, help="Also attach it to every later session of this project.")
@command
async def input_add(app: App, handles: tuple[str, ...], kind: str | None, save_: bool) -> None:
    """Attach inputs to the running session: kaglet input add owner/dataset titanic

    owner/name is a dataset, a single name a competition, owner/model/framework/variation a model.
    """
    if save_ and (kind or not app.config.exists):
        raise UsageError("--save needs a kaglet.toml, and does not work with --kind.")
    added = []
    async with app.agent(start=True) as agent:
        for handle in handles:
            chosen = kind or inputs.kind_of(handle)
            app.out.say(f"Attaching {chosen} {handle}…")
            path = await inputs.attach(agent, handle, chosen)
            added.append({"kind": chosen, "handle": handle, "path": path})
            app.out.done(path)
            if save_ and handle not in app.config.inputs and not add_input(app.config, handle):
                app.out.warn(f"Please add {handle} to inputs in kaglet.toml yourself.")
    app.out.data["added"] = added


@input_.command("ls")
@command
async def input_ls(app: App) -> None:
    """What is attached."""
    async with app.agent() as agent:
        found = (await agent.call("fs.list", path="/kaggle/input")).data["entries"]
    app.out.data["inputs"] = [f"/kaggle/input/{e['path']}" for e in found]
    app.out.done("\n".join(app.out.data["inputs"]) or "Nothing is attached.")


@click.command()
@command
async def quota(app: App) -> None:
    """GPU and TPU hours left this week."""
    async with KaggleApi() as api:
        found = await api.quota()
    app.out.data = found
    rows = [[n.upper(), f"{found[n]['left']:.1f} h", f"{found[n]['total']:.0f} h"] for n in ("gpu", "tpu")]
    app.out.table(rows, "", "left", "of")
    if found["refresh"]:
        app.out.say(f"Refills {str(found['refresh'])[:16].replace('T', ' ')} UTC")


def _target(app: App, given: str | None) -> str:
    name = parse_notebook(given) if given else app.config.notebook
    if not name:
        raise UsageError("Which notebook?", hint="Give owner/name, or set notebook in kaglet.toml.")
    return name


@click.command()
@click.argument("path", type=click.Path(path_type=Path))
@click.option("--to", help="owner/name; the project's notebook if not given.")
@click.option("--run", is_flag=True, help="Save and run all, on Kaggle's batch machines.")
@click.option("--accelerator", help="For the run, e.g. NvidiaTeslaT4.")
@click.option("--no-internet", is_flag=True)
@command
async def save(app: App, path: Path, to: str | None, run: bool, accelerator: str | None, no_internet: bool) -> None:
    """Save a local .ipynb as a new version of the Kaggle notebook."""
    book = notebook.load(path)
    for cell in book["cells"]:
        cell["source"] = notebook.source(cell)  # Kaggle wants one string
        if cell.get("cell_type") == "code" and run:
            cell["outputs"], cell["execution_count"] = [], None
    target = _target(app, to)
    async with KaggleApi() as api:
        reply = await api.save(target, book, run=run, accelerator=accelerator, internet=not no_internet)
    app.out.data = {"notebook": target, "version": reply.get("versionNumber"), "url": reply.get("url")}
    app.out.done(f"Saved version {reply.get('versionNumber', '?')} of {target}")
    if run:
        app.out.done("Follow it: kaglet logs")


@click.command()
@click.argument("notebook_", metavar="NOTEBOOK", required=False)
@command
async def logs(app: App, notebook_: str | None) -> None:
    """The log of the latest saved run; follows it while it is running."""
    async with KaggleApi() as api:
        async for text in api.logs(_target(app, notebook_)):
            app.out.raw(text.encode())


@click.command()
@click.argument("notebook_", metavar="NOTEBOOK", required=False)
@click.option("-o", "--output", type=click.Path(path_type=Path), help="Download here. Without it, only lists.")
@click.option("--force", is_flag=True, help="Replace local files.")
@command
async def output(app: App, notebook_: str | None, output: Path | None, force: bool) -> None:
    """Files made by the latest saved run (for the live session use ls and get)."""
    async with KaggleApi() as api:
        found = (await api.output(_target(app, notebook_)))["files"]
        app.out.data["files"] = [f["fileName"] for f in found]
        for item in found:
            if output is None:
                app.out.done(item["fileName"])
                continue
            target = files.local_path(output, item["fileName"])
            files.check_destination(target)
            if target.exists() and not force:
                raise UsageError(f"{target} exists.", hint="Use --force to replace it.")
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_name(f".{target.name}.part")
            async with api.http.get(item["url"], timeout=None) as reply:  # a signed link; no token is sent
                if reply.status != 200:
                    raise RemoteError(f"Kaggle answered {reply.status} for {item['fileName']}")
                with part.open("wb") as f:
                    async for piece in reply.content.iter_chunked(2**20):
                        await asyncio.to_thread(f.write, piece)
            replace_file(part, target)
            app.out.done(str(target))
    if not found:
        app.out.done("That run has no files.")


COMMANDS = [input_, quota, save, logs, output]
