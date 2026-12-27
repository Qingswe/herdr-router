"""Transport-neutral, one-shot delivery. A policy cannot grant authorization."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field, replace
import re
import subprocess
from uuid import uuid4

from ..core.policy import EFFORTS, validate_dispatch


@dataclass(frozen=True)
class DispatchRequest:
    prompt: str
    cwd: str
    kind: str
    model: str | None = None
    effort: str | None = None
    args: tuple[str, ...] = ()
    authorized: bool = False
    task_id: str | None = None
    dispatch_id: str = field(default_factory=lambda: str(uuid4()))


@dataclass(frozen=True)
class DispatchResult:
    dispatch_id: str
    adapter: str
    authorization: str
    target_ref: dict = field(default_factory=dict)
    stage: str = "preflight"
    status: str = "ready"
    prompt_status: str = "not_sent"
    session_id: str | None = None
    recovery: str | None = None
    error: str | None = None
    repeated: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    def denied(self, code: str, recovery: str | None = None) -> DispatchResult:
        return replace(self, status="failed", error=code, recovery=recovery)

    def uncertain(self, code: str) -> DispatchResult:
        return replace(self, status="unknown", prompt_status="unknown", error=code,
                       recovery="Inspect the original target and dispatch ID. Do not resend.")

    def confirmed(self, **fields) -> DispatchResult:
        return replace(self, stage="complete", status="confirmed", prompt_status="confirmed", **fields)


class Adapter(ABC):
    name: str
    supports_model = True
    supports_effort = True

    def __init__(self, config: dict | None = None):
        self.config = {} if config is None else config

    def capabilities(self) -> dict:
        return {"adapter": self.name, "model": self.supports_model, "effort": self.supports_effort,
                "requires_authorization": True, "live_wait": False, "live_inspect": False}

    def preflight(self, request: DispatchRequest) -> DispatchResult:
        granted = request.authorized is True
        result = DispatchResult(request.dispatch_id, self.name, "explicit" if granted else "not_granted")
        if not granted:
            return result.denied("authorization_required", "Provide explicit per-request authorization.")
        settings = self.config if self.name == "herdr" else {"adapter": self.name, self.name: self.config}
        errors = validate_dispatch({"dispatch": settings})
        if errors:
            return result.denied("invalid_dispatch_config", errors[0][1])
        if not isinstance(request.kind, str) or not re.fullmatch(r"[a-z][a-z0-9_-]*", request.kind):
            return result.denied("invalid_agent")
        if not isinstance(request.prompt, str):
            return result.denied("invalid_prompt")
        if request.model is not None and (not isinstance(request.model, str)
                                          or not re.fullmatch(r"[\w.][\w.:\[\]=,/-]*", request.model)):
            return result.denied("invalid_model")
        if request.effort is not None and request.effort not in EFFORTS:
            return result.denied("invalid_effort")
        if request.effort and not self.supports_effort:
            return result.denied("unsupported_effort", "Select a profile without an effort override.")
        if request.model and not self.supports_model:
            return result.denied("unsupported_model", "Select a profile without a model override.")
        try:
            if not request.prompt.strip() or "\0" in request.prompt or len(request.prompt.encode()) > 65536:
                return result.denied("invalid_prompt")
            return self._resolve(request, result)
        except (OSError, ValueError, subprocess.SubprocessError):
            return result.denied("preflight_failed")

    def _resolve(self, request: DispatchRequest, result: DispatchResult) -> DispatchResult:
        return result

    def dispatch(self, request: DispatchRequest, *, before_send=None) -> DispatchResult:
        result = self.preflight(request)
        if result.status != "ready":
            return result
        if before_send is not None:
            before_send(result)
        return self._send(request, replace(result, stage="prompt"))

    @abstractmethod
    def _send(self, request: DispatchRequest, result: DispatchResult) -> DispatchResult:
        """Submit once. A missing delivery receipt must never trigger a second send."""

    def inspect(self, result: DispatchResult) -> DispatchResult:
        """Synchronous transports expose their last receipt, never a fabricated live state."""
        if result.adapter != self.name:
            raise ValueError("receipt belongs to another adapter")
        return result

    def wait(self, result: DispatchResult) -> DispatchResult:
        return self.inspect(result)
