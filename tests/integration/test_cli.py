"""The program as a person uses it: separate processes, real exit codes."""

import json
import subprocess
import sys
import time

import pytest

OWN_KERNEL = True


@pytest.fixture
def cli(kernel, tmp_path):
    root = tmp_path / f"cli-{kernel[1][:8]}"
    root.mkdir()

    def run(*args, stdin="", as_json=True, check=None):
        command = [sys.executable, "-m", "kaglet", "-C", str(root), *(["--json"] if as_json else []), *args]
        done = subprocess.run(command, input=stdin, capture_output=True, text=True, encoding="utf-8", timeout=25)
        if check is not None:
            assert done.returncode == check, done.stdout + done.stderr
        return json.loads(done.stdout) if as_json else done

    run.root = root
    run.address = f"{kernel[0]}/api/kernels/{kernel[1]}/channels"
    run("connect", "--stdin", stdin=run.address + "\n", check=0)
    return run


def test_daily_loop(cli):
    (cli.root / "train.py").write_text("import sys, helper\nprint(helper.V, *sys.argv[1:])\nsys.exit(3)\n")
    (cli.root / "helper.py").write_text("V = 'नमस्ते'\n", "utf-8")
    (cli.root / ".env").write_text("SECRET=1")
    reply = cli("run", "train.py", "--lr", "0.1", check=3)
    assert reply["output"] == "नमस्ते --lr 0.1\n" and reply["exit"] == 3
    assert reply["sync"]["sent"] == ["helper.py", "train.py"]
    assert cli("exec", "z = 5; z", check=0)["outputs"][0]["data"]["text/plain"] == "5"
    assert [v["name"] for v in cli("vars")["vars"]] == ["z"]
    assert cli("exec", "1/0", check=1)["status"] == "error"
    out = cli.root / "back"
    assert len(cli("get", "*.py", "-o", str(out), check=0)["saved"]) == 2
    assert (out / "train.py").read_bytes() == (cli.root / "train.py").read_bytes()
    assert cli("sh", "echo hi; exit 4", check=4)["output"] == "hi\n"
    assert cli("get", "nothing.txt", check=5)["error"]["code"] == "not_found"


def test_relative_paths_are_inside_the_project(cli):
    assert cli("ls", check=5)["error"]["code"] == "not_found"  # not sent yet
    (cli.root / "w.bin").write_bytes(b"12345")
    cli("put", str(cli.root / "w.bin"), "outputs/", check=0)
    assert cli("sh", "cat outputs/w.bin", check=0)["output"] == "12345"
    assert cli("cat", "outputs/w.bin", check=0)["output"] == "12345"
    assert cli("ls", check=0)["root"].endswith(cli.root.name)
    saved = cli("get", "outputs", "-o", str(cli.root / "x"), check=0)["saved"]
    assert saved == [str(cli.root / "x/outputs/w.bin")]
    cli("rm", "outputs/w.bin", check=0)
    assert cli("ls", "outputs")["entries"] == []
    assert cli("ls", "/kaggle/input", check=0)["root"] == "/kaggle/input"


def test_detached_job(cli):
    id = cli("sh", "-d", "for i in 1 2 3; do echo $i; sleep .3; done", check=0)["job"]
    assert cli("job", "logs", "-f", id, check=0)["output"] == "1\n2\n3\n"
    assert [j["state"] for j in cli("job", "ls")["jobs"] if j["id"] == id] == ["done"]


def test_dev_syncs_on_save(cli):
    process = subprocess.Popen(
        [sys.executable, "-m", "kaglet", "-C", str(cli.root), "dev"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    )
    try:
        time.sleep(3)
        (cli.root / "live.py").write_text("L = 1")
        until = time.monotonic() + 8
        while time.monotonic() < until and cli("sh", "cat live.py")["output"] != "L = 1":
            time.sleep(0.3)
        assert cli("sh", "cat live.py")["output"] == "L = 1"
    finally:
        process.kill()


def test_failures_are_one_json_object_and_hide_the_address(cli, tmp_path):
    assert cli("disconnect", check=0)["ok"]
    assert cli("status", check=3)["error"]["code"] == "not_connected"
    assert cli("quota", check=4)["error"]["code"] == "not_signed_in"
    assert cli("nonsense", check=2)["error"]["code"] == "usage"
    wrong = cli.address.replace("/k/1/", "/k/2/")
    done = cli("connect", "--stdin", stdin=wrong, as_json=False, check=3)
    assert "ended" in done.stderr and "test-token" not in done.stdout + done.stderr


def test_dev_says_when_the_session_has_ended(cli):
    """Without a project file it must not open another one by itself."""
    from kaglet.state import Route, Store

    store = Store(cli.root)
    route = store.load()
    store.save(Route(route.base_url.replace("/k/1/", "/k/2/"), "2", route.kernel_id))
    done = cli("dev", as_json=False)
    assert done.returncode == 3 and "ended" in done.stderr
