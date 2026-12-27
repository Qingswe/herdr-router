"""Record a single dispatch attempt using the selected adapter or the legacy Herdr flow."""

from __future__ import annotations

from dataclasses import dataclass, replace
import re
import uuid

from ..adapters import agents, herdr, log, sessions, workspace as workspaces
from ..adapters.alma_herdr import AlmaHerdrAdapter
from ..adapters.base import Adapter, DispatchRequest, DispatchResult
from ..adapters.direct_cli import DirectCLIAdapter
from ..adapters.http_mcp import HttpMcpAdapter
from ..adapters.rex import RexAdapter
from ..adapters.usage_magpie import read_snapshots
from ..core.usage import evaluate_eligibility
from .score import Decision


@dataclass
class Dispatched:
    agent: str
    pane_id: str | None
    prompt_result: dict | None
    dispatch_id: str
    stage: str
    prompt_status: str
    session_id: str
    session_warning: str | None = None
    workspace: dict | None = None
    receipt: DispatchResult | None = None


_NAME_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_CONFIRM_STATES = ("working", "blocked")
_CONFIRM_TIMEOUT_MS = 15000
# Only the explicit pre-write rejection is certain. agent_not_found can also
# happen during the post-write activity wait if the agent exits quickly.
_NOT_SENT_ERRORS = {"agent_blocked"}


