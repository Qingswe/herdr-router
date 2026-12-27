"""In-memory policy schema, validation and backwards-compatible migrations."""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

EFFORTS = ["low", "medium", "high", "xhigh", "max"]

# herdr 0.9.3 `herdr agent` kinds; herdr.supported_kinds() reads the live list.
KNOWN_KINDS = ["pi", "claude", "codex", "gemini", "cursor", "devin", "agy", "cline", "omp",
               "mastracode", "opencode", "copilot", "kimi", "kiro", "droid", "amp", "grok",
               "hermes", "kilo", "qodercli", "qwen", "letta", "maki", "muse"]

_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def migrate(policy: dict) -> dict:
    """Read older flat policies as v4 without rewriting the source or losing extensions."""
    if not isinstance(policy, dict) or policy.get("version", 2) >= 4:
        return policy
    if policy.get("version", 2) < 3:
        policy = _migrate_ranges(policy)
    dispatch = policy.get("dispatch", {})
    if isinstance(dispatch, dict):
        dispatch = {"adapter": "herdr", **dispatch}
    return {**policy, "version": 4, "dispatch": dispatch}


def _migrate_ranges(policy: dict) -> dict:
    """v2 profiles held a [min, max] range per score dimension; v3 holds one point.
    A range becomes its midpoint; a full range (or none) means the profile does not care."""
    levels = {d.get("id"): len(d.get("levels") or []) for d in policy.get("dimensions", []) if isinstance(d, dict)}
    for pr in policy.get("profiles", []):
        if not isinstance(pr, dict) or "ranges" not in pr:
            continue
        point = {}
        for did, rng in (pr.pop("ranges") or {}).items():
            if isinstance(rng, list) and len(rng) == 2 and list(rng) != [0, levels.get(did, 0) - 1]:
                point[did] = (rng[0] + rng[1]) / 2
        if point:
            pr["point"] = point
    policy["version"] = 3
    return policy


# --------------------------------------------------------------------------
# Accessors

def dimensions(policy: dict, type_: str | None = None) -> list[dict]:
    return [d for d in policy.get("dimensions", []) if type_ is None or d.get("type") == type_]


def levels_max(dim: dict) -> int:
    return len(dim.get("levels", [])) - 1


def profile(policy: dict, profile_id: str) -> dict | None:
    return next((p for p in policy.get("profiles", []) if p.get("id") == profile_id), None)


# --------------------------------------------------------------------------
# Validation: a list of {"path": "profiles[2].point.difficulty", "message": ...}

