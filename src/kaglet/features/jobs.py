"""Commands as background jobs whose output is on the runtime's disk (ADR-0006)."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator
from typing import Any

from ..agent.link import AgentLink
from ..jupyter.client import RECONNECT_FOR

PIECE = 256 * 1024


async def start(
    agent: AgentLink, command: str | list[str], *, cwd: str, env: dict[str, str] | None = None, name: str | None = None
) -> dict[str, Any]:
    id = secrets.token_hex(3)
    reply = await agent.call("job.start", id=id, command=command, cwd=cwd, env=env or {}, name=name)
    return dict(reply.data)


class Follow:
    """The job's log from `offset` to the end. Can be stopped and continued: nothing is missed or repeated."""

    def __init__(self, agent: AgentLink, id: str, offset: int = 0):
        self.agent, self.id, self.offset = agent, id, offset
        self.exit: int | None = None
        self.state = "running"

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while True:
            reply = await self.agent.call(
                "job.read", id=self.id, offset=self.offset, length=PIECE, wait=20, timeout=RECONNECT_FOR + 60
            )
            self.offset, self.exit, self.state = reply.data["offset"], reply.data["exit"], reply.data["state"]
            if reply.body:
                yield reply.body
            if reply.data["end"]:
                return
            if not self.agent.streaming and not reply.body:
                await asyncio.sleep(1)


async def resolve(agent: AgentLink, id: str | None) -> str:
    """A job by its id or the start of it; the latest one if not given."""
    from ..errors import NotFound

    jobs = (await agent.call("job.list")).data["jobs"]
    matches = [j["id"] for j in jobs if id is None or j["id"].startswith(id)]
    if not matches or (id and len(matches) > 1):
        raise NotFound(f"No such job: {id}" if id else "There are no jobs yet.", hint="List them with `kaglet job ls`.")
    return str(matches[-1])
