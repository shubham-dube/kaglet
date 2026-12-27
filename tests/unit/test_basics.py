import json
import os

import pytest

from kaglet import config
from kaglet.errors import KagletError, UsageError
from kaglet.features import files, notebook, ports
from kaglet.jupyter import framing
from kaglet.jupyter.url import kernel_in, parse_address
from kaglet.redact import redact
from kaglet.state import Route, Store

GOOD = "https://kkb-production.jupyter-proxy.kaggle.net/k/331412/eyJhbGciOi.J9.abc-_x/proxy"


@pytest.mark.parametrize("tail", ["", "/", "/api/kernels/abc/channels?session_id=1", "?x=1"])
def test_address(tail):
    assert parse_address(f" {GOOD}{tail}\n") == (GOOD, "331412")
    assert parse_address(GOOD.replace("https", "wss") + tail)[0] == GOOD


def test_kernel_in_the_address():
    id = "0a1b2c3d-0000-4000-8000-0123456789ab"
    assert kernel_in(f"{GOOD}/api/kernels/{id}/channels?session_id=1") == id
    assert kernel_in(GOOD) is None


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "hello",
        GOOD.replace("https", "http"),
        GOOD.replace("kaggle.net", "kaggle.net.evil.com"),
        GOOD.replace("kkb-production.jupyter-proxy", "evil-jupyter-proxy"),
        GOOD.replace("https://", "https://me:pw@"),
        GOOD.replace(".net/", ".net:8443/"),
        GOOD.replace("/k/331412", "/k/abc"),
        "http://10.0.0.1/k/1/t/proxy",
        "https://[bad",
    ],
)
def test_bad_addresses_are_refused_and_not_repeated(bad):
    with pytest.raises(UsageError) as e:
        parse_address(bad)
    assert "eyJ" not in str(e.value)


def test_redaction():
    text = f"at {GOOD}/api Bearer abcdefghijkl KGAT_0123456789abcdef Cookie: a=b; c=d"
    clean = redact(text)
    for secret in ("eyJ", "abcdefghijkl", "0123456789", "a=b"):
        assert secret not in clean
    assert "331412" in clean
    assert redact("epoch 3, loss 0.25 key words stay") == "epoch 3, loss 0.25 key words stay"


def test_store_is_private(tmp_path, private_home):
    store = Store(tmp_path)
    assert store.load() is None
    store.save(Route(GOOD, "331412", "k"))
    assert store.load().base_url == GOOD
    assert "eyJ" not in repr(store.load())
    saved = next((private_home / "kaglet" / "routes").iterdir())
    if os.name == "nt":
        assert b"eyJ" not in saved.read_bytes()
    else:
        assert saved.stat().st_mode & 0o077 == 0
    assert Store(tmp_path / "other").load() is None
    saved.write_bytes(b"damaged")
    assert store.load() is None
    store.clear()
    store.clear()


def test_framing_round_trip_and_garbage():
    message = framing.make("x", "control", {"a": "é"}, "s", [b"", b"\x00\xff", b"abc"])
    back = framing.decode(framing.encode(message))
    assert back["content"] == {"a": "é"} and back["buffers"] == [b"", b"\x00\xff", b"abc"]
    assert framing.decode(framing.encode(framing.make("x", "shell", {}, "s")))["buffers"] == []
    for bad in (
        "",
        "[]",
        "null",
        '{"header": 1}',
        b"",
        b"\x00\x00",
        b"\xff" * 40,
        b"\x00\x00\x00\x01\xff\xff\xff\xff{}",
    ):
        assert framing.decode(bad) is None


def test_config(tmp_path):
    (tmp_path / "deep/er").mkdir(parents=True)
    made = config.Config(tmp_path, "me/my-nb", "NvidiaTeslaT4", remote_dir="/kaggle/working/x")
    (tmp_path / "kaglet.toml").write_text(config.render(made), "utf-8")
    assert config.load(tmp_path / "deep/er") == made
    for bad in ('notebok = "a/b"', "internet = 1", 'remote_dir = "/kaggle/working"', 'remote_dir = "/a/../b"', "x = ["):
        (tmp_path / "kaglet.toml").write_text(bad)
        with pytest.raises(UsageError):
            config.load(tmp_path)
    assert config.parse_notebook("https://www.kaggle.com/code/me/my-nb/edit?x=1") == "me/my-nb"
    with pytest.raises(UsageError):
        config.parse_notebook("https://evil.com/code/me/my-nb")


def test_names_from_the_runtime(tmp_path):
    assert files.local_path(tmp_path, "a/b c.txt") == tmp_path / "a" / "b c.txt"
    for bad in ("../x", "a/../../x", "/etc/passwd", "", "a//b", "a\\..\\b", "a\x00b", "."):
        with pytest.raises(KagletError):
            files.local_path(tmp_path, bad)
    if os.name == "nt":
        for bad in ("con", "NUL.txt", "a:b", "x.", "C:/x"):
            with pytest.raises(KagletError):
                files.local_path(tmp_path, bad)


def test_glob():
    def hit(pattern, path):
        return bool(files.glob_regex(pattern).fullmatch(path))

    assert hit("*.csv", "a.csv") and not hit("*.csv", "b/a.csv")
    assert hit("**/*.csv", "a.csv") and hit("**/*.csv", "x/y/a.csv")
    assert hit("m/**", "m/a/b") and not hit("a.c", "abc") and hit("a?.t", "ab.t")


def test_cells_and_ports():
    assert notebook.choose("1,3-4", 6) == {1, 3, 4} and notebook.choose("4-", 6) == {4, 5, 6}
    assert len(notebook.choose(None, 3)) == 3
    for bad in ("0", "7", "x", "3-x"):
        with pytest.raises(UsageError):
            notebook.choose(bad, 6)
    assert ports.parse("6006") == (6006, 6006) and ports.parse("80:9000") == (80, 9000)
    for bad in ("x", "0", "70000", "1:"[:1] + ":x"):
        with pytest.raises(UsageError):
            ports.parse(bad)


def test_agent_source_is_one_clean_expression():
    from kaglet.agent.link import loader

    compile(loader(), "x", "eval")
    assert "@VERSION@" not in loader() and json.dumps(loader())
