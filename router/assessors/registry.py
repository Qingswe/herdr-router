"""Pluggable assessor registry.

Jev (`jev-1.13-free`) is the only selectable judge; the offline keyword rules
are the fallback when Jev is unavailable, slow or circuit-broken. Every judge
call is wrapped with a hard timeout, a per-endpoint circuit breaker and a TTL
cache. Additional assessors can be registered in Python for probing/extension;
they never replace Jev through policy.
"""

from __future__ import annotations

import copy
import json
import re
import threading
import time

from ..core.assessment import Assessment
from . import systemone
from .resilience import CircuitBreaker, TTLCache

JUDGE_MODEL = systemone.JUDGE_MODEL
JUDGE_NAME = "jev"
DEFAULT_TIMEOUT_S = 5.0
DEFAULT_CACHE_TTL_S = 60.0
DEFAULT_FAILURE_THRESHOLD = 3
DEFAULT_COOLDOWN_S = 30.0
PROBE_STATE = "probe: estimate the difficulty of renaming one variable"
_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


class Assessor:
    name: str = ""
    model: str | None = None
    primary = False
    offline = False

    def probe(self, policy: dict, *, live: bool = False, caller=None) -> dict:
        raise NotImplementedError


def _run_with_timeout(fn, timeout_s: float):
    """Run fn in a daemon thread; a stuck DNS/HTTP call cannot block the caller."""
    box: dict = {}
    done = threading.Event()

    def target():
        try:
            box["value"] = fn()
        except BaseException as exc:  # re-raised in the calling thread
            box["error"] = exc
        finally:
            done.set()

    threading.Thread(target=target, daemon=True, name="taskrouter-assessor").start()
    if not done.wait(timeout_s):
        raise TimeoutError("timeout")
    if "error" in box:
        raise box["error"]
    return box["value"]


class _JevState:
    def __init__(self, failure_threshold=DEFAULT_FAILURE_THRESHOLD, cooldown_s=DEFAULT_COOLDOWN_S):
        self.breaker = CircuitBreaker(failure_threshold, cooldown_s)
        self.cache = TTLCache(256)


class JevAssessor(Assessor):
    name = JUDGE_NAME
    model = JUDGE_MODEL
    primary = True

    def __init__(self):
        self._states: dict = {}
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self._states.clear()

    def _state(self, policy: dict) -> _JevState:
        be = policy.get("backend", {})
        key = (str(be.get("base_url", "")), be.get("failure_threshold", DEFAULT_FAILURE_THRESHOLD),
               float(be.get("circuit_cooldown_s", DEFAULT_COOLDOWN_S)))
        with self._lock:
            state = self._states.get(key)
            if state is None:
                state = self._states[key] = _JevState(key[1], key[2])
            return state

    def assess(self, state: str, policy: dict, *, caller=None, bypass_cache: bool = False) -> Assessment:
        be = policy.get("backend", {})
        slot = self._state(policy)
        ttl = float(be.get("cache_ttl_s", DEFAULT_CACHE_TTL_S))
        request = systemone.systemone_request(state, policy)
        key = json.dumps(request, sort_keys=True, ensure_ascii=False)
        if ttl > 0 and not bypass_cache:
            hit, cached = slot.cache.get(key, ttl=ttl)
            if hit:
                return copy.deepcopy(cached)
        if not slot.breaker.allow():
            raise systemone.SystemOneUnavailable(
                "circuit_open: assessor skipped after repeated failures; retry later")
        timeout_s = float(be.get("timeout_s", DEFAULT_TIMEOUT_S))
        fn = caller or systemone.call_systemone
        try:
            result = _run_with_timeout(lambda: fn(state, policy), timeout_s)
        except TimeoutError:
            slot.breaker.record_failure()
            raise systemone.SystemOneUnavailable("timeout") from None
        except systemone.SystemOneUnavailable:
            slot.breaker.record_failure()
            raise
        slot.breaker.record_success()
        # Cache a private copy and hand out copies: callers apply inline overrides in place.
        stored = copy.deepcopy(result)
        if ttl > 0:
            slot.cache.set(key, stored)
        return copy.deepcopy(stored)

    def probe(self, policy: dict, *, live: bool = False, caller=None) -> dict:
        be = policy.get("backend", {})
        slot = self._state(policy)
        base_url = be.get("base_url", "")
        configured = bool(be.get("enabled", True)) and isinstance(base_url, str) \
            and base_url.startswith(("http://", "https://"))
        out = {"name": self.name, "model": self.model, "primary": True, "offline": False,
               "configured": configured, "available": None if configured else False,
               "circuit": slot.breaker.snapshot(), "cache": slot.cache.stats()}
        if live and configured:
            started = time.perf_counter()
            try:
                result = self.assess(PROBE_STATE, policy, caller=caller, bypass_cache=True)
                out["live"] = {"ok": True, "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                               "source": result.source}
                out["available"] = True
            except systemone.SystemOneUnavailable as e:
                out["live"] = {"ok": False, "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                               "error": str(e) or "unavailable"}
                out["available"] = False
            out["circuit"] = slot.breaker.snapshot()
            out["cache"] = slot.cache.stats()
        elif live:
            out["live"] = {"ok": False, "latency_ms": 0.0, "error": "backend disabled or base_url invalid"}
        return out


class HeuristicAssessor(Assessor):
    """Offline keyword rules. Always available; used only as fallback."""

    name = "heuristic"
    model = None
    primary = False
    offline = True

    def probe(self, policy: dict, *, live: bool = False, caller=None) -> dict:
        return {"name": self.name, "model": None, "primary": False, "offline": True,
                "configured": True, "available": True, "circuit": None, "cache": None}


_ASSESSORS: dict[str, Assessor] = {JUDGE_NAME: JevAssessor(), "heuristic": HeuristicAssessor()}


def register_assessor(assessor: Assessor) -> None:
    """Register an extra assessor for probing. Jev remains the only judge policy can select."""
    if not isinstance(assessor, Assessor) or not isinstance(assessor.name, str) or not _NAME_RE.match(assessor.name):
        raise ValueError("assessor needs a lowercase name matching [a-z][a-z0-9_-]{0,31}")
    if assessor.name == JUDGE_NAME:
        raise ValueError("the jev judge cannot be replaced")
    _ASSESSORS[assessor.name] = assessor


def get_assessor(name: str) -> Assessor:
    return _ASSESSORS[name]


def list_assessors() -> list[dict]:
    return [{"name": a.name, "model": a.model, "primary": a.primary, "offline": a.offline}
            for a in _ASSESSORS.values()]


def assess_with_judge(state: str, policy: dict, *, caller=None) -> Assessment:
    """Run the fixed Jev judge through timeout, breaker and cache."""
    return _ASSESSORS[JUDGE_NAME].assess(state, policy, caller=caller)


def probe_assessors(policy: dict, *, live: bool = False, caller=None, names=None) -> list[dict]:
    selected = list(_ASSESSORS) if names is None else list(names)
    out = []
    for name in selected:
        if name not in _ASSESSORS:
            raise KeyError(name)
        out.append(_ASSESSORS[name].probe(policy, live=live, caller=caller))
    return out


def reset_assessor_state() -> None:
    for assessor in _ASSESSORS.values():
        if hasattr(assessor, "reset"):
            assessor.reset()
