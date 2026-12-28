"""The kaglet browser window (ADR-0002).

An ordinary Chrome or Edge with its own profile. The person signs in and answers Kaggle; kaglet opens the notebook,
may press "Start session", and notes the Jupyter address the page connects to. It reads nothing else.
"""

from __future__ import annotations

import asyncio
import itertools
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import TracebackType
from typing import Any, Self
from urllib.parse import urlsplit

import aiohttp

from ..errors import KagletError, NotConnected, UsageError
from ..jupyter.url import parse_address
from ..state import home, private_dir

SITE = os.environ.get("KAGLET_SITE_URL", "https://www.kaggle.com")
Say = Callable[[str], None]

# Presses a visible, enabled control named exactly "Start session". Never anything else.
_START = """(() => {
  const named = e => [e.getAttribute('aria-label'), e.getAttribute('title'), e.textContent]
    .some(t => /^\\s*(start|turn on|power on) session\\s*$/i.test(t || ''));
  const e = [...document.querySelectorAll('button,[role=button]')]
    .find(e => named(e) && !e.disabled && e.getClientRects().length);
  if (e) e.click();
  return !!e;
})()"""


def find_browser() -> str | None:
    if chosen := os.environ.get("KAGLET_BROWSER"):
        return chosen
    places: list[Path] = []
    if sys.platform == "win32":
        roots = [os.environ.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        ends = ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe")
        places = [Path(root) / end for end in ends for root in roots if root]
    elif sys.platform == "darwin":
        names = ("Google Chrome", "Microsoft Edge", "Chromium")
        places = [Path(f"/Applications/{n}.app/Contents/MacOS/{n}") for n in names]
    else:
        names = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge")
        return next((found for n in names if (found := shutil.which(n))), None)
    return next((str(p) for p in places if p.exists()), None)


class Browser:
    def __init__(self, url: str, *, extra_args: tuple[str, ...] = ()):
        self.url, self.extra = url, extra_args
        self.address: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self.pages: dict[str, str] = {}  # debugger session -> page address
        self.closed = asyncio.Event()
        self._ids = itertools.count(1)
        self._waiting: dict[int, tuple[str | None, asyncio.Future[dict[str, Any]]]] = {}
        self._http: aiohttp.ClientSession | None = None
        self._process: subprocess.Popen[bytes] | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._reader: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()

    async def __aenter__(self) -> Self:
        program = find_browser()
        if program is None:
            raise UsageError("Chrome or Edge was not found.", hint="Use `kaglet connect` to paste the address instead.")
        profile = private_dir(private_dir(home()) / "browser")
        port_file = profile / "DevToolsActivePort"
        try:
            port_file.unlink(missing_ok=True)
        except PermissionError:
            raise _in_use() from None
        # Its own process group, so that Ctrl+C in the terminal does not kill the window half way.
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP
        process = subprocess.Popen(  # noqa: ASYNC220
            [
                program,
                f"--user-data-dir={profile}",
                "--remote-debugging-port=0",
                "--no-first-run",
                "--no-default-browser-check",
                *self.extra,
                "about:blank",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            start_new_session=sys.platform != "win32",
        )
        self._process = process
        until = time.monotonic() + 30
        while True:
            lines = port_file.read_text().split("\n") if port_file.exists() else []
            if len(lines) >= 2 and lines[1]:
                break
            if time.monotonic() > until or process.poll() is not None:
                raise _in_use()
            await asyncio.sleep(0.1)
        self._http = aiohttp.ClientSession()
        self._ws = await self._http.ws_connect(f"ws://127.0.0.1:{lines[0]}{lines[1]}", max_msg_size=0)
        self._reader = asyncio.create_task(self._read())
        await self._watch(None)
        await self.go(self.url)
        return self

    async def __aexit__(self, *_: type[BaseException] | BaseException | TracebackType | None) -> None:
        try:  # also when the last window was closed: the program may still be running without one
            await asyncio.wait_for(self._send("Browser.close"), 5)
        except (KagletError, TimeoutError, ConnectionError):
            pass
        if self._process:
            try:
                await asyncio.to_thread(self._process.wait, 5)
            except subprocess.TimeoutExpired:
                self._process.terminate()
        for task in (*self._tasks, *([self._reader] if self._reader else [])):
            task.cancel()
        if self._ws:
            await self._ws.close()
        if self._http:
            await self._http.close()

    async def _send(self, method: str, params: dict[str, Any] | None = None, session: str | None = None) -> Any:
        assert self._ws is not None
        id = next(self._ids)
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._waiting[id] = session, future
        message: dict[str, Any] = {"id": id, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        try:
            await self._ws.send_json(message)
            reply = await asyncio.wait_for(future, 20)
        finally:
            self._waiting.pop(id, None)
        return reply.get("result", {})

    async def _watch(self, session: str | None) -> None:
        """Be told about pages, frames and workers below this one, paused until we are listening."""
        params = {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True}
        await self._send("Target.setAutoAttach", params, session)

    async def _attached(self, session: str, kind: str) -> None:
        try:
            if kind in ("page", "iframe", "worker", "shared_worker", "service_worker"):
                await self._send("Network.enable", {}, session)
                await self._watch(session)
            await self._send("Runtime.runIfWaitingForDebugger", {}, session)
        except (KagletError, TimeoutError, ConnectionError):
            pass  # it closed again

    async def _read(self) -> None:
        assert self._ws is not None
        async for frame in self._ws:
            if frame.type != aiohttp.WSMsgType.TEXT:
                continue
            message = frame.json()
            if "id" in message:
                waiting = self._waiting.get(message["id"])
                if waiting and not waiting[1].done():
                    waiting[1].set_result(message)
                continue
            method, params = message.get("method"), message.get("params", {})
            if method == "Target.attachedToTarget":
                info = params["targetInfo"]
                if info["type"] == "page":
                    self.pages[params["sessionId"]] = info["url"]
                task = asyncio.create_task(self._attached(params["sessionId"], info["type"]))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            elif method == "Target.detachedFromTarget":
                self._hang_up(params["sessionId"])
                if self.pages.pop(params["sessionId"], None) is not None and not self.pages:
                    self.closed.set()
            elif method == "Network.webSocketCreated":
                self._look(params["url"])
            elif method == "Network.requestWillBeSent":
                self._look(params["request"]["url"])
                if params.get("type") == "Document" and message.get("sessionId") in self.pages:
                    self.pages[message["sessionId"]] = params["documentURL"]
        self.closed.set()
        self._hang_up(None)

    def _hang_up(self, session: str | None) -> None:
        """A closed page never answers: tell whoever is waiting for it (None: for anything)."""
        for asked, future in self._waiting.values():
            if session in (None, asked) and not future.done():
                future.set_exception(ConnectionError("The page was closed"))

    def _look(self, url: str) -> None:
        if "/proxy/" not in url or self.address.done():
            return
        try:
            parse_address(url)
        except UsageError:
            return
        self.address.set_result(url)

    async def _page(self) -> str:
        for _ in range(100):
            if self.closed.is_set():
                raise ConnectionError("The window was closed")
            if self.pages:
                return next(iter(self.pages))
            await asyncio.sleep(0.1)
        raise KagletError("The browser window did not open a page", code="browser")

    async def go(self, url: str) -> None:
        await self._send("Page.navigate", {"url": url}, await self._page())

    async def evaluate(self, script: str) -> Any:
        """None if the page is closing or too busy to say."""
        params = {"expression": script, "returnByValue": True}
        try:
            reply = await self._send("Runtime.evaluate", params, await self._page())
        except (TimeoutError, ConnectionError):
            return None
        return reply.get("result", {}).get("value")

    async def location(self) -> str:
        return str(await self.evaluate("location.href") or "")


def _in_use() -> KagletError:
    return KagletError(
        "The kaglet browser window could not start.",
        code="browser",
        hint="If one is still open from before, close it and try again.",
    )


async def sign_in(say: Say) -> None:
    async with Browser(f"{SITE}/account/login") as browser:
        say("Sign in to Kaggle in the window that opened. It closes by itself when you are done.")
        until = time.monotonic() + 600
        while time.monotonic() < until:
            await asyncio.sleep(1)
            if browser.closed.is_set():
                raise KagletError("The window was closed before the sign-in finished.", code="browser")
            place = urlsplit(await browser.location())
            if place.netloc == urlsplit(SITE).netloc and not place.path.startswith("/account"):
                await asyncio.sleep(1)  # let the browser store the sign-in
                return
    raise KagletError("Nobody signed in for ten minutes.", code="browser")


async def open_session(
    notebook: str | None, say: Say, *, timeout: float = 600, extra_args: tuple[str, ...] = ()
) -> tuple[str, str | None]:
    """Open the notebook (or a new one) and wait for its Jupyter address. Returns (address, owner/name)."""
    start = f"{SITE}/code/{notebook}/edit" if notebook else f"{SITE}/code/new"
    async with Browser(start, extra_args=extra_args) as browser:
        say("Opening the notebook in the kaglet browser window…")
        until, told_sign_in, told_start, pressed = time.monotonic() + timeout, False, False, 0.0
        opened, presses = time.monotonic(), 0
        while time.monotonic() < until:
            done, _ = await asyncio.wait([browser.address], timeout=1)
            if done:
                return browser.address.result(), _slug(await browser.location()) or notebook
            if browser.closed.is_set():
                raise NotConnected("The window was closed before the session started.")
            place = await browser.location()
            if "/account/" in place:
                if not told_sign_in:
                    say("Please sign in to Kaggle in that window. kaglet continues by itself.")
                    told_sign_in = True
                opened = time.monotonic()
            elif place.partition("?")[0].endswith("/edit"):
                now = time.monotonic()
                if now - opened > 5 and now - pressed > 30 and await browser.evaluate(_START):
                    pressed, presses = now, presses + 1
                    if presses == 1:
                        say("Starting the session…")
                    elif presses == 3:
                        say(
                            "Kaggle has not started it yet. Look at that window: it may say why. Common reasons: no "
                            "internet, no GPU hours left, or too many sessions (`kaglet sessions`)."
                        )
                elif now - opened > 25 and not told_start and not presses:
                    say("If the session is off, press Run → Start Session in that window.")
                    told_start = True
    raise NotConnected("No session started in time.", hint="Start it on the website, then use `kaglet connect`.")


def _slug(url: str) -> str | None:
    match = re.search(r"/code/([\w-]+)/([\w-]+)/edit", url)
    return f"{match[1]}/{match[2]}" if match else None
