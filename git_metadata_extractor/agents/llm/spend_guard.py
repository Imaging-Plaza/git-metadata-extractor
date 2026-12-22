"""A spending cap for paid model APIs, enforced on the HTTP client.

Every response of the Messages API carries its token usage. The guard prices
it, adds it to a running total kept in a file (shared by the worker processes
and kept across restarts), and refuses to send any further request once the
total reaches ``V2_LLM_SPEND_LIMIT_USD``. A refused request never reaches the
API, so it costs nothing; the model call fails like any other provider error.

Settings:
    V2_LLM_SPEND_LIMIT_USD   the cap in US dollars; no cap when unset
    V2_LLM_SPEND_FILE        where the running total is kept; in memory when unset
    V2_LLM_PRICE_PER_MTOK    "input,output" dollars per million tokens, for a
                             model missing from ``PRICES_PER_MTOK``
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)

LIMIT_ENV = "V2_LLM_SPEND_LIMIT_USD"
FILE_ENV = "V2_LLM_SPEND_FILE"
PRICE_ENV = "V2_LLM_PRICE_PER_MTOK"

# Dollars per million tokens: (input, output) up to the long-prompt threshold,
# then (input, output) beyond it.
PRICES_PER_MTOK: dict[str, tuple[tuple[float, float], tuple[float, float]]] = {
    "claude-haiku-5-5": ((0.10, 0.50), (0.50, 2.50)),
}
_LONG_PROMPT_TOKENS = 100_000
_CACHE_WRITE_FACTOR = 1.25
_CACHE_READ_FACTOR = 0.10


class SpendLimitReachedError(RuntimeError):
    """The running total reached the cap; the request was not sent."""


def _limit() -> float | None:
    raw = os.getenv(LIMIT_ENV)
    if not raw or not raw.strip():
        return None
    try:
        value = float(raw)
    except ValueError:
        logger.warning("%s=%r is not a number; no spending cap", LIMIT_ENV, raw)
        return None
    return value if value > 0 else None


def _prices(model: str, prompt_tokens: int) -> tuple[float, float] | None:
    table = PRICES_PER_MTOK.get(model)
    if table is not None:
        return table[1] if prompt_tokens > _LONG_PROMPT_TOKENS else table[0]
    raw = os.getenv(PRICE_ENV)
    if raw:
        try:
            given_input, given_output = (float(part) for part in raw.split(","))
        except ValueError:
            return None
        return given_input, given_output
    return None


def response_cost(model: str, usage: dict[str, Any]) -> float | None:
    """Dollars for one response's ``usage``; None for a model without prices."""
    plain = int(usage.get("input_tokens") or 0)
    written = int(usage.get("cache_creation_input_tokens") or 0)
    read = int(usage.get("cache_read_input_tokens") or 0)
    output = int(usage.get("output_tokens") or 0)
    prices = _prices(model, plain + written + read)
    if prices is None:
        return None
    input_price, output_price = prices
    weighted_input = plain + written * _CACHE_WRITE_FACTOR + read * _CACHE_READ_FACTOR
    return (weighted_input * input_price + output * output_price) / 1_000_000


class SpendLedger:
    """The running total, in a file when a path is given."""

    def __init__(self, path: str | None) -> None:
        self._path = Path(path) if path else None
        self._lock = threading.Lock()
        self._memory = {"usd": 0.0, "responses": 0, "unpriced": 0}

    def _read(self, handle: Any) -> dict[str, Any]:
        handle.seek(0)
        text = handle.read()
        try:
            data = json.loads(text) if text.strip() else {}
        except json.JSONDecodeError:
            data = {}
        return {"usd": float(data.get("usd") or 0.0), "responses": int(data.get("responses") or 0),
                "unpriced": int(data.get("unpriced") or 0)}

    def total(self) -> dict[str, Any]:
        with self._lock:
            if self._path is None:
                return dict(self._memory)
            if not self._path.exists():
                return {"usd": 0.0, "responses": 0, "unpriced": 0}
            with self._path.open("r") as handle:
                fcntl.flock(handle, fcntl.LOCK_SH)
                try:
                    return self._read(handle)
                finally:
                    fcntl.flock(handle, fcntl.LOCK_UN)

    def add(self, usd: float | None) -> dict[str, Any]:
        with self._lock:
            if self._path is None:
                state = self._memory
            else:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                handle = self._path.open("a+")
                fcntl.flock(handle, fcntl.LOCK_EX)
                state = self._read(handle)
            state["responses"] += 1
            if usd is None:
                state["unpriced"] += 1
            else:
                state["usd"] += usd
            if self._path is not None:
                handle.seek(0)
                handle.truncate()
                handle.write(json.dumps(state))
                handle.flush()
                fcntl.flock(handle, fcntl.LOCK_UN)
                handle.close()
            return dict(state)


_LEDGERS: dict[str | None, SpendLedger] = {}
_LEDGERS_LOCK = threading.Lock()


def ledger() -> SpendLedger:
    path = os.getenv(FILE_ENV) or None
    with _LEDGERS_LOCK:
        if path not in _LEDGERS:
            _LEDGERS[path] = SpendLedger(path)
        return _LEDGERS[path]


async def _refuse_over_limit(request: httpx.Request) -> None:  # noqa: ARG001 - httpx passes it
    limit = _limit()
    if limit is None:
        return
    spent = ledger().total()["usd"]
    if spent >= limit:
        message = f"spending cap reached: ${spent:.2f} of ${limit:.2f} ({LIMIT_ENV}); request not sent"
        logger.error(message)
        raise SpendLimitReachedError(message)


async def _record_usage(response: httpx.Response) -> None:
    if response.status_code != 200 or not response.request.url.path.endswith("/messages"):  # noqa: PLR2004
        return
    await response.aread()
    try:
        body = response.json()
    except ValueError:
        return
    usage = body.get("usage") if isinstance(body, dict) else None
    if not isinstance(usage, dict):
        return
    model = str(body.get("model") or "")
    cost = response_cost(model, usage)
    state = ledger().add(cost)
    if cost is None:
        logger.warning("spend guard: no price for model %r; response not counted", model)
    if state["responses"] % 50 == 0:
        logger.info("spend guard: $%.4f after %d responses", state["usd"], state["responses"])


def guarded_http_client(
    *, timeout: float = 600, connect: float = 5, transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """An HTTP client that prices every response and stops at the cap."""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout=timeout, connect=connect),
        event_hooks={"request": [_refuse_over_limit], "response": [_record_usage]},
        transport=transport,
    )
