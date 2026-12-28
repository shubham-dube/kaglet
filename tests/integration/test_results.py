"""Results come home, and never over a person's own edits."""

import asyncio

from kaglet.features import jobs
from kaglet.features.results import Results


async def write(agent, project, command):
    await agent.call("fs.mkdir", path=project.remote_dir)
    job = await jobs.start(agent, command, cwd=project.remote_dir)
    async for _ in (follow := jobs.Follow(agent, job["id"])):
        pass
    assert follow.exit == 0


async def test_results(agent, project, tmp_path):
    record = tmp_path / "record.json"
    assert (await Results(project, record).pull(agent)).saved == []  # no folder yet
    await write(
        agent, project, "mkdir -p outputs/m; echo 1 > outputs/m/a; echo 1 > outputs/b; truncate -s 3M outputs/big"
    )
    found = await Results(project, record).pull(agent, limit=2**20)
    assert sorted(found.saved) == ["outputs/b", "outputs/m/a"] and found.big == ["outputs/big"]
    a, b = project.root / "outputs/m/a", project.root / "outputs/b"
    b.write_text("my own note")
    await write(agent, project, "echo 2 > outputs/m/a; echo 2 > outputs/b")
    found = await Results(project, record).pull(agent, limit=2**20)
    assert found.saved == ["outputs/m/a"] and found.kept == ["outputs/b"]
    assert a.read_text() == "2\n" and b.read_text() == "my own note"
    a.unlink()  # deleted here: comes back
    found = await Results(project, record).pull(agent, limit=None, force=True)
    assert sorted(found.saved) == ["outputs/b", "outputs/big", "outputs/m/a"] and b.read_text() == "2\n"
    assert (await Results(project, record).pull(agent, limit=None)).saved == []


async def test_only_settled_files_come_while_running(agent, project, tmp_path):
    results = Results(project, tmp_path / "record.json")
    await agent.call("fs.mkdir", path=f"{project.remote_dir}/outputs")
    loop = "echo x > outputs/still; for i in $(seq 40); do echo $i >> outputs/growing; sleep 0.1; done"
    await jobs.start(agent, loop, cwd=project.remote_dir)
    await asyncio.sleep(0.6)
    assert (await results.pull(agent, settled=True)).saved == []  # the first look knows nothing yet
    await asyncio.sleep(0.6)
    assert (await results.pull(agent, settled=True)).saved == ["outputs/still"]
