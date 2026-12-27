"""Ports of the runtime on your machine, over the same connection. Loopback only."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable

from ..agent.link import AgentLink, AgentStream
from ..errors import KagletError, UsageError

log = logging.getLogger(__name__)

Read = Callable[[], Awaitable[bytes]]
Write = Callable[[bytes], Awaitable[None]]


async def pump(stream: AgentStream, read: Read, write: Write) -> None:
    """Join a local pair of read/write with a remote TCP stream until the remote side closes."""

    async def outgoing() -> None:
        while data := await read():
            await stream.write(data)
        await stream.eof()

    sender: asyncio.Task[None] | None = None
    try:
        async for piece in stream:
            if sender is None:  # the first piece says "open"
                sender = asyncio.create_task(outgoing())
            if piece.body:
                await write(piece.body)
    finally:
        if sender:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)


async def listen(agent: AgentLink, remote_port: int, local_port: int) -> asyncio.Server:
    async def connected(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async def write(data: bytes) -> None:
            writer.write(data)
            await writer.drain()

        try:
            await pump(agent.stream("tcp.open", port=remote_port), lambda: reader.read(65536), write)
        except KagletError as e:
            log.warning("%s", e)
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            writer.close()
            with contextlib.suppress(ConnectionError, asyncio.CancelledError):
                await writer.wait_closed()

    try:
        return await asyncio.start_server(connected, "127.0.0.1", local_port)
    except OSError:
        raise UsageError(
            f"Port {local_port} on your machine is taken.", hint=f"Pick another: kaglet forward {remote_port}:9000"
        ) from None


def parse(text: str) -> tuple[int, int]:
    """`6006` or `6006:9000` → (remote, local)."""
    try:
        remote, _, local = text.partition(":")
        ports = int(remote), int(local or remote)
    except ValueError:
        raise UsageError(f"Not a port: {text}", hint="Use 6006, or 6006:9000 for port 9000 here.") from None
    if not all(0 < p < 65536 for p in ports):
        raise UsageError(f"Not a port: {text}")
    return ports
