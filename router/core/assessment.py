"""Task distributions and explicit inline overrides."""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field

from .policy import dimensions, levels_max, profile


@dataclass
class Assessment:
    """dists: score dim -> {level(int): p}; choice dim -> {option: p}."""

    dists: dict
    source: str  # "systemone" | "heuristic", plus "+override"
    confidence: float
    bumped: bool = False
    details: dict = field(default_factory=dict)

    def expected(self, dim_id: str) -> float | None:
        d = self.dists.get(dim_id)
        if not d or not all(isinstance(k, int) for k in d):
            return None
        return round(sum(k * p for k, p in d.items()), 2)

    def top_choice(self, dim_id: str) -> str | None:
        d = self.dists.get(dim_id)
        if not d or all(isinstance(k, int) for k in d):
            return None
        return max(d, key=d.get)

    def to_dict(self, policy: dict | None = None) -> dict:
        out = asdict(self)
        out["dists"] = {k: {str(lv): p for lv, p in v.items()} for k, v in self.dists.items()}
        if policy:
            out["expected"] = {d["id"]: self.expected(d["id"]) for d in dimensions(policy, "score")
                               if d["id"] in self.dists}
            out["choices"] = {d["id"]: self.top_choice(d["id"]) for d in dimensions(policy, "choice")
                              if d["id"] in self.dists}
        return out


def point(value: float) -> dict:
    """A degenerate distribution; fractional values split between neighbours."""
    lo = math.floor(value)
    frac = round(value - lo, 6)
    return {lo: 1.0} if frac == 0 else {lo: round(1 - frac, 6), lo + 1: frac}


# --------------------------------------------------------------------------
# Inline overrides: @alias / @profile-id pins a profile, !alias / !dim=value pins dimensions

@dataclass
class Overrides:
    profile: str | None = None
    dims: dict = field(default_factory=dict)  # dim_id -> value
    tokens: list[str] = field(default_factory=list)


_TOKEN_RE = re.compile(r"(?<!\S)([@!][a-z][a-z0-9_-]*(?:=\d+(?:\.\d+)?)?)(?!\S)")


def parse_overrides(task: str, policy: dict) -> tuple[str, Overrides]:
    aliases = policy.get("aliases", {})
    score_dims = {d["id"]: d for d in dimensions(policy, "score")}
    ov = Overrides()

    def take(m: re.Match) -> str:
        tok = m.group(1)
        if tok.startswith("@"):
            target = aliases.get(tok) or (tok[1:] if profile(policy, tok[1:]) else None)
            if not target:
                return m.group(0)
            ov.profile = target
        elif tok in aliases:
            ov.dims.update(aliases[tok])
        elif "=" in tok:
            did, val = tok[1:].split("=", 1)
            if did not in score_dims or not 0 <= float(val) <= levels_max(score_dims[did]):
                return m.group(0)
            ov.dims[did] = float(val)
        else:
            return m.group(0)
        ov.tokens.append(tok)
        return ""

    cleaned = _TOKEN_RE.sub(take, task)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
    return cleaned, ov
