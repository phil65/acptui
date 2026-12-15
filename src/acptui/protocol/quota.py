"""**Unstable** ACP quota status: the connection's snapshot and how it reads as text.

An agent with the ``quota`` capability answers ``quota/status`` with a snapshot of its
quota pools and sends ``quota/status_update`` with a full new snapshot when it changes.
A prompt that hits a limit fails with ``-32003`` (Quota exceeded), whose data names the
pool, the meter and the reset time. Quota belongs to the connection, not to a session.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
import re
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

from aclientp.schema.v2 import QuotaExceededErrorData
from aclientp.schema.v2.base import is_set
from pydantic import MISSING, ValidationError


if TYPE_CHECKING:
    from collections.abc import Sequence

    from aclientp.schema.v2 import QuotaMeter, QuotaPool


type PoolState = Literal["available", "exhausted", "unavailable"]
type MeterLevel = Literal["ok", "warning", "exceeded", "unknown"]

WARNING_PERCENT = 80.0
"""Without a ``status`` from the agent, a meter from this percentage on is a warning."""

CURRENCY_SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥"}

_DURATION = re.compile(
    r"P(?:(?P<Y>\d+(?:\.\d+)?)Y)?(?:(?P<Mo>\d+(?:\.\d+)?)M)?(?:(?P<W>\d+(?:\.\d+)?)W)?"
    r"(?:(?P<D>\d+(?:\.\d+)?)D)?"
    r"(?:T(?:(?P<H>\d+(?:\.\d+)?)H)?(?:(?P<Mi>\d+(?:\.\d+)?)M)?(?:(?P<S>\d+(?:\.\d+)?)S)?)?"
)
_LEVELS: dict[str, MeterLevel] = {"ok": "ok", "warning": "warning", "exceeded": "exceeded"}
_DURATION_UNITS = {"Y": "y", "Mo": "mo", "W": "w", "D": "d", "H": "h", "Mi": "min", "S": "s"}


@dataclass
class QuotaState:
    """The quota snapshot of one connection: each snapshot replaces the previous one."""

    pools: list[QuotaPool] = field(default_factory=list)
    received_at: datetime | None = None
    """When the snapshot arrived (``None``: none yet, quota unknown)."""

    def replace(self, pools: Sequence[QuotaPool], now: datetime | None = None) -> None:
        """Take a new snapshot (``quota/status`` result or ``quota/status_update``)."""
        self.pools = list(pools)
        self.received_at = now or datetime.now(UTC)

    def find(
        self, pool_id: str | None, meter_id: str | None
    ) -> tuple[QuotaPool | None, QuotaMeter | None]:
        """The pool and meter with these ids, as far as the snapshot has them."""
        pool = next((p for p in self.pools if p.pool_id == pool_id), None)
        if pool is None or meter_id is None:
            return pool, None
        return pool, next((m for m in pool.meters if m.meter_id == meter_id), None)


def _opt[T](value: T | MISSING | None) -> T | None:
    """An optional v2 field: ``None`` when omitted or null."""
    return value if is_set(value) else None


def pool_state(pool: QuotaPool) -> PoolState | None:
    """Whether the pool can be used; unknown values count as ``unavailable``."""
    match _opt(pool.state):
        case None:
            return None
        case "available":
            return "available"
        case "exhausted":
            return "exhausted"
        case _:
            return "unavailable"


def meter_level(meter: QuotaMeter) -> MeterLevel | None:
    """How close the meter is to its limit: the agent's ``status``, else from the percentage."""
    if (status := _opt(meter.status)) is not None:
        return _LEVELS.get(status, "unknown")
    percent = _opt(meter.used_percent)
    if percent is None:
        return None
    if percent >= 100:  # noqa: PLR2004
        return "exceeded"
    return "warning" if percent >= WARNING_PERCENT else "ok"


def pool_name(pool: QuotaPool) -> str:
    """The pool's label, else its id."""
    return _opt(pool.label) or pool.pool_id


def pool_url(pool: QuotaPool) -> str | None:
    """The page where the user sees or manages this pool, if it is a web link.

    The URL is the agent's content: only ``http(s)`` with a host is passed on (anything
    else is dropped), and it is opened only when the user asks for it.
    """
    url = _opt(pool.url)
    if not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    return url if parts.scheme in {"http", "https"} and parts.netloc else None


def meter_name(meter: QuotaMeter) -> str:
    """The meter's label, else its id."""
    return _opt(meter.label) or meter.meter_id


def window_label(window: str) -> str:
    """An ISO 8601 duration, short: ``PT5H`` -> ``5h``, ``P7D`` -> ``7d``, ``P1M`` -> ``1mo``."""
    match = _DURATION.fullmatch(window.strip().upper())
    if match is None or not any(match.groupdict().values()):
        return window
    return "".join(
        f"{value.removesuffix('.0')}{_DURATION_UNITS[name]}"
        for name, value in match.groupdict().items()
        if value is not None
    )


def _number(value: float, decimals: int = 2) -> str:
    if value == int(value):
        return f"{int(value):,}"
    return f"{value:,.{decimals}f}".rstrip("0").rstrip(".")


