from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from git_metadata_extractor.observation.evidence import observe_provider
from git_metadata_extractor.observation.query_log import QueryLog, query_log_var
from git_metadata_extractor.providers.cache import ProviderCache


def test_cache_miss_returns_none(tmp_path: Path) -> None:
    cache = ProviderCache(tmp_path / "p.db")
    assert cache.get("missing") is None


def test_cache_get_or_set_calls_factory_once(tmp_path: Path) -> None:
    cache = ProviderCache(tmp_path / "p.db")
    calls: list[int] = []

    def factory() -> dict[str, str]:
        calls.append(1)
        return {"name": "EPFL"}

    key = ProviderCache.make_key("ror", "search_organizations", query="EPFL")
    first = cache.get_or_set(key, factory)
    second = cache.get_or_set(key, factory)
    assert first == {"name": "EPFL"}
    assert second == {"name": "EPFL"}
    assert calls == [1]


def test_cache_set_with_explicit_ttl_expires(tmp_path: Path) -> None:
    cache = ProviderCache(tmp_path / "p.db", default_ttl_seconds=60)
    cache.set("k", {"v": 1}, ttl_seconds=0.05)
    assert cache.get("k") == {"v": 1}
    time.sleep(0.1)
    assert cache.get("k") is None


def test_factory_exception_does_not_cache(tmp_path: Path) -> None:
    cache = ProviderCache(tmp_path / "p.db")
    boom = RuntimeError("boom")

    def factory() -> dict[str, str]:
        raise boom

    key = ProviderCache.make_key("github", "get_user", username="ghost")
    with pytest.raises(RuntimeError):
        cache.get_or_set(key, factory)
    assert cache.get(key) is None


def test_none_factory_result_is_not_cached(tmp_path: Path) -> None:
    cache = ProviderCache(tmp_path / "p.db")
    calls: list[int] = []

    def factory() -> None:
        calls.append(1)
        return None

    key = ProviderCache.make_key("orcid", "get_person_by_orcid", orcid="0000-0000-0000-0000")
    cache.get_or_set(key, factory)
    cache.get_or_set(key, factory)
    assert calls == [1, 1]


def test_make_key_is_deterministic_and_arg_sensitive() -> None:
    a = ProviderCache.make_key("github", "get_user", username="a")
    b = ProviderCache.make_key("github", "get_user", username="a")
    c = ProviderCache.make_key("github", "get_user", username="b")
    assert a == b
    assert a != c


def test_clear_returns_real_deleted_count(tmp_path: Path) -> None:
    # `DELETE FROM <table>` with no WHERE triggers SQLite's truncate
    # optimization, under which `cursor.rowcount` is 0 even when rows are
    # removed. `clear()` must still report the true count.
    cache = ProviderCache(tmp_path / "p.db")
    for i in range(7):
        cache.set(f"k{i}", {"v": i})

    assert cache.clear() == 7
    assert cache.clear() == 0
    assert cache.get("k0") is None


# --------------------------------------------------------------------------
# fetch times
# --------------------------------------------------------------------------

#: A float round-trip through SQLite and an ISO string, in seconds.
_SAME_MOMENT = 0.001


def _fetched_at(cache: ProviderCache, key: str) -> float | None:
    with sqlite3.connect(str(cache._db_path)) as conn:  # noqa: SLF001
        row = conn.execute(
            "SELECT fetched_at FROM responses WHERE key = ?;",
            (key,),
        ).fetchone()
    return row[0] if row else None


def test_an_entry_keeps_the_time_it_was_fetched(tmp_path: Path) -> None:
    cache = ProviderCache(tmp_path / "p.db")
    before = time.time()
    cache.set("k", {"v": 1})
    fetched = _fetched_at(cache, "k")
    assert fetched is not None
    assert before <= fetched <= time.time()


def test_a_database_from_before_fetch_times_is_migrated_as_unknown(
    tmp_path: Path,
) -> None:
    """Old rows keep NULL: the expiry minus today's TTL would be a guess."""
    path = tmp_path / "old.db"
    with sqlite3.connect(str(path)) as conn:
        conn.executescript(
            "CREATE TABLE responses (key TEXT PRIMARY KEY, value TEXT NOT NULL,"
            " expires_at REAL NOT NULL);",
        )
        conn.execute(
            "INSERT INTO responses VALUES ('k', '{\"v\": 1}', ?);",
            (time.time() + 60,),
        )

    cache = ProviderCache(path)

    assert cache.get("k") == {"v": 1}
    assert _fetched_at(cache, "k") is None


def test_a_hit_tells_the_evidence_trace_when_it_was_fetched(tmp_path: Path) -> None:
    cache = ProviderCache(tmp_path / "p.db")

    class Ror:
        def search_organizations(self, query: str) -> dict[str, str]:
            return cache.get_or_set(f"ror:{query}", lambda: {"name": query})

    log = QueryLog(run_id="cache-run", extract_full_path="https://github.com/acme/tool")
    token = query_log_var.set(log)
    try:
        ror = observe_provider(Ror(), "ror")
        ror.search_organizations("EPFL")
        fetched = _fetched_at(cache, "ror:EPFL")
        ror.search_organizations("EPFL")
    finally:
        query_log_var.reset(token)

    fresh, hit = log.evidence.queries.values()
    assert fresh["cache_hit"] is False
    assert fresh["fetched_at"] == fresh["ended"]
    assert hit["cache_hit"] is True
    assert fetched is not None
    assert hit["fetched_at"] is not None
    assert abs(_epoch(hit["fetched_at"]) - fetched) < _SAME_MOMENT
    node = next(n for n in log.evidence.document([])["@graph"] if n["@id"] == hit["id"])
    assert node["gme:fetchedAt"] == hit["fetched_at"]


def test_a_hit_on_an_entry_with_no_fetch_time_leaves_it_unknown(tmp_path: Path) -> None:
    cache = ProviderCache(tmp_path / "p.db")
    cache.set("k", {"name": "EPFL"})
    with sqlite3.connect(str(cache._db_path)) as conn:  # noqa: SLF001
        conn.execute("UPDATE responses SET fetched_at = NULL;")

    class Ror:
        def search_organizations(self, _query: str) -> dict[str, str]:
            return cache.get("k")

    log = QueryLog(run_id="cache-run", extract_full_path="https://github.com/acme/tool")
    token = query_log_var.set(log)
    try:
        observe_provider(Ror(), "ror").search_organizations("EPFL")
    finally:
        query_log_var.reset(token)

    [query] = log.evidence.queries.values()
    assert query["cache_hit"] is True
    assert query["fetched_at"] is None


def _epoch(value: str) -> float:
    from datetime import datetime  # noqa: PLC0415

    return datetime.fromisoformat(value).timestamp()
