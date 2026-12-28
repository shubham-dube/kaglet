import asyncio

import pytest

from kaglet.agent.link import run_cell
from kaglet.errors import Busy, KernelDied, LinkLost, RemoteError
from kaglet.runtime import open_runtime
from kaglet.state import Route

from .conftest import text

OWN_KERNEL = True


async def test_cells_keep_variables_and_report_errors(runtime):
    assert (await runtime.execute("x = 20")).ok
    result = await runtime.execute("print('hi'); x + 1")
    assert text(result) == "hi\n"
    assert result.outputs[-1]["data"]["text/plain"] == "21"
    bad = await runtime.execute("1/0")
    assert bad.status == "error" and bad.outputs[-1]["ename"] == "ZeroDivisionError"


async def test_agent_leaves_no_trace_in_the_notebook(runtime):
    before = await runtime.execute("__before = set(dir()); 5")
    assert before.execution_count == 1
    runtime.forget_agent()
    await runtime.agent()
    after = await runtime.execute("print(sorted(set(dir()) - __before - {'__before'})); _")
    assert after.execution_count == 2
    assert "kaglet" not in text(after)
    assert after.outputs[-1]["data"]["text/plain"] == "5"


async def test_everything_works_while_a_cell_runs(runtime, agent):
    cell = asyncio.create_task(runtime.execute("import time\nbig = [1,2,3]\nfor i in range(30): time.sleep(.1)"))
    await asyncio.sleep(0.5)
    async with asyncio.timeout(2.5):
        assert (await agent.call("stats")).data["cpus"] > 0
        assert "big" in [v["name"] for v in (await agent.call("vars")).data["vars"]]
    assert not cell.done()
    assert (await cell).ok


async def test_a_cell_survives_a_dropped_connection(runtime, agent, wire):
    seen = []
    code = "import time\nfor i in range(20): print(i, flush=True); time.sleep(.15)\ndone = i"
    cell = asyncio.create_task(runtime.execute(code, seen.append))
    await asyncio.sleep(0.8)
    await wire.cut(0.6)
    async with asyncio.timeout(15):
        result = await cell
    assert result.ok and result.gap
    assert (await runtime.execute("done")).outputs[-1]["data"]["text/plain"] == "19"


async def test_a_cell_that_ends_while_we_are_away_is_not_run_again(runtime, agent, wire):
    cell = asyncio.create_task(runtime.execute("import time\nn = globals().get('n', 0) + 1\ntime.sleep(.7)"))
    await asyncio.sleep(0.4)
    await wire.cut(1.5)
    async with asyncio.timeout(20):
        assert (await cell).ok
    assert (await runtime.execute("n")).outputs[-1]["data"]["text/plain"] == "1"


async def test_requests_with_effects_happen_once_across_drops(runtime, agent, wire):
    async def start(i):
        await agent.call("job.start", id=f"once{i}", command="echo ran >> /tmp/once-$$; echo x", cwd="/")

    tasks = [asyncio.create_task(start(i)) for i in range(10)]
    await asyncio.sleep(0.01)
    await wire.cut(0.3)
    async with asyncio.timeout(20):
        await asyncio.gather(*tasks)
    jobs = [j for j in (await agent.call("job.list")).data["jobs"] if j["id"].startswith("once")]
    assert len(jobs) == 10
    for job in jobs:
        await agent.call("job.stop", id=job["id"])
        await agent.call("job.remove", id=job["id"])


async def test_input_is_asked_for(runtime):
    async def answer(prompt, password):
        assert (prompt, password) == ("name? ", False)
        return "Asha"

    assert text(await runtime.execute("print('hello', input('name? '))", None, answer)).endswith("hello Asha\n")


async def test_interrupt_and_restart(runtime, agent):
    cell = asyncio.create_task(runtime.execute("y = 1\nwhile True: pass"))
    await asyncio.sleep(0.5)
    await runtime.interrupt()
    assert (await cell).outputs[-1]["ename"] == "KeyboardInterrupt"
    assert (await runtime.execute("y")).ok
    epoch = runtime.info["epoch"]
    await runtime.restart()
    await runtime.agent(20)
    assert runtime.info["epoch"] != epoch
    assert (await runtime.execute("y")).status == "error"


async def test_a_dying_kernel_is_reported(runtime, agent):
    with pytest.raises(KernelDied):
        async with asyncio.timeout(20):
            await runtime.execute("import os; os.kill(os.getpid(), 9)")


async def test_busy_kernel_without_the_agent_says_so(kernel):
    async with (
        open_runtime(Route(kernel[0], "1", kernel[1])) as other,
        open_runtime(Route(kernel[0], "1", kernel[1])) as us,
    ):
        assert await us._kernel_answers(20)
        code = "import time; time.sleep(9)"

        async def someone_else():
            async for _ in run_cell(other.socket, code, silent=False):
                pass

        cell = asyncio.create_task(someone_else())
        await asyncio.sleep(0.3)
        for _ in range(2):  # the second time, Jupyter itself wrongly says "idle"
            with pytest.raises(Busy):
                await us.agent()
        await us.agent(wait=15)
        await cell


async def test_busy_is_reported_correctly(runtime, agent):
    cell = asyncio.create_task(runtime.execute("import time; time.sleep(1)"))
    await asyncio.sleep(0.4)
    assert await runtime.busy()
    await cell
    assert not await runtime.busy()


async def test_a_slow_line_is_not_a_missing_agent_or_a_busy_kernel(runtime, wire):
    """Seen on Kaggle while an upload filled the line: replies took longer than any fixed limit."""
    wire.delay = 2.5
    async with asyncio.timeout(25):
        await runtime.agent()  # not loaded yet, idle: loads
    epoch = runtime.info["epoch"]
    cell = asyncio.create_task(runtime.execute("import time; time.sleep(6)"))
    await asyncio.sleep(3)
    runtime.forget_agent()
    await runtime.agent()  # a cell is running: found, not "busy"
    assert runtime.info["epoch"] == epoch
    assert (await cell).ok


async def test_without_control_messages_the_shell_is_used(runtime, monkeypatch):
    """A server that drops our control messages: slower, but it works."""
    real = runtime.socket.send

    async def send(message):
        if message["channel"] != "control":
            await real(message)

    monkeypatch.setattr(runtime.socket, "send", send)
    monkeypatch.setattr("kaglet.runtime.SLOW_LINE", 1.0)
    agent = await runtime.agent(20)
    assert not agent.streaming
    assert (await agent.call("stats")).data["cpus"] > 0
    await agent.call("fs.write", [b"\x00\xff" * 1000], path="/tmp/fb/x", id="a1", offset=0)
    assert (await agent.call("fs.read", path="/tmp/fb/.kaglet-a1.part", length=9999)).body == b"\x00\xff" * 1000
    with pytest.raises(RemoteError, match="not available"):
        agent.stream("term.open")


async def test_starting_without_internet_waits_for_it(kernel, wire, monkeypatch):
    route = Route(f"http://127.0.0.1:{wire.port}/k/1/test-token/proxy", "1", kernel[1])
    cut = asyncio.create_task(wire.cut(2.5))
    await asyncio.sleep(0.1)
    async with open_runtime(route) as runtime:
        assert (await runtime.execute("1 + 1")).ok
    await cut
    monkeypatch.setattr("kaglet.jupyter.client.CONNECT_FOR", 1.0)
    wire.server.close()
    with pytest.raises(LinkLost):
        async with open_runtime(route):
            pass
