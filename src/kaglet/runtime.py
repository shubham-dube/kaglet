"""An open session: run cells in the kernel, ask the agent for everything else."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from .agent.link import AgentLink, ShellLink, agent_version, loader, run_cell
from .errors import Busy, KagletError, KernelDied, NotConnected, RemoteError
from .jupyter import framing
from .jupyter.client import Dead, JupyterServer, KernelSocket, Restored, SessionEnded
from .state import Route, Store

log = logging.getLogger(__name__)

SLOW_LINE = 15.0  # the longest a reply may take before we call the line dead
ANSWERS_TOGETHER = 1.0  # two replies to questions sent together arrive within this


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
        self._control = True  # do control messages get through?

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

    async def _probe(self, link: AgentLink, timeout: float | None = None) -> bool:
        """Is the agent there? A slow line must not look like a missing agent, so the time alone never decides:
        the kernel is asked something every kernel answers right after, and silence counts once that is back."""
        timeout = timeout or SLOW_LINE
        ping = asyncio.create_task(link.call("ping", timeout=timeout))
        tasks: list[asyncio.Task[Any]] = [ping]
        try:
            if link.streaming:
                if not self._control:
                    return False
                known = asyncio.create_task(self._kernel_answers(timeout, "control"))
                tasks.append(known)
                await asyncio.wait([ping, known], return_when=asyncio.FIRST_COMPLETED)
                if not ping.done():
                    await asyncio.wait([ping], timeout=ANSWERS_TOGETHER)
                if not ping.done():
                    self._control = known.done() and not known.exception() and known.result()
                    return False
            info = (await ping).data
        except TimeoutError:
            if link.streaming:
                self._control = False
            return False
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.info = info
        return bool(info.get("version") == agent_version())

    async def _load(self, link: AgentLink, wait: float) -> None:
        await self.wait_idle(wait)
        async with asyncio.timeout(60):
            async for message in run_cell(self.socket, loader(), silent=True):
                content = message["content"]
                if message["header"]["msg_type"] == "execute_reply" and content.get("status") != "ok":
                    raise RemoteError(f"The agent could not start: {content.get('ename')}: {content.get('evalue')}")
        if await self._probe(link):
            self._agent = link
            return
        shell = ShellLink(self.socket)
        if not await self._probe(shell, 20):
            raise RemoteError("The agent was loaded but does not answer")
        log.warning("Kaggle's server is not passing control messages: only one thing at a time will work.")
        self._agent = shell

    async def wait_idle(self, wait: float) -> None:
        """Asks the kernel itself. Jupyter's own busy flag is wrong after any control message, ours included."""
        state = await self.server.kernel_state(self.route.kernel_id)
        if state == "missing":
            raise SessionEnded
        patience = max(wait, 30 if state == "starting" else 2)
        idle = asyncio.create_task(self._kernel_answers(SLOW_LINE + patience))
        try:
            if self._control:  # a busy kernel answers here, so waiting starts when the line has shown it works
                await self._kernel_answers(SLOW_LINE, "control")
            await asyncio.wait([idle], timeout=patience)
            answered = idle.done() and idle.result()
        finally:
            idle.cancel()
            await asyncio.gather(idle, return_exceptions=True)
        if not answered:
            raise Busy(
                "The kernel is running a cell, and kaglet has not been loaded into it yet.",
                hint="Add --wait 600 to wait for the cell to finish, or stop it with `kaglet interrupt`.",
            )

    async def _kernel_answers(self, timeout: float = 10, channel: str = "shell") -> bool:
        """On shell, only when no cell is running; on control, always."""
        message = framing.make("kernel_info_request", channel, {}, self.socket.session)
        inbox = self.socket.open(message)
        try:
            await self.socket.send(message)
            async with asyncio.timeout(timeout):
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

    async def busy(self) -> bool:
        """Is a cell running?"""
        if self._agent and self._agent.streaming:
            return bool((await self._agent.call("ping")).data["busy"])
        return not await self._kernel_answers(2)

    # ---------------------------------------------------------------- cells

    async def execute(
        self, code: str, on_output: OnOutput | None = None, on_input: OnInput | None = None
    ) -> CellResult:
        """Run a cell once. If the connection drops, find out how it ended instead of running it again."""
        agent = self._agent
        if agent is None:
            with contextlib.suppress(Busy):  # then this cell waits its turn, as in any notebook
                agent = await self.agent()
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
                    item = await asyncio.wait_for(inbox.get(), 3 if result.gap or replied else None)
                except TimeoutError:
                    if replied:  # "idle" was lost; nothing comes after the reply but the last output
                        result.gap = True
                        break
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


async def discover(base_url: str, run_id: str, kernel_id: str | None = None) -> Route:
    """Check an address and find the notebook's kernel behind it: the given one if it lives, else the last used."""
    server = JupyterServer(base_url)
    try:
        kernels = await server.kernels()
    finally:
        await server.close()
    if not kernels:
        raise NotConnected("The session is running but has no kernel yet.", hint="Run any cell in the notebook once.")
    if kernel_id not in [k.get("id") for k in kernels]:
        kernel_id = str(max(kernels, key=lambda k: str(k.get("last_activity", "")))["id"])
    assert kernel_id is not None
    return Route(base_url, run_id, kernel_id)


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
