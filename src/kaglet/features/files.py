"""Moving files of any size, in checked pieces, without overwriting anyone's work."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import unicodedata
import uuid
from collections.abc import AsyncIterator, Callable, Iterable
from pathlib import Path
from typing import Any, BinaryIO

from ..agent.link import AgentLink, Reply
from ..errors import Conflict, KagletError, NotFound, RemoteError
from ..state import is_link, replace_file

PIECE = 512 * 1024
AHEAD = 8  # pieces on the way at once
HASH_TIMEOUT = 1800

Progress = Callable[[int], None]


def sha_of(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


async def upload(agent: AgentLink, source: BinaryIO, remote: str, progress: Progress | None = None) -> None:
    """Send to a side file on the runtime, check it there, then put it in place in one step."""
    id, digest, offset = uuid.uuid4().hex, hashlib.sha256(), 0
    slots = asyncio.Semaphore(AHEAD)

    async def send(piece: bytes, at: int) -> None:
        try:
            await agent.call("fs.write", [piece], path=remote, id=id, offset=at, timeout=300)
        finally:
            slots.release()
        if progress:
            progress(len(piece))

    try:
        async with asyncio.TaskGroup() as group:
            while piece := await asyncio.to_thread(source.read, PIECE):
                digest.update(piece)
                await slots.acquire()
                group.create_task(send(piece, offset))
                offset += len(piece)
        await agent.call("fs.commit", path=remote, id=id, sha256=digest.hexdigest(), size=offset, timeout=HASH_TIMEOUT)
    except BaseException as e:
        try:
            await asyncio.wait_for(asyncio.shield(agent.call("fs.abort", path=remote, id=id)), 5)
        except (KagletError, TimeoutError):
            pass
        raise _first(e) from None


def _first(e: BaseException) -> BaseException:
    while isinstance(e, BaseExceptionGroup):
        e = e.exceptions[0]
    return e


async def _pieces(agent: AgentLink, remote: str, info: dict[str, Any], start: int) -> AsyncIterator[bytes]:
    """The file's contents in order, asking ahead."""
    size, offset = info["size"], start
    waiting: list[asyncio.Task[Reply]] = []
    try:
        while offset < size or waiting:
            while offset < size and len(waiting) < AHEAD:
                call = agent.call(
                    "fs.read", path=remote, offset=offset, length=PIECE, mtime_ns=info["mtime_ns"], timeout=300
                )
                waiting.append(asyncio.create_task(call))
                offset += PIECE
            yield (await waiting.pop(0)).body
    finally:
        for task in waiting:
            task.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)


async def read(agent: AgentLink, remote: str) -> AsyncIterator[bytes]:
    info = (await agent.call("fs.stat", path=remote)).data
    if info["type"] != "file":
        raise NotFound(f"Not a file: {remote}")
    async for piece in _pieces(agent, remote, info, 0):
        yield piece


async def download(
    agent: AgentLink,
    remote: str,
    target: Path,
    *,
    force: bool = False,
    progress: Progress | None = None,
    ours: str | None = None,
    base: Path | None = None,
) -> bool:
    """False if the local file was already the same. An unfinished download continues where it stopped.

    `ours` is the hash of what we saved there last time: that, a newer version may replace.
    """
    info = (await agent.call("fs.stat", path=remote, sha=True, timeout=HASH_TIMEOUT)).data
    if info["type"] != "file":
        raise NotFound(f"Not a file: {remote}")
    check_destination(target, base)
    if target.exists():
        here = await asyncio.to_thread(sha_of, target) if target.is_file() else ""
        if here == info["sha256"]:
            return False
        if not force and (not here or here != ours):
            raise Conflict(f"{target} is different here.", hint="Use --force to replace it, or -o to save elsewhere.")
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(f".{target.name}.{info['sha256'][:12]}.part")
    have = part.stat().st_size if part.exists() else 0
    if have > info["size"]:
        have = 0
    if progress and have:
        progress(have)
    with part.open("r+b" if have else "wb") as f:
        f.seek(have)
        async for piece in _pieces(agent, remote, info, have):
            f.write(piece)
            if progress:
                progress(len(piece))
    if await asyncio.to_thread(sha_of, part) != info["sha256"]:
        part.unlink()
        raise RemoteError(f"{remote} arrived damaged, or changed while it was read. Try again.")
    replace_file(part, target)
    return True


# ---------------------------------------------------------------- names from the runtime are not trusted

_RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?")


def local_path(folder: Path, rel: str) -> Path:
    """Where a remote relative path may be written locally."""
    parts = rel.split("/")
    for part in parts:
        bad = part in ("", ".", "..") or any(unicodedata.category(c) == "Cc" for c in part) or "\\" in part
        if os.name == "nt":
            bad = (
                bad or bool(re.search(r'[<>:"|?*]', part)) or part[-1:] in (".", " ") or bool(_RESERVED.fullmatch(part))
            )
        if bad:
            raise KagletError(f"This name cannot be saved on your machine: {rel!r}", code="bad_name")
    return folder.joinpath(*parts)


def check_destination(target: Path, base: Path | None = None) -> None:
    """Refuse to write through a link that sits below `base`, or else the current folder."""
    here = (base or Path.cwd()).resolve()
    for folder in target.absolute().parents:
        if folder == here or not folder.is_relative_to(here):
            return
        if is_link(folder):
            raise KagletError(f"{folder} is a link; not writing through it", code="unsafe_destination")


def glob_regex(pattern: str) -> re.Pattern[str]:
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out)


async def find(agent: AgentLink, wanted: Iterable[str]) -> list[tuple[str, str, int]]:
    """(remote path, name to save under, size) for files, folders and patterns."""
    found: dict[str, tuple[str, str, int]] = {}
    for item in wanted:
        item = item.replace("\\", "/")
        fixed = []
        for part in item.split("/"):
            if any(c in part for c in "*?"):
                break
            fixed.append(part)
        pattern = "/".join(item.split("/")[len(fixed) :])
        base = "/".join(fixed) or ("/" if item.startswith("/") else ".")
        listing = (await agent.call("fs.list", path=base, recursive=True, timeout=120)).data
        if listing["cut"]:
            raise RemoteError(f"Too many files under {base}; ask for a smaller part.")
        regex = glob_regex(pattern) if pattern else None
        root = listing["root"].rstrip("/")
        single = listing.get("single", False)
        prefix = "" if regex or single or base in (".", "/") else root.rsplit("/", 1)[-1] + "/"
        before = len(found)
        for entry in listing["entries"]:
            hidden = entry["path"].split("/")[0] == ".kaglet" or entry["path"].endswith(".part")
            if entry["type"] == "file" and not hidden and (regex is None or regex.fullmatch(entry["path"])):
                remote = f"{root}/{entry['path']}"
                found[remote] = (remote, prefix + entry["path"], entry["size"])
        if len(found) == before:
            raise NotFound(f"Nothing on the runtime matches {item}")
    return list(found.values())
