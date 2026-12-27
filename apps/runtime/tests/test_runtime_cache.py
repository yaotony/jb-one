"""AppCache 的世代計數：查詢期間被失效時，不可把較舊的查詢結果寫回快取。"""

from __future__ import annotations

import uuid

from jb_one_runtime.cache import AppCache, AppEntry


def _entry(code: str = "demo", version: int = 1) -> AppEntry:
    return AppEntry(
        application_id=uuid.uuid4(),
        code=code,
        name="示範",
        description=None,
        environment="test",
        version_id=uuid.uuid4(),
        version=version,
        dsl_version="1.0",
    )


def test_set_with_current_generation_is_cached() -> None:
    cache = AppCache(60)
    generation = cache.generation("demo")
    entry = _entry()

    assert cache.set(entry, generation=generation) is True
    assert cache.get("demo") == entry


def test_invalidate_during_query_rejects_stale_result() -> None:
    cache = AppCache(60)
    generation = cache.generation("demo")  # 開始查詢
    cache.invalidate("demo")  # 查詢期間收到失效通知

    assert cache.set(_entry(version=1), generation=generation) is False
    assert cache.get("demo") is None

    fresh = _entry(version=2)
    assert cache.set(fresh, generation=cache.generation("demo")) is True
    assert cache.get("demo") == fresh


def test_clear_during_query_rejects_stale_result_for_every_code() -> None:
    cache = AppCache(60)
    generation = cache.generation("other")
    cache.clear()

    assert cache.set(_entry("other"), generation=generation) is False
    assert cache.get("other") is None


def test_invalidating_another_code_does_not_reject() -> None:
    cache = AppCache(60)
    generation = cache.generation("demo")
    cache.invalidate("unrelated")

    assert cache.set(_entry(), generation=generation) is True


def test_expired_entries_are_dropped() -> None:
    cache = AppCache(0)
    cache.set(_entry())

    assert cache.get("demo") is None
