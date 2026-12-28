"""Kaggle's public API: the few calls we need, with the credentials the official CLI already uses."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import aiohttp

from .. import __version__
from ..errors import KagletError, NotFound, NotSignedIn, OutcomeUnknown, RemoteError
from ..redact import redact

BASE = os.environ.get("KAGLET_API_URL", "https://api.kaggle.com")
KERNELS = "kernels.KernelsApiService"


@dataclass
class Credentials:
    source: str
    token: str | None = field(default=None, repr=False)
    username: str | None = None
    key: str | None = field(default=None, repr=False)
    refresh: str | None = field(default=None, repr=False)

    @property
    def header(self) -> str:
        if self.token:
            return f"Bearer {self.token}"
        return aiohttp.encode_basic_auth(self.username or "", self.key or "")


def find_credentials() -> Credentials | None:
    """In the official CLI's order: token, legacy key, `kaggle auth login`. Read only; we never write these."""
    folder = Path(os.environ.get("KAGGLE_CONFIG_DIR") or Path.home() / ".kaggle")
    if value := os.environ.get("KAGGLE_API_TOKEN", "").strip():
        return Credentials("KAGGLE_API_TOKEN", token=_read(Path(value)) or value)
    for name in ("access_token", "access_token.txt"):
        if token := _read(folder / name):
            return Credentials(str(folder / name), token=token)
    user, key = os.environ.get("KAGGLE_USERNAME"), os.environ.get("KAGGLE_KEY")
    if user and key:
        return Credentials("KAGGLE_USERNAME and KAGGLE_KEY", username=user, key=key)
    legacy = _json(folder / "kaggle.json")
    if legacy.get("username") and legacy.get("key"):
        return Credentials(str(folder / "kaggle.json"), username=legacy["username"], key=legacy["key"])
    login = _json(folder / "credentials.json")
    if login.get("refresh_token"):
        found = Credentials(str(folder / "credentials.json"), username=login.get("username") or None)
        found.refresh = login["refresh_token"]
        try:
            fresh = datetime.fromisoformat(login["access_token_expiration"]) > datetime.now(UTC) + timedelta(minutes=5)
        except (KeyError, ValueError, TypeError):
            fresh = False
        if fresh:
            found.token = login.get("access_token") or None
        return found
    return None


def _read(path: Path) -> str:
    try:
        return path.read_text("utf-8").strip()
    except (OSError, ValueError):
        return ""


