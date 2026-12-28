"""Files on the runtime."""

from __future__ import annotations

import time
from pathlib import Path

import click

from ..errors import Conflict, NotFound, UsageError
from ..features import files
from ..features.results import Results
from .app import App, command
from .gitbash import REMOTE
from .output import size
from .pulling import tell_pulled


@click.command()
@click.argument("path", default=".", type=REMOTE)
@click.option("-r", "--recursive", is_flag=True)
@command
async def ls(app: App, path: str, recursive: bool) -> None:
    """List files. Paths are inside your project on the runtime; /kaggle/input and other full paths work too."""
    async with app.agent() as agent:
        try:
            found = (await agent.call("fs.list", path=app.there(path), recursive=recursive, timeout=120)).data
        except NotFound:
            if path != ".":
                raise
            raise NotFound("Your project is not on the runtime yet.", hint="Send it with `kaglet sync`.") from None
    app.out.data = found
    rows = []
    for e in found["entries"]:
        when = time.strftime("%b %d %H:%M", time.localtime(e["mtime_ns"] / 1e9))
        rows.append(
            [size(e["size"]) if e["type"] == "file" else "", when, e["path"] + ("/" if e["type"] == "dir" else "")]
        )
    app.out.table(rows, "size", "changed", found["root"])
    if found["cut"]:
        app.out.warn("The list was cut; ask for a smaller folder.")


@click.command()
@click.argument("path", type=REMOTE)
@command
async def cat(app: App, path: str) -> None:
    """Print a file."""
    async with app.agent() as agent:
        async for piece in files.read(agent, app.there(path)):
            app.out.raw(piece)


@click.command()
@click.argument("paths", nargs=-1, required=True, type=REMOTE)
@click.option("-o", "--output", type=click.Path(path_type=Path), default=Path("outputs"), show_default=True)
@click.option("--force", is_flag=True, help="Replace local files that are different.")
@command
async def get(app: App, paths: tuple[str, ...], output: Path, force: bool) -> None:
    """Download files, folders or patterns: kaglet get models "logs/**/*.csv"

    Any size. Run it again after a break and it continues.
    """
    async with app.agent() as agent:
        found = await files.find(agent, tuple(app.there(p) for p in paths))
        targets = [(remote, files.local_path(output, name.removeprefix(f"{output}/"))) for remote, name, _ in found]
        if len({str(t).casefold() for _, t in targets}) != len(targets):
            raise UsageError("Two of these would be saved under the same name; get them separately.")
        saved, same = [], 0
        with app.out.progress("Downloading", sum(n for *_, n in found)) as progress:
            for remote, target in targets:
                if await files.download(agent, remote, target, force=force, progress=progress):
                    saved.append(str(target))
                else:
                    same += 1
    app.out.data = {"saved": saved, "unchanged": same}
    for path in saved[:20]:
        app.out.done(path)
    app.out.done(f"{len(saved)} saved, {same} already here")


@click.command()
@click.argument("sources", nargs=-1, required=True, type=click.Path(exists=True, path_type=Path))
@click.argument("target", type=REMOTE)
@click.option("--force", is_flag=True, help="Replace files that are different on the runtime.")
@command
async def put(app: App, sources: tuple[Path, ...], target: str, force: bool) -> None:
    """Upload files or folders of any size: kaglet put weights.pt models/"""
    slash = "/" if target.endswith(("/", ".")) else ""
    target = app.there(target) + slash
    async with app.agent(start=True) as agent:
        try:
            folder = (await agent.call("fs.stat", path=target)).data["type"] == "dir"
        except NotFound:
            folder = target.endswith("/") or len(sources) > 1
        plan: list[tuple[Path, str]] = []
        for source in sources:
            base = f"{target.rstrip('/')}/{source.resolve().name}" if folder else target
            if source.is_dir():
                inside = sorted(p for p in source.rglob("*") if p.is_file() and not p.is_symlink())
                plan += [(p, f"{base}/{p.relative_to(source).as_posix()}") for p in inside]
            else:
                plan.append((source, base))
        sent, same = [], 0
        with app.out.progress("Uploading", sum(p.stat().st_size for p, _ in plan)) as progress:
            for source, remote in plan:
                try:
                    there = (await agent.call("fs.stat", path=remote, sha=True, timeout=files.HASH_TIMEOUT)).data
                except NotFound:
                    there = None
                if there and there.get("sha256") == files.sha_of(source):
                    same += 1
                    continue
                if there and not force:
                    raise Conflict(f"{remote} is different on the runtime.", hint="Use --force to replace it.")
                with source.open("rb") as f:
                    await files.upload(agent, f, remote, progress)
                sent.append(remote)
    app.out.data = {"sent": sent, "unchanged": same}
    app.out.done(f"{len(sent)} sent, {same} already there")


@click.command()
@click.argument("paths", nargs=-1, required=True, type=REMOTE)
@click.option("-r", "--recursive", is_flag=True, help="Folders with everything in them.")
@command
async def rm(app: App, paths: tuple[str, ...], recursive: bool) -> None:
    """Delete files on the runtime."""
    async with app.agent() as agent:
        gone = [(await agent.call("fs.remove", path=app.there(p), recursive=recursive)).data["path"] for p in paths]
    app.out.data["removed"] = gone
    app.out.done("\n".join(f"Removed {p}" for p in gone))


@click.command()
@click.option("--force", is_flag=True, help="Replace files you changed here.")
@command
async def pull(app: App, force: bool) -> None:
    """Bring the project's results home (the folders in run.results; outputs, if not changed)."""
    async with app.agent() as agent:
        found = await Results(app.config, app.store.results).pull(agent, limit=None, force=force)
    tell_pulled(app, found)
    if not (found.saved or found.kept or found.unready):
        app.out.done("Nothing new.")


COMMANDS = [ls, cat, get, put, pull, rm]
