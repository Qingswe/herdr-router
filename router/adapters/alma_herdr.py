"""Alma Herdr CLI. Resolve exactly one existing workspace before launching."""

from dataclasses import replace
import json
import os
from pathlib import Path
import re
import subprocess

from . import processes
from .base import Adapter


def _alma(*args: str, timeout: float) -> str:
    command = ["alma"]
    if os.name == "nt":
        # Bypass alma.cmd's batch expansion of prompt text.
        resources = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Alma/alma-server/resources"
        if not resources.is_absolute():
            raise OSError("Alma location unknown")
        command = [str(resources / "bun/bun.exe"), str(resources / "cli/alma")]
    env = {k: os.environ[k] for k in ("PATH", "HOME", "USERPROFILE", "SystemRoot", "LOCALAPPDATA",
                                     "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL") if k in os.environ}
    result = subprocess.run([*command, "herdr", *args], env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, encoding="utf-8", check=True, shell=False,
                            timeout=timeout, **processes.hidden())
    return result.stdout.strip()


class AlmaHerdrAdapter(Adapter):
    name = "alma_herdr"
    supports_effort = False

    def _resolve(self, request, result):
        if request.prompt.startswith("-") or len(request.prompt.encode()) > 16000:
            return result.denied("invalid_alma_prompt")
        cfg = self.config
        computer, workspace = cfg["computer_id"], cfg["workspace_id"]
        local = computer == "local"
        timeout = cfg.get("timeout_s", 60)
        fleet = json.loads(_alma("computers", "--workspaces", "--json", timeout=timeout))
        if (not isinstance(fleet, dict) or fleet.get("computersError") or fleet.get("error")
                or fleet.get("ok", True) is not True or not isinstance(fleet.get("computers"), list)):
            return result.denied("computer_probe_failed")
        matches = [c for c in fleet["computers"] if isinstance(c, dict) and "id" in c
                   and c["id"] == (None if local else computer)]
        if len(matches) != 1 or matches[0].get("local") is not local:
            return result.denied("computer_mismatch")
        host = matches[0]
        if host.get("online") is not True or host.get("error") or not isinstance(host.get("workspaces"), list):
            return result.denied("computer_unavailable")
        spaces = [w for w in host["workspaces"] if isinstance(w, dict) and w.get("id") == workspace]
        folder = spaces[0].get("folder") if len(spaces) == 1 else None
        if (not isinstance(folder, str) or not folder or folder.startswith("-")
                or cfg.get("project", folder) != folder):
            return result.denied("workspace_mismatch")
        where = _alma("where", "--workspace", workspace if local else folder, timeout=timeout)
        expected = (f"Use: --workspace {workspace} (this computer: no --computer)" if local
                    else f"Use: --computer {computer} --workspace {workspace}")
        hints = [s.split() for s in where.splitlines() if s.strip().startswith("Use:")]
        if hints != [expected.split()]:
            return result.denied("where_mismatch")
        return replace(result, target_ref={"computer_id": computer, "workspace_id": workspace,
                                           "folder": folder, "agent": request.kind})

    def _send(self, request, result):
        target = result.target_ref
        computer = target["computer_id"]
        args = ["new", "--workspace", target["workspace_id"]]
        suffix = ""
        if computer != "local":
            args.extend(["--computer", computer])
            suffix = r' on "[^"]*" \(' + re.escape(computer) + r'\)'
        args.extend(["--agent", request.kind])
        if request.model:
            args.extend(["--model", request.model])
        try:
            lines = _alma(*args, "--no-group", request.prompt,
                          timeout=self.config.get("timeout_s", 60)).splitlines()
        except (OSError, ValueError, subprocess.SubprocessError):
            return result.uncertain("alma_delivery_unknown")
        card = r'✅ Herdr chat started: ([\w:-]+) \[([\w-]+)\] in "[^"]*"' + suffix
        match = re.fullmatch(card, lines[0]) if lines else None
        folders = [line[8:] for line in lines if line.startswith("Folder: ")]
        folder, home = target["folder"], os.environ.get("HOME")
        short = "~" + folder[len(home):] if home and folder.startswith(home + "/") else folder
        if (not match or lines[0] != lines[-1] or match[2] != request.kind
                or (folders and folders not in ([folder], [short]))):
            return result.uncertain("alma_receipt_mismatch")
        return result.confirmed(target_ref={**target, "pane_id": match[1]})
