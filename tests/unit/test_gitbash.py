import tempfile
from pathlib import Path

import click
import pytest

from kaglet.cli import gitbash


@pytest.fixture
def git_bash(monkeypatch):
    monkeypatch.setattr(gitbash.sys, "platform", "win32")
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    monkeypatch.setattr(gitbash.shutil, "which", lambda _: "C:/Program Files/Git/usr/bin/cygpath.exe")


def test_git_bash_paths_are_put_back(git_bash):
    git = "C:/Program Files/Git"
    temp = Path(tempfile.gettempdir()).as_posix()
    for given, meant in {
        f"{git}/kaggle/input/x": "/kaggle/input/x",
        f"--data={git}/kaggle/input": "--data=/kaggle/input",
        f"{git}/": "/",
        f"{temp}/x.bin": "/tmp/x.bin",
        "models/a.pt": "models/a.pt",
        "ls /kaggle | wc -l": "ls /kaggle | wc -l",
        "C:/Program Files/GitHub/x": "C:/Program Files/GitHub/x",
    }.items():
        assert gitbash.restore(given) == meant


def test_other_windows_paths_are_refused(git_bash):
    with pytest.raises(click.BadParameter):
        gitbash.REMOTE.convert("D:/data/x", None, None)
    assert gitbash.REMOTE.convert("/kaggle/working", None, None) == "/kaggle/working"


def test_elsewhere_nothing_changes(git_bash, monkeypatch):
    monkeypatch.delenv("MSYSTEM")
    assert gitbash.restore("C:/Program Files/Git/kaggle") == "C:/Program Files/Git/kaggle"
