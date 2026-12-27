import os
import subprocess

import pytest

from kaglet.config import Config
from kaglet.errors import KagletError
from kaglet.features.files import check_destination
from kaglet.features.sync import scan


def make(root, *names, data=b"x"):
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def test_follows_git_and_never_sends_secrets(tmp_path):
    repo = tmp_path / "repo"
    root = repo / "proj"
    make(root, "a.py", "keep/x.log", "drop/x.txt", "sub/y.tmp", "sub/z.py", "data/big.csv", "data/small.csv")
    make(root, ".env", ".env.example", "kaggle.json", "keys/id_rsa", "x.pem", ".git/config", "__pycache__/a.pyc")
    make(root, "outputs/model.bin", "src/outputs/fine.txt", "from_above.dat")
    (repo / ".gitignore").write_text("*.dat\n")
    (repo / ".git").mkdir()
    (root / ".git/config").unlink()
    (root / ".git").rmdir()
    (root / ".gitignore").write_text("*.log\n!keep/*.log\ndrop/\n!.env\n")
    (root / "sub/.gitignore").write_text("*.tmp\n")
    (root / ".kagletignore").write_text("data/big.csv\n")
    found = scan(Config(root, ignore=["z.py"]))
    assert sorted(found.files) == [
        ".env.example",
        ".gitignore",
        ".kagletignore",
        "a.py",
        "data/small.csv",
        "keep/x.log",
        "src/outputs/fine.txt",
        "sub/.gitignore",
    ]


def test_agrees_with_git(tmp_path):
    make(tmp_path, "a/b/c.txt", "a/b/d.md", "x/build/o.txt", "build/o.txt", "foo.txt", "a/foo.txt", "q/w.md")
    (tmp_path / ".gitignore").write_text("/build\n**/d.md\n/foo.txt\nq/*\n!q/w.md\n")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    command = ["git", "-C", str(tmp_path), "ls-files", "-co", "--exclude-standard"]
    listed = subprocess.run(command, capture_output=True, text=True, check=True).stdout.split()
    assert sorted(scan(Config(tmp_path)).files) == sorted(listed)


def test_limits(tmp_path):
    make(tmp_path, "big.bin", data=b"x" * (2 * 2**20))
    make(tmp_path, "a.txt")
    assert scan(Config(tmp_path, max_file_mb=1)).too_big == ["big.bin"]
    with pytest.raises(KagletError) as e:
        scan(Config(tmp_path, max_total_mb=1))
    assert e.value.code == "too_big"


@pytest.mark.skipif(os.name != "nt", reason="Junctions exist on Windows only")
def test_junctions_are_not_followed(tmp_path, monkeypatch):
    make(tmp_path, "root/a.txt", "elsewhere/private.txt")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(tmp_path / "root/link"), str(tmp_path / "elsewhere")], check=True)
    assert list(scan(Config(tmp_path / "root")).files) == ["a.txt"]
    monkeypatch.chdir(tmp_path / "root")
    with pytest.raises(KagletError):  # nor does a download write through one
        check_destination(tmp_path / "root/link/new.txt")
