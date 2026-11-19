from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from conceptflowai.scheduling.recurrence import (
    DueDecision,
    Recurrence,
    RecurrenceError,
    due_decision,
    next_occurrences,
)


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def _daily(zone: str = "Europe/Berlin", clock: str = "09:00") -> Recurrence:
    return Recurrence.model_validate({"kind": "daily", "timezone": zone, "local_time": clock})


def _interval(minutes: int = 5, anchor: str = "2026-01-01T00:00:00Z") -> Recurrence:
    return Recurrence.model_validate(
        {
            "kind": "interval",
            "timezone": "Europe/Berlin",
            "interval_minutes": minutes,
            "anchor": anchor,
        }
    )


def _assert_utc(values: tuple[datetime, ...]) -> None:
    assert all(value.tzinfo is UTC for value in values)
    assert list(values) == sorted(set(values))


def test_strict_variant_roundtrip_contains_only_meaningful_fields() -> None:
    documents: list[dict[str, Any]] = [
        {
            "kind": "interval",
            "timezone": "UTC",
            "interval_minutes": 5,
            "anchor": "2026-01-01T00:00:00Z",
        },
        {"kind": "daily", "timezone": "Europe/Berlin", "local_time": "09:00"},
        {"kind": "weekly", "timezone": "Asia/Kathmandu", "local_time": "23:59", "weekdays": [6, 0]},
        {
            "kind": "monthly",
            "timezone": "America/New_York",
            "local_time": "00:00",
            "day_of_month": 31,
        },
    ]
    for document in documents:
        rule = Recurrence.model_validate_json(json.dumps(document))
        serialized = rule.model_dump(mode="json")
        assert set(serialized) == set(document)
        assert rule == Recurrence.model_validate(serialized)
        assert rule.kind == document["kind"] and rule.timezone == document["timezone"]
    changes: list[tuple[Any, str, Any]] = [
        (rule.root, "timezone", "UTC"),
        (rule, "root", _daily().root),
    ]
    for target, name, replacement in changes:
        with pytest.raises(ValidationError):
            setattr(target, name, replacement)


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "cron"},
        {"timezone": "Not/AZone"},
        {"timezone": "localtime"},
        {"timezone": "../UTC"},
        {"timezone": "/etc/localtime"},
        {"timezone": "right/UTC"},
        {"timezone": "posix/UTC"},
        {"timezone": " UTC"},
        {"timezone": 1},
        {"local_time": "9:00"},
        {"local_time": "24:00"},
        {"local_time": "12:60"},
        {"local_time": "12:00:00"},
        {"local_time": "12:00Z"},
        {"local_time": 900},
        {"interval_minutes": None},
        {"weekdays": None},
        {"day_of_month": None},
        {"anchor": None},
        {"unexpected": True},
    ],
)
def test_daily_rejects_coercions_unknown_zones_and_irrelevant_fields(
    change: dict[str, Any],
) -> None:
    document = {"kind": "daily", "timezone": "UTC", "local_time": "09:00", **change}
    with pytest.raises(ValidationError):
        Recurrence.model_validate(document)


@pytest.mark.parametrize("missing", ["kind", "timezone", "local_time"])
def test_daily_requires_explicit_kind_timezone_and_local_time(missing: str) -> None:
    document = {"kind": "daily", "timezone": "UTC", "local_time": "09:00"}
    del document[missing]
    with pytest.raises(ValidationError):
        Recurrence.model_validate(document)


@pytest.mark.parametrize("minutes", [True, 4, 525601, "5", 5.0, None])
def test_interval_minutes_are_bounded_strict_integers(minutes: Any) -> None:
    with pytest.raises(ValidationError):
        _interval(minutes)


@pytest.mark.parametrize(
    "anchor",
    [
        "2026-01-01T00:00:00",
        "2026-01-01",
        "2026-01-01T01:00:00+01:00",
        "1969-12-31T23:59:59Z",
        "2101-01-01T00:00:00Z",
        1,
        True,
        None,
    ],
)
def test_interval_anchor_requires_aware_utc_in_supported_horizon(anchor: Any) -> None:
    with pytest.raises(ValidationError):
        _interval(anchor=anchor)


