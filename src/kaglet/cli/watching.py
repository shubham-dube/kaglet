"""Staying with a background job (ADR-0009).

Kaggle ends a session that nobody is connected to, even while it is computing. So for as long as a job really runs, a
small process on this machine stays connected, and saves the job's log and results. It ends with the job.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
from pathlib import Path

from ..errors import KagletError, LinkLost, NotConnected
from ..features import jobs
from ..state import Lock, home, private_dir
from .app import App
from .pulling import bringing_results

log = logging.getLogger(__name__)
FOLDER = "outputs/jobs"


def _lock(id: str) -> Lock:
    return Lock(f"watch-{id}.lock")


def watched(id: str) -> bool:
    lock = _lock(id)
    if not lock.path.exists():
        return False
    if not lock.take():
        return True
    lock.free()
    lock.path.unlink(missing_ok=True)
    return False


def watch(app: App, id: str) -> None:
    """Start the watcher, on its own, so that it outlives this terminal."""
    if watched(id):
        return
    notes = private_dir(private_dir(home()) / "watch") / f"{id}.txt"
    command = [sys.executable, "-m", "kaglet", "-C", str(app.config.root), "--no-up", "job", "watch", "--here", id]
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    with notes.open("w") as out:
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=out,
            cwd=home(),
            creationflags=flags,
            start_new_session=sys.platform != "win32",
        )


def say_watching(app: App, id: str) -> None:
    app.out.data["watched"] = True
    app.out.say(f"Its log and results are saved here in outputs. Leave this PC on and online until it is done ({id}).")


async def stay(app: App, id: str) -> int:
    """The watcher itself."""
    lock = _lock(id)
    if not lock.take():
        return 0
    try:
        target = app.config.root / Path(FOLDER) / f"{id}.log"
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("wb") as out:
            while True:
                try:
                    async with app.agent() as agent, bringing_results(app, agent):
                        follow = jobs.Follow(agent, id, out.tell())
                        async for piece in follow:
                            out.write(piece)
                            out.flush()
                    out.write(f"\n[{follow.state}, exit {follow.exit}]\n".encode())
                    return 0
                except LinkLost as e:
                    log.warning("%s", e)
                except NotConnected as e:
                    out.write(f"\n[{e} The job ended with it.]\n".encode())
                    raise
                except (KagletError, TimeoutError) as e:
                    if isinstance(e, KagletError) and e.code == "not_found":
                        raise
                    log.warning("%s", e)
                await asyncio.sleep(15)
    finally:
        lock.free()
        if os.path.exists(lock.path):
            lock.path.unlink(missing_ok=True)
