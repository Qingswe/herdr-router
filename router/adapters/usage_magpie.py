"""Read local Magpie quota files. No API calls, credential reads or disk cache."""

from __future__ import annotations

import json
import math
import threading
import time
from concurrent.futures import Future
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from ..core.usage import UsageSnapshot, UsageWindow

_MAX_BYTES = 2 * 1024 * 1024
_UNKNOWN = UsageSnapshot("", "magpie", None, "unknown")


def _timestamp(value) -> float:
    if isinstance(value, str):
        date = datetime.fromisoformat(value)
        if date.tzinfo is None:
            raise ValueError("timestamp needs a timezone")
        return date.timestamp()
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("invalid timestamp")
    return value / 1000 if value >= 1e12 else value


def _window(row: dict, default_pool: str) -> UsageWindow:
    if not isinstance(row, dict):
        raise ValueError("invalid quota window")
    pool = row.get("pool", default_pool)
    if not isinstance(pool, str) or not pool:
        raise ValueError("invalid pool")
    value = row.get("remaining_ratio", row.get("remainingRatio"))
    if value is None:
        percent = row.get("remaining_percent", row.get("remainingPercent"))
        if type(percent) in (int, float):
            value = percent / 100
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise ValueError("invalid remaining ratio")
    reset = row.get("reset_at", row.get("resetAt"))
    return UsageWindow(pool, value, _timestamp(reset) if reset is not None else None)


def _snapshot(row, observed, now, max_age_s):
    if not isinstance(row, dict):
        return _UNKNOWN
    account = row.get("account_id", row.get("accountId"))
    if not isinstance(account, str) or not account.strip():
        return _UNKNOWN
    pool = row.get("pool_id", row.get("poolId", account))
    if not isinstance(pool, str) or not pool:
        return UsageSnapshot(account, "magpie", None, "unknown")
    try:
        at = _timestamp(row.get("observed_at", row.get("observedAt", observed)))
        raw = row.get("windows", [])
        if isinstance(raw, dict):
            raw = [dict(v, pool=k) if isinstance(v, dict) else None for k, v in raw.items()]
        if not isinstance(raw, list):
            raise ValueError("invalid windows")
        windows = tuple(_window(w, pool) for w in raw)
        certainty = row.get("certainty", "fresh")
        if (row.get("error") or row.get("ok", True) is not True
                or certainty not in ("fresh", "stale", "exhausted") or at > now + 60):
            certainty = "unknown"
        elif now - at > max_age_s or any(w.reset_at is not None and w.reset_at <= now for w in windows):
            certainty = "stale"
        elif certainty != "stale":
            if not windows:
                certainty = "exhausted" if certainty == "exhausted" else "unknown"
            elif min(w.remaining_ratio for w in windows) == 0:
                certainty = "exhausted"
            elif certainty == "exhausted":
                certainty = "unknown"  # contradictory evidence
        return UsageSnapshot(account, "magpie", at, certainty, windows, pool)
    except (ValueError, TypeError, OSError, OverflowError):
        return UsageSnapshot(account, "magpie", None, "unknown", (), pool)


def parse_snapshots(data, *, now: float, max_age_s: float = 300, modified_at=None) -> tuple[UsageSnapshot, ...]:
    observed, source_stale = modified_at, False
    if isinstance(data, dict):
        observed = data.get("observed_at", data.get("observedAt", modified_at))
        if "account_id" in data or "accountId" in data:
            data = [data]
        else:
            state = data.get("certainty", "fresh")
            if data.get("error") or data.get("ok", True) is not True or state not in ("fresh", "stale"):
                return (_UNKNOWN,)
            source_stale = state == "stale"
            data = data.get("accounts", data.get("quotas", data.get("snapshots")))
    if isinstance(data, dict):
        data = [dict(v, account_id=k) if isinstance(v, dict) else None for k, v in data.items()]
    if not isinstance(data, list) or not data:
        return (_UNKNOWN,)
    if source_stale:
        data = [dict(row, certainty="stale") if isinstance(row, dict) else row for row in data]
    return tuple(_snapshot(row, observed, now, max_age_s) for row in data)


def _load(path: Path):
    if path.is_dir():
        path = path / "quotas.json"
    with path.open("rb") as stream:
        content = stream.read(_MAX_BYTES + 1)
        if len(content) > _MAX_BYTES:
            raise ValueError("oversized snapshot")
        modified = path.stat().st_mtime
    return json.loads(content), modified


class MagpieUsage:
    """One in-flight read per source. A stuck filesystem cannot block the caller."""

    def __init__(self, path: str | Path | None = None, *, timeout_s: float = 0.5,
                 cache_ttl_s: float = 15, max_age_s: float = 300):
        self.path = Path(path).expanduser() if path else Path.home() / ".config/magpie/quotas.json"
        self.timeout_s, self.cache_ttl_s, self.max_age_s = timeout_s, cache_ttl_s, max_age_s
        self._lock = threading.Lock()
        self._pending = None
        self._expires = 0.0

    def _read(self, future):
        try:
            payload = _load(self.path)
        except Exception:
            payload = (None, None)
        with self._lock:
            self._expires = time.monotonic() + self.cache_ttl_s
            future.set_result(payload)

    def read(self) -> tuple[UsageSnapshot, ...]:
        with self._lock:
            future = self._pending
            if future is None or (future.done() and time.monotonic() >= self._expires):
                future = self._pending = Future()
                threading.Thread(target=self._read, args=(future,), daemon=True).start()
        try:
            data, modified = future.result(timeout=self.timeout_s)
        except TimeoutError:
            return (_UNKNOWN,)
        # Re-evaluate freshness and reset boundaries even on a cache hit.
        return parse_snapshots(data, now=time.time(), max_age_s=self.max_age_s, modified_at=modified)


@lru_cache(maxsize=8)
def _reader(path: Path, **options) -> MagpieUsage:
    return MagpieUsage(path, **options)


def read_snapshots(path: str | Path | None = None, **options) -> tuple[UsageSnapshot, ...]:
    try:
        source = Path(path).expanduser().absolute() if path else Path.home() / ".config/magpie/quotas.json"
        return _reader(source, **options).read()
    except (OSError, RuntimeError, ValueError):
        return (_UNKNOWN,)