@pytest.mark.parametrize("days", [[], [0, 0], [-1], [7], [True], ["1"], "Monday", {1, 2}])
def test_weekdays_are_explicit_unique_iso_weekday_indices(days: Any) -> None:
    with pytest.raises(ValidationError):
        Recurrence.model_validate(
            {"kind": "weekly", "timezone": "UTC", "local_time": "09:00", "weekdays": days}
        )


@pytest.mark.parametrize("day", [0, 32, True, "1", 1.0, None])
def test_month_day_is_a_strict_supported_day(day: Any) -> None:
    with pytest.raises(ValidationError):
        Recurrence.model_validate(
            {"kind": "monthly", "timezone": "UTC", "local_time": "09:00", "day_of_month": day}
        )


def test_daily_is_exclusive_and_emits_exact_utc_with_wall_clock_roundtrip() -> None:
    rule = _daily()
    values = next_occurrences(rule, _at("2026-01-01T08:00:00Z"), 3)
    assert values == tuple(
        _at(value)
        for value in ("2026-01-02T08:00:00Z", "2026-01-03T08:00:00Z", "2026-01-04T08:00:00Z")
    )
    _assert_utc(values)
    assert all(
        value.astimezone(ZoneInfo(rule.timezone)).strftime("%H:%M") == "09:00" for value in values
    )


def test_berlin_spring_gap_is_skipped_without_moving_the_wall_clock() -> None:
    values = next_occurrences(_daily(clock="02:30"), _at("2026-03-28T00:00:00Z"), 3)
    assert values == tuple(
        _at(value)
        for value in ("2026-03-28T01:30:00Z", "2026-03-30T00:30:00Z", "2026-03-31T00:30:00Z")
    )
    _assert_utc(values)


def test_berlin_fall_fold_runs_once_at_earlier_instant() -> None:
    rule = _daily(clock="02:30")
    values = next_occurrences(rule, _at("2026-10-24T12:00:00Z"), 2)
    assert values == (_at("2026-10-25T00:30:00Z"), _at("2026-10-26T01:30:00Z"))
    # Asking after the earlier fold must not return the later repeated02:30.
    assert next_occurrences(rule, values[0], 1)[0] == values[1]
    assert values[0].astimezone(ZoneInfo(rule.timezone)).fold == 0
    _assert_utc(values)


def test_lord_howe_half_hour_gap_and_fold() -> None:
    values = next_occurrences(
        _daily("Australia/Lord_Howe", "02:15"), _at("2026-10-02T20:00:00Z"), 3
    )
    assert values == tuple(
        _at(value)
        for value in ("2026-10-04T15:15:00Z", "2026-10-05T15:15:00Z", "2026-10-06T15:15:00Z")
    )
    # Oct4local02:15 is nonexistent, so first result is Oct5local02:15.
    assert values[0].astimezone(ZoneInfo("Australia/Lord_Howe")).date().isoformat() == "2026-10-05"
    fold = next_occurrences(_daily("Australia/Lord_Howe", "01:45"), _at("2026-04-04T00:00:00Z"), 1)[
        0
    ]
    assert fold == _at("2026-04-04T14:45:00Z")
    assert fold.astimezone(ZoneInfo("Australia/Lord_Howe")).fold == 0


def test_apia_entire_missing_calendar_day_is_skipped() -> None:
    values = next_occurrences(_daily("Pacific/Apia"), _at("2011-12-29T00:00:00Z"), 3)
    assert values == tuple(
        _at(value)
        for value in ("2011-12-29T19:00:00Z", "2011-12-30T19:00:00Z", "2011-12-31T19:00:00Z")
    )
    assert [value.astimezone(ZoneInfo("Pacific/Apia")).date().isoformat() for value in values] == [
        "2011-12-29",
        "2011-12-31",
        "2012-01-01",
    ]


