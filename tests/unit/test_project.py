"""A folder and what belongs to it: its settings, its saved session, its lock."""

import json
import subprocess
import sys
import time

import pytest

from kaglet import config
from kaglet.cli.opening import add_input, remember
from kaglet.errors import UsageError
from kaglet.features.sync import scan
from kaglet.state import Lock, Route, Store, all_stores, protect


class Quiet:
    class out:
        say = staticmethod(lambda _: None)


def test_new_settings(tmp_path):
    file = tmp_path / "kaglet.toml"
    file.write_text(config.render(config.Config(tmp_path)))
    made = config.load(tmp_path)
    assert made.auto_up and made.results == ["outputs"] and made.inputs == [] and made.setup == ""
    file.write_text(
        'auto_up = false\n[run]\nresults = ["runs/a/", "models"]\n[session]\ninputs = ["titanic"]\nsetup = "pip list"'
    )
    made = config.load(tmp_path)
    assert not made.auto_up and made.results == ["runs/a", "models"] and made.setup == "pip list"
    for bad in ("../x", "/abs", "a/../b", "", ".", "*.csv", "C:/x"):
        file.write_text(f"[run]\nresults = [{json.dumps(bad)}]")
        with pytest.raises(UsageError):
            config.load(tmp_path)


def test_results_are_never_sent(tmp_path):
    (tmp_path / "models").mkdir()
    (tmp_path / "models/a.pt").write_text("x")
    (tmp_path / "src/models").mkdir(parents=True)
    (tmp_path / "src/models/net.py").write_text("x")
    assert list(scan(config.Config(tmp_path, results=["models"])).files) == ["src/models/net.py"]


def test_folder_follows_the_last_notebook_and_keeps_other_settings(tmp_path):
    file = tmp_path / "kaglet.toml"
    remember(Quiet, config.Config(tmp_path), "me/one")
    file.write_text(file.read_text() + 'KEY = "kept"\n')
    remember(Quiet, config.load(tmp_path), "me/two")
    made = config.load(tmp_path)
    assert made.notebook == "me/two" and made.env == {"KEY": "kept"} and file.read_text().count("notebook =") == 1


def test_inputs_are_written_down(tmp_path):
    file = tmp_path / "kaglet.toml"
    file.write_text(config.render(config.Config(tmp_path)))
    assert add_input(config.load(tmp_path), "a/b") and add_input(config.load(tmp_path), "titanic")
    assert config.load(tmp_path).inputs == ["a/b", "titanic"]
    file.write_text('notebook = "me/x"\n')
    assert add_input(config.load(tmp_path), "a/b") and config.load(tmp_path).inputs == ["a/b"]
    by_hand = '[session]\ninputs = [\n  "a/b",\n]\n'
    file.write_text(by_hand)
    assert not add_input(config.load(tmp_path), "c/d") and file.read_text() == by_hand


def test_saved_sessions_know_their_folder(tmp_path):
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        Store(tmp_path / name).save(Route("http://x", name, "k"))
    assert sorted(s.load().run_id for s in all_stores()) == ["a", "b"]
    old = {"base_url": "http://x", "run_id": "9", "kernel_id": "k", "saved_at": 1.0}  # written by an earlier kaglet
    Store(tmp_path)._path.write_bytes(protect(json.dumps(old).encode()))
    assert Store(tmp_path).load().run_id == "9" and len(all_stores()) == 2


def test_lock_is_freed_when_its_owner_dies(private_home):
    code = "import time; from kaglet.state import Lock; l = Lock('x'); print(l.take(), flush=True); time.sleep(60)"
    other = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
    assert other.stdout.readline().strip() == b"True"
    mine = Lock("x")
    assert not mine.take()
    other.kill()
    other.wait()
    until = time.monotonic() + 5  # Windows frees it a moment later
    while not (free := mine.take()) and time.monotonic() < until:
        time.sleep(0.05)
    assert free
    mine.free()
    assert mine.take()
    mine.free()
