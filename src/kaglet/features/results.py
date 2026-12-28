"""Results come home: the project's result folders, copied from the runtime while it still exists."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..agent.link import AgentLink
from ..config import Config
from ..errors import Conflict, NotFound, RemoteError
from ..state import private_dir, write_atomic
from . import files

EVERY = 60.0
BIG = 50 * 2**20  # bigger files come only when asked for


@dataclass
class Pulled:
    saved: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)  # changed here by a person
    big: list[str] = field(default_factory=list)
    unready: list[str] = field(default_factory=list)  # still being written


class Results:
    def __init__(self, config: Config, record: Path):
        self.config, self.record = config, record
        self._before: dict[str, Any] = {}
        try:
            self.known: dict[str, Any] = json.loads(record.read_text("utf-8"))
        except (OSError, ValueError):
            self.known = {}

    async def _list(self, agent: AgentLink) -> dict[str, dict[str, Any]]:
        found = {}
        for name in self.config.results:
            try:
                there = await agent.call(
                    "fs.list", path=f"{self.config.remote_dir}/{name}", recursive=True, timeout=120
                )
            except NotFound:
                continue
            for entry in there.data["entries"]:
                if entry["type"] == "file" and not entry["path"].endswith(".part"):
                    found[f"{name}/{entry['path']}"] = entry
        return found

    async def pull(
        self,
        agent: AgentLink,
        *,
        limit: int | None = BIG,
        settled: bool = False,
        force: bool = False,
        progress: files.Progress | None = None,
    ) -> Pulled:
        """`settled`: only files that have not changed since the last look, for while the program still runs."""
        out, root = Pulled(), self.config.root
        there = await self._list(agent)
        before, self._before = self._before, {k: (e["size"], e["mtime_ns"]) for k, e in there.items()}
        for rel, entry in there.items():
            stamp = [entry["size"], entry["mtime_ns"]]
            target = files.local_path(root, rel)
            known = self.known.get(rel) or [None, None, None]
            if known[:2] == stamp and target.exists() and not force:
                continue
            if limit is not None and entry["size"] > limit:
                out.big.append(rel)
                continue
            if settled and before.get(rel) != tuple(stamp):
                continue
            remote = f"{self.config.remote_dir}/{rel}"
            try:
                new = await files.download(
                    agent, remote, target, force=force, progress=progress, ours=known[2], base=root
                )
            except Conflict as e:
                (out.kept if e.code == "conflict" else out.unready).append(rel)
                continue
            except (NotFound, RemoteError) as e:
                if e.code not in ("remote", "not_found"):
                    raise
                out.unready.append(rel)
                continue
            self.known[rel] = [*stamp, await asyncio.to_thread(files.sha_of, target)]
            self._save()
            if new:
                out.saved.append(rel)
        return out

    def _save(self) -> None:
        private_dir(self.record.parent)
        write_atomic(self.record, json.dumps(self.known).encode())
