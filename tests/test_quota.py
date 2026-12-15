"""Quota status (unstable): the snapshot, its text, the status indicator and the view."""

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from aclientp.schema.v2 import (
    OVERLOADED,
    QUOTA_EXCEEDED,
    Error,
    IdleStateSessionUpdate,
    QuotaExceededErrorData,
    QuotaMeter,
    QuotaPool,
    QuotaStatusUpdateNotification,
)

from acptui.protocol.quota import (
    QuotaState,
    format_amount,
    format_duration,
    format_reset,
    indicator,
    meter_level,
    meter_values,
    pool_state,
    pool_url,
    quota_error_detail,
    window_label,
)
from acptui.protocol.state import NoticeEntry, SessionState
from acptui.ui.screens.quota import quota_content, usage_pages


if TYPE_CHECKING:
    from collections.abc import Mapping


NOW = datetime(2026, 10, 6, 15, 47, tzinfo=UTC)
EXAMPLE: dict[str, object] = {
    "pools": [
        {
            "poolId": "plan",
            "label": "Plan usage",
            "state": "exhausted",
            "meters": [
                {
                    "meterId": "five_hour",
                    "label": "5-hour limit",
                    "usedPercent": 100,
                    "window": "PT5H",
                    "resetsAt": "2026-10-06T18:00:00Z",
                    "status": "exceeded",
                },
                {
                    "meterId": "seven_day",
                    "label": "Weekly limit",
                    "usedPercent": 64,
                    "window": "P7D",
                    "resetsAt": "2026-10-09T09:00:00Z",
                    "status": "ok",
                },
            ],
        },
        {
            "poolId": "extra_usage",
            "label": "Extra usage",
            "state": "available",
            "meters": [
                {
                    "meterId": "monthly_cap",
                    "label": "Monthly spend limit",
                    "used": 12.4,
                    "limit": 50,
                    "unit": "USD",
                    "usedPercent": 24.8,
                    "resetsAt": "2026-11-01T00:00:00Z",
                    "status": "ok",
                }
            ],
        },
    ]
}
"""The RFD's example snapshot."""


def snapshot(data: Mapping[str, object] = EXAMPLE) -> QuotaState:
    """A quota state holding ``data`` (wire format)."""
    state = QuotaState()
    state.replace(QuotaStatusUpdateNotification.model_validate(data).pools, NOW)
    return state


def meter(**fields: object) -> QuotaMeter:
    return QuotaMeter.model_validate({"meterId": "m", **fields})


def pool(**fields: object) -> QuotaPool:
    return QuotaPool.model_validate({"poolId": "p", "meters": [], **fields})


def test_each_snapshot_replaces_the_last() -> None:
    state = QuotaState()
    assert state.received_at is None
    assert indicator(state) is None
    state.replace([pool(poolId="a"), pool(poolId="b")], NOW)
    assert [p.pool_id for p in state.pools] == ["a", "b"]
    state.replace([pool(poolId="c")])
    assert [p.pool_id for p in state.pools] == ["c"]  # missing pools no longer apply
    state.replace([])
    assert state.pools == []
    assert state.received_at is not None


def test_pool_state_and_meter_level() -> None:
    assert pool_state(pool()) is None
    assert pool_state(pool(state="exhausted")) == "exhausted"
    assert pool_state(pool(state="_custom")) == "unavailable"  # unknown counts as unavailable
    assert pool_state(pool(state="paused")) == "unavailable"
    assert meter_level(meter(status="warning")) == "warning"
    assert meter_level(meter(status="_custom", usedPercent=99)) == "unknown"
    assert meter_level(meter()) is None
    assert meter_level(meter(usedPercent=79)) == "ok"  # no status: from the percentage
    assert meter_level(meter(usedPercent=80)) == "warning"
    assert meter_level(meter(usedPercent=120)) == "exceeded"


