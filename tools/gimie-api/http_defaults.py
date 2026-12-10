# A standalone module copied into the sidecar image next to main.py, not a package.
# ruff: noqa: INP001
"""Default timeout and connect retries for the HTTP requests gimie makes.

gimie 0.7.2 calls ``requests.get``/``requests.post`` with no timeout and no
retries. On a network that silently drops a share of new connections, each
dropped connect then blocks until the kernel gives up (about two minutes on
Linux) and gimie fails the whole extraction. Every one of those calls goes
through ``requests.Session``, so giving that class a default timeout and a
connect-retry adapter covers them without patching gimie itself.

Retrying a failed *connect* is safe for any method, POST included: a
connection that was never established carried no request. Read failures are
never retried, so a slow GraphQL POST is not sent twice.
"""

from __future__ import annotations

import os
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

DEFAULT_CONNECT_TIMEOUT_SECONDS = 5.0
DEFAULT_READ_TIMEOUT_SECONDS = 60.0
DEFAULT_CONNECT_RETRIES = 4
BACKOFF_FACTOR = 0.5

_INSTALLED = "_gme_http_defaults"


def _env_float(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default
    return value if value > 0 else default


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default
    return value if value >= 0 else default


def install(session_cls: type[requests.Session] = requests.Session) -> dict[str, Any]:
    """Give every new ``session_cls`` a default timeout and connect retries.

    Reads ``GIMIE_HTTP_CONNECT_TIMEOUT_SECONDS``, ``GIMIE_HTTP_READ_TIMEOUT_SECONDS``
    and ``GIMIE_HTTP_CONNECT_RETRIES``. An explicit ``timeout=`` from the caller
    wins. Idempotent; returns the effective settings.
    """
    if getattr(session_cls, _INSTALLED, None):
        return getattr(session_cls, _INSTALLED)

    timeout = (
        _env_float(
            "GIMIE_HTTP_CONNECT_TIMEOUT_SECONDS",
            DEFAULT_CONNECT_TIMEOUT_SECONDS,
        ),
        _env_float("GIMIE_HTTP_READ_TIMEOUT_SECONDS", DEFAULT_READ_TIMEOUT_SECONDS),
    )
    retries = _env_int("GIMIE_HTTP_CONNECT_RETRIES", DEFAULT_CONNECT_RETRIES)
    retry = Retry(
        total=retries,
        connect=retries,
        read=0,
        other=0,
        backoff_factor=BACKOFF_FACTOR,
        raise_on_status=False,
    )
    original_init = session_cls.__init__
    original_request = session_cls.request

    def init_with_connect_retries(
        self: requests.Session,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        original_init(self, *args, **kwargs)
        adapter = HTTPAdapter(max_retries=retry)
        self.mount("https://", adapter)
        self.mount("http://", adapter)

    def request_with_default_timeout(
        self: requests.Session,
        method: str,
        url: str,
        *args: Any,
        **kwargs: Any,
    ) -> requests.Response:
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = timeout
        return original_request(self, method, url, *args, **kwargs)

    session_cls.__init__ = init_with_connect_retries  # type: ignore[method-assign]
    session_cls.request = request_with_default_timeout  # type: ignore[method-assign]
    settings = {"timeout": timeout, "connect_retries": retries}
    setattr(session_cls, _INSTALLED, settings)
    return settings
