"""Talking to the agent (docs/architecture/protocol.md)."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import importlib.resources
import json
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from .. import __version__
from ..errors import KernelDied, OutcomeUnknown, RemoteError, from_agent
from ..jupyter import framing
from ..jupyter.client import Dead, KernelSocket, Restored
from ..jupyter.framing import Message

ACK_EVERY = 16
REPEAT_AFTER = 1.5  # after a reconnect, how long to wait for a late reply before asking again
MIME = "application/vnd.kaglet+json"


@dataclass
class Reply:
    data: Any
    buffers: list[bytes] = field(default_factory=list)

    @property
    def body(self) -> bytes:
        return self.buffers[0] if self.buffers else b""


def _source() -> tuple[str, str]:
    source = importlib.resources.files(__package__).joinpath("remote.py").read_text("utf-8")
    return source, f"{__version__}+{hashlib.sha256(source.encode()).hexdigest()[:8]}"


def agent_version() -> str:
    """Changes with the agent's code, so that an agent left by another kaglet is replaced."""
    return _source()[1]


def loader() -> str:
    """One expression that starts the agent without adding a name to the user's notebook."""
    source, version = _source()
    source = source.replace("@VERSION@", version)
    return (
        f"__import__('builtins').exec(compile({source!r}, '<kaglet>', 'exec'), "
        "{'__name__': '_kaglet_agent', '__builtins__': __import__('builtins')})"
    )


def unwrap(content: dict[str, Any], buffers: list[bytes]) -> Reply:
    if not content.get("ok"):
        raise from_agent(content.get("error") or {})
    return Reply(content.get("data"), buffers)


class AgentLink:
    """Requests over the control channel. Safe to use for many things at once."""

    streaming = True

    def __init__(self, socket: KernelSocket):
        self.socket = socket

    async def call(self, op: str, buffers: Sequence[bytes] = (), timeout: float = 60, **args: Any) -> Reply:
        """Ask, and ask again if the connection dropped: `rid` lets the agent recognise a repeat."""
        content = {"v": 1, "op": op, "args": args, "rid": uuid.uuid4().hex}
        async with asyncio.timeout(timeout) if timeout else contextlib.nullcontext():
            while True:
                message = framing.make("kaglet_request", "control", content, self.socket.session, buffers)
                inbox = self.socket.open(message)
                try:
                    try:
                        await self.socket.send(message)
                    except OutcomeUnknown:
                        continue
                    patience: float | None = None
                    while True:
                        try:
                            item = await asyncio.wait_for(inbox.get(), patience)
                        except TimeoutError:
                            break
                        if isinstance(item, Restored):
                            patience = REPEAT_AFTER
                        elif isinstance(item, Dead):
                            raise KernelDied("The kernel died while the runtime was working on this")
                        elif isinstance(item, Exception):
                            raise item
                        elif item["header"]["msg_type"] == "kaglet_reply":
                            return unwrap(item["content"], item["buffers"])
                finally:
                    self.socket.close(message)

    def stream(self, op: str, **args: Any) -> AgentStream:
        return AgentStream(self.socket, op, args)