def test_quarter_hour_offset_and_non_utc_reference_are_supported() -> None:
    zone = ZoneInfo("Asia/Kathmandu")
    reference = datetime(2026, 1, 1, 8, 59, tzinfo=zone)
    assert next_occurrences(_daily(zone.key), reference, 1) == (_at("2026-01-01T03:15:00Z"),)


def test_weekly_days_follow_local_wall_clock_and_are_sorted_canonically() -> None:
    rule = Recurrence.model_validate(
        {"kind": "weekly", "timezone": "Europe/Berlin", "local_time": "09:00", "weekdays": [4, 0]}
    )
    assert rule.model_dump(mode="json")["weekdays"] == [0, 4]
    values = next_occurrences(rule, _at("2026-03-27T08:00:00Z"), 3)
    assert values == tuple(
        _at(value)
        for value in ("2026-03-30T07:00:00Z", "2026-04-03T07:00:00Z", "2026-04-06T07:00:00Z")
    )


def test_monthly_missing_dates_skip_instead_of_clamping() -> None:
    rule = Recurrence.model_validate(
        {"kind": "monthly", "timezone": "UTC", "local_time": "09:00", "day_of_month": 31}
    )
    values = next_occurrences(rule, _at("2026-01-31T09:00:00Z"), 3)
    assert values == tuple(
        _at(value)
        for value in ("2026-03-31T09:00:00Z", "2026-05-31T09:00:00Z", "2026-07-31T09:00:00Z")
    )
    rule = Recurrence.model_validate(
        {"kind": "monthly", "timezone": "UTC", "local_time": "00:00", "day_of_month": 29}
    )
    assert next_occurrences(rule, _at("2028-01-30T00:00:00Z"), 1) == (_at("2028-02-29T00:00:00Z"),)


def test_elapsed_interval_does_not_follow_dst_wall_clock_shift() -> None:
    rule = _interval(60, "2026-03-29T00:30:00Z")
    values = next_occurrences(rule, _at("2026-03-29T00:29:00Z"), 3)
    assert values == tuple(
        _at(value)
        for value in ("2026-03-29T00:30:00Z", "2026-03-29T01:30:00Z", "2026-03-29T02:30:00Z")
    )
    assert [value.astimezone(ZoneInfo(rule.timezone)).hour for value in values] == [1, 3, 4]
    _assert_utc(values)


def test_interval_anchor_is_first_slot_and_preserves_exact_microsecond_phase() -> None:
    rule = _interval(5, "2026-01-01T00:00:12.123456+00:00")
    anchor = _at("2026-01-01T00:00:12.123456Z")
    assert next_occurrences(rule, anchor - timedelta(microseconds=1), 1) == (anchor,)
    assert next_occurrences(rule, anchor, 1) == (anchor + timedelta(minutes=5),)


@pytest.mark.parametrize("count", [0, 21, True, "1", 1.0])
def test_preview_count_is_a_bounded_integer(count: Any) -> None:
    with pytest.raises(RecurrenceError, match="SCHEDULE_ARGUMENT_INVALID"):
        next_occurrences(_daily(), _at("2026-01-01T00:00:00Z"), count)


@pytest.mark.parametrize(
    "reference,code",
    [
        (datetime(2026, 1, 1), "SCHEDULE_TIME_INVALID"),
        (_at("1969-12-31T23:59:59Z"), "SCHEDULE_HORIZON_EXCEEDED"),
        (_at("2101-01-01T00:00:00Z"), "SCHEDULE_HORIZON_EXCEEDED"),
    ],
)
def test_invalid_reference_and_supported_horizon(reference: datetime, code: str) -> None:
    with pytest.raises(RecurrenceError, match=code):
        next_occurrences(_daily(), reference)