def format_amount(value: float, unit: str | None) -> str:
    """An amount in its unit: money for currency codes, ``1,234 requests``, a plain number."""
    if unit is not None and len(unit) == 3 and unit.isalpha() and unit.isupper():  # noqa: PLR2004
        money = f"{value:,.2f}"
        symbol = CURRENCY_SYMBOLS.get(unit)
        return f"{symbol}{money}" if symbol else f"{money} {unit}"
    return f"{_number(value)} {unit}" if unit else _number(value)


def parse_time(text: str | None) -> datetime | None:
    """An RFC 3339 timestamp (``None`` if missing or invalid)."""
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def format_duration(seconds: float) -> str:
    """A rough duration: ``45s``, ``13m``, ``2h 13m``, ``3d 4h``."""
    seconds = max(0, int(seconds))
    days, rest = divmod(seconds, 86_400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days}d {hours}h" if hours and days < 7 else f"{days}d"  # noqa: PLR2004
    if hours:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    return f"{minutes}m" if minutes else f"{seconds}s"


def format_reset(resets_at: str, now: datetime | None = None) -> str:
    """When a window resets, in local time: ``resets 18:00 (in 2h 13m)``.

    Today shows the time, this week the weekday and time, later the date.
    """
    when = parse_time(resets_at)
    if when is None:
        return f"resets {resets_at}"
    now = now or datetime.now(UTC).astimezone()
    local = when.astimezone(now.tzinfo)
    delta = (when - now).total_seconds()
    if local.date() == now.astimezone(now.tzinfo).date():
        at = f"{local:%H:%M}"
    elif 0 < delta < 6 * 86_400:
        at = f"{local:%a %H:%M}"
    else:
        at = f"{local:%Y-%m-%d}"
    if delta <= 0:
        return f"reset at {at}"
    return f"resets {at} (in {format_duration(delta)})"


def meter_values(meter: QuotaMeter) -> str:
    """What the meter reports: ``42% used``, ``$12.40 of $50.00``, ``300 credits left``.

    Values the agent did not report are left out (never shown as zero).
    """
    unit = _opt(meter.unit)
    used, limit, remaining = _opt(meter.used), _opt(meter.limit), _opt(meter.remaining)
    parts: list[str] = []
    if (percent := _opt(meter.used_percent)) is not None:
        parts.append(f"{_number(percent, 1)}% used")
    if used is not None and limit is not None:
        parts.append(f"{format_amount(used, unit)} of {format_amount(limit, unit)}")
    elif used is not None:
        parts.append(f"{format_amount(used, unit)} used")
    elif limit is not None:
        parts.append(f"limit {format_amount(limit, unit)}")
    if remaining is not None:
        parts.append(f"{format_amount(remaining, unit)} left")
    return " · ".join(parts)


@dataclass(frozen=True)
class Indicator:
    """The compact quota summary of the status line."""

    text: str
    level: MeterLevel | None


def indicator(state: QuotaState) -> Indicator | None:
    """The status line's summary: an exhausted pool, else the most-used meter.

    The meter is named by its window (``5h 42%``), else its label. ``None`` when there
    is nothing to show (no snapshot, no pools, no values).
    """
    for pool in state.pools:
        if pool_state(pool) == "exhausted":
            return Indicator(f"{pool_name(pool)} exhausted", "exceeded")
    meters = [m for pool in state.pools for m in pool.meters]
    with_percent = [m for m in meters if _opt(m.used_percent) is not None]
    if with_percent:
        meter = max(with_percent, key=lambda m: _opt(m.used_percent) or 0.0)
        window = _opt(meter.window)
        name = window_label(window) if window else meter_name(meter)
        return Indicator(
            f"{name} {_number(_opt(meter.used_percent) or 0.0, 0)}%", meter_level(meter)
        )
    for meter in meters:
        if (remaining := _opt(meter.remaining)) is not None:
            amount = format_amount(remaining, _opt(meter.unit))
            return Indicator(f"{meter_name(meter)} {amount} left", meter_level(meter))
    return None


def quota_error_data(data: object) -> QuotaExceededErrorData | None:
    """The data of a ``-32003`` error, parsed (wire dict) or as aclientp parsed it."""
    if isinstance(data, QuotaExceededErrorData):
        return data
    if isinstance(data, dict):
        try:
            return QuotaExceededErrorData.model_validate(data)
        except ValidationError:
            return None
    return None


def quota_error_detail(
    message: str, data: object, state: QuotaState | None = None, now: datetime | None = None
) -> str:
    """A ``-32003`` error for the user: the message, the limit and when it resets.

    The limit is named by the snapshot's labels when it has the pool and meter, else
    by their ids: ``Plan usage: 5-hour limit · resets 18:00 (in 2h 13m)``. A pool with
    a usage page adds its link as a last line.
    """
    parsed = quota_error_data(data)
    if parsed is None:
        return message
    pool_id, meter_id = _opt(parsed.pool_id), _opt(parsed.meter_id)
    pool, meter = state.find(pool_id, meter_id) if state is not None else (None, None)
    where = [
        pool_name(pool) if pool is not None else pool_id,
        meter_name(meter) if meter is not None else meter_id,
    ]
    limit = ": ".join(part for part in where if part)
    resets_at = _opt(parsed.resets_at) or (_opt(meter.resets_at) if meter is not None else None)
    reset = format_reset(resets_at, now) if resets_at else ""
    detail = " · ".join(part for part in (limit, reset) if part)
    url = pool_url(pool) if pool is not None else None
    return "\n".join(part for part in (message, detail, url) if part)