def _json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text("utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


class KaggleApi:
    def __init__(self, credentials: Credentials | None = None):
        found = credentials or find_credentials()
        if found is None:
            raise NotSignedIn("No Kaggle API token was found.")
        self.credentials = found
        self.http = aiohttp.ClientSession(
            headers={"User-Agent": f"kaglet/{__version__}"}, timeout=aiohttp.ClientTimeout(total=60, connect=15)
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: type[BaseException] | BaseException | TracebackType | None) -> None:
        await self.http.close()

    async def _headers(self) -> dict[str, str]:
        found = self.credentials
        if found.refresh and not found.token:
            body = {"refreshToken": found.refresh, "apiVersion": "API_VERSION_V1", "expirationDuration": "43200s"}
            reply = await self._post("users.AccountService", "GenerateAccessToken", body, {}, reads=True)
            found.token = reply.get("token")
            found.username = found.username or reply.get("userName")
            if not found.token:
                raise NotSignedIn("Your Kaggle sign-in has expired.", hint="Run `kaggle auth login` again.")
        return {"Authorization": found.header}

    async def call(self, method: str, body: dict[str, Any], *, reads: bool = False) -> dict[str, Any]:
        return await self._post(KERNELS, method, body, await self._headers(), reads=reads)

    async def _post(
        self, service: str, method: str, body: dict[str, Any], headers: dict[str, str], *, reads: bool
    ) -> dict[str, Any]:
        """Only calls that merely read are ever tried again."""
        body = {k: v for k, v in body.items() if v is not None}
        attempts, tries = [False, True] if reads else [True], [None] * 15
        while attempts:
            last = attempts.pop(0)
            try:
                async with self.http.post(
                    f"{BASE}/v1/{service}/{method}", json=body, headers=headers, allow_redirects=False
                ) as reply:
                    if reply.status >= 500 and not last:
                        await asyncio.sleep(1)
                        continue
                    text = await reply.text()
                    return self._check(reply.status, text, method)
            except (aiohttp.ClientError, TimeoutError) as e:
                if isinstance(e, aiohttp.ClientConnectorError) and tries:  # never sent: safe to try again
                    tries.pop()
                    attempts.append(last)
                    await asyncio.sleep(1)
                    continue
                if not last:
                    await asyncio.sleep(1)
                    continue
                reason = redact(str(e)) or type(e).__name__
                if reads:
                    raise RemoteError(f"Could not reach Kaggle: {reason}") from None
                raise OutcomeUnknown(f"No answer from Kaggle to {method}; it may have happened ({reason})") from None
        raise AssertionError("unreachable")

    def _check(self, status: int, text: str, method: str) -> dict[str, Any]:
        try:
            value = json.loads(text) if text.strip() else {}
        except ValueError:
            value = None
        said = ""
        if isinstance(value, dict):
            inner = value.get("error")
            said = str(value.get("message") or (inner.get("message") if isinstance(inner, dict) else inner) or "")
            if status == 200 and isinstance(value.get("code"), int) and value["code"] >= 400:
                status = value["code"]
        if status == 401:
            raise NotSignedIn(f"Kaggle did not accept the token from {self.credentials.source}.")
        if status == 403:
            raise RemoteError(f"Kaggle does not allow this: {redact(said) or method}", code="forbidden")
        if status == 404:
            raise NotFound(redact(said) or "Kaggle does not know that notebook.")
        if status == 429:
            raise RemoteError("Kaggle asks to slow down. Try again in a few minutes.", code="rate_limited")
        if status != 200 or not isinstance(value, dict):
            raise RemoteError(f"Kaggle answered {status} to {method}: {redact(said) or 'not data'}")
        return value

    # ---------------------------------------------------------------- what we use

    async def username(self) -> str:
        await self._headers()
        if not self.credentials.username:
            body = {"token": self.credentials.token}
            reply = await self._post(
                "security.OAuthService", "IntrospectToken", body, await self._headers(), reads=True
            )
            if not reply.get("active") or not reply.get("username"):
                raise NotSignedIn(f"The token from {self.credentials.source} is no longer valid.")
            self.credentials.username = str(reply["username"])
        return self.credentials.username

    async def quota(self) -> dict[str, Any]:
        reply = await self.call("GetAcceleratorQuotaStatistics", {}, reads=True)
        out: dict[str, Any] = {"refresh": reply.get("quotaRefreshTime")}
        for name in ("gpu", "tpu"):
            item = reply.get(f"{name}Quota") or {}
            total, used = _hours(item.get("totalTimeAllowed")), _hours(item.get("timeUsed"))
            out[name] = {"used": used, "total": total, "left": round(max(0.0, total - used), 2)}
        return out

    async def stop_session(self, run_id: str) -> None:
        reply = await self.call("CancelKernelSession", {"kernelSessionId": int(run_id)})
        if reply.get("errorMessage"):
            raise RemoteError(f"Kaggle did not stop the session: {redact(str(reply['errorMessage']))}")

    async def notebook(self, notebook: str) -> dict[str, Any]:
        owner, name = notebook.split("/")
        return await self.call("GetKernel", {"userName": owner, "kernelSlug": name}, reads=True)

    async def save(
        self,
        notebook: str,
        source: dict[str, Any],
        *,
        run: bool,
        title: str | None = None,
        accelerator: str | None = None,
        internet: bool = True,
        new: bool = False,
    ) -> dict[str, Any]:
        """A new version. Saving replaces the notebook's list of inputs, so the present ones are sent along."""
        keep: dict[str, Any] = {"isPrivate": True}
        if not new:
            present = (await self.notebook(notebook)).get("metadata")
            if not present:  # guessing here could make a private notebook public, or drop its inputs
                raise RemoteError("Kaggle did not say how the notebook is set up now, so it was not saved.")
            names = ("datasetDataSources", "kernelDataSources", "competitionDataSources", "modelDataSources")
            keep = {k: present.get(k) for k in (*names, "categoryIds", "isPrivate")}
            keep["isPrivate"] = present.get("isPrivate", False)
            accelerator = accelerator or present.get("machineShape")
        reply = await self.call(
            "SaveKernel",
            {
                "slug": notebook,
                "newTitle": title,
                "text": json.dumps(source),
                "language": "python",
                "kernelType": "notebook",
                "enableInternet": internet,
                "machineShape": accelerator,
                "kernelExecutionType": "SAVE_AND_RUN_ALL" if run else "QUICK_SAVE",
                **keep,
            },
        )
        if reply.get("error"):
            raise RemoteError(f"Kaggle did not save it: {redact(str(reply['error']))}")
        return reply

    async def version_status(self, notebook: str) -> dict[str, Any]:
        owner, name = notebook.split("/")
        return await self.call("GetKernelSessionStatus", {"userName": owner, "kernelSlug": name}, reads=True)

    async def output(self, notebook: str) -> dict[str, Any]:
        owner, name = notebook.split("/")
        files: list[dict[str, Any]] = []
        body: dict[str, Any] = {"userName": owner, "kernelSlug": name, "pageSize": 100}
        while True:
            reply = await self.call("ListKernelSessionOutput", body, reads=True)
            files += reply.get("files") or []
            token = reply.get("nextPageToken")
            if not token or token == body.get("pageToken"):
                return {"files": files, "log": reply.get("log") or ""}
            body["pageToken"] = token

    async def logs(self, notebook: str) -> AsyncIterator[str]:
        """Follows a running version; prints the saved log of a finished one."""
        headers = {**await self._headers(), "Accept": "text/event-stream, */*"}
        seen, failures = 0, 0
        while True:
            at = 0
            try:
                async with self.http.get(
                    f"{BASE}/v1/kernels/logs/stream/{notebook}",
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=None, connect=15),
                ) as reply:
                    if reply.status != 200:
                        self._check(reply.status, await reply.text(), "logs")
                    if "event-stream" not in reply.headers.get("Content-Type", ""):
                        for event in _events(await reply.text())[seen:]:
                            yield event
                        return
                    async for raw in reply.content:
                        line = raw.decode("utf-8", "replace").strip()
                        if not line.startswith("data:"):
                            continue
                        value = line[5:].strip()
                        if value == "END_OF_LOG":
                            return
                        at += 1
                        if at > seen:  # after a reconnect Kaggle starts again from the beginning
                            seen, failures = at, 0
                            yield _event(value)
            except (aiohttp.ClientError, TimeoutError):
                pass
            failures += 1
            if failures > 5:
                raise RemoteError("The log stream keeps breaking off.")
            await asyncio.sleep(1)


def _hours(text: Any) -> float:
    return round(float(str(text or "0s").rstrip("s")) / 3600, 2)


def _event(value: str) -> str:
    try:
        parsed = json.loads(value)
    except ValueError:
        return value + "\n"
    return str(parsed.get("data", "")) if isinstance(parsed, dict) else value + "\n"


def _events(text: str) -> list[str]:
    try:
        parsed = json.loads(text)
    except ValueError:
        return [line + "\n" for line in text.splitlines()]
    return [str(e.get("data", "")) for e in (parsed if isinstance(parsed, list) else [parsed]) if isinstance(e, dict)]


__all__ = ["Credentials", "KaggleApi", "KagletError", "find_credentials"]