def test_formatting() -> None:
    assert window_label("PT5H") == "5h"
    assert window_label("P7D") == "7d"
    assert window_label("P1M") == "1mo"
    assert window_label("PT1M") == "1min"
    assert window_label("P1DT12H") == "1d12h"
    assert window_label("weekly") == "weekly"
    assert format_amount(12.4, "USD") == "$12.40"
    assert format_amount(3, "CHF") == "3.00 CHF"
    assert format_amount(1234, "requests") == "1,234 requests"
    assert format_amount(0.5, None) == "0.5"
    assert format_duration(45) == "45s"
    assert format_duration(13 * 60) == "13m"
    assert format_duration(2 * 3600 + 13 * 60) == "2h 13m"
    assert format_duration(3 * 86_400 + 4 * 3600) == "3d 4h"
    assert format_duration(26 * 86_400) == "26d"
    assert format_reset("2026-10-06T18:00:00Z", NOW) == "resets 18:00 (in 2h 13m)"
    assert format_reset("2026-10-09T09:00:00Z", NOW) == "resets Fri 09:00 (in 2d 17h)"
    assert format_reset("2026-11-01T00:00:00Z", NOW) == "resets 2026-11-01 (in 25d)"
    assert format_reset("2026-10-06T12:00:00Z", NOW) == "reset at 12:00"
    assert format_reset("soon", NOW) == "resets soon"


def test_meter_values_leave_out_what_is_not_reported() -> None:
    assert meter_values(meter()) == ""
    assert meter_values(meter(usedPercent=42)) == "42% used"
    assert meter_values(meter(used=12.4, limit=50, unit="USD", usedPercent=24.8)) == (
        "24.8% used · $12.40 of $50.00"
    )
    assert meter_values(meter(remaining=300, unit="credits")) == "300 credits left"
    assert meter_values(meter(used=7)) == "7 used"


def test_indicator() -> None:
    exhausted = indicator(snapshot())
    assert exhausted is not None
    assert (exhausted.text, exhausted.level) == ("Plan usage exhausted", "exceeded")

    state = QuotaState()
    state.replace([
        pool(
            meters=[
                {"meterId": "a", "usedPercent": 42, "window": "PT5H", "status": "ok"},
                {"meterId": "b", "label": "Weekly", "usedPercent": 85, "status": "warning"},
            ]
        )
    ])
    most_used = indicator(state)
    assert most_used is not None
    assert (most_used.text, most_used.level) == ("Weekly 85%", "warning")

    state.replace([pool(meters=[{"meterId": "balance", "remaining": 3.5, "unit": "USD"}])])
    balance = indicator(state)
    assert balance is not None
    assert balance.text == "balance $3.50 left"

    state.replace([pool(state="unavailable")])  # nothing to show
    assert indicator(state) is None


def test_quota_error_detail() -> None:
    data = {"poolId": "plan", "meterId": "five_hour", "resetsAt": "2026-10-06T18:00:00Z"}
    assert quota_error_detail("5-hour limit reached", data, snapshot(), NOW) == (
        "5-hour limit reached\nPlan usage: 5-hour limit · resets 18:00 (in 2h 13m)"
    )
    # Without a snapshot: the ids from the data.
    assert quota_error_detail("Limit", data, None, NOW) == (
        "Limit\nplan: five_hour · resets 18:00 (in 2h 13m)"
    )
    # The reset time from the snapshot when the data has none; parsed data works too.
    parsed = QuotaExceededErrorData(pool_id="plan", meter_id="seven_day")
    assert quota_error_detail("Limit", parsed, snapshot(), NOW) == (
        "Limit\nPlan usage: Weekly limit · resets Fri 09:00 (in 2d 17h)"
    )
    assert quota_error_detail("Limit", {}, snapshot(), NOW) == "Limit"
    # A pool with a usage page: its link is the last line.
    linked = QuotaState()
    linked.replace([pool(poolId="plan", label="Plan usage", url="https://example.com/usage")])
    assert quota_error_detail("Limit", {"poolId": "plan"}, linked, NOW) == (
        "Limit\nPlan usage\nhttps://example.com/usage"
    )
    assert quota_error_detail("Limit", "not an object", snapshot(), NOW) == "Limit"
    assert quota_error_detail("Limit", None, snapshot(), NOW) == "Limit"


