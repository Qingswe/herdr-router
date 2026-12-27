"""System One probability requests and response normalization for Jev and Kev."""

from __future__ import annotations

import json
import os
import ssl
import urllib.error
import urllib.request

from .. import __version__
from ..core.assessment import Assessment
from ..core.policy import dimensions


JUDGE_MODEL = "jev-1.13-free"


class SystemOneUnavailable(Exception):
    pass


def systemone_request(state: str, policy: dict) -> dict:
    questions = {}
    for d in dimensions(policy):
        q = {"type": d["type"], "instructions": d["instructions"]}
        q["criteria"] = d["levels"] if d["type"] == "score" else d["options"]
        questions[d["id"]] = q
    # The judge model is fixed; a policy field cannot swap it.
    return {"state": state, "model": JUDGE_MODEL, "questions": questions}


def parse_systemone(resp: dict, policy: dict) -> Assessment:
    answers = resp.get("answers")
    if not isinstance(answers, dict):
        raise SystemOneUnavailable("unexpected response shape: no answers")
    dists, confs = {}, []
    for d in dimensions(policy):
        a = answers.get(d["id"])
        probs = (a or {}).get("probabilities")
        if not isinstance(probs, dict):
            continue
        try:
            if d["type"] == "score":
                dist = {int(float(k)): float(v) for k, v in probs.items()}
            else:
                dist = {k: float(v) for k, v in probs.items() if k in d["options"]}
        except (TypeError, ValueError):
            continue
        total = sum(dist.values())
        if total <= 0:
            continue
        dists[d["id"]] = {k: round(v / total, 4) for k, v in dist.items()}
        if _is_num(a.get("confidence")):
            confs.append(float(a["confidence"]))
    if not dists:
        raise SystemOneUnavailable("unexpected response shape: no usable answers")
    return Assessment(dists=dists, source="systemone", confidence=round(min(confs, default=0.0), 2),
                      details={"latency_ms": resp.get("latency_ms"), "usage": resp.get("usage")})


def _ssl_context() -> ssl.SSLContext:
    """python.org builds ship without CA roots; fall back to certifi or the system bundle."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        pass
    paths = ssl.get_default_verify_paths()
    if not (paths.cafile and os.path.exists(paths.cafile)) and os.path.exists("/etc/ssl/cert.pem"):
        return ssl.create_default_context(cafile="/etc/ssl/cert.pem")
    return ssl.create_default_context()


def call_systemone(state: str, policy: dict) -> Assessment:
    be = policy.get("backend", {})
    body = json.dumps(systemone_request(state, policy)).encode()
    url = be.get("base_url", "https://opencode.ai/zen").rstrip("/") + "/v1/systemone"
    # Cloudflare in front of opencode.ai rejects urllib's default User-Agent (error 1010).
    headers = {"Content-Type": "application/json", "User-Agent": f"herdr-router/{__version__}"}
    key = os.environ.get(be.get("api_key_env") or "", "")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    ctx = _ssl_context() if url.startswith("https:") else None
    try:
        with urllib.request.urlopen(req, timeout=float(be.get("timeout_s", 5.0)), context=ctx) as r:
            resp = json.load(r)
    except urllib.error.HTTPError as e:
        raise SystemOneUnavailable(f"HTTP {e.code}: {e.read()[:200].decode(errors='replace').strip()}") from e
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
        raise SystemOneUnavailable(str(e)) from e
    return parse_systemone(resp, policy)


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)
