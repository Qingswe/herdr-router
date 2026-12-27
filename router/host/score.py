"""Apply local CLI availability and preserve the legacy Decision payload."""

from __future__ import annotations

import shutil
from dataclasses import asdict, dataclass, field
from typing import Callable

from ..adapters import agents
from ..core import score
from ..core.assessment import Assessment
from ..core.policy import profile
from ..core.score import NoAgentAvailable, Ranked, penalty


@dataclass
class Decision:
    profile_id: str
    profile_label: str
    kind: str
    model: str | None
    effort: str | None
    args: list[str]
    prompt: str
    reason: str
    assessment: dict
    ranking: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def summary(self) -> str:
        return agents.describe(self.kind, self.model, self.effort)


def rank(a: Assessment, policy: dict, which: Callable[[str], str | None] = shutil.which,
         include_disabled: bool = False) -> list[Ranked]:
    return score.rank(a, policy, which, include_disabled)


def rank_at(policy: dict, at: dict[str, float], choice: dict | None = None,
            which: Callable[[str], str | None] = shutil.which) -> list[Ranked]:
    return score.rank_at(policy, at, choice, which)


def territory(policy: dict, x_id: str, y_id: str, choice: dict | None = None,
              which: Callable[[str], str | None] = shutil.which, steps: int = 48) -> dict:
    return score.territory(policy, x_id, y_id, choice, which, steps)


def decide(task: str, a: Assessment, policy: dict, *, pinned_profile: str | None = None,
           kind: str | None = None, model: str | None = None, effort: str | None = None,
           which: Callable[[str], str | None] = shutil.which) -> Decision:
    """Pick a profile.

    pinned_profile (from @alias or --profile) wins outright. kind restricts the
    ranking to that agent kind. model / effort patch whichever profile wins.
    """
    ranking = rank(a, policy, which, include_disabled=bool(pinned_profile))
    if pinned_profile:
        chosen = next((r for r in ranking if r.profile_id == pinned_profile), None)
        if chosen is None:
            raise NoAgentAvailable(f"unknown profile '{pinned_profile}'")
        if chosen.why_unavailable and chosen.why_unavailable != "disabled":
            raise NoAgentAvailable(f"{pinned_profile}: {chosen.why_unavailable}")
        reason = "explicitly pinned"
    else:
        pool = [r for r in ranking if r.available and (not kind or r.kind == kind)]
        if not pool:
            scope = f"kind '{kind}'" if kind else "any profile"
            raise NoAgentAvailable(f"no available profile for {scope}: " + "; ".join(
                f"{r.profile_id}: {r.why_unavailable}" for r in ranking if r.why_unavailable))
        chosen = pool[0]
        skipped = [r.profile_id for r in ranking[:ranking.index(chosen)] if not r.available]
        reason = f"lowest penalty {chosen.total}" + (f" (kind={kind})" if kind else "")
        if skipped:
            reason += f", skipped unavailable {', '.join(skipped)}"

    prof = profile(policy, chosen.profile_id)
    final_model = model or prof.get("model")
    final_effort = effort or prof.get("effort")
    return Decision(
        profile_id=prof["id"], profile_label=prof.get("label", prof["id"]),
        kind=prof["kind"], model=final_model, effort=final_effort,
        args=agents.build_args(prof["kind"], final_model, final_effort),
        prompt=prof.get("prompt_prefix", "") + task,
        reason=reason,
        assessment=a.to_dict(policy),
        ranking=[asdict(r) for r in ranking],
    )