def dispatch(decision: Decision, *, target_pane: str | None, cwd: str,
             name: str | None = None, direction: str = "auto",
             start_timeout_ms: int = 60000, wait: bool = False,
             wait_timeout_ms: int | None = None, parent_id: str | None = None,
             phase: str = "task", task: str | None = None,
             handoff: dict | None = None, isolation: str | None = None,
             workspace_plan: dict | None = None, worktree_timeout_ms: int = 60000,
             adapter: Adapter | None = None, authorized: bool = False,
             task_id: str | None = None, dispatch_id: str | None = None) -> Dispatched:
    dispatch_id = dispatch_id or str(uuid.uuid4())
    stage, prompt_status, status = "prepare", "not_sent", "failed"
    pane_id, agent = None, name
    error = "unexpected_error"
    session_id, result, failure = None, None, None
    session_warning = None
    herdr_preflight = None
    active_workspace, workspace_pending = None, False
    record = {"event": "dispatch", "cwd": cwd, "decision": None,
              "parent_id": parent_id, "phase": phase}

    def checkpoint(*, delivery=None, required=True):
        nonlocal session_warning
        try:
            sessions.update(dispatch_id, stage=stage, status="in_progress",
                            prompt_status=prompt_status if delivery is None else delivery,
                            agent=agent, pane_id=pane_id)
        except sessions.SessionError as e:
            code = e.code if e.code == "session_store_busy" else "session_store_error"
            message = "could not persist dispatch checkpoint"
            if required:
                raise herdr.HerdrError(code, message) from None
            session_warning = session_warning or f"{code}: {message}"

    def save_workspace(metadata):
        nonlocal active_workspace, workspace_pending
        active_workspace, workspace_pending = dict(metadata), True
        try:
            sessions.set_workspace(dispatch_id, active_workspace)
        except sessions.SessionError as e:
            raise herdr.HerdrError(e.code, e.message) from None
        workspace_pending = False

    try:
        record["decision"] = decision.to_dict()
        if adapter is not None:
            if authorized is not True:
                raise herdr.HerdrError("authorization_required", "Explicit per-request authorization required")
            record["adapter"] = adapter.name
            record["decision"]["adapter"] = adapter.name
            record["decision"]["task_id"] = task_id
        if "\0" in decision.prompt:
            raise herdr.HerdrError("invalid_prompt", "prompt must not contain NUL")
        try:
            prompt_bytes = len(decision.prompt.encode("utf-8"))
        except UnicodeError:
            # This snapshot cannot be written to UTF-8 JSONL either. Keep one
            # safe terminal record without letting logging mask invalid_prompt.
            record["decision"] = None
            raise herdr.HerdrError("invalid_prompt", "prompt must contain valid UTF-8 text") from None
        try:
            if workspace_plan is None:
                parent_workspace = sessions.get(parent_id)["workspace"] if parent_id is not None else None
                workspace_plan = workspaces.inspect(cwd, isolation=isolation,
                                                     parent_workspace=parent_workspace,
                                                     timeout_ms=worktree_timeout_ms)
            active_workspace = workspace_plan["workspace"]
            sessions.create(dispatch_id, decision=record["decision"], cwd=cwd,
                            parent_id=parent_id, phase=phase, task=task, handoff=handoff,
                            workspace=active_workspace)
        except sessions.SessionError as e:
            raise herdr.HerdrError(e.code, e.message) from None
        except workspaces.WorkspaceError as e:
            active_workspace = e.workspace or active_workspace
            raise herdr.HerdrError(e.code, e.message) from None
        session_id = dispatch_id
        if prompt_bytes > 64 * 1024:
            raise herdr.HerdrError("prompt_too_large", "prompt exceeds 64 KiB of UTF-8 text")
        if workspace_plan["mode"] != "shared":
            stage = "workspace"
            checkpoint()
            try:
                prepared = workspaces.materialize(workspace_plan, dispatch_id, worktree_timeout_ms,
                                                  before_create=save_workspace)
            except workspaces.WorkspaceError as e:
                if e.workspace is not None:
                    active_workspace, workspace_pending = e.workspace, True
                raise herdr.HerdrError(e.code, e.message) from None
            save_workspace(prepared)
            cwd = prepared["cwd"]
            record["cwd"] = cwd
        if adapter is not None:
            request = DispatchRequest(prompt=decision.prompt, cwd=cwd, kind=decision.kind,
                                      model=decision.model, effort=decision.effort, args=tuple(decision.args),
                                      authorized=authorized, task_id=task_id, dispatch_id=dispatch_id)
            stage = "preflight"

            def before_send(ready):
                nonlocal stage, prompt_status
                if adapter.name == "direct_cli":
                    agents.prepare(decision.kind, decision.model, decision.effort)
                stage = "prompt"
                checkpoint(delivery="unknown")
                prompt_status = "unknown"

            if isinstance(adapter, HerdrAdapter):
                # This host already owns the session. Continue through the original
                # checkpoints below instead of opening a second Herdr dispatch.
                receipt = adapter.preflight(request)
                if receipt.status == "ready":
                    herdr_preflight = receipt
                    target_pane = target_pane or adapter.config.get("pane")
                    direction = adapter.config.get("direction", direction)
                    start_timeout_ms = adapter.config.get("agent_start_timeout_ms", start_timeout_ms)
            else:
                receipt = adapter.dispatch(request, before_send=before_send)
            if herdr_preflight is None:
                receipt = replace(receipt, session_id=session_id)
                record["receipt"] = receipt.to_dict()
                stage, prompt_status = receipt.stage, receipt.prompt_status
                # The legacy session schema tracks delivery uncertainty in prompt_status.
                status = "confirmed" if receipt.status == "confirmed" else "failed"
                error = receipt.error
                agent = decision.kind
                pane_id = receipt.target_ref.get("pane_id") or receipt.target_ref.get("block_id")
                result = Dispatched(agent, pane_id, None, dispatch_id, stage, prompt_status, session_id,
                                    workspace=active_workspace, receipt=receipt)
                return result
        stage = "prepare"
        try:
            agents.prepare(decision.kind, decision.model, decision.effort)
        except OSError:
            raise herdr.HerdrError("prepare_failed", "could not prepare agent launch files") from None

        stage = "resolve"
        checkpoint()
        if agent is None:
            base = (decision.model or decision.kind).split("/")[-1][:16]
            agent = herdr.unique_agent_name(f"r-{base}-{dispatch_id[:8]}")
        if not _NAME_RE.fullmatch(agent):
            raise herdr.HerdrError("invalid_agent_name", "agent name must match [a-z][a-z0-9_-]{0,31}")
        checkpoint()
        target = target_pane or herdr.current_pane_id()
        if direction == "auto":
            direction = herdr.auto_direction(target)

        stage = "split"
        checkpoint()
        pane_id = herdr.split(target, direction, cwd)
        stage = "start"
        checkpoint()
        herdr.agent_start(agent, decision.kind, pane_id, decision.args, start_timeout_ms)

        stage = "prompt"
        # Persist uncertainty before the write. If this fails, no prompt is sent
        # and the in-memory outcome remains not_sent.
        checkpoint(delivery="unknown")
        prompt_status = "unknown"
        try:
            prompt_result = herdr.agent_prompt(agent, decision.prompt, wait=True,
                                               until=_CONFIRM_STATES, timeout_ms=_CONFIRM_TIMEOUT_MS)
        except herdr.HerdrError as e:
            if e.code in _NOT_SENT_ERRORS or e.before_submission:
                prompt_status = "not_sent"
            if e.code != "agent_prompt_stalled":
                raise
            # The write may have succeeded. Observe once; never send the task again.
            prompt_result = herdr.agent_wait(agent, until=_CONFIRM_STATES,
                                             timeout_ms=_CONFIRM_TIMEOUT_MS)
        prompt_status = "confirmed"
        # No further send occurs. Try to persist confirmation, but a storage
        # failure must not change the delivery fact or skip the optional wait.
        stage = "wait" if wait else "prompt"
        checkpoint(required=False)
        if wait:
            # Herdr's default wait observes idle/done/blocked; "settled" is not a CLI state.
            prompt_result = herdr.agent_wait(agent, timeout_ms=wait_timeout_ms)
        stage, status, error = "complete", "confirmed", None
        result = Dispatched(agent=agent, pane_id=pane_id, prompt_result=prompt_result,
                            dispatch_id=dispatch_id, stage=stage, prompt_status=prompt_status,
                            session_id=session_id, session_warning=session_warning,
                            workspace=active_workspace)
        if herdr_preflight is not None:
            result.receipt = herdr_preflight.confirmed(session_id=session_id,
                                                       target_ref={"agent": agent, "pane_id": pane_id})
            record["receipt"] = result.receipt.to_dict()
        return result
    except BaseException as e:
        failure = e
        if getattr(e, "workspace", None) is not None:
            active_workspace, workspace_pending = e.workspace, True
        if isinstance(e, herdr.HerdrError):
            error = e.code
            pane_id = pane_id if pane_id is not None else e.pane_id
            agent = agent if agent is not None else e.agent
        elif isinstance(e, (KeyboardInterrupt, SystemExit)):
            error = "interrupted"
        e.pane_id, e.agent = pane_id, agent
        e.dispatch_id, e.stage, e.prompt_status = dispatch_id, stage, prompt_status
        e.session_id, e.session_warning = session_id, session_warning
        e.workspace = active_workspace
        raise
    finally:
        if session_id is not None:
            if workspace_pending:
                try:
                    sessions.set_workspace(session_id, active_workspace)
                except Exception:
                    session_warning = session_warning or "session_store_error: could not persist workspace state"
            try:
                sessions.update(session_id, stage=stage, status=status, prompt_status=prompt_status,
                                agent=agent, pane_id=pane_id, error=error)
            except Exception as e:
                code = ("session_store_busy" if isinstance(e, sessions.SessionError)
                        and e.code == "session_store_busy" else "session_store_error")
                session_warning = session_warning or f"{code}: could not persist terminal dispatch snapshot"
            record["session_id"] = session_id
        if result is not None:
            result.session_warning = session_warning
        if failure is not None:
            failure.session_warning = session_warning
        if session_warning is not None:
            record["session_warning"] = session_warning
        if active_workspace is not None:
            record["workspace"] = active_workspace
        record.update(agent=agent, pane_id=pane_id, dispatch_id=dispatch_id,
                      stage=stage, prompt_status=prompt_status, status=status)
        if error is not None:
            record["error"] = error
        try:
            log.append(record)
        except (OSError, UnicodeError):
            pass  # logging is best effort, including during an interrupted RPC


