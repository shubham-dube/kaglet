"""Typing into a real Windows console (ConPTY)."""

import json
import re
import subprocess
import sys
import threading
import time
import uuid

import pytest

if sys.platform != "win32":
    pytest.skip("Windows consoles only", allow_module_level=True)

import winpty

OWN_KERNEL = True


class Typing:
    def __init__(self, root, *args):
        command = [sys.executable, "-m", "kaglet", "-C", str(root), *args]
        self.process, self.seen = winpty.PtyProcess.spawn(command, dimensions=(30, 100)), ""
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        while True:
            try:
                self.seen += self.process.read(4096)
            except EOFError:
                return

    def expect(self, text, seconds=15):
        """Waits for it, and forgets everything up to it."""
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            plain = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07", "", self.seen)
            if text in plain:
                self.seen = plain.split(text, 1)[1]
                return
            time.sleep(0.05)
        raise AssertionError(f"{text!r} did not appear in {self.seen[-1500:]!r}")

    def type(self, text):
        self.process.write(text)

    def exit(self, seconds=10):
        until = time.monotonic() + seconds
        while self.process.isalive() and time.monotonic() < until:
            time.sleep(0.05)
        return self.process.exitstatus


@pytest.fixture
def root(kernel, tmp_path):
    address = f"{kernel[0]}/api/kernels/{kernel[1]}/channels\n"
    command = [sys.executable, "-m", "kaglet", "-C", str(tmp_path), "connect", "--stdin"]
    subprocess.run(command, input=address.encode(), check=True, capture_output=True, timeout=25)
    return tmp_path


def test_shell(root):
    shell = Typing(root, "shell")
    shell.expect("#")
    shell.type("echo $((40+2)) नमस्ते; stty size\r")
    shell.expect("42 नमस्ते")
    shell.expect("30 100")
    shell.process.setwinsize(40, 120)
    time.sleep(1.2)
    shell.type("stty size\r")
    shell.expect("40 120")
    shell.type("sleep 60\r")
    time.sleep(0.7)
    shell.type("\x03")
    shell.type("echo wrogn\x7f\x7fng; echo e'n'd\r")  # backspace
    shell.expect("end")
    shell.type("echo o'n'e\r")
    shell.expect("one")
    shell.type("\x1b[A\r")  # arrow up repeats it
    shell.expect("one")
    shell.type("exit 5\r")
    assert shell.exit() == 5


def test_repl(root):
    repl = Typing(root, "repl")
    repl.expect(">>> ")
    repl.type("x = 41\r")
    repl.expect(">>> ")
    repl.type("x + 1\r")
    repl.expect("42")
    repl.type("for i in range(2):\r    print('n', i)\r\r")
    repl.expect("n 1")
    repl.expect(">>> ")
    repl.type("import time; time.sleep(60)\r")
    time.sleep(1.5)
    repl.type("\x03")
    repl.expect("KeyboardInterrupt")
    repl.expect(">>> ")
    repl.type("input('name? ') + '!'\r")
    repl.expect("name? ")
    repl.type("Kaggle\r")
    repl.expect("Kaggle!")
    repl.type("exit\r")
    assert repl.exit() == 0


def test_ctrl_c_stops_a_run(root):
    name = f"{root.name}-{uuid.uuid4().hex[:6]}.py"  # the testbed is shared
    (root / name).write_text("import time\nprint('started')\ntime.sleep(60)")
    run = Typing(root, "run", name)
    run.expect("started")
    run.type("\x03")
    run.expect("Stopping the job")
    assert run.exit(12) == 130
    left = subprocess.run([sys.executable, "-m", "kaglet", "-C", str(root), "--json", "job", "ls"], capture_output=True)
    assert [j["exit"] for j in json.loads(left.stdout)["jobs"] if name in j["name"]] == [130]
