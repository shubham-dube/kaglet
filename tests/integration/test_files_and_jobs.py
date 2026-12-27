import asyncio
import hashlib
import io
import os
import uuid

import pytest

from kaglet.errors import Conflict, NotFound
from kaglet.features import files, jobs


async def output(agent, id, offset=0):
    log, out = jobs.Follow(agent, id, offset), b""
    async for piece in log:
        out += piece
    return out, log


async def test_big_files_both_ways(agent, tmp_path):
    data = os.urandom(40 * 2**20 + 17)  # more than the 30 MiB Kaggle's own file address allows
    name = f"/tmp/t/{uuid.uuid4().hex}.bin"
    await files.upload(agent, io.BytesIO(data), name)
    assert await files.download(agent, name, tmp_path / "x.bin")
    assert hashlib.sha256((tmp_path / "x.bin").read_bytes()).digest() == hashlib.sha256(data).digest()
    assert not await files.download(agent, name, tmp_path / "x.bin")
    (tmp_path / "x.bin").write_text("my own notes")
    with pytest.raises(Conflict):
        await files.download(agent, name, tmp_path / "x.bin")
    assert (tmp_path / "x.bin").read_text() == "my own notes"


async def test_download_continues_where_it_stopped(agent, tmp_path):
    data = os.urandom(5 * 2**20)
    name = f"/tmp/t/{uuid.uuid4().hex}.bin"
    await files.upload(agent, io.BytesIO(data), name)
    sha = hashlib.sha256(data).hexdigest()
    (tmp_path / f".y.bin.{sha[:12]}.part").write_bytes(data[: 4 * 2**20])
    counted = []
    assert await files.download(agent, name, tmp_path / "y.bin", progress=counted.append)
    assert counted[0] == 4 * 2**20 and sum(counted[1:]) == 2**20
    assert (tmp_path / "y.bin").read_bytes() == data


async def test_empty_file_and_transfer_across_drops(agent, tmp_path, wire):
    name = f"/tmp/t/{uuid.uuid4().hex}"
    await files.upload(agent, io.BytesIO(b""), name)
    await files.download(agent, name, tmp_path / "empty")
    assert (tmp_path / "empty").read_bytes() == b""
    data = os.urandom(12 * 2**20)
    task = asyncio.create_task(files.upload(agent, io.BytesIO(data), name + "b"))
    await asyncio.sleep(0.1)
    await wire.cut(0.2)
    await task
    task = asyncio.create_task(files.download(agent, name + "b", tmp_path / "b"))
    await asyncio.sleep(0.15)
    await wire.cut(0.2)
    async with asyncio.timeout(30):
        await task
    assert (tmp_path / "b").read_bytes() == data


async def test_find(agent):
    top = f"/tmp/t/{uuid.uuid4().hex}"
    for name in ("a.csv", "sub/b.csv", "sub/deep/c.csv", "sub/d.txt"):
        await files.upload(agent, io.BytesIO(b"1"), f"{top}/{name}")
    name = top.rsplit("/", 1)[1]
    assert [n for _, n, _ in await files.find(agent, [f"{top}/*.csv"])] == ["a.csv"]
    assert sorted(n for _, n, _ in await files.find(agent, [f"{top}/**/*.csv"])) == [
        "a.csv",
        "sub/b.csv",
        "sub/deep/c.csv",
    ]
    assert sorted(n for _, n, _ in await files.find(agent, [f"{top}/sub"])) == [
        "sub/b.csv",
        "sub/d.txt",
        "sub/deep/c.csv",
    ]
    assert [n for _, n, _ in await files.find(agent, [f"{top}/a.csv"])] == ["a.csv"]
    assert len(await files.find(agent, [top])) == 4 and (await files.find(agent, [top]))[0][1].startswith(name + "/")
    with pytest.raises(NotFound):
        await files.find(agent, [f"{top}/*.zip"])


async def test_job_output_is_complete_across_drops(agent, wire):
    job = await jobs.start(agent, "for i in $(seq 300); do echo line $i; sleep 0.01; done; exit 7", cwd="/tmp")
    task = asyncio.create_task(output(agent, job["id"]))
    for _ in range(3):
        await asyncio.sleep(0.5)
        await wire.cut(0.2)
    async with asyncio.timeout(30):
        out, log = await task
    assert out.decode().split("\n")[:-1] == [f"line {i}" for i in range(1, 301)]
    assert log.exit == 7


async def test_job_survives_a_kernel_restart(runtime, agent):
    job = await jobs.start(agent, "for i in $(seq 40); do echo $i; sleep 0.1; done; exit 5", cwd="/tmp")
    await runtime.restart()
    agent = await runtime.agent(20)
    out, log = await output(agent, job["id"])
    assert out.split()[-1] == b"40" and log.exit == 5


async def test_job_stop_and_matplotlib_backend(agent):
    job = await jobs.start(agent, "echo $MPLBACKEND; trap '' TERM; while true; do sleep 0.1; done", cwd="/tmp")
    await asyncio.sleep(0.4)
    reply = (await agent.call("job.stop", id=job["id"], grace=0.5)).data
    assert reply == {"state": "done", "exit": 137}
    assert b"module://" not in (await output(agent, job["id"]))[0]
    for pause in (0, 0.02, 0.05, 0.1, 0.4):  # also while it is only just starting
        polite = await jobs.start(agent, ["sleep", "60"], cwd="/tmp")
        await asyncio.sleep(pause)
        assert (await agent.call("job.stop", id=polite["id"])).data == {"state": "done", "exit": 143}
    with pytest.raises(NotFound):
        await jobs.start(agent, "true", cwd="/nowhere")


async def test_ctrl_c_reaches_a_job(agent):
    code = "import time\ntry: time.sleep(60)\nexcept KeyboardInterrupt: print('saved', flush=True); raise SystemExit(9)"
    job = await jobs.start(agent, ["python", "-c", code], cwd="/tmp")
    await asyncio.sleep(0.7)
    assert (await agent.call("job.stop", id=job["id"], sig="INT")).data["exit"] == 9
    assert (await output(agent, job["id"]))[0] == b"saved\n"
