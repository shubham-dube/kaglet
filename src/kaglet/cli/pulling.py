"""Bringing results home while a job or notebook runs, and once more at its end."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

from ..agent.link import AgentLink
from ..errors import KagletError
from ..features.results import EVERY, Pulled, Results
from .app import App

log = logging.getLogger(__name__)


def tell_pulled(app: App, found: Pulled) -> None:
    app.out.data["results"] = vars(found)
    if found.saved:
        more = f" and {len(found.saved) - 5} more" if len(found.saved) > 5 else ""
        app.out.say(f"Results saved here: {', '.join(found.saved[:5])}{more}")
    if found.kept:
        app.out.warn(f"You changed these here, so they were kept: {', '.join(found.kept[:5])} (`kaglet pull --force`)")
    if found.big:
        app.out.warn(f"Big results are still on Kaggle: {', '.join(found.big[:5])}. Get them with `kaglet pull`.")
    if found.unready:
        app.out.warn(f"Still changing, not saved: {', '.join(found.unready[:5])}. Try `kaglet pull` later.")


@contextlib.asynccontextmanager
async def bringing_results(app: App, agent: AgentLink) -> AsyncIterator[None]:
    """Never makes the command fail: the work itself went as it went."""
    if not app.config.results or not app.config.exists:
        yield
        return
    results = Results(app.config, app.store.results)

    async def now_and_then() -> None:
        while True:
            await asyncio.sleep(EVERY)
            try:
                await results.pull(agent, settled=True)
            except (KagletError, TimeoutError, OSError) as e:
                log.debug("Results: %s", e)

    task = asyncio.create_task(now_and_then())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    try:
        tell_pulled(app, await results.pull(agent))
    except (KagletError, TimeoutError, OSError) as e:
        app.out.warn(f"The results could not be saved here: {e}. Try `kaglet pull`.")
