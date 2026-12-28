"""What every command shares: the project, the output, the session, and how failures end."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import sys
from collections.abc import AsyncIterator, Callable, Coroutine
from pathlib import Path
from typing import Any

import click

from ..agent.link import AgentLink
from ..config import Config, load
from ..errors import KagletError
from ..runtime import Runtime, saved_runtime
from ..state import Store
from .output import Out


class App:
    def __init__(self, project: Path, as_json: bool, wait: float):
        self.project, self.wait = project, wait
        self.out = Out(as_json)

    @functools.cached_property
    def config(self) -> Config:
        return load(self.project)

    @functools.cached_property
    def store(self) -> Store:
        return Store(self.config.root)

    @contextlib.asynccontextmanager
    async def runtime(self) -> AsyncIterator[Runtime]:
        async with saved_runtime(self.store) as runtime:
            yield runtime

    @contextlib.asynccontextmanager
    async def agent(self) -> AsyncIterator[AgentLink]:
        async with self.runtime() as runtime:
            yield await runtime.agent(self.wait)


pass_app = click.make_pass_decorator(App)


def plain(error: BaseException) -> BaseException:
    """The first real failure inside a task group."""
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    return error


def reader_left(error: BaseException) -> bool:
    """`kaglet ls | head -1`: head has seen enough and is gone. Windows calls that "invalid argument"."""
    if isinstance(error, BrokenPipeError):
        return True
    return sys.platform == "win32" and isinstance(error, OSError) and error.errno == 22 and not error.filename


def command(fn: Callable[..., Coroutine[Any, Any, int | None]]) -> Callable[..., None]:
    """Run an async command, print its result once, and turn every failure into a message and an exit code."""

    @pass_app
    @functools.wraps(fn)
    def wrapper(app: App, *args: Any, **kwargs: Any) -> None:
        try:
            code = asyncio.run(fn(app, *args, **kwargs)) or 0
        except (KeyboardInterrupt, asyncio.CancelledError):
            if app.out.as_json:
                app.out.failure(KagletError("Stopped", code="cancelled"))
            sys.exit(130)
        except click.ClickException:
            raise
        except BaseException as e:
            error = plain(e)
            if reader_left(error):
                raise error from None  # main() ends quietly
            if isinstance(error, TimeoutError):
                error = KagletError("The runtime did not answer in time.", code="timeout", hint="Try `kaglet doctor`.")
                error.exit_code = 7
            if not isinstance(error, KagletError):
                if logging.getLogger("kaglet").isEnabledFor(logging.DEBUG) or not isinstance(error, Exception):
                    raise
                kind = type(error).__name__
                error = KagletError(f"{kind}: {error}", code="internal", hint="This is a bug. -v shows where.")
            app.out.failure(error)
            sys.exit(error.exit_code)
        app.out.result()
        sys.exit(code)

    return wrapper
