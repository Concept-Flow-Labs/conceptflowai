"""Bounded, timezone-explicit calendar schedules and default misfire decisions.

UTC occurrence instants in 1970..2100 are supported. Calendar rules skip missing
local times/dates and use only the earlier fold. Intervals measure elapsed UTC
minutes from their anchor. No local/server timezone is inferred.

Missed interval counts use exact arithmetic. Calendar counting examines only
candidate dates inside the fixed horizon (at most 47,849 dates including local
boundary dates), never an unbounded minute-by-minute backlog. A caller persists
one summarized missed count and at most one latest occurrence; this module does
not create runs, acquire leases, decide overlap or mutate durable cursors.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, RootModel, StrictInt, field_validator

MIN_INSTANT = datetime(1970, 1, 1, tzinfo=UTC)
END_INSTANT = datetime(2101, 1, 1, tzinfo=UTC)
MAX_INTERVAL_MINUTES = 525_600
MAX_OCCURRENCES = 20
MAX_GRACE_SECONDS = 900
_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")
_ZONE = re.compile(r"[A-Za-z0-9._+-]+(?:/[A-Za-z0-9._+-]+)*\Z")


class RecurrenceError(ValueError):
    """Classified scheduling failure without private rule or input details."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    timezone: str = Field(strict=True, min_length=1, max_length=100)

    @field_validator("timezone")
    @classmethod
    def explicit_zone(cls, value: str) -> str:
        if (
            _ZONE.fullmatch(value) is None
            or value in {"localtime", "posixrules"}
            or value.startswith(("posix/", "right/"))
            or any(part in {".", ".."} for part in value.split("/"))
        ):
            raise ValueError("Choose an explicit IANA timezone")
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Choose an available IANA timezone") from None
        return value


class _Interval(_Rule):
    kind: Literal["interval"]
    interval_minutes: int = Field(strict=True, ge=5, le=MAX_INTERVAL_MINUTES)
    anchor: datetime

    @field_validator("anchor", mode="before")
    @classmethod
    def anchor_value(cls, value: object) -> datetime:
        if isinstance(value, str) and len(value) <= 64:
            try:
                value = datetime.fromisoformat(value)
            except ValueError:
                raise ValueError("Use an aware UTC anchor") from None
        if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
            raise ValueError("Use an aware UTC anchor")
        result = value.astimezone(UTC)
        if not MIN_INSTANT <= result < END_INSTANT:
            raise ValueError("The anchor must be in 1970..2100 UTC")
        return result


class _Calendar(_Rule):
    local_time: str = Field(strict=True)

    @field_validator("local_time")
    @classmethod
    def clock_time(cls, value: str) -> str:
        if _TIME.fullmatch(value) is None:
            raise ValueError("Use a local time in HH:MM form")
        return value


class _Daily(_Calendar):
    kind: Literal["daily"]


