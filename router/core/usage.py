"""Quota observations are independent of assessment, pricing and scoring."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Iterable, Literal


@dataclass(frozen=True)
class UsageWindow:
    pool: str
    remaining_ratio: float
    reset_at: float | None = None  # UTC epoch seconds


@dataclass(frozen=True)
class UsageSnapshot:
    account_id: str
    source: str
    observed_at: float | None
    certainty: Literal["fresh", "stale", "unknown", "exhausted"]
    windows: tuple[UsageWindow, ...] = ()
    pool_id: str | None = None


@dataclass(frozen=True)
class PoolEligibility:
    pool_id: str
    accounts: tuple[str, ...]
    status: str
    remaining_ratio: float | None


@dataclass(frozen=True)
class Eligibility:
    status: str
    pools: tuple[PoolEligibility, ...]
    message: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _remaining(snapshot: UsageSnapshot, now: float | None) -> float | None:
    if snapshot.certainty not in ("fresh", "exhausted"):
        return None
    if not snapshot.windows:
        return 0.0 if snapshot.certainty == "exhausted" else None
    ratios = []
    for window in snapshot.windows:
        value = window.remaining_ratio
        if (type(value) not in (float, int) or not 0 <= value <= 1
                or (window.reset_at is not None and (
                    type(window.reset_at) not in (float, int) or not math.isfinite(window.reset_at)
                    or (now is not None and window.reset_at <= now)))):
            return None
        ratios.append(value)
    tightest = min(ratios)
    return None if snapshot.certainty == "exhausted" and tightest > 0 else tightest


def evaluate_eligibility(snapshots: Iterable[UsageSnapshot], *, now: float | None = None) -> Eligibility:
    """Compare distinct pools without summing aliases or selecting an executor."""
    groups: dict[str, list[UsageSnapshot]] = {}
    for snapshot in snapshots:
        groups.setdefault(snapshot.pool_id or snapshot.account_id, []).append(snapshot)
    pools = []
    for key, members in groups.items():
        # A confirmed observation of a shared pool also covers its aliases.
        known = [ratio for s in members if (ratio := _remaining(s, now)) is not None]
        remaining = min(known, default=None)
        status = "unknown" if remaining is None else "exhausted" if remaining == 0 else "eligible"
        accounts = tuple(dict.fromkeys(s.account_id for s in members))
        pools.append(PoolEligibility(key, accounts, status, remaining))
    pools.sort(key=lambda p: -(p.remaining_ratio if p.remaining_ratio is not None else -1))
    if pools and all(p.status == "exhausted" for p in pools):
        return Eligibility("exhausted", tuple(pools), "可用额度已全部确认耗尽，请重新选择账号或工具。")
    if any(p.status == "eligible" for p in pools):
        return Eligibility("eligible", tuple(pools))
    return Eligibility("unknown", tuple(pools), "暂时无法确认剩余额度，请检查用量来源。")