def validate(policy: dict, kinds: list[str] | None = None) -> list[dict]:
    errs: list[dict] = []
    kinds = kinds or KNOWN_KINDS

    def err(path: str, msg: str) -> None:
        errs.append({"path": path, "message": msg})

    if not isinstance(policy, dict):
        return [{"path": "", "message": "policy must be a JSON object"}]

    dims = policy.get("dimensions")
    if not isinstance(dims, list) or not dims:
        err("dimensions", "at least one dimension is required")
        dims = []
    dim_by_id: dict[str, dict] = {}
    for i, d in enumerate(dims):
        p = f"dimensions[{i}]"
        did = d.get("id") if isinstance(d, dict) else None
        if not isinstance(did, str) or not _ID_RE.match(did):
            err(f"{p}.id", "id must match [a-z][a-z0-9_-]{0,31}")
            continue
        if did in dim_by_id:
            err(f"{p}.id", f"duplicate dimension id '{did}'")
        dim_by_id[did] = d
        if d.get("type") == "score":
            lv = d.get("levels")
            if not isinstance(lv, list) or len(lv) < 2 or not all(isinstance(x, str) and x.strip() for x in lv):
                err(f"{p}.levels", "a score dimension needs at least 2 non-empty levels")
        elif d.get("type") == "choice":
            opts = d.get("options")
            if not isinstance(opts, dict) or len(opts) < 2:
                err(f"{p}.options", "a choice dimension needs at least 2 options")
            elif not all(isinstance(k, str) and _ID_RE.match(k) for k in opts):
                err(f"{p}.options", "option keys must match [a-z][a-z0-9_-]{0,31}")
        else:
            err(f"{p}.type", "type must be 'score' or 'choice'")
        if not _is_num(d.get("weight", 1.0)) or d.get("weight", 1.0) < 0:
            err(f"{p}.weight", "weight must be a number >= 0")
        if not isinstance(d.get("instructions", ""), str) or not d.get("instructions", "").strip():
            err(f"{p}.instructions", "instructions (the question asked) must not be empty")

    profiles = policy.get("profiles")
    if not isinstance(profiles, list) or not profiles:
        err("profiles", "at least one profile is required")
        profiles = []
    seen: set[str] = set()
    for i, pr in enumerate(profiles):
        p = f"profiles[{i}]"
        if not isinstance(pr, dict):
            err(p, "profile must be an object")
            continue
        pid = pr.get("id")
        if not isinstance(pid, str) or not _ID_RE.match(pid):
            err(f"{p}.id", "id must match [a-z][a-z0-9_-]{0,31}")
        elif pid in seen:
            err(f"{p}.id", f"duplicate profile id '{pid}'")
        else:
            seen.add(pid)
        if pr.get("kind") not in kinds:
            err(f"{p}.kind", f"unknown herdr agent kind '{pr.get('kind')}'")
        if pr.get("effort") not in (None, *EFFORTS):
            err(f"{p}.effort", f"effort must be one of {', '.join(EFFORTS)}")
        if pr.get("model") is not None and (not isinstance(pr["model"], str) or not re.match(r"^[\w.:\[\]=,/-]+$", pr["model"])):
            err(f"{p}.model", "model must be a plain identifier (letters, digits, . _ - : / [ ] = ,)")
        if not _is_num(pr.get("cost", 0)) or pr.get("cost", 0) < 0:
            err(f"{p}.cost", "cost must be a number >= 0")
        if not _is_num(pr.get("time", 0)) or pr.get("time", 0) < 0:
            err(f"{p}.time", "time (minutes per task) must be a number >= 0")
        if "ranges" in pr:
            err(f"{p}.ranges", "ranges was replaced by point in policy version 3")
        for did, v in (pr.get("point") or {}).items():
            pp = f"{p}.point.{did}"
            d = dim_by_id.get(did)
            if not d or d.get("type") != "score":
                err(pp, f"'{did}' is not a score dimension")
            elif not _is_num(v) or not 0 <= v <= levels_max(d):
                err(pp, f"point must be a number within 0..{levels_max(d)}")
        for did, aff in (pr.get("affinity") or {}).items():
            ap = f"{p}.affinity.{did}"
            d = dim_by_id.get(did)
            if not d or d.get("type") != "choice":
                err(ap, f"'{did}' is not a choice dimension")
                continue
            if not isinstance(aff, dict):
                err(ap, "affinity must be an object of option -> 0..1")
                continue
            for opt, v in aff.items():
                if opt != "*" and opt not in d.get("options", {}):
                    err(f"{ap}.{opt}", f"unknown option '{opt}'")
                if not _is_num(v) or not 0 <= v <= 1:
                    err(f"{ap}.{opt}", "affinity must be between 0 and 1")
    if profiles and not any(isinstance(pr, dict) and pr.get("enabled", True) for pr in profiles):
        err("profiles", "at least one profile must be enabled")

    # models: a catalog of model id -> {label, vendor, via: {agent kind: that agent's model id}};
    # the editor uses it to switch which agent runs a model and to colour by vendor.
    catalog = policy.get("models", {})
    if not isinstance(catalog, dict):
        err("models", "models must be an object of model id -> {label, vendor, via}")
        catalog = {}
    for mid, entry in catalog.items():
        mp = f"models.{mid}"
        if not isinstance(entry, dict):
            err(mp, "a model entry must be an object")
            continue
        via = entry.get("via")
        if not isinstance(via, dict) or not via:
            err(f"{mp}.via", "via must map at least one agent kind to that agent's model id")
            continue
        for k, v in via.items():
            if k not in kinds:
                err(f"{mp}.via.{k}", f"unknown herdr agent kind '{k}'")
            elif not isinstance(v, str) or not re.match(r"^[\w.:\[\]=,/-]+$", v):
                err(f"{mp}.via.{k}", "model id must be a plain identifier")

    for tok, target in (policy.get("aliases") or {}).items():
        ap = f"aliases.{tok}"
        if tok.startswith("@"):
            if target not in seen:
                err(ap, f"alias points to unknown profile '{target}'")
        elif tok.startswith("!"):
            if not isinstance(target, dict):
                err(ap, "a ! alias maps dimension ids to values")
                continue
            for did, v in target.items():
                d = dim_by_id.get(did)
                if not d or d.get("type") != "score":
                    err(f"{ap}.{did}", f"'{did}' is not a score dimension")
                elif not _is_num(v) or not 0 <= v <= levels_max(d):
                    err(f"{ap}.{did}", f"value must be within 0..{levels_max(d)}")
        else:
            err(ap, "alias must start with @ (profile) or ! (dimension values)")

    sc = policy.get("scoring", {})
    ac = sc.get("agent_cost", {})
    if not isinstance(ac, dict):
        err("scoring.agent_cost", "agent_cost must map agent kinds to a factor >= 0")
    else:
        for k, v in ac.items():
            if k not in kinds:
                err(f"scoring.agent_cost.{k}", f"unknown herdr agent kind '{k}'")
            elif not _is_num(v) or v < 0:
                err(f"scoring.agent_cost.{k}", "factor must be a number >= 0")
    for key in ("under_penalty", "over_penalty", "cost_weight", "time_weight", "min_confidence", "tolerance"):
        if key in sc and (not _is_num(sc[key]) or sc[key] < 0):
            err(f"scoring.{key}", "must be a number >= 0")
    if policy.get("terminal_language", "zh") not in ("zh", "en"):
        err("terminal_language", "terminal_language must be 'zh' or 'en'")
    be = policy.get("backend", {})
    if be.get("enabled") and not str(be.get("base_url", "")).startswith(("http://", "https://")):
        err("backend.base_url", "base_url must be an http(s) URL")
    if "model" in be and be["model"] != "jev-1.13-free":
        err("backend.model", "the judgement model is fixed to jev-1.13-free")
    if "assessor" in be and be["assessor"] != "jev":
        err("backend.assessor", "the judgement assessor is fixed to jev")
    if "cache_ttl_s" in be and (not _is_num(be["cache_ttl_s"]) or not 0 <= be["cache_ttl_s"] <= 3600):
        err("backend.cache_ttl_s", "cache_ttl_s must be a number between 0 and 3600")
    if "failure_threshold" in be and (type(be["failure_threshold"]) is not int
                                      or not 1 <= be["failure_threshold"] <= 20):
        err("backend.failure_threshold", "failure_threshold must be an integer between 1 and 20")
    if "circuit_cooldown_s" in be and (not _is_num(be["circuit_cooldown_s"])
                                       or not 0 <= be["circuit_cooldown_s"] <= 3600):
        err("backend.circuit_cooldown_s", "circuit_cooldown_s must be a number between 0 and 3600")

    # Validate launch settings before a saved policy can create a pane.
    for path, message in validate_dispatch(policy):
        err(path, message)
    return errs


