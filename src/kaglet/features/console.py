"""Your side of a remote terminal: raw keys in, raw bytes out, on Windows and elsewhere."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import sys
import threading
from collections.abc import Callable, Iterator

from ..agent.link import AgentLink
from ..errors import KagletError, UsageError

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.GetStdHandle.restype = wintypes.HANDLE
    _k32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.ReadConsoleW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]

    @contextlib.contextmanager
    def raw_mode() -> Iterator[None]:
        saved = []
        # input: only "virtual terminal input"; output: processed + virtual terminal + no automatic newline
        for which, mode in ((-10, 0x0200), (-11, 0x0001 | 0x0004 | 0x0008)):
            handle, old = _k32.GetStdHandle(which), wintypes.DWORD()
            if not _k32.GetConsoleMode(handle, ctypes.byref(old)):
                raise UsageError("`kaglet shell` needs a real terminal window.")
            saved.append((handle, old.value))
            _k32.SetConsoleMode(handle, mode)
        code_page = _k32.GetConsoleOutputCP()
        _k32.SetConsoleOutputCP(65001)
        try:
            yield
        finally:
            _k32.SetConsoleOutputCP(code_page)
            for handle, value in saved:
                _k32.SetConsoleMode(handle, value)

    def read_keys() -> bytes:
        buffer, count = ctypes.create_unicode_buffer(1024), wintypes.DWORD()
        if not _k32.ReadConsoleW(_k32.GetStdHandle(-10), buffer, 1023, ctypes.byref(count), None):
            return b""
        units = ctypes.string_at(buffer, count.value * 2)
        return units.decode("utf-16-le", "replace").encode()

else:
    import termios
    import tty

    @contextlib.contextmanager
    def raw_mode() -> Iterator[None]:
        if not sys.stdin.isatty():
            raise UsageError("`kaglet shell` needs a real terminal.")
        fd = sys.stdin.fileno()
        saved = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            yield
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)

    def read_keys() -> bytes:
        return os.read(sys.stdin.fileno(), 4096)


def feed(read: Callable[[], bytes]) -> asyncio.Queue[bytes]:
    """Blocking reads on a daemon thread, so that a waiting read never keeps the program open. b"" is the end."""
    loop, out = asyncio.get_running_loop(), asyncio.Queue[bytes]()

    def work() -> None:
        with contextlib.suppress(RuntimeError):  # the loop closed first
            while data := read():
                loop.call_soon_threadsafe(out.put_nowait, data)
            loop.call_soon_threadsafe(out.put_nowait, b"")

    threading.Thread(target=work, daemon=True).start()
    return out


async def take(queue: asyncio.Queue[bytes], most: int = 2**18) -> bytes:
    """Everything that has piled up, so that many small pieces do not each cost a round trip. b"" is the end."""
    data = await queue.get()
    while data and len(data) < most and not queue.empty():
        more = queue.get_nowait()
        if not more:
            queue.put_nowait(more)  # the end is for the next call
            break
        data += more
    return data


async def shell(agent: AgentLink, cwd: str, command: list[str] | None = None) -> int:
    size = shutil.get_terminal_size()
    term = os.environ.get("TERM") or "xterm-256color"
    with raw_mode():
        stream = agent.stream("term.open", command=command, cwd=cwd, cols=size.columns, rows=size.lines, term=term)

        async def keys() -> None:
            queue = feed(read_keys)
            while data := await take(queue):
                with contextlib.suppress(KagletError):
                    await stream.write(data)

        async def resizes() -> None:
            last = size
            while True:
                await asyncio.sleep(0.5)
                now = shutil.get_terminal_size()
                if now != last:
                    last = now
                    await stream.post("term.resize", cols=now.columns, rows=now.lines)

        helpers: list[asyncio.Task[None]] = []
        try:
            async for piece in stream:
                sys.stdout.buffer.write(piece.body)
                sys.stdout.buffer.flush()
                if not helpers:  # the terminal exists once it has said something
                    helpers = [asyncio.create_task(keys()), asyncio.create_task(resizes())]
        finally:
            for task in helpers:
                task.cancel()
            await asyncio.gather(*helpers, return_exceptions=True)
    return int(stream.result["exit"])
