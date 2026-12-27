import asyncio
import os

import pytest

from kaglet.errors import Conflict
from kaglet.features.sync import sync

from .conftest import text


async def remote(agent, path, data=None):
    if data is None:
        return (await agent.call("fs.read", path=path)).body
    await agent.call("fs.write", [data], path=path, id="t1", offset=0)
    await agent.call("fs.move", source=f"{os.path.dirname(path)}/.kaglet-t1.part", target=path)


async def test_add_change_delete(agent, project):
    root, there = project.root, project.remote_dir
    (root / "pkg").mkdir()
    (root / "pkg/a.py").write_bytes(b"A = 1\n")
    (root / "ünï code.txt").write_text("नमस्ते", "utf-8")
    (root / "go.sh").write_bytes(b"#!/bin/sh\necho ok\n")
    first = await sync(agent, project)
    assert sorted(first.sent) == ["go.sh", "pkg/a.py", "ünï code.txt"]
    assert not (await sync(agent, project)).changed
    (root / "pkg/a.py").write_bytes(b"A = 2\n")
    (root / "go.sh").unlink()
    second = await sync(agent, project)
    assert (second.sent, second.deleted) == (["pkg/a.py"], ["go.sh"])
    assert await remote(agent, f"{there}/pkg/a.py") == b"A = 2\n"
    (root / "pkg/a.py").unlink()
    await sync(agent, project)
    names = [e["path"] for e in (await agent.call("fs.list", path=there)).data["entries"]]
    assert "pkg" not in names


async def test_work_on_the_runtime_is_never_lost(agent, project):
    root, there = project.root, project.remote_dir
    for name in ("a.txt", "b.txt"):
        (root / name).write_bytes(b"mine")
    await sync(agent, project)
    await remote(agent, f"{there}/model.bin", b"trained")
    for name in ("a.txt", "b.txt"):
        await agent.call("fs.remove", path=f"{there}/{name}")
        await remote(agent, f"{there}/{name}", b"edited on kaggle")
    (root / "a.txt").write_bytes(b"changed here too")
    (root / "new.txt").write_bytes(b"new")
    with pytest.raises(Conflict) as e:
        await sync(agent, project)
    assert e.value.data["paths"] == ["a.txt", "b.txt"]
    assert await remote(agent, f"{there}/a.txt") == b"edited on kaggle"
    names = [x["path"] for x in (await agent.call("fs.list", path=there)).data["entries"]]
    assert "new.txt" not in names  # all or nothing
    (root / "b.txt").unlink()
    forced = await sync(agent, project, force=True)
    assert "a.txt" in forced.sent and forced.deleted == ["b.txt"]
    assert await remote(agent, f"{there}/model.bin") == b"trained"


async def test_a_file_deleted_here_but_edited_there_is_kept(agent, project):
    (project.root / "a.txt").write_bytes(b"mine")
    await sync(agent, project)
    await agent.call("fs.remove", path=f"{project.remote_dir}/a.txt")
    await remote(agent, f"{project.remote_dir}/a.txt", b"theirs")
    (project.root / "a.txt").unlink()
    assert (await sync(agent, project)).kept == ["a.txt"]
    assert await remote(agent, f"{project.remote_dir}/a.txt") == b"theirs"


async def test_new_code_is_really_used(runtime, agent, project):
    """Same length, same second: the case where Python trusts its old bytecode."""
    module = f"m{project.root.name[2:]}"
    file = project.root / f"{module}.py"
    file.write_bytes(b"V = 1\n")
    await sync(agent, project)
    assert text(await runtime.execute(f"import {module}; print({module}.V)")) == "1\n"
    file.write_bytes(b"V = 2\n")
    result = await sync(agent, project)
    assert result.loaded == [module]
    assert text(await runtime.execute(f"import {module}; print({module}.V)")) == "1\n"
    assert (await agent.call("mod.evict", root=project.remote_dir)).data["modules"] == [module]
    assert text(await runtime.execute(f"import {module}; print({module}.V)")) == "2\n"


async def test_paths_cannot_escape(agent, project):
    for bad in ("../x", "/etc/x", "a/../../x", ".kaglet/manifest.json", "a\\b"):
        with pytest.raises(Exception, match="Bad path"):
            await agent.call("sync.plan", root=project.remote_dir, files={bad: "0"})


async def test_sync_during_a_cell_and_across_a_drop(runtime, agent, project, wire):
    for i in range(40):
        (project.root / f"f{i}.bin").write_bytes(os.urandom(100_000))
    cell = asyncio.create_task(runtime.execute("import time; time.sleep(5)"))
    await asyncio.sleep(0.3)
    task = asyncio.create_task(sync(agent, project))
    await asyncio.sleep(0.15)
    await wire.cut(0.3)
    async with asyncio.timeout(20):
        assert len((await task).sent) == 40
    assert not (await sync(agent, project)).changed
    await runtime.interrupt()
    await cell