class HerdrAdapter(Adapter):
    """Expose the original checkpointed Herdr flow through the same component API."""

    name = "herdr"

    def _resolve(self, request, result):
        if not herdr.inside_herdr():
            return result.denied("not_in_herdr")
        return replace(result, target_ref={"agent": request.kind, "cwd": request.cwd})

    def _send(self, request, result):
        decision = Decision(request.kind, request.kind, request.kind, request.model, request.effort,
                            list(request.args), request.prompt, "", {})
        try:
            sent = dispatch(decision, target_pane=self.config.get("pane"), cwd=request.cwd,
                            direction=self.config.get("direction", "auto"),
                            start_timeout_ms=self.config.get("agent_start_timeout_ms", 60000),
                            dispatch_id=request.dispatch_id)
        except herdr.HerdrError as exc:
            receipt = replace(result, stage=exc.stage, session_id=exc.session_id,
                              prompt_status=exc.prompt_status,
                              target_ref={"pane_id": exc.pane_id, "agent": exc.agent})
            if exc.prompt_status == "unknown":
                return receipt.uncertain(exc.code)
            return receipt.denied(exc.code)
        return result.confirmed(session_id=sent.session_id,
                                target_ref={"agent": sent.agent, "pane_id": sent.pane_id})


_ADAPTERS = {cls.name: cls for cls in (HerdrAdapter, DirectCLIAdapter, AlmaHerdrAdapter,
                                       RexAdapter, HttpMcpAdapter)}


def get_adapter(settings: dict) -> Adapter:
    name = settings.get("adapter", "herdr")
    if name not in _ADAPTERS:
        raise ValueError("unsupported dispatch adapter")
    return _ADAPTERS[name](settings if name == "herdr" else settings.get(name, {}))


def usage_status(path=None, account_id=None):
    snapshots = read_snapshots(path)
    if account_id is not None:
        pools = {s.pool_id or s.account_id for s in snapshots if s.account_id == account_id}
        snapshots = [s for s in snapshots if (s.pool_id or s.account_id) in pools]
    return evaluate_eligibility(snapshots)


def check_usage(settings: dict) -> None:
    # Unconfigured policies retain their original behavior. Never try another account.
    if "usage" in settings:
        cfg = settings["usage"]
        eligibility = usage_status(cfg.get("path"), cfg["account_id"])
        if eligibility.status != "eligible":
            exc = herdr.HerdrError("usage_" + eligibility.status, eligibility.message)
            exc.stage, exc.prompt_status = "eligibility", "not_sent"
            raise exc
