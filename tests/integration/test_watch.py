"""A background job is not left alone, and an unused session is let go."""

import os
import subprocess
import sys
import time

import pytest

from .test_cli import cli  # noqa: F401

OWN_KERNEL = True


def until(check, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if value := check():
            return value
        time.sleep(0.3)
    pytest.fail("did not happen in time")


def test_a_detached_job_is_watched_until_it_ends(cli):  # noqa: F811
    (cli.root / "kaglet.toml").write_text(f'remote_dir = "/kaggle/working/{cli.root.name}"')
    work = "mkdir -p outputs; for i in $(seq 12); do echo $i; sleep 1; done; echo 7 > outputs/r"
    id = cli("sh", "-d", work, check=0)["job"]
    log = cli.root / f"outputs/jobs/{id}.log"
    until(lambda: log.exists() and b"2" in log.read_bytes())
    assert [j["watched"] for j in cli("status", check=0)["jobs"] if j["id"] == id] == [True]
    until(lambda: b"exit 0" in log.read_bytes(), 25)
    assert log.read_text().split()[:12] == [str(i) for i in range(1, 13)]
    assert (cli.root / "outputs/r").read_text() == "7\n"


def test_dev_lets_go_when_nothing_happens_and_comes_back(cli):  # noqa: F811
    (cli.root / "kaglet.toml").write_text(f'remote_dir = "/kaggle/working/{cli.root.name}"')
    command = [sys.executable, "-u", "-m", "kaglet", "-C", str(cli.root), "dev"]
    out = cli.root.parent / "said.txt"
    with out.open("wb") as f:
        process = subprocess.Popen(command, stdout=f, stderr=f, env={**os.environ, "KAGLET_QUIET": "2"})
    try:
        until(lambda: b"let go" in out.read_bytes())
        (cli.root / "new.py").write_text("N = 1")
        until(lambda: b"+ new.py" in out.read_bytes())
    finally:
        process.kill()
