from __future__ import annotations

import asyncio
import contextlib
import json
import urllib.request
import uuid

import pytest

from kaglet.config import Config
from kaglet.runtime import open_runtime
from kaglet.state import Route
from tests.conftest import PORTS, _answers


def pytest_collection_modifyitems(items):
    for item in items:
        if "integration" in str(item.path):
            item.add_marker(pytest.mark.testbed)


class Wire:
    """A TCP proxy that can cut every connection, like bad Wi-Fi."""

    def __init__(self, port: int):
        self.target, self.writers, self.refuse, self.delay = port, set(), False, 0

    async def start(self):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def _serve(self, reader, writer):
        if self.refuse:
            writer.close()
            return
        up_reader, up_writer = await asyncio.open_connection("127.0.0.1", self.target)
        self.writers |= {writer, up_writer}

        async def copy(source, sink):
            try:
                while data := await source.read(65536):
                    if self.delay and sink is up_writer:
                        await asyncio.sleep(self.delay)
                    sink.write(data)
                    await sink.drain()
            except (ConnectionError, asyncio.CancelledError):
                pass
            finally:
                sink.close()

        await asyncio.gather(copy(reader, up_writer), copy(up_reader, writer), return_exceptions=True)

    async def cut(self, seconds: float = 0):
        self.refuse = True
        for writer in self.writers:
            writer.transport.abort()
        self.writers.clear()
        await asyncio.sleep(seconds)
        self.refuse = False


def _request(url, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    with urllib.request.urlopen(urllib.request.Request(url, data, method=method), timeout=20) as reply:
        text = reply.read()
        return json.loads(text) if text else None


@pytest.fixture(params=["latest", "old"])
def variant(request):
    if not _answers(PORTS[request.param]):
        pytest.skip("The testbed is not running: bash testbed/build.sh")
    return PORTS[request.param]


@contextlib.contextmanager
def new_kernel(port):
    base = f"http://127.0.0.1:{port}/k/1/test-token/proxy"
    found = _request(f"{base}/api/kernels", "POST", {"name": "python3"})
    yield base, found["id"]
    with contextlib.suppress(OSError):  # some tests kill it
        _request(f"{base}/api/kernels/{found['id']}", "DELETE")


@pytest.fixture(scope="module")
def shared():
    """Starting a kernel takes two seconds; tests that leave it as they found it share one per file."""
    with contextlib.ExitStack() as stack:
        kernels = {}

        def get(port):
            if port not in kernels:
                kernels[port] = stack.enter_context(new_kernel(port))
            return kernels[port]

        yield get


@pytest.fixture
def kernel(request, variant, shared):
    if getattr(request.module, "OWN_KERNEL", False):
        with new_kernel(variant) as own:
            yield own
    else:
        yield shared(variant)


@pytest.fixture
async def wire(variant):
    out = await Wire(variant).start()
    yield out
    out.server.close()


@pytest.fixture
async def runtime(kernel, wire):
    base = f"http://127.0.0.1:{wire.port}/k/1/test-token/proxy"
    async with open_runtime(Route(base, "1", kernel[1])) as runtime:
        yield runtime


@pytest.fixture
async def agent(runtime):
    return await runtime.agent(20)


@pytest.fixture
def project(tmp_path):
    name = f"p-{uuid.uuid4().hex[:8]}"
    root = tmp_path / name
    root.mkdir()
    return Config(root)


def text(result):
    return "".join(o.get("text", "") for o in result.outputs if o["output_type"] == "stream")
