"""Commit-bookend lookups run a few at a time, with the request's context.

Over 100 repositories (2026-12-02) the lookups, two GitHub requests per
contributor for up to 50 contributors, ran one at a time: a median of 32 s
per repository and 140 s of torvalds/linux's 600 s timeout, before any
person work started.
"""

from __future__ import annotations

import contextvars
import threading
from typing import TYPE_CHECKING, Any

from git_metadata_extractor.agents import ProviderSet
from git_metadata_extractor.pipeline.stages.context_gather import (
    _enrich_contributors_with_commit_bookends,
)

if TYPE_CHECKING:
    import pytest

REQUEST_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "test_request_id",
    default=None,
)
WAIT_SECONDS = 5


class _Provider:
    """Answers per login; optionally holds every lookup until `parallel` arrive."""

    def __init__(self, *, parallel: int = 0) -> None:
        self._barrier = threading.Barrier(parallel) if parallel else None
        self.seen_request_ids: list[str | None] = []
        self._lock = threading.Lock()

    def get_commit_bookends(self, _full_name: str, login: str) -> dict[str, Any]:
        with self._lock:
            self.seen_request_ids.append(REQUEST_ID.get())
        if self._barrier is not None:
            # Raises BrokenBarrierError, so the lookup fails, unless the
            # others are in flight at the same time.
            self._barrier.wait(timeout=WAIT_SECONDS)
        if login == "broken":
            message = "GitHub unavailable"
            raise RuntimeError(message)
        return {
            "first_date": f"2020-01-01T00:00:00Z#{login}",
            "last_date": f"2024-01-01T00:00:00Z#{login}",
            "count": len(login),
            "author_name": login.title(),
        }


def _contributors(*logins: str) -> list[dict[str, Any]]:
    return [{"login": login} for login in logins]


def test_lookups_run_concurrently_and_land_on_their_contributor() -> None:
    contributors = _contributors("ada", "grace", "linus", "margaret")
    provider = _Provider(parallel=4)

    _enrich_contributors_with_commit_bookends(
        "owner/repo",
        contributors,
        ProviderSet(github=provider),
    )

    assert [c["gitAuthorName"] for c in contributors] == [
        "Ada",
        "Grace",
        "Linus",
        "Margaret",
    ]
    assert [c["contributions"] for c in contributors] == [3, 5, 5, 8]
    assert contributors[2]["firstContributionDate"].endswith("#linus")


def test_each_lookup_sees_the_request_context() -> None:
    token = REQUEST_ID.set("req-42")
    try:
        provider = _Provider()
        _enrich_contributors_with_commit_bookends(
            "owner/repo",
            _contributors("ada", "grace", "linus"),
            ProviderSet(github=provider),
        )
    finally:
        REQUEST_ID.reset(token)

    assert provider.seen_request_ids == ["req-42"] * 3


def test_one_failed_lookup_leaves_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("V2_CONTRIBUTOR_BOOKENDS_WORKERS", "2")
    contributors = _contributors("ada", "broken", "grace")

    _enrich_contributors_with_commit_bookends(
        "owner/repo",
        contributors,
        ProviderSet(github=_Provider()),
    )

    assert contributors[0]["gitAuthorName"] == "Ada"
    assert contributors[1] == {"login": "broken"}
    assert contributors[2]["gitAuthorName"] == "Grace"


def test_one_worker_runs_the_lookups_one_at_a_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("V2_CONTRIBUTOR_BOOKENDS_WORKERS", "1")
    contributors = _contributors("ada", "grace")
    calls: list[str] = []

    class _Sequential(_Provider):
        def get_commit_bookends(self, full_name: str, login: str) -> dict[str, Any]:
            calls.append(threading.current_thread().name)
            return super().get_commit_bookends(full_name, login)

    _enrich_contributors_with_commit_bookends(
        "owner/repo",
        contributors,
        ProviderSet(github=_Sequential()),
    )

    assert calls == [threading.current_thread().name] * 2
    assert [c["gitAuthorName"] for c in contributors] == ["Ada", "Grace"]


def test_contributors_beyond_the_cap_are_not_looked_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("V2_CONTRIBUTOR_BOOKENDS_TOP_N", "2")
    contributors = _contributors("ada", "grace", "linus")

    warning = _enrich_contributors_with_commit_bookends(
        "owner/repo",
        contributors,
        ProviderSet(github=_Provider()),
    )

    assert "gitAuthorName" not in contributors[2]
    assert warning is not None
    assert "1 other contributor" in warning
