"""觀察期狀態機與健康檢查結果（P7-h #60）：`jb_one_worker.observation` 的純函式部分。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from jb_one_worker.observation import (
    ALERT,
    CONTINUE,
    PASSED,
    ROLLBACK,
    Counters,
    HealthCheck,
    _service_targets,
    decide,
)

NOW = datetime(2026, 12, 28, 10, 0, tzinfo=UTC)
ENDS = NOW + timedelta(minutes=10)


def _decide(counters: Counters, healthy: bool | None, **kwargs: object) -> tuple[str, Counters]:
    options: dict[str, object] = {
        "now": NOW,
        "ends_at": ENDS,
        "threshold": 3,
        "rollback_safe": True,
        "has_previous": True,
    }
    options.update(kwargs)
    decision = decide(counters, healthy, **options)  # type: ignore[arg-type]
    return decision.action, decision.counters


def test_healthy_resets_consecutive_failures_and_continues() -> None:
    action, counters = _decide(Counters(4, 2, 2), True)
    assert action == CONTINUE and counters == Counters(5, 2, 0)


def test_unknown_does_not_count() -> None:
    action, counters = _decide(Counters(4, 2, 2), None)
    assert action == CONTINUE and counters == Counters(4, 2, 2)


def test_failures_reaching_threshold_roll_back() -> None:
    action, counters = _decide(Counters(4, 2, 2), False)
    assert action == ROLLBACK and counters == Counters(5, 3, 3)


def test_unsafe_version_and_first_publish_only_alert() -> None:
    action, _ = _decide(Counters(4, 2, 2), False, rollback_safe=False)
    assert action == ALERT
    decision = decide(
        Counters(4, 2, 2),
        False,
        now=NOW,
        ends_at=ENDS,
        threshold=3,
        rollback_safe=True,
        has_previous=False,
    )
    assert decision.action == ALERT and "第一次發布" in decision.reason
    decision = decide(
        Counters(4, 2, 2),
        False,
        now=NOW,
        ends_at=ENDS,
        threshold=3,
        rollback_safe=False,
        has_previous=True,
    )
    assert "rollback_safe=false" in decision.reason


def test_window_end_passes_unless_last_check_reaches_threshold() -> None:
    action, _ = _decide(Counters(9, 1, 1), True, now=ENDS)
    assert action == PASSED
    action, _ = _decide(Counters(9, 1, 1), None, now=ENDS + timedelta(minutes=5))
    assert action == PASSED
    # 期滿那一輪剛好達門檻：先處理失敗
    action, _ = _decide(Counters(9, 2, 2), False, now=ENDS)
    assert action == ROLLBACK


def test_health_check_combines_runtime_and_services() -> None:
    assert HealthCheck(True, "ok", {"a": (True, "HTTP 200")}).healthy is True
    # 服務沒有探測結果：不能當成健康（sandbox-worker 忙於建置時，壞掉的新版不該被判通過）
    assert HealthCheck(True, "ok", {"a": (None, "沒有探測結果")}).healthy is None
    assert HealthCheck(None, "連不上", {"a": (None, "")}).healthy is None
    failing = HealthCheck(None, "連不上", {"a": (False, "HTTP 500")})
    assert failing.healthy is False and failing.problems() == ["a：HTTP 500"]
    runtime_down = HealthCheck(False, "狀態 error", {})
    assert runtime_down.healthy is False and runtime_down.problems() == ["runtime：狀態 error"]
    assert failing.as_json()["services"]["a"] == {"ok": False, "detail": "HTTP 500"}


def test_service_targets_from_deployment_plan() -> None:
    plan = {
        "services": {
            "report_api": {
                "base_url": "http://jb-one-svc-prod-111111111111111111:8000",
                "health_path": "/healthz",
            },
            "page": {"base_url": "http://jb-one-svc-prod-222222222222222222:3000"},
            "broken": {"base_url": "not a url"},
            "junk": "x",
        }
    }
    targets = _service_targets(plan)
    assert [(t.service, t.container_name, t.port, t.health_path) for t in targets] == [
        ("page", "jb-one-svc-prod-222222222222222222", 3000, "/healthz"),
        ("report_api", "jb-one-svc-prod-111111111111111111", 8000, "/healthz"),
    ]
    assert _service_targets({}) == ()


def test_window_end_without_any_valid_check_extends_then_alerts() -> None:
    started = NOW - timedelta(minutes=10)
    # 期滿但一次有效檢查都沒有：延長一個觀察期長度
    action, _ = _decide(Counters(0, 0, 0), None, now=ENDS, started_at=started)
    assert action == CONTINUE
    decision = decide(
        Counters(0, 0, 0),
        None,
        now=ENDS + timedelta(minutes=20),
        ends_at=ENDS,
        threshold=3,
        rollback_safe=True,
        has_previous=True,
        started_at=started,
    )
    assert decision.action == ALERT and "沒有任何一次有效的健康檢查" in decision.reason
    # 有過有效檢查就照常期滿通過
    action, _ = _decide(Counters(1, 0, 0), None, now=ENDS, started_at=started)
    assert action == PASSED
