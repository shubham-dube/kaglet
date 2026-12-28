"""A real, invisible Chrome or Edge, a pretend Kaggle website, and a real kernel behind it."""

import asyncio
import functools
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from click.testing import CliRunner

from kaglet.cli.main import cli
from kaglet.errors import NotConnected
from kaglet.kaggle import browser
from kaglet.state import Route, Store

pytestmark = pytest.mark.skipif(browser.find_browser() is None, reason="Chrome or Edge is not installed")
HEADLESS = (
    "--headless=new",
    "--disable-gpu",
    "--no-sandbox",
    "--disable-extensions",
    "--disable-background-networking",
)
OWN_KERNEL = True

EDITOR = """<button disabled>Start session</button><button>Delete</button>
<button aria-label="Start session" onclick="go()">x</button><script>
function go() {
  const f = document.createElement('iframe'); f.src = '/frame'; document.body.append(f);
}</script>"""
FRAME = """<script>
const w = new Worker(URL.createObjectURL(new Blob([`new WebSocket(%s)`])));
</script>"""


@pytest.fixture
def site(kernel, monkeypatch):
    signed_in = threading.Event()
    socket = f"{kernel[0]}/api/kernels/{kernel[1]}/channels?session_id=page".replace("http", "ws")

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.partition("?")[0]
            if path == "/signed":
                signed_in.set()
            if path.startswith("/code/") and not signed_in.is_set():
                return self.answer("", "/account/login?returnUrl=" + self.path)
            if path == "/code/new":
                return self.answer("", "/code/me/fresh-one/edit")
            body = {"/account/login": "<script>setTimeout(() => location = '/signed', 1500)</script>"}
            body["/frame"] = FRAME % json.dumps(socket)
            body["/signed"] = "<script>location = '/code/me/nb/edit'</script>"
            self.answer(body.get(path, EDITOR if path.endswith("/edit") else ""))

        def answer(self, body, to=None):
            self.send_response(302 if to else 200)
            if to:
                self.send_header("Location", to)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(browser, "SITE", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(browser, "open_session", functools.partial(browser.open_session, extra_args=HEADLESS))
    yield signed_in
    server.shutdown()


def test_up_from_signed_out_to_a_working_kernel(site, tmp_path):
    """Sign in, press Start session, find the address in a worker inside a frame, connect, run."""

    def kaglet(*args):
        done = CliRunner().invoke(cli, ["--json", "-C", str(tmp_path), *args], standalone_mode=False)
        return done, json.loads(done.stdout)

    done, reply = kaglet("up", "me/nb")
    assert reply["ok"] and reply["ready"], done.output
    assert "test-token" not in done.output
    assert 'notebook = "me/nb"' in (tmp_path / "kaglet.toml").read_text()
    assert kaglet("exec", "40 + 2")[1]["outputs"][0]["data"]["text/plain"] == "42"


async def test_new_notebook_gets_a_name(site):
    site.set()
    address, name = await browser.open_session(None, lambda _: None, timeout=25)
    assert "/k/1/" in address and name == "me/fresh-one"


async def test_closing_the_window_is_noticed(site, monkeypatch):
    site.set()
    real = browser.Browser.go

    async def go(self, url):
        await real(self, "about:blank")
        page = await self._page()

        async def close():
            await asyncio.sleep(1.5)
            await self._send("Page.close", {}, page)

        self._tasks.add(asyncio.create_task(close()))

    monkeypatch.setattr(browser.Browser, "go", go)
    started = []
    popen = browser.subprocess.Popen
    monkeypatch.setattr(browser.subprocess, "Popen", lambda *a, **k: started.append(popen(*a, **k)) or started[-1])
    with pytest.raises(NotConnected, match="closed"):
        await browser.open_session("me/nb", lambda _: None, timeout=20)
    assert started[0].poll() is not None  # no invisible browser is left behind


def test_work_commands_open_and_reopen_the_folders_session(site, kernel, tmp_path):
    """No session: one is opened. An ended session: another is opened, with the setup done again. Then: resumed."""
    site.set()
    mark = kernel[1]  # the testbed is shared
    (tmp_path / "kaglet.toml").write_text(
        'notebook = "me/nb"\n[session]\nsetup = "echo x >> /tmp/setup-MARK"\n[run]\nresults = ["outputs"]\n'.replace(
            "MARK", mark
        )
    )
    (tmp_path / "job.py").write_text(
        "import os\nos.makedirs('outputs', exist_ok=True)\nopen('outputs/r.txt', 'w').write('7')"
    )
    said = []

    def kaglet(*args, folder=tmp_path):
        done = CliRunner().invoke(cli, ["-C", str(folder), *args])
        said.append(done.output)
        return done

    assert kaglet("--no-up", "run", "job.py").exit_code == 3
    assert kaglet("ls").exit_code == 3  # looking at files needs a session that already has some
    done = kaglet("run", "job.py")
    assert done.exit_code == 0 and "opening one" in done.output, done.output
    assert (tmp_path / "outputs/r.txt").read_text() == "7"
    assert "opening one" not in kaglet("run", "job.py").output  # resumed
    store = Store(tmp_path)
    route = store.load()
    ended = Route(route.base_url.replace("/k/1/", "/k/2/"), "2", route.kernel_id, prepared=True)
    store.save(ended)
    inside = tmp_path / "deep"
    inside.mkdir()
    done = kaglet("sh", f"wc -l < /tmp/setup-{mark}", folder=inside)
    assert done.exit_code == 0 and "opening one" in done.output, done.output
    assert done.output.strip().endswith("2")
    assert "test-token" not in "".join(said)
    assert json.loads(kaglet("--json", "sessions").output)["sessions"][0]["folder"] == str(tmp_path)


def test_a_folder_that_is_no_project_opens_nothing(site, tmp_path):
    assert CliRunner().invoke(cli, ["-C", str(tmp_path), "sh", "ls"]).exit_code == 3