def test_end_of_horizon_never_returns_partial_or_out_of_range_preview() -> None:
    with pytest.raises(RecurrenceError, match="SCHEDULE_HORIZON_EXCEEDED"):
        next_occurrences(_daily("UTC", "23:59"), _at("2100-12-31T23:58:00Z"), 2)
    with pytest.raises(RecurrenceError, match="SCHEDULE_HORIZON_EXCEEDED"):
        next_occurrences(_interval(), _at("2100-12-31T23:59:59Z"), 1)


def test_instant_horizon_allows_valid_utc_occurrence_with_local1969_date() -> None:
    rule = _daily("America/New_York", "20:00")
    assert next_occurrences(rule, _at("1970-01-01T00:00:00Z"), 1) == (_at("1970-01-01T01:00:00Z"),)


def test_not_due_does_not_move_the_durable_cursor() -> None:
    cursor = _at("2026-01-01T08:00:00Z")
    assert due_decision(_daily(), cursor, cursor - timedelta(seconds=1)) == DueDecision(
        None, cursor, 0, None
    )


def test_due_launches_only_latest_within_inclusive_fifteen_minute_grace() -> None:
    rule = _daily("UTC")
    cursor = _at("2026-01-01T09:00:00Z")
    latest = _at("2026-01-03T09:00:00Z")
    decision = due_decision(rule, cursor, latest + timedelta(minutes=15))
    assert decision == DueDecision(latest, _at("2026-01-04T09:00:00Z"), 2, latest)
    decision = due_decision(rule, cursor, latest + timedelta(minutes=15, microseconds=1))
    assert decision == DueDecision(latest, _at("2026-01-04T09:00:00Z"), 3, None)


def test_exact_due_and_zero_grace() -> None:
    cursor = _at("2026-01-01T00:00:00Z")
    assert due_decision(_interval(), cursor, cursor, 0) == DueDecision(
        cursor, cursor + timedelta(minutes=5), 0, cursor
    )
    assert (
        due_decision(_interval(), cursor, cursor + timedelta(microseconds=1), 0).launch_at is None
    )


def test_decades_missed_intervals_are_counted_arithmetically() -> None:
    rule = _interval(5, "1970-01-01T00:00:00Z")
    cursor = _at("1970-01-01T00:00:00Z")
    latest = _at("2100-01-01T00:00:00Z")
    started = time.monotonic()
    decision = due_decision(rule, cursor, latest + timedelta(minutes=1))
    assert decision.latest_due_at == latest and decision.launch_at == latest
    assert decision.skipped_count == (latest - cursor) // timedelta(minutes=5)
    assert decision.next_due_at == latest + timedelta(minutes=5)
    assert time.monotonic() - started < 1


def test_calendar_due_counts_exclude_skipped_gap_and_second_fold() -> None:
    rule = _daily(clock="02:30")
    cursor = _at("2026-03-28T01:30:00Z")
    latest = _at("2026-03-31T00:30:00Z")
    decision = due_decision(rule, cursor, latest)
    assert decision == DueDecision(latest, _at("2026-04-01T00:30:00Z"), 2, latest)
    cursor = _at("2026-10-24T00:30:00Z")
    decision = due_decision(rule, cursor, _at("2026-10-25T01:35:00Z"))
    assert decision.latest_due_at == _at("2026-10-25T00:30:00Z")
    assert decision.skipped_count == 2 and decision.launch_at is None
    assert decision.next_due_at == _at("2026-10-26T01:30:00Z")


def test_weekly_and_monthly_due_counts_include_only_real_calendar_slots() -> None:
    weekly = Recurrence.model_validate(
        {"kind": "weekly", "timezone": "UTC", "local_time": "09:00", "weekdays": [0, 4]}
    )
    result = due_decision(weekly, _at("2026-03-02T09:00:00Z"), _at("2026-03-13T09:01:00Z"))
    assert result.skipped_count == 3 and result.launch_at == _at("2026-03-13T09:00:00Z")
    monthly = Recurrence.model_validate(
        {"kind": "monthly", "timezone": "UTC", "local_time": "09:00", "day_of_month": 31}
    )
    result = due_decision(monthly, _at("2026-01-31T09:00:00Z"), _at("2026-07-31T09:01:00Z"))
    assert result.skipped_count == 3 and result.launch_at == _at("2026-07-31T09:00:00Z")
    assert result.next_due_at == _at("2026-08-31T09:00:00Z")