ADAPTERS = ("herdr", "direct_cli", "alma_herdr", "rex", "http_mcp")
TASK_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")


def valid_endpoint(value) -> bool:
    """Only authenticated transports or literal loopback. Never resolve DNS here."""
    if (not isinstance(value, str) or not value.isascii() or "\\" in value
            or re.search(r"[\x00-\x20\x7f]", value) or "#" in value):
        return False
    try:
        url = urlsplit(value)
        host = url.hostname
        if (not host or url.username is not None or "%" in url.netloc or url.port == 0
                or url.netloc.endswith(":") or ("]" in url.netloc and not re.fullmatch(
                    r"\[[0-9a-fA-F:.]+\](?::[0-9]+)?", url.netloc))):
            return False
        if url.scheme == "https":
            return True
        return url.scheme == "http" and (host == "localhost" or ipaddress.ip_address(host).is_loopback)
    except ValueError:
        return False


def validate_dispatch(policy: dict) -> list[tuple[str, str]]:
    """The launch boundary also checks policies loaded directly from disk."""
    errs = []
    cfg = policy.get("dispatch", {})
    if not isinstance(cfg, dict):
        return [("dispatch", "dispatch must be an object")]
    if "authorized" in cfg or "authorization" in cfg:
        errs.append(("dispatch", "authorization is per request and cannot be stored in policy"))
    selected = cfg.get("adapter", "herdr")
    if selected not in ADAPTERS:
        errs.append(("dispatch.adapter", "unsupported dispatch adapter"))
    for name in ADAPTERS[1:]:
        if name not in cfg and selected != name:
            continue
        options = cfg.get(name, {})
        prefix = f"dispatch.{name}"
        if not isinstance(options, dict):
            errs.append((prefix, "adapter settings must be an object"))
            continue
        timeout = options.get("timeout_s", 60)
        if not _is_num(timeout) or not 0 < timeout <= 3600:
            errs.append((prefix + ".timeout_s", "must be in (0, 3600] seconds"))
        if "authorized" in options or "authorization" in options:
            errs.append((prefix, "authorization is per request and cannot be stored in policy"))
        if name == "direct_cli":
            argv = options.get("argv")
            if (not isinstance(argv, list) or not argv or any(not isinstance(x, str) or "\0" in x for x in argv)
                    or not argv[0].strip() or options.get("shell", False) is not False):
                errs.append((prefix + ".argv", "supply an executable and arguments as a list without a shell"))
        elif name == "alma_herdr":
            if options.get("require_explicit_authorization", True) is not True:
                errs.append((prefix + ".require_explicit_authorization", "must be true"))
            if "project" in options and (not isinstance(options["project"], str) or not options["project"].strip()):
                errs.append((prefix + ".project", "expected an existing workspace folder"))
            for key in ("computer_id", "workspace_id"):
                item = options.get(key)
                if not isinstance(item, str) or item == "auto" or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_:-]{0,127}", item):
                    errs.append((prefix + "." + key, "an explicit ID is required"))
        elif name == "rex":
            for key in ("caller", "host", "project", "session_id"):
                if key == "session_id" and key not in options:
                    continue
                item = options.get(key)
                if (not isinstance(item, str) or not item.strip() or item.startswith("-")
                        or item == "auto" or re.search(r'[\x00-\x1f"&|<>^%!]', item)):
                    errs.append((prefix + "." + key, "supply an explicit target or caller"))
        elif name == "http_mcp":
            if not valid_endpoint(options.get("endpoint")):
                errs.append((prefix + ".endpoint", "HTTPS or HTTP loopback required"))
            if "token" in options or "headers" in options:
                errs.append((prefix, "use token_env instead of inline credentials"))
            token_env = options.get("token_env")
            if "token_env" in options and (not isinstance(token_env, str) or not re.fullmatch(r"[A-Za-z_]\w*", token_env)):
                errs.append((prefix + ".token_env", "expected an environment variable name"))
            if "tool" in options and (not isinstance(options["tool"], str) or not options["tool"].strip()):
                errs.append((prefix + ".tool", "expected an MCP tool name"))
    if "usage" in cfg:
        usage = cfg["usage"]
        if (not isinstance(usage, dict) or usage.get("source", "magpie") != "magpie"
                or not isinstance(usage.get("account_id"), str) or not usage["account_id"].strip()
                or ("path" in usage and (not isinstance(usage["path"], str) or not usage["path"].strip()))):
            errs.append(("dispatch.usage", "expected a Magpie account_id and optional path"))
    if cfg.get("direction", "auto") not in ("auto", "right", "down"):
        errs.append(("dispatch.direction", "direction must be auto, right, or down"))
    value = cfg.get("agent_start_timeout_ms", 60000)
    if type(value) is not int or not 1000 <= value <= 300000:
        errs.append(("dispatch.agent_start_timeout_ms", "must be an integer between 1000 and 300000"))
    return errs


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)
