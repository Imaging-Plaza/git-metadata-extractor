"""A commit page that hides its total is not a single commit.

On a query it has not answered recently GitHub can send `Link: rel="next"`
without `rel="last"`, and for torvalds/linux it never sends it (0 of 8
contributors, still none after 90 s). The provider read the missing total as
"fits on one page" and recorded one commit, with the first date equal to the
latest. Over the 2026-12-02 runs 34 contributions of the baseline were recorded
as one commit that another run saw with more than five, and running the lookups
four at a time made it frequent (julia: 8 of 30). Probed live, a later request
for the same julia page carried the total.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from git_metadata_extractor.agents import ProviderSet
from git_metadata_extractor.pipeline.stages import context_gather
from git_metadata_extractor.pipeline.stages.context_gather import (
    _BOOKENDS_RETRY_PAUSE_SECONDS,
    _enrich_contributors_with_commit_bookends,
)
from git_metadata_extractor.providers import github_provider
from git_metadata_extractor.providers.cache import ProviderCache

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

LATEST = "2024-06-01T00:00:00Z"
OLDEST = "2019-03-01T00:00:00Z"
TOTAL = 725
NEXT = '<https://api.github.com/x?per_page=1&page=2>; rel="next"'
NEXT_AND_LAST = (
    f'{NEXT}, <https://api.github.com/x?per_page=1&page={TOTAL}>; rel="last"'
)


class _Response:
    status_code = 200

    def __init__(self, *, date: str, link: str) -> None:
        self.headers = {"Link": link} if link else {}
        self._date = date

    def json(self) -> list[dict[str, Any]]:
        author = {"name": "Ada Lovelace", "date": self._date}
        return [{"commit": {"author": author, "committer": {"date": self._date}}}]


def _github(
    monkeypatch: pytest.MonkeyPatch,
    first_page_links: list[str],
) -> list[int]:
    """Serve page 1 with each link header in turn, then the oldest page."""
    pages: list[int] = []
    links = iter(first_page_links)

    def fake_get(url: str, **kwargs: Any) -> _Response:
        del url
        page = int(kwargs["params"]["page"])
        pages.append(page)
        if page == 1:
            return _Response(date=LATEST, link=next(links))
        return _Response(date=OLDEST, link="")

    monkeypatch.setattr(github_provider.requests, "get", fake_get)
    return pages


def test_a_missing_total_is_not_one_commit_and_is_not_cached(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    pages = _github(monkeypatch, [NEXT, NEXT_AND_LAST])
    provider = github_provider.RealGitHubProvider(
        cache=ProviderCache(tmp_path / "providers.db"),
    )

    first = provider.get_commit_bookends("o/r", "ada")

    assert first == {
        "first_date": None,
        "last_date": LATEST,
        "count": None,
        "author_name": "Ada Lovelace",
    }
    assert pages == [1]

    # Nothing was cached, so asking again reaches GitHub and gets the total.
    second = provider.get_commit_bookends("o/r", "ada")

    assert second["count"] == TOTAL
    assert second["first_date"] == OLDEST
    assert pages == [1, 1, TOTAL]


def test_a_page_without_links_is_one_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = _github(monkeypatch, [""])

    bookends = github_provider.RealGitHubProvider().get_commit_bookends("o/r", "ada")

    assert bookends["count"] == 1
    assert bookends["first_date"] == bookends["last_date"] == LATEST
    assert pages == [1]


class _SlowTotals:
    """Answers without a total until a login has been asked `answers_after` times."""

    def __init__(self, answers_after: dict[str, int]) -> None:
        self._answers_after = answers_after
        self.asked: dict[str, int] = {}

    def get_commit_bookends(self, _full_name: str, login: str) -> dict[str, Any]:
        self.asked[login] = self.asked.get(login, 0) + 1
        if self.asked[login] < self._answers_after[login]:
            return {
                "first_date": None,
                "last_date": LATEST,
                "count": None,
                "author_name": login.title(),
            }
        return {
            "first_date": OLDEST,
            "last_date": LATEST,
            "count": TOTAL,
            "author_name": login.title(),
        }


def test_the_stage_asks_once_more_for_a_missing_total(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pauses: list[float] = []
    monkeypatch.setattr(context_gather.time, "sleep", pauses.append)
    # ada has hers at once, grace on the second ask, linus never.
    provider = _SlowTotals({"ada": 1, "grace": 2, "linus": 99})
    contributors: list[dict[str, Any]] = [
        {"login": "ada"},
        {"login": "grace"},
        {"login": "linus"},
    ]

    warning = _enrich_contributors_with_commit_bookends(
        "o/r",
        contributors,
        ProviderSet(github=provider),
    )

    assert provider.asked == {"ada": 1, "grace": 2, "linus": 2}
    assert pauses == [_BOOKENDS_RETRY_PAUSE_SECONDS]
    assert contributors[1]["firstContributionDate"] == OLDEST
    assert contributors[1]["contributions"] == TOTAL
    linus = contributors[2]
    assert linus["lastContributionDate"] == LATEST
    assert linus["gitAuthorName"] == "Linus"
    assert "firstContributionDate" not in linus
    assert "contributions" not in linus
    assert warning is not None
    assert "no commit total for 1 of 3" in warning


def test_no_pause_when_every_total_is_known(monkeypatch: pytest.MonkeyPatch) -> None:
    pauses: list[float] = []
    monkeypatch.setattr(context_gather.time, "sleep", pauses.append)

    warning = _enrich_contributors_with_commit_bookends(
        "o/r",
        [{"login": "ada"}],
        ProviderSet(github=_SlowTotals({"ada": 1})),
    )

    assert pauses == []
    assert warning is None
