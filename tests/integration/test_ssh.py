"""ssh, as the person's own OpenSSH runs it. The testbed has the SSH server already; Kaggle may need to download it."""

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SSH = Path(os.environ.get("SYSTEMROOT", "/none"), "System32/OpenSSH/ssh.exe")  # what VS Code uses on Windows
SSH = str(SSH) if SSH.exists() else shutil.which("ssh")

pytestmark = pytest.mark.skipif(not SSH, reason="OpenSSH is not installed")


def test_ssh(kernel, tmp_path, private_home):
    def run(command, data=b""):
        return subprocess.run(command, input=data, capture_output=True, timeout=28)

    def kaglet(*args, data=b""):
        return run([sys.executable, "-m", "kaglet", "-C", str(tmp_path), *args], data)

    address = f"{kernel[0]}/api/kernels/{kernel[1]}/channels\n"
    assert kaglet("connect", "--stdin", data=address.encode()).returncode == 0
    ready = kaglet("--json", "ssh")
    assert ready.returncode == 0, ready.stdout + ready.stderr
    config = next((private_home / "kaglet/ssh").glob("*.conf"))
    host = config.stem
    data = os.urandom(3_000_000)
    done = run([SSH, "-F", str(config), host, "sha256sum; exit 7"], data)
    assert done.returncode == 7, done.stderr
    assert done.stdout.decode().split()[0] == hashlib.sha256(data).hexdigest()

    known = config.with_suffix(".known")
    kind = known.read_text().split()[1]
    other = "AAAAC3NzaC1lZDI1NTE5AAAAIJ7dK1c6D1RkCFlZ9PvUqJwZC0nS0eJq0m3c1l5cG9zQ"
    known.write_text(f"{host} {kind} {other}\n")
    assert run([SSH, "-F", str(config), host, "true"]).returncode == 255  # a server with another key is refused
