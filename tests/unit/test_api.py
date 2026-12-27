"""The official API client against a server that behaves like Kaggle's, including badly."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from aiohttp import web

from kaglet.errors import KagletError, NotFound, NotSignedIn, OutcomeUnknown, RemoteError
from kaglet.kaggle import api as module
from kaglet.kaggle.api import Credentials, KaggleApi, find_credentials


class Fake:
    def __init__(self):
        self.calls, self.answers, self.streams = [], {}, []

    async def post(self, request):
        method = request.match_info["method"]
        self.calls.append((method, await request.json(), request.headers.get("Authorization")))
        answer = self.answers.get(method, {})
        if isinstance(answer, list):
            answer = answer.pop(0)
        if answer == "drop":
            request.transport.close()
            return web.Response()
        if isinstance(answer, tuple):
            return web.Response(status=answer[0], text=answer[1])
        return web.json_response(answer)

    async def logs(self, request):
        lines, kind = self.streams.pop(0)
        if kind == "json":
            return web.json_response(lines)
        reply = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await reply.prepare(request)
        for line in lines:
            await reply.write(f"data: {line}\n\n".encode())
        if kind == "cut":
            request.transport.close()
        return reply


@pytest.fixture
async def kaggle(monkeypatch):
    fake = Fake()
    app = web.Application()
    app.router.add_post("/v1/{service}/{method}", fake.post)
    app.router.add_get("/v1/kernels/logs/stream/{owner}/{name}", fake.logs)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    monkeypatch.setattr(module, "BASE", f"http://127.0.0.1:{runner.addresses[0][1]}")

    async def quickly(_):
        pass

    monkeypatch.setattr(module.asyncio, "sleep", quickly)
    async with KaggleApi(Credentials("a test", token="tok", username="me")) as client:
        fake.client = client
        yield fake
    await runner.cleanup()


async def test_quota(kaggle):
    kaggle.answers["GetAcceleratorQuotaStatistics"] = [
        (503, ""),
        {"gpuQuota": {"totalTimeAllowed": "108000s", "timeUsed": "5400.5s"}},
    ]
    found = await kaggle.client.quota()
    assert found["gpu"] == {"used": 1.5, "total": 30.0, "left": 28.5} and found["tpu"]["total"] == 0
    assert kaggle.calls[0][2] == "Bearer tok"


@pytest.mark.parametrize(
    ("answer", "error", "code"),
    [
        ((401, "{}"), NotSignedIn, "not_signed_in"),
        ((403, '{"message": "no"}'), RemoteError, "forbidden"),
        ((404, ""), NotFound, "not_found"),
        ((429, ""), RemoteError, "rate_limited"),
        ((200, "<html>"), RemoteError, None),
        ({"code": 404, "message": "gone"}, NotFound, "not_found"),
    ],
)
async def test_refusals(kaggle, answer, error, code):
    kaggle.answers["GetKernel"] = answer
    with pytest.raises(error) as e:
        await kaggle.client.notebook("me/nb")
    assert code is None or e.value.code == code
    assert "tok" not in str(e.value).split()


async def test_changes_are_never_sent_twice(kaggle):
    for answer, error in (("drop", OutcomeUnknown), ((502, ""), RemoteError)):
        kaggle.calls.clear()
        kaggle.answers["CancelKernelSession"] = answer
        with pytest.raises(error):
            await kaggle.client.stop_session("12")
        assert [c[1] for c in kaggle.calls] == [{"kernelSessionId": 12}]


async def test_save_keeps_inputs_and_privacy(kaggle):
    kaggle.answers["GetKernel"] = {
        "metadata": {"isPrivate": True, "datasetDataSources": ["a/b"], "machineShape": "NvidiaTeslaT4"}
    }
    await kaggle.client.save("me/nb", {"cells": []}, run=True)
    sent = kaggle.calls[-1][1]
    assert sent["isPrivate"] and sent["datasetDataSources"] == ["a/b"] and sent["machineShape"] == "NvidiaTeslaT4"
    assert sent["kernelExecutionType"] == "SAVE_AND_RUN_ALL"
    kaggle.answers["GetKernel"] = {}
    kaggle.calls.clear()
    with pytest.raises(RemoteError):
        await kaggle.client.save("me/nb", {"cells": []}, run=False)
    assert [c[0] for c in kaggle.calls] == ["GetKernel"]


async def test_logs_continue_after_a_break(kaggle):
    def line(text):
        return json.dumps({"stream_name": "stdout", "data": text})

    kaggle.streams = [
        ([line("a"), line("b")], "cut"),
        ([line("a"), line("b"), line("c"), "END_OF_LOG"], "ok"),
    ]
    assert [x async for x in kaggle.client.logs("me/nb")] == ["a", "b", "c"]
    kaggle.streams = [([{"data": "x"}, {"data": "y"}], "json")]
    assert [x async for x in kaggle.client.logs("me/nb")] == ["x", "y"]


async def test_output_pages(kaggle):
    kaggle.answers["ListKernelSessionOutput"] = [
        {"files": [{"fileName": "a"}], "nextPageToken": "2"},
        {"files": [{"fileName": "b"}], "log": "L"},
    ]
    assert [f["fileName"] for f in (await kaggle.client.output("me/nb"))["files"]] == ["a", "b"]


async def test_credentials_in_the_official_order(kaggle, private_home, monkeypatch):
    folder = private_home / "kaggle"
    folder.mkdir()
    assert find_credentials() is None
    with pytest.raises(NotSignedIn):
        KaggleApi()
    login = {"refresh_token": "r", "access_token": "old", "username": "me"}
    login["access_token_expiration"] = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    (folder / "credentials.json").write_text(json.dumps(login))
    kaggle.answers["GenerateAccessToken"] = {"token": "new"}
    async with KaggleApi() as client:
        await client.quota()
    assert kaggle.calls[-2][1]["refreshToken"] == "r" and kaggle.calls[-1][2] == "Bearer new"
    (folder / "kaggle.json").write_text('{"username": "u", "key": "k"}')
    assert find_credentials().header.startswith("Basic ")
    (folder / "access_token").write_text("file-token\n")
    assert find_credentials().token == "file-token"
    monkeypatch.setenv("KAGGLE_API_TOKEN", "env-token")
    found = find_credentials()
    assert found.token == "env-token" and "env-token" not in repr(found)
    assert issubclass(NotSignedIn, KagletError)
