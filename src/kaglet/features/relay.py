"""A Jupyter address on your own machine that never changes, for VS Code (ADR-0007)."""

from __future__ import annotations

import asyncio
import hmac

import aiohttp
from aiohttp import web

from ..jupyter.client import JupyterServer
from ..state import Store

_DROP = {
    "host", "origin", "referer", "authorization", "cookie", "connection", "upgrade", "content-length",
    "transfer-encoding", "accept-encoding", "keep-alive", "te", "trailer",
}  # fmt: skip
_DROP_REPLY = {"content-length", "transfer-encoding", "content-encoding", "connection", "set-cookie", "keep-alive"}


class Relay:
    def __init__(self, store: Store, token: str):
        self.store, self.token = store, token
        self._server: JupyterServer | None = None

    def app(self) -> web.Application:
        app = web.Application(client_max_size=256 * 2**20)
        app.router.add_route("*", "/{path:.*}", self.handle)
        app.on_cleanup.append(self._close)
        return app

    async def _close(self, _: web.Application) -> None:
        if self._server:
            await self._server.close()

    async def _target(self) -> JupyterServer:
        route = self.store.load()  # every time: `kaglet up` may have found a new session
        if route is None:
            raise web.HTTPServiceUnavailable(text="Not connected to Kaggle. Run: kaglet up")
        if self._server is None or self._server.base_url != route.base_url:
            if self._server:
                await self._server.close()
            self._server = JupyterServer(route.base_url)
        return self._server

    def _check(self, request: web.Request) -> None:
        host = request.host.rsplit(":", 1)[0]
        given = request.query.get("token") or request.headers.get("Authorization", "").partition(" ")[2]
        if host not in ("127.0.0.1", "localhost") or not hmac.compare_digest(given.encode(), self.token.encode()):
            raise web.HTTPForbidden(text="Use the address printed by `kaglet jupyter`.")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self._check(request)
        server = await self._target()
        query = [(k, v) for k, v in request.query.items() if k != "token"]
        url = f"{server.base_url}/{request.match_info['path']}"
        if request.headers.get("Upgrade", "").lower() == "websocket":
            return await self._socket(request, server, url, query)
        headers = {k: v for k, v in request.headers.items() if k.lower() not in _DROP}
        try:
            async with server.http.request(
                request.method, url, params=query, headers=headers, data=await request.read(), allow_redirects=False
            ) as reply:
                kept = {k: v for k, v in reply.headers.items() if k.lower() not in _DROP_REPLY}
                out = web.StreamResponse(status=reply.status, headers=kept)
                await out.prepare(request)
                async for piece in reply.content.iter_chunked(65536):
                    await out.write(piece)
                await out.write_eof()
                return out
        except (aiohttp.ClientError, TimeoutError):
            raise web.HTTPBadGateway(text="Kaggle did not answer") from None

    async def _socket(
        self, request: web.Request, server: JupyterServer, url: str, query: list[tuple[str, str]]
    ) -> web.StreamResponse:
        offered = [p.strip() for p in request.headers.get("Sec-WebSocket-Protocol", "").split(",") if p.strip()]
        try:
            remote = await server.http.ws_connect(url, params=query, protocols=offered, max_msg_size=0, heartbeat=20)
        except (aiohttp.ClientError, TimeoutError):
            raise web.HTTPBadGateway(text="Kaggle did not accept the connection") from None
        local = web.WebSocketResponse(protocols=[remote.protocol] if remote.protocol else [], max_msg_size=0)
        await local.prepare(request)

        async def copy(
            source: web.WebSocketResponse | aiohttp.ClientWebSocketResponse,
            target: web.WebSocketResponse | aiohttp.ClientWebSocketResponse,
        ) -> None:
            async for frame in source:
                if frame.type == aiohttp.WSMsgType.TEXT:
                    await target.send_str(frame.data)
                elif frame.type == aiohttp.WSMsgType.BINARY:
                    await target.send_bytes(frame.data)

        tasks = [asyncio.create_task(copy(local, remote)), asyncio.create_task(copy(remote, local))]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await remote.close()
            await local.close()
        return local
