import asyncio
import contextlib
import json
import os

import aiohttp
from aiohttp import web

from kaglet.agent.link import loader, run_cell
from kaglet.features import notebook, ports
from kaglet.features.relay import Relay
from kaglet.jupyter import framing
from kaglet.state import Route, Store

ECHO = """
import socket, threading
srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(); port = srv.getsockname()[1]
def one(c):
    while (d := c.recv(65536)): c.sendall(d)
    c.sendall(b"bye"); c.close()
def loop():
    while True: threading.Thread(target=one, args=(srv.accept()[0],), daemon=True).start()
threading.Thread(target=loop, daemon=True).start()
port
"""


async def test_terminal(agent):
    stream, out = agent.stream("term.open", cols=91, rows=22, cwd="/tmp"), b""

    async def read():
        nonlocal out
        async for piece in stream:
            out += piece.body

    task = asyncio.create_task(read())
    while not out:  # the terminal is there once it has said something
        await asyncio.sleep(0.05)
    await stream.write(b"stty size; tty; echo $((6*7)); seq 60000 | tail -1\n")
    await asyncio.sleep(0.5)
    await stream.post("term.resize", cols=100, rows=30)
    await stream.write(b"stty size\n")
    await stream.write(b"sleep 30\n")
    await asyncio.sleep(0.3)
    await stream.write(b"\x03")  # Ctrl+C reaches the program (and drops what was typed ahead, as terminals do)
    await asyncio.sleep(0.3)
    await stream.write(b"exit 4\n")
    try:
        async with asyncio.timeout(10):
            await task
    except TimeoutError:
        raise AssertionError(out[-600:]) from None
    assert b"22 91" in out and b"/dev/pts/" in out and b"42" in out and b"60000" in out and b"30 100" in out
    assert stream.result["exit"] == 4


async def test_loading_twice_keeps_what_is_open(runtime, agent):
    """Two kaglet commands may start at the same moment."""
    stream = agent.stream("term.open", command=["cat"])
    reading = stream.__aiter__()
    first = asyncio.create_task(reading.__anext__())
    await asyncio.sleep(0.5)
    epoch = (await agent.call("ping")).data["epoch"]
    async for _ in run_cell(runtime.socket, loader(), silent=True):
        pass
    assert (await agent.call("ping")).data["epoch"] == epoch
    await stream.write(b"still here\n")
    assert b"still here" in (await first).body
    await reading.aclose()


async def test_flood_does_not_block_other_work(agent):
    """A terminal printing without end, and nobody reading: the rest must still answer."""
    stream = agent.stream("term.open", command=["yes"])
    reading = stream.__aiter__()
    await reading.__anext__()
    await asyncio.sleep(0.5)
    async with asyncio.timeout(3):
        await agent.call("stats")
    await reading.aclose()


async def test_forward_carries_big_and_parallel_traffic(runtime, agent):
    port = int((await runtime.execute(ECHO)).outputs[-1]["data"]["text/plain"])
    server = await ports.listen(agent, port, 0)
    local = server.sockets[0].getsockname()[1]

    async def talk(size):
        data = os.urandom(size)
        reader, writer = await asyncio.open_connection("127.0.0.1", local)

        async def send():
            writer.write(data)
            await writer.drain()
            writer.write_eof()

        sending = asyncio.create_task(send())
        back = await reader.read(-1)
        await sending
        writer.close()
        return back == data + b"bye"

    async with asyncio.timeout(30):
        assert all(await asyncio.gather(talk(5_000_000), talk(10), talk(300_000), talk(1)))
    server.close()


async def test_notebook(runtime, tmp_path):
    cells = [
        {"cell_type": "markdown", "metadata": {}, "source": "# t"},
        {"cell_type": "code", "metadata": {}, "outputs": [], "execution_count": None, "source": ["a = 2\n", "a * 3"]},
        {"cell_type": "code", "metadata": {}, "outputs": [], "execution_count": None, "source": "print(a); 1/0"},
        {"cell_type": "code", "metadata": {}, "outputs": [], "execution_count": None, "source": "print('no')"},
    ]
    path, out = tmp_path / "n.ipynb", tmp_path / "o.ipynb"
    path.write_text(json.dumps({"cells": cells, "metadata": {}, "nbformat": 4, "nbformat_minor": 5}))
    show = {"on_cell": lambda *_: None, "on_output": lambda _: None}
    assert await notebook.run(runtime, path, out, **show) == 1
    done = json.loads(out.read_text("utf-8"))["cells"]
    assert done[1]["outputs"][0]["data"]["text/plain"] == "6"
    assert [o["output_type"] for o in done[2]["outputs"]] == ["stream", "error"]
    assert done[3]["outputs"] == []
    assert await notebook.run(runtime, path, out, cells="4", **show) == 0


async def test_relay_serves_a_jupyter_client(kernel, tmp_path):
    store = Store(tmp_path)
    store.save(Route(kernel[0], "1", kernel[1]))
    runner = web.AppRunner(Relay(store, "sesame").app())
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    async with aiohttp.ClientSession() as http:
        assert (await http.get(f"{base}/api/kernels")).status == 403
        assert (await http.get(f"{base}/api/kernels?token=sesame", headers={"Host": "evil.example"})).status == 403
        reply = await http.get(f"{base}/api/kernels", headers={"Authorization": "token sesame"})
        assert kernel[1] in [k["id"] for k in await reply.json()]
        async with http.ws_connect(f"{base}/api/kernels/{kernel[1]}/channels?token=sesame&session_id=s") as ws:
            message = framing.make("kernel_info_request", "shell", {}, "s")
            await ws.send_str(framing.encode(message))
            async with asyncio.timeout(15):
                while framing.decode((await ws.receive()).data)["header"]["msg_type"] != "kernel_info_reply":
                    pass
        store.clear()
        assert (await http.get(f"{base}/api?token=sesame")).status == 503
    with contextlib.suppress(Exception):
        await runner.cleanup()
