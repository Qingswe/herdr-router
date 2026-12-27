"""The routing policy: dimensions, agent profiles, scoring knobs.

The policy is plain JSON so the web editor can round-trip it. The user's copy
(config dir `policy.json`) replaces the shipped default wholesale.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

from .. import PLUGIN_ID
from ..core.policy import (EFFORTS, KNOWN_KINDS, dimensions, levels_max, migrate,
                           profile, validate, validate_dispatch)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_POLICY = REPO_ROOT / "config" / "policy.default.json"
BACKUPS_KEPT = 10


def config_dir() -> Path:
    env = os.environ.get("TASK_ROUTER_CONFIG_DIR") or os.environ.get("HERDR_PLUGIN_CONFIG_DIR")
    if env:
        return Path(env)
    if os.name == "nt":
        base = os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming"
        return Path(base) / "TaskRouter"
    return Path.home() / ".config" / "herdr" / "plugins" / "config" / PLUGIN_ID


def state_dir() -> Path:
    env = os.environ.get("TASK_ROUTER_STATE_DIR") or os.environ.get("HERDR_PLUGIN_STATE_DIR")
    if env:
        return Path(env)
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
        return Path(base) / "TaskRouter"
    return Path.home() / ".local" / "state" / "herdr" / "plugins" / PLUGIN_ID


def user_policy_path() -> Path:
    return config_dir() / "policy.json"


def load(path: Path | None = None) -> dict:
    """Explicit path > user policy.json > shipped default."""
    for p in (path, user_policy_path(), DEFAULT_POLICY):
        if p and p.is_file():
            with p.open(encoding="utf-8") as f:
                return migrate(json.load(f))
    raise FileNotFoundError(DEFAULT_POLICY)


def load_default() -> dict:
    with DEFAULT_POLICY.open(encoding="utf-8") as f:
        return migrate(json.load(f))


# Saving

class InvalidPolicy(ValueError):
    def __init__(self, errors: list[dict]):
        super().__init__(f"{len(errors)} validation error(s)")
        self.errors = errors


def save(policy: dict, kinds: list[str] | None = None, path: Path | None = None) -> Path:
    """Validate, back up the current file, then replace it atomically."""
    policy = migrate(policy)
    errors = validate(policy, kinds)
    if errors:
        raise InvalidPolicy(errors)
    path = path or user_policy_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        backups = path.parent / "policy.backups"
        backups.mkdir(exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        (backups / f"policy-{stamp}-{time.time_ns() % 1000000:06d}.json").write_bytes(path.read_bytes())
        for old in sorted(backups.glob("policy-*.json"))[:-BACKUPS_KEPT]:
            old.unlink(missing_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".policy-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(policy, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path