def test_a_turn_failing_on_quota_names_the_limit() -> None:
    state = SessionState("s", "/", quota=snapshot())
    error = Error.model_validate({
        "code": QUOTA_EXCEEDED,
        "message": "5-hour limit reached",
        "data": {"poolId": "plan", "meterId": "five_hour", "resetsAt": "2026-10-06T18:00:00Z"},
    })
    state.apply(IdleStateSessionUpdate(stop_reason="error", error=error))
    notice = state.entries[-1]
    assert isinstance(notice, NoticeEntry)
    assert notice.title == "Quota exceeded"
    assert notice.description is not None
    assert notice.description.startswith("5-hour limit reached\nPlan usage: 5-hour limit · reset")

    other = SessionState("s", "/")
    other.apply(IdleStateSessionUpdate(stop_reason="error", error=Error(code=-32603, message="x")))
    assert isinstance(other.entries[-1], NoticeEntry)
    assert other.entries[-1].title == "The turn failed"


def test_a_turn_failing_as_overloaded_says_to_retry() -> None:
    state = SessionState("s", "/")
    error = Error(code=OVERLOADED, message="Upstream model is overloaded")
    state.apply(IdleStateSessionUpdate(stop_reason="error", error=error))
    notice = state.entries[-1]
    assert isinstance(notice, NoticeEntry)
    assert notice.severity == "warning"
    assert notice.title == "The agent is overloaded: try again later"
    assert notice.description == "Upstream model is overloaded"


def test_only_web_links_are_usage_pages() -> None:
    assert pool_url(pool()) is None
    assert pool_url(pool(url=None)) is None
    assert (
        pool_url(pool(url="https://example.com/usage?tab=1")) == "https://example.com/usage?tab=1"
    )
    assert pool_url(pool(url="http://localhost:8080/usage")) == "http://localhost:8080/usage"
    for unsafe in (
        "javascript:alert(1)",
        "file:///etc/passwd",
        "example.com/usage",
        "https://",
        "",
    ):
        assert pool_url(pool(url=unsafe)) is None, unsafe


def test_quota_view_links_the_usage_pages() -> None:
    state = QuotaState()
    state.replace(
        [
            pool(poolId="a", label="A"),
            pool(poolId="b", label="B", url="https://example.com/b"),
            pool(poolId="c", label="C", url="javascript:alert(1)"),
            pool(poolId="d", label="D", url="https://example.com/d"),
        ],
        NOW,
    )
    assert usage_pages(state) == ["https://example.com/b", "https://example.com/d"]
    content = quota_content(state, NOW)
    assert "javascript" not in content.plain
    # Each link runs the screen's action with its position among the usage pages.
    clicks = {
        content.plain[span.start : span.end]: span.style.meta["@click"]
        for span in content.spans
        if not isinstance(span.style, str) and "@click" in span.style.meta
    }
    assert clicks == {
        "https://example.com/b": "screen.open_usage_page(0)",
        "https://example.com/d": "screen.open_usage_page(1)",
    }


def test_quota_view_text() -> None:
    assert quota_content(QuotaState()).plain == "No quota data yet."
    empty = QuotaState()
    empty.replace([])
    assert "no quota data" in quota_content(empty).plain
    text = quota_content(snapshot(), NOW).plain
    lines = text.splitlines()
    assert lines[0] == "Plan usage  exhausted"
    assert "5-hour limit (5h)  exceeded" in lines[1]
    assert "100% used · resets 18:00 (in 2h 13m)" in lines[2]
    assert "Extra usage  available" in text
    assert "24.8% used · $12.40 of $50.00 · resets 2026-11-01" in text
