"""An open session: run cells in the kernel, ask the agent for everything else."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from . import __version__
from .agent.link import AgentLink, ShellLink, loader, run_cell
from .errors import Busy, KagletError, KernelDied, NotConnected, RemoteError
from .jupyter import framing
from .jupyter.client import Dead, JupyterServer, KernelSocket, Restored, SessionEnded
from .state import Route, Store

log = logging.getLogger(__name__)

PROBE_TIMEOUT = 5.0


@dataclass
class CellResult:
    status: str  # ok | error | aborted
    outputs: list[dict[str, Any]] = field(default_factory=list)  # as stored in a notebook
    execution_count: int | None = None
    gap: bool = False  # the connection dropped, so some output may be missing

    @property
    def ok(self) -> bool:
        return self.status == "ok"


OnOutput = Callable[[dict[str, Any]], None]
OnInput = Callable[[str, bool], Awaitable[str]]


class Runtime:
    def __init__(self, server: JupyterServer, socket: KernelSocket, route: Route):
        self.server = server
        self.socket = socket
        self.route = route
        self.info: dict[str, Any] = {}
        self._agent: AgentLink | None = None

    # ---------------------------------------------------------------- the agent

    async def agent(self, wait: float = 0) -> AgentLink:
        """The agent, loading it first if this kernel has not seen it. Loading needs the kernel to be idle once."""
        if self._agent is None:
            link = AgentLink(self.socket)
            if not await self._probe(link):
                await self._load(link, wait)
            else:
                self._agent = link
        assert self._agent is not None
        return self._agent

    def forget_agent(self) -> None:
        self._agent = None

    async def _probe(self, link: AgentLink, timeout: float = 1.5) -> bool:
        try:
            info = (await link.call("ping", timeout=timeout)).data
        except TimeoutError:
            return False
        self.info = info
        return bool(info.get("version") == __version__)

    async def _load(self, link: AgentLink, wait: float) -> None:
        await self.wait_idle(wait)
        async with asyncio.timeout(60):
            async for message in run_cell(self.socket, loader(), silent=True):
                content = message["content"]
                if message["header"]["msg_type"] == "execute_reply" and content.get("status") != "ok":
                    raise RemoteError(f"The agent could not start: {content.get('ename')}: {content.get('evalue')}")
        if await self._probe(link, PROBE_TIMEOUT):
            self._agent = link
            return
        shell = ShellLink(self.socket)
        if not await self._probe(shell, 20):
            raise RemoteError("The agent was loaded but does not answer")
        log.warning("Kaggle's server is not passing control messages: only one thing at a time will work.")
        self._agent = shell

    async def wait_idle(self, wait: float) -> None:
        until = time.monotonic() + wait
        while True:
            state = await self.server.kernel_state(self.route.kernel_id)
            if state == "idle":
                return
            if state == "missing":
                raise SessionEnded
            # "starting" is what Jupyter says about a kernel nobody has talked to yet
            if state == "starting" and await self._kernel_answers():
                return
            if time.monotonic() >= until:
                raise Busy(
                    f"The kernel is {state}, and kaglet has not been loaded into it yet.",
                    hint="Add --wait 600 to wait for the cell to finish, or stop it with `kaglet interrupt`.",
                )
            await asyncio.sleep(1)

    async def _kernel_answers(self) -> bool:
        message = framing.make("kernel_info_request", "shell", {}, self.socket.session)
        inbox = self.socket.open(message)
        try:
            await self.socket.send(message)
            async with asyncio.timeout(10):
                while True:
                    item = await inbox.get()
                    if isinstance(item, KagletError):
                        raise item
                    if isinstance(item, dict) and item["header"]["msg_type"] == "kernel_info_reply":
                        return True
        except TimeoutError:
            return False
        finally:
            self.socket.close(message)

    # ---------------------------------------------------------------- cells

    async def execute(
        self, code: str, on_output: OnOutput | None = None, on_input: OnInput | None = None
    ) -> CellResult:
        """Run a cell once. If the connection drops, find out how it ended instead of running it again."""
        agent = await self.agent(wait=0) if self._agent is None and await self._is_idle() else self._agent
        content = {
            "code": code,
            "silent": False,
            "store_history": True,
            "user_expressions": {},
            "allow_stdin": on_input is not None,
            "stop_on_error": True,
        }
        message = framing.make("execute_request", "shell", content, self.socket.session)
        result = CellResult("ok")
        inbox = self.socket.open(message)
        replied = idle = False
        try:
            await self.socket.send(message)
            while not (replied and idle):
                try:
                    item = await asyncio.wait_for(inbox.get(), 3 if result.gap else None)
                except TimeoutError:
                    ended = await self._cell_ended(agent, message["header"]["msg_id"])
                    if ended:
                        result.status = ended
                        break
                    continue
                if isinstance(item, Restored):
                    result.gap = True
                    continue
                if isinstance(item, Dead):
                    raise KernelDied("The kernel died while running this")
                if isinstance(item, KagletError):
                    raise item
                kind, body = item["header"]["msg_type"], item["content"]
                if kind == "execute_reply":
                    replied = True
                    status = str(body.get("status"))
                    result.status = status if status in ("ok", "error") else "aborted"
                    result.execution_count = body.get("execution_count")
                elif kind == "status":
                    idle = idle or body.get("execution_state") == "idle"
                elif kind == "input_request" and on_input:
                    value = await on_input(str(body.get("prompt", "")), bool(body.get("password")))
                    answer = framing.make("input_reply", "stdin", {"value": value}, self.socket.session)
                    answer["parent_header"] = item["header"]
                    await self.socket.send(answer)
                else:
                    self._collect(result, kind, body, on_output)
        finally:
            self.socket.close(message)
        return result

    async def _is_idle(self) -> bool:
        return await self.server.kernel_state(self.route.kernel_id) == "idle"

    @staticmethod
    async def _cell_ended(agent: AgentLink | None, id: str) -> str | None:
        if agent is None or not agent.streaming:
            return None
        state = (await agent.call("cell.status", id=id)).data["state"]
        return state if state in ("ok", "error") else None

    @staticmethod
    def _collect(result: CellResult, kind: str, body: dict[str, Any], on_output: OnOutput | None) -> None:
        outputs = result.outputs
        if kind == "stream":
            output = {"output_type": "stream", "name": body.get("name", "stdout"), "text": body.get("text", "")}
        elif kind in ("display_data", "execute_result"):
            output = {"output_type": kind, "data": body.get("data", {}), "metadata": body.get("metadata", {})}
            if kind == "execute_result":
                output["execution_count"] = body.get("execution_count")
        elif kind == "error":
            output = {"output_type": "error"} | {k: body.get(k) for k in ("ename", "evalue", "traceback")}
        else:
            return
        if on_output:
            on_output(output)
        last = outputs[-1] if outputs else None
        if kind == "stream" and last and last["output_type"] == "stream" and last["name"] == output["name"]:
            last["text"] += output["text"]
        else:
            outputs.append(dict(output))

    # ---------------------------------------------------------------- the kernel

    async def interrupt(self) -> None:
        await self.server.interrupt(self.route.kernel_id)

    async def restart(self, timeout: float = 60) -> None:
        """Restart and prove it: the new kernel must not know the old agent."""
        await self.server.restart(self.route.kernel_id)
        self._agent = None
        async with asyncio.timeout(timeout):
            while not await self._kernel_answers():
                pass
        if await self._probe(AgentLink(self.socket)):
            raise RemoteError("Kaggle said it restarted the kernel, but the old one is still answering")


@contextlib.asynccontextmanager
async def open_runtime(route: Route) -> AsyncIterator[Runtime]:
    server = JupyterServer(route.base_url)
    try:
        async with KernelSocket(server, route.kernel_id) as socket:
            yield Runtime(server, socket, route)
    finally:
        await server.close()


async def discover(base_url: str, run_id: str) -> Route:
    """Check an address and find the notebook's kernel behind it."""
    server = JupyterServer(base_url)
    try:
        kernels = await server.kernels()
    finally:
        await server.close()
    if not kernels:
        raise NotConnected("The session is running but has no kernel yet.", hint="Run any cell in the notebook once.")
    newest = max(kernels, key=lambda k: str(k.get("last_activity", "")))
    return Route(base_url, run_id, str(newest["id"]))


@contextlib.asynccontextmanager
async def saved_runtime(store: Store) -> AsyncIterator[Runtime]:
    """The project's saved session. Forgets it when Kaggle says it is over."""
    route = store.load()
    if route is None:
        raise NotConnected("This folder is not connected to a Kaggle session.")
    try:
        async with open_runtime(route) as runtime:
            yield runtime
    except SessionEnded:
        store.clear()
        raise
