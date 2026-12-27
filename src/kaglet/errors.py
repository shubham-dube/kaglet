"""Failures a person can do something about. Anything else escaping to the terminal is a bug."""

from __future__ import annotations

from typing import Any


class KagletError(Exception):
    """`code` is stable for scripts, `hint` is the next step for a person."""

    code = "failed"
    exit_code = 1
    hint: str | None = None

    def __init__(self, message: str, *, hint: str | None = None, code: str | None = None, data: Any = None):
        super().__init__(message)
        if hint is not None:
            self.hint = hint
        if code is not None:
            self.code = code
        self.data = data


class UsageError(KagletError):
    code = "usage"
    exit_code = 2


class NotConnected(KagletError):
    code = "not_connected"
    exit_code = 3
    hint = "Run `kaglet up` to open a session, or `kaglet connect` to paste an address."


class NotSignedIn(KagletError):
    code = "not_signed_in"
    exit_code = 4
    hint = "Create a token at https://www.kaggle.com/settings, or run `kaggle auth login`."


class NotFound(KagletError):
    code = "not_found"
    exit_code = 5


class Conflict(KagletError):
    code = "conflict"
    exit_code = 6


class Busy(Conflict):
    code = "busy"


class RemoteError(KagletError):
    """Kaggle or the runtime failed."""

    code = "remote"
    exit_code = 7


class LinkLost(RemoteError):
    """The connection went away and did not come back."""

    code = "link_lost"
    hint = "Check your internet, then `kaglet status`. Jobs keep running: `kaglet job logs -f`."


class KernelDied(RemoteError):
    code = "kernel_died"
    hint = "Usually out of memory. The kernel restarted empty; background jobs were not affected."


class OutcomeUnknown(RemoteError):
    """It may or may not have happened. Never repeated automatically."""

    code = "outcome_unknown"


AGENT_ERRORS: dict[str, type[KagletError]] = {
    "not_found": NotFound,
    "conflict": Conflict,
    "exists": Conflict,
    "changed": Conflict,
    "busy": Busy,
}


def from_agent(error: dict[str, Any]) -> KagletError:
    code = str(error.get("code", "agent_error"))
    kind = AGENT_ERRORS.get(code, RemoteError)
    return kind(str(error.get("message", "The runtime reported a failure")), code=code, data=error.get("data"))