class AgentStream:
    """A two-way stream: iterate to receive, `write` to send. `result` is set at the end."""

    def __init__(self, socket: KernelSocket, op: str, args: dict[str, Any]):
        self.socket = socket
        self.result: Any = None
        self._message = framing.make("kaglet_request", "control", {"v": 1, "op": op, "args": args}, socket.session)
        self.id: str = self._message["header"]["msg_id"]
        self._link = AgentLink(socket)
        self._done = False

    async def __aiter__(self) -> AsyncIterator[Reply]:
        inbox = self.socket.open(self._message)
        expected = 0
        alive = asyncio.create_task(self._keep_alive())
        try:
            await self.socket.send(self._message)
            while True:
                item = await inbox.get()
                if isinstance(item, Restored):
                    continue
                if isinstance(item, Dead):
                    raise KernelDied("The kernel died")
                if isinstance(item, Exception):
                    raise item
                if item["header"]["msg_type"] != "kaglet_reply":
                    continue
                content = item["content"]
                if content["seq"] != expected:
                    raise RemoteError("Part of the stream was lost when the connection dropped")
                expected += 1
                if content.get("final"):
                    self._done = True
                    self.result = unwrap(content, item["buffers"]).data
                    return
                yield Reply(content.get("data"), item["buffers"])
                if expected % ACK_EVERY == 0:
                    await self._post("flow.ack", id=self.id, seq=expected - 1)
        finally:
            alive.cancel()
            self.socket.close(self._message)
            if not self._done:
                with contextlib.suppress(Exception):
                    await self._post("stream.cancel", id=self.id)

    async def _keep_alive(self) -> None:
        while True:
            await asyncio.sleep(30)
            with contextlib.suppress(Exception):
                await self._post("ping")

    async def _post(self, op: str, **args: Any) -> None:
        """Send without waiting for the reply."""
        await self.socket.send(
            framing.make("kaglet_request", "control", {"v": 1, "op": op, "args": args}, self.socket.session)
        )

    async def write(self, data: bytes) -> None:
        # Not repeated after a drop: typing the same keys twice is worse than losing them.
        await self._send_once("stream.write", [data])

    async def eof(self) -> None:
        await self._send_once("stream.eof", [])

    async def post(self, op: str, **args: Any) -> None:
        await self._post(op, id=self.id, **args)

    async def _send_once(self, op: str, buffers: list[bytes]) -> None:
        content = {"v": 1, "op": op, "args": {"id": self.id}}
        message = framing.make("kaglet_request", "control", content, self.socket.session, buffers)
        inbox = self.socket.open(message)
        try:
            await self.socket.send(message)
            while True:
                item = await inbox.get()
                if isinstance(item, Restored | Dead):
                    raise RemoteError("The connection dropped while sending")
                if isinstance(item, Exception):
                    raise item
                if item["header"]["msg_type"] == "kaglet_reply":
                    unwrap(item["content"], item["buffers"])
                    return
        finally:
            self.socket.close(message)


class ShellLink(AgentLink):
    """The same requests as shell cells, for a server that does not pass control messages. Waits for running cells."""

    streaming = False

    async def call(self, op: str, buffers: Sequence[bytes] = (), timeout: float = 60, **args: Any) -> Reply:
        if op == "job.read":
            args["wait"] = 0  # a long wait here would block the user's own cells
        packed = [base64.b64encode(b).decode() for b in buffers]
        request = {"v": 1, "op": op, "args": args, "rid": uuid.uuid4().hex, "buffers": packed}
        code = (
            f"__import__('sys').modules['_kaglet_agent'].shell_call(__import__('json').loads({json.dumps(request)!r}))"
        )
        found: Reply | None = None
        async with asyncio.timeout(timeout) if timeout else contextlib.nullcontext():
            async for message in run_cell(self.socket, code, silent=False):
                kind, content = message["header"]["msg_type"], message["content"]
                if kind == "error":
                    raise RemoteError(f"The agent failed: {content.get('evalue')}")
                if kind == "display_data" and MIME in content.get("data", {}):
                    value = content["data"][MIME]
                    found = unwrap(value, [base64.b64decode(b) for b in value.pop("buffers", [])])
        if found is None:
            raise RemoteError("The agent did not answer")
        return found

    def stream(self, op: str, **args: Any) -> AgentStream:
        raise RemoteError(
            "Terminals and ports are not available on this session.",
            hint="Kaggle's server is not passing control messages. `kaglet run` and `kaglet sh` still work.",
        )


async def run_cell(socket: KernelSocket, code: str, *, silent: bool) -> AsyncIterator[Message]:
    """Run our own small cell to the end. Not for user code: a dropped connection is an error here."""
    content = {
        "code": code,
        "silent": silent,
        "store_history": False,
        "user_expressions": {},
        "allow_stdin": False,
        "stop_on_error": False,
    }
    message = framing.make("execute_request", "shell", content, socket.session)
    inbox = socket.open(message)
    replied = idle = False
    try:
        await socket.send(message)
        while not (replied and idle):
            try:
                item = await asyncio.wait_for(inbox.get(), 2 if replied else None)
            except TimeoutError:
                return  # a kernel that has only just started may lose its first "idle"
            if isinstance(item, Restored):
                raise OutcomeUnknown("The connection dropped while the agent was working")
            if isinstance(item, Dead):
                raise KernelDied("The kernel died")
            if isinstance(item, Exception):
                raise item
            kind = item["header"]["msg_type"]
            replied = replied or kind == "execute_reply"
            idle = idle or (kind == "status" and item["content"].get("execution_state") == "idle")
            yield item
    finally:
        socket.close(message)
