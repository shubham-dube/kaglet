"""Kaggle's Jupyter server: a few REST calls, and one WebSocket that puts itself back together."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from types import TracebackType
from typing import Any, Self

import aiohttp

from ..errors import KagletError, LinkLost, NotConnected, OutcomeUnknown, RemoteError
from ..redact import redact
from . import framing
from .framing import Message
from .url import ORIGIN

log = logging.getLogger(__name__)

CONNECT_FOR = 20.0  # at the start of a command
RECONNECT_FOR = 600.0  # in the middle of one: a train tunnel, a laptop waking up
GREET_EVERY = 0.4
GREET_FOR = 20.0
_GONE = {401, 403, 404, 410}


def _say_waiting(already: bool) -> bool:
    if not already:
        log.warning("No connection to Kaggle; trying again for %d seconds…", CONNECT_FOR)
    return True


class SessionEnded(NotConnected):
    code = "session_ended"

    def __init__(self) -> None:
        super().__init__("The Kaggle session has ended, or its address has expired.")


class JupyterServer:
    def __init__(self, base_url: str):
        self.base_url = base_url
        self.http = aiohttp.ClientSession(
            headers={"Origin": ORIGIN},
            cookie_jar=aiohttp.DummyCookieJar(),
            timeout=aiohttp.ClientTimeout(total=30, connect=15),
        )

    async def close(self) -> None:
        await self.http.close()

    async def _call(self, method: str, path: str, *, tries: int = 1) -> Any:
        until, waited = time.monotonic() + CONNECT_FOR, False
        while True:
            tries -= 1
            try:
                async with self.http.request(method, self.base_url + path, allow_redirects=False) as reply:
                    if reply.status in _GONE:
                        raise SessionEnded
                    if reply.status >= 500 and tries > 0:
                        await asyncio.sleep(0.5)
                        continue
                    if reply.status >= 300:
                        raise RemoteError(f"Kaggle's Jupyter server answered {reply.status}")
                    if reply.status == 204:
                        return None
                    try:
                        return await reply.json()
                    except (aiohttp.ContentTypeError, ValueError):
                        raise RemoteError("Kaggle answered with a web page instead of data") from None
            except (aiohttp.ClientError, TimeoutError) as e:
                if isinstance(e, aiohttp.ClientConnectorError) and time.monotonic() < until:
                    # Nothing was sent, so this is safe for every method.
                    waited = _say_waiting(waited)
                    await asyncio.sleep(1)
                    tries += 1
                    continue
                if tries > 0:
                    await asyncio.sleep(0.5)
                    continue
                if method == "GET":
                    raise LinkLost(f"Could not reach the session: {redact(str(e)) or type(e).__name__}") from None
                raise OutcomeUnknown(
                    f"No answer from Kaggle to {path.rsplit('/', 1)[-1]}; it may have happened"
                ) from None

    async def kernels(self) -> list[dict[str, Any]]:
        value = await self._call("GET", "/api/kernels", tries=3)
        if not isinstance(value, list):
            raise RemoteError("Kaggle's kernel list was not a list")
        return value

    async def kernel_state(self, kernel_id: str) -> str:
        for kernel in await self.kernels():
            if kernel.get("id") == kernel_id:
                return str(kernel.get("execution_state", "unknown"))
        return "missing"

    async def interrupt(self, kernel_id: str) -> None:
        await self._call("POST", f"/api/kernels/{kernel_id}/interrupt")

    async def restart(self, kernel_id: str) -> None:
        await self._call("POST", f"/api/kernels/{kernel_id}/restart")


class Restored:
    """Placed in every inbox after a reconnect: messages may have been missed."""


class Dead:
    """Placed in every inbox when the kernel died under us."""


Item = Message | Restored | Dead | KagletError


class KernelSocket:
    """One WebSocket for any number of conversations, sorted by the message they answer.

    After a drop it reconnects with the same session id, so that Jupyter keeps sending us the replies to messages
    sent before the drop. It never sends anything again by itself.
    """

    def __init__(self, server: JupyterServer, kernel_id: str):
        self.server = server
        self.kernel_id = kernel_id
        self.session = uuid.uuid4().hex
        self.drops = 0
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._up = asyncio.Event()
        self._inboxes: dict[str, asyncio.Queue[Item]] = {}
        self._reader: asyncio.Task[None] | None = None
        self._failed: KagletError | None = None
        self.gone = asyncio.Event()  # set when it is lost for good

    async def __aenter__(self) -> Self:
        until, waited = time.monotonic() + CONNECT_FOR, False
        while True:
            try:
                await self._connect()
                break
            except LinkLost:
                if time.monotonic() > until:
                    raise
            waited = _say_waiting(waited)
            await asyncio.sleep(1)
        self._reader = asyncio.create_task(self._read())
        return self

    async def __aexit__(self, *_: type[BaseException] | BaseException | TracebackType | None) -> None:
        if self._reader:
            self._reader.cancel()
            await asyncio.gather(self._reader, return_exceptions=True)
        if self._ws:
            await self._ws.close()

    async def _connect(self) -> None:
        url = f"{self.server.base_url}/api/kernels/{self.kernel_id}/channels?session_id={self.session}"
        try:
            self._ws = await self.server.http.ws_connect(
                url, heartbeat=20, max_msg_size=0, timeout=aiohttp.ClientWSTimeout(ws_close=3)
            )
        except aiohttp.WSServerHandshakeError as e:
            if e.status in _GONE:
                raise SessionEnded from None
            raise LinkLost(f"Kaggle refused the connection ({e.status})") from None
        except (aiohttp.ClientError, TimeoutError) as e:
            raise LinkLost(f"Could not connect: {redact(str(e)) or type(e).__name__}") from None

    async def _greet(self) -> None:
        """Say hello until something comes back.

        Jupyter opens the WebSocket first and its channels a moment later, and silently drops what arrives in between.
        Hello goes over control, which a busy kernel answers too.
        """
        until = time.monotonic() + GREET_FOR
        while not self._up.is_set() and time.monotonic() < until:
            hello = framing.encode(framing.make("kernel_info_request", "control", {}, self.session))
            assert self._ws is not None and isinstance(hello, str)
            try:
                await self._ws.send_str(hello)
            except (aiohttp.ClientError, ConnectionError, RuntimeError):
                return  # dropped again; the reader sees it too
            try:
                await asyncio.wait_for(self._up.wait(), GREET_EVERY)
            except TimeoutError:
                pass
        self._up.set()

    async def _read(self) -> None:
        while True:
            assert self._ws is not None
            greeting = asyncio.create_task(self._greet())
            try:
                async for frame in self._ws:
                    if frame.type in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                        self._up.set()
                        self._deliver(framing.decode(frame.data))
            finally:
                greeting.cancel()
                await asyncio.gather(greeting, return_exceptions=True)
            self._up.clear()
            self.drops += 1
            log.info("Connection lost; reconnecting")
            try:
                await self._reconnect()
            except KagletError as e:
                self._failed = e
                self._up.set()
                self.gone.set()
                self._broadcast(e)
                return
            self._broadcast(Restored())

    async def _reconnect(self) -> None:
        began, delay, told = time.monotonic(), 0.25, False
        while True:
            try:
                await self._connect()
                if told:
                    log.warning("Connected again.")
                return
            except LinkLost:
                away = time.monotonic() - began
                if away + delay > RECONNECT_FOR:
                    raise LinkLost(f"The connection was lost and did not come back in {RECONNECT_FOR:.0f} s.") from None
                if away > 3 and not told:
                    told = True
                    log.warning("The connection was lost; trying again for %d minutes…", RECONNECT_FOR / 60)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 5)

    def _deliver(self, message: Message | None) -> None:
        if message is None:
            return
        if message["header"]["msg_type"] == "status" and message["content"].get("execution_state") in (
            "restarting",
            "autorestarting",
            "dead",
        ):
            self._broadcast(Dead())
        elif inbox := self._inboxes.get(message["parent_id"]):
            inbox.put_nowait(message)

    def _broadcast(self, item: Item) -> None:
        for inbox in self._inboxes.values():
            inbox.put_nowait(item)

    def open(self, message: Message) -> asyncio.Queue[Item]:
        """The inbox for replies to `message`. Open it before sending; close it when done."""
        inbox = self._inboxes[message["header"]["msg_id"]] = asyncio.Queue()
        return inbox

    def close(self, message: Message) -> None:
        self._inboxes.pop(message["header"]["msg_id"], None)

    async def send(self, message: Message) -> None:
        await self._up.wait()
        if self._failed:
            raise self._failed
        ws = self._ws
        assert ws is not None
        data = framing.encode(message)
        try:
            await (ws.send_str(data) if isinstance(data, str) else ws.send_bytes(data))
        except (aiohttp.ClientError, ConnectionError, RuntimeError) as e:
            if self._ws is ws:  # the reader has not noticed yet; make the next sender wait for the reconnect
                self._up.clear()
            raise OutcomeUnknown("The connection dropped while sending") from e
