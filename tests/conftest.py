from __future__ import annotations

import os
import shutil
import subprocess
import time
import urllib.request

import pytest

PORTS = {"latest": 18881, "old": 18882}
_started: list[str] = []


def _answers(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/k/1/test-token/proxy/api", timeout=2) as reply:
            return reply.status == 200
    except OSError:
        return False


def pytest_configure(config: pytest.Config) -> None:
    """Start the testbed once, in the main process, before any worker."""
    if hasattr(config, "workerinput"):
        return
    chosen = " ".join(map(str, config.args)) + str(config.getoption("markexpr", ""))
    if "tests/unit" in chosen or "not testbed" in chosen or not shutil.which("docker"):
        return
    for tag, port in PORTS.items():
        if not _answers(port):
            name = f"kaglet-test-{tag}"
            command = ["docker", "run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1:{port}:8888"]
            if subprocess.run([*command, f"kaglet-testbed:{tag}"], capture_output=True).returncode == 0:
                _started.append(name)
    until = time.monotonic() + 40
    while _started and time.monotonic() < until and not all(_answers(p) for p in PORTS.values()):
        time.sleep(0.3)


def pytest_unconfigure(config: pytest.Config) -> None:
    if _started and not os.environ.get("KAGLET_KEEP_TESTBED"):
        subprocess.run(["docker", "rm", "-f", *_started], capture_output=True)


@pytest.fixture(autouse=True)
def private_home(tmp_path_factory, monkeypatch):
    """Tests never see or change the real store or Kaggle credentials."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("KAGLET_HOME", str(home / "kaglet"))
    monkeypatch.setenv("KAGGLE_CONFIG_DIR", str(home / "kaggle"))
    for name in ("KAGGLE_API_TOKEN", "KAGGLE_USERNAME", "KAGGLE_KEY"):
        monkeypatch.delenv(name, raising=False)
    return home
