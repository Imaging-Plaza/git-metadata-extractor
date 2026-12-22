"""How a refiner calls its model: within a timeout, and once more if it hangs.

A call that runs past its timeout usually meets a slow provider, not a bad
prompt, so it is tried a second time. The second attempt is made only when the
stage that runs the refiners still has time for all of it: that stage's
deadline is atomic (missing it discards every refinement of the repository),
so a retry must never be what makes it run out.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from git_metadata_extractor.agents.llm.refiners.input_budget import run_refiner_prompt
from git_metadata_extractor.agents.llm.runtime import LLMTimeoutError

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger(__name__)

_stage_deadline: ContextVar[float | None] = ContextVar(
    "refiner_stage_deadline",
    default=None,
)


@contextmanager
def stage_deadline(seconds: float) -> Iterator[None]:
    """Tell the refiner calls made inside this block when their stage must end."""
    token = _stage_deadline.set(asyncio.get_running_loop().time() + seconds)
    try:
        yield
    finally:
        _stage_deadline.reset(token)


def _time_for_another(timeout: float) -> bool:
    deadline = _stage_deadline.get()
    return deadline is None or deadline - asyncio.get_running_loop().time() > timeout


async def run_refiner_call(
    runtime: Any,
    *,
    timeout: float,
    what: str,
    **prompt: Any,
) -> Any:
    """Run one refiner prompt within ``timeout`` seconds, retrying a timeout once.

    ``what`` names the call in messages ("<entity> — person refiner LLM call").
    The retry is skipped when the stage has no room for it; the last timeout
    raises ``LLMTimeoutError``.
    """
    try:
        return await asyncio.wait_for(
            run_refiner_prompt(runtime, **prompt),
            timeout=timeout,
        )
    except TimeoutError as exc:
        if not _time_for_another(timeout):
            raise _timed_out(what, timeout) from exc
    logger.warning("%s timed out after %.1fs; trying once more", what, timeout)
    try:
        return await asyncio.wait_for(
            run_refiner_prompt(runtime, **prompt),
            timeout=timeout,
        )
    except TimeoutError as exc:
        raise _timed_out(what, timeout) from exc


def _timed_out(what: str, timeout: float) -> LLMTimeoutError:
    message = f"{what} timed out after {timeout:.1f}s"
    logger.warning(message)
    return LLMTimeoutError(message)