class _Weekly(_Calendar):
    kind: Literal["weekly"]
    weekdays: tuple[StrictInt, ...] = Field(min_length=1, max_length=7)

    @field_validator("weekdays", mode="before")
    @classmethod
    def ordered_weekdays(cls, value: object) -> object:
        if not isinstance(value, list | tuple):
            raise ValueError("Choose weekday numbers 0 (Monday)..6 (Sunday)")
        return value

    @field_validator("weekdays")
    @classmethod
    def valid_weekdays(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        if any(day < 0 or day > 6 for day in value) or len(set(value)) != len(value):
            raise ValueError("Choose unique weekday numbers 0 (Monday)..6 (Sunday)")
        return tuple(sorted(value))


class _Monthly(_Calendar):
    kind: Literal["monthly"]
    day_of_month: int = Field(strict=True, ge=1, le=31)


_RuleValue = Annotated[_Interval | _Daily | _Weekly | _Monthly, Field(discriminator="kind")]


class Recurrence(RootModel[_RuleValue]):
    """Strict discriminated JSON object; serialization contains only its fields.

    Weekly weekday numbers follow datetime.weekday():0Monday through6Sunday.
    Monthly dates absent from a month are skipped, never clamped to month-end.
    """

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    @property
    def kind(self) -> Literal["interval", "daily", "weekly", "monthly"]:
        return self.root.kind

    @property
    def timezone(self) -> str:
        return self.root.timezone


@dataclass(frozen=True)
class DueDecision:
    latest_due_at: datetime | None
    next_due_at: datetime
    skipped_count: int
    launch_at: datetime | None


def _instant(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise RecurrenceError("SCHEDULE_TIME_INVALID")
    result = value.astimezone(UTC)
    if not MIN_INSTANT <= result < END_INSTANT:
        raise RecurrenceError("SCHEDULE_HORIZON_EXCEEDED")
    return result


def _horizon(value: datetime) -> datetime:
    if not MIN_INSTANT <= value < END_INSTANT:
        raise RecurrenceError("SCHEDULE_HORIZON_EXCEEDED")
    return value


def _local_instant(day: date, rule: _Calendar) -> datetime | None:
    naive = datetime.combine(day, time.fromisoformat(rule.local_time))
    zone = ZoneInfo(rule.timezone)
    # A UTC roundtrip distinguishes a missing local time from an ambiguous one;
    # attaching tzinfo alone silently manufactures an instant inside a gap.
    candidate = naive.replace(tzinfo=zone, fold=0).astimezone(UTC)
    if candidate.astimezone(zone).replace(tzinfo=None) != naive:
        return None
    return candidate


def _candidate_dates(rule: _Calendar, start: date, end: date) -> Iterator[date]:
    if isinstance(rule, _Monthly):
        first = start.year * 12 + start.month - 1
        last = end.year * 12 + end.month - 1
        for month_index in range(first, last + 1):
            year, month = divmod(month_index, 12)
            try:
                candidate = date(year, month + 1, rule.day_of_month)
            except ValueError:  # No February 31 or implicit month-end clamp.
                continue
            if start <= candidate <= end:
                yield candidate
        return
    current = start
    while current <= end:
        if isinstance(rule, _Weekly):
            jump = min((day - current.weekday()) % 7 for day in rule.weekdays)
            current += timedelta(days=jump)
            if current > end:
                return
        yield current
        current += timedelta(days=1)


def next_occurrences(rule: Recurrence, after: datetime, count: int = 3) -> tuple[datetime, ...]:
    """Return exactly count UTC instants strictly after an aware reference."""
    if (
        not isinstance(rule, Recurrence)
        or type(count) is not int
        or not 1 <= count <= MAX_OCCURRENCES
    ):
        raise RecurrenceError("SCHEDULE_ARGUMENT_INVALID")
    reference = _instant(after)
    value = rule.root
    if isinstance(value, _Interval):
        step = timedelta(minutes=value.interval_minutes)
        ordinal = max(0, (reference - value.anchor) // step + 1)
        first = value.anchor + ordinal * step
        return tuple(_horizon(first + index * step) for index in range(count))
    start = reference.astimezone(ZoneInfo(value.timezone)).date()
    # Extreme offset zones can have a local 2101 date whose UTC instant is still
    # in 2100. The supported horizon is explicitly an instant/UTC boundary.
    end = date(2101, 1, 2)
    results: list[datetime] = []
    for day in _candidate_dates(value, start, end):
        candidate = _local_instant(day, value)
        if candidate is not None and candidate > reference:
            _horizon(candidate)
            results.append(candidate)
            if len(results) == count:
                return tuple(results)
    raise RecurrenceError("SCHEDULE_HORIZON_EXCEEDED")


def _valid_cursor(rule: _Rule, cursor: datetime) -> bool:
    if isinstance(rule, _Interval):
        return cursor >= rule.anchor and (cursor - rule.anchor) % timedelta(
            minutes=rule.interval_minutes
        ) == timedelta(0)
    if not isinstance(rule, _Calendar):
        return False
    local = cursor.astimezone(ZoneInfo(rule.timezone))
    if isinstance(rule, _Weekly) and local.weekday() not in rule.weekdays:
        return False
    if isinstance(rule, _Monthly) and local.day != rule.day_of_month:
        return False
    return _local_instant(local.date(), rule) == cursor


def due_decision(
    rule: Recurrence,
    next_due_at: datetime,
    now: datetime,
    grace_seconds: int = MAX_GRACE_SECONDS,
) -> DueDecision:
    """Skip stale slots, launching at most the latest slot within the grace.

    next_due_at must be an actual occurrence previously returned for this rule.
    The caller atomically advances it with occurrence/run/outbox acceptance.
    """
    if (
        not isinstance(rule, Recurrence)
        or type(grace_seconds) is not int
        or not 0 <= grace_seconds <= MAX_GRACE_SECONDS
    ):
        raise RecurrenceError("SCHEDULE_ARGUMENT_INVALID")
    cursor, reference = _instant(next_due_at), _instant(now)
    value = rule.root
    if not _valid_cursor(value, cursor):
        raise RecurrenceError("SCHEDULE_CURSOR_INVALID")
    if cursor > reference:
        return DueDecision(None, cursor, 0, None)
    if isinstance(value, _Interval):
        step = timedelta(minutes=value.interval_minutes)
        due_count = (reference - cursor) // step + 1
        latest = cursor + (due_count - 1) * step
        following = _horizon(latest + step)
    else:
        due_count = 0
        latest = cursor
        # An offset rollback across midnight can temporarily decrease the local
        # date. UTC endpoints plus one day cover every legal timezone offset,
        # including an intervening local date absent from both local endpoints.
        for day in _candidate_dates(
            value, (cursor - timedelta(days=1)).date(), (reference + timedelta(days=1)).date()
        ):
            candidate = _local_instant(day, value)
            if candidate is not None and cursor <= candidate <= reference:
                due_count += 1
                latest = candidate
        following = next_occurrences(rule, reference, 1)[0]
    launch = latest if reference - latest <= timedelta(seconds=grace_seconds) else None
    return DueDecision(latest, following, due_count - int(launch is not None), launch)