def test_full_supported_calendar_horizon_count_is_bounded() -> None:
    rule = _daily("UTC")
    cursor, latest = _at("1970-01-01T09:00:00Z"), _at("2100-12-30T09:00:00Z")
    started = time.monotonic()
    result = due_decision(rule, cursor, latest)
    assert result.skipped_count == (latest - cursor).days
    assert result.next_due_at == _at("2100-12-31T09:00:00Z")
    assert time.monotonic() - started < 2


@pytest.mark.parametrize(
    "rule,cursor",
    [
        (_daily(), "2026-01-01T09:00:00Z"),
        (_daily(clock="02:30"), "2026-10-25T01:30:00Z"),
        (_interval(), "2026-01-01T00:01:00Z"),
        (_interval(), "2025-12-31T23:55:00Z"),
    ],
)
def test_due_cursor_must_be_an_actual_occurrence_and_earlier_fold(
    rule: Recurrence, cursor: str
) -> None:
    with pytest.raises(RecurrenceError, match="SCHEDULE_CURSOR_INVALID"):
        due_decision(rule, _at(cursor), _at("2026-12-01T00:00:00Z"))


@pytest.mark.parametrize("grace", [-1, 901, True, 1.5, "900"])
def test_grace_is_explicit_bounded_integer_seconds(grace: Any) -> None:
    cursor = _at("2026-01-01T00:00:00Z")
    with pytest.raises(RecurrenceError, match="SCHEDULE_ARGUMENT_INVALID"):
        due_decision(_interval(), cursor, cursor, grace)


def test_due_reference_is_aware_and_horizon_is_not_silently_extended() -> None:
    with pytest.raises(RecurrenceError, match="SCHEDULE_TIME_INVALID"):
        due_decision(_interval(), datetime(2026, 1, 1), _at("2026-01-01T00:00:00Z"))
    with pytest.raises(RecurrenceError, match="SCHEDULE_HORIZON_EXCEEDED"):
        due_decision(
            _daily("UTC", "23:59"), _at("2100-12-31T23:59:00Z"), _at("2100-12-31T23:59:00Z")
        )


def test_cross_midnight_rollback_counts_intervening_local_date() -> None:
    # Casey moved from+11 to+08 at2010-03-04T15Z: local March5
    # 02:00 rolled back to March4 23:00. Both endpoints below have March4
    # local dates, but the earlier March5 00:30 occurrence is already due.
    rule = _daily("Antarctica/Casey", "00:30")
    cursor = _at("2010-03-03T13:30:00Z")
    now = _at("2010-03-04T15:00:00Z")
    assert (
        cursor.astimezone(ZoneInfo(rule.timezone)).date()
        == now.astimezone(ZoneInfo(rule.timezone)).date()
    )
    result = due_decision(rule, cursor, now)
    assert result.latest_due_at == _at("2010-03-04T13:30:00Z")
    assert result.skipped_count == 2 and result.launch_at is None
    assert result.next_due_at == _at("2010-03-05T16:30:00Z")


def test_cross_midnight_rollback_handles_decreasing_local_date_endpoints() -> None:
    rule = _daily("Antarctica/Casey", "01:00")
    cursor, now = _at("2010-03-04T14:00:00Z"), _at("2010-03-04T15:00:00Z")
    assert (
        cursor.astimezone(ZoneInfo(rule.timezone)).date()
        > now.astimezone(ZoneInfo(rule.timezone)).date()
    )
    result = due_decision(rule, cursor, now)
    assert result.latest_due_at == cursor and result.skipped_count == 1
    assert result.launch_at is None and result.next_due_at == _at("2010-03-05T17:00:00Z")
