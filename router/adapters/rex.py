"""HomeRepo Rex preview and one explicit launch using the same task ID."""

from dataclasses import replace
import json
import ntpath
import shutil
import subprocess

from ..core.policy import TASK_ID
from . import processes
from .base import Adapter


class RexAdapter(Adapter):
    name = "rex"
    supports_model = False
    supports_effort = False

    def _call(self, request, *, launch):
        cfg = self.config
        # On Windows the installed entry point is home-rex.cmd.
        program = shutil.which("home-rex") or "home-rex"
        argv = [program, "route", "--requested", "--rex", "--from", cfg["caller"],
                "--to", request.kind, "--host", cfg["host"], "--project", cfg["project"],
                "--task-id", request.task_id]
        if cfg.get("session_id"):
            argv.extend(["--session", cfg["session_id"]])
        if launch:
            argv.append("--launch")
        io = {"input": request.prompt.encode("utf-8")} if launch else {"stdin": subprocess.DEVNULL}
        completed = subprocess.run([*argv, "--json"], capture_output=True, shell=False,
                                   timeout=cfg.get("timeout_s", 60), **io, **processes.hidden())
        data = json.loads(completed.stdout)
        if not isinstance(data, dict):
            raise ValueError("invalid Rex receipt")
        # Pending and repeated requests can carry the original IDs even on exit 1.
        if completed.returncode != 0:
            data["ok"] = False
        return data

    def _matches(self, request, data, *, preview):
        cfg = self.config
        path = data.get("project")
        if not isinstance(path, str):
            return False
        if path != cfg["project"] and (preview or ntpath.basename(path).casefold() != cfg["project"].casefold()):
            return False
        return (data.get("route") == "rex"
                and data.get("host") == cfg["host"] and data.get("client") == request.kind
                and data.get("key") == request.task_id
                and (not cfg.get("session_id") or data.get("session_id") == cfg["session_id"]))

    def _resolve(self, request, result):
        if not isinstance(request.task_id, str) or not TASK_ID.fullmatch(request.task_id):
            return result.denied("invalid_task_id")
        if len(request.prompt.encode()) > 16000:
            return result.denied("prompt_too_large")
        target = {"task_id": request.task_id, "host": self.config["host"],
                  "project": self.config["project"], "client": request.kind}
        result = replace(result, target_ref=target)
        data = self._call(request, launch=False)
        if (data.get("ok") is not True or not self._matches(request, data, preview=True)
                or data.get("action") != "preview" or data.get("started") is not False):
            return result.denied("rex_preview_mismatch")
        return result

    def _send(self, request, result):
        try:
            data = self._call(request, launch=True)
        except (ValueError, OSError, subprocess.SubprocessError):
            return result.uncertain("rex_delivery_unknown")
        if not self._matches(request, data, preview=False):
            return result.uncertain("rex_receipt_mismatch")
        ids = {k: data[k] for k in ("session_id", "block_id") if isinstance(data.get(k), str) and data[k]}
        result = replace(result, repeated=data.get("repeated") is True,
                         target_ref={**result.target_ref, "project": data["project"], **ids})
        if (data.get("ok") is not True or data.get("started") is not True
                or data.get("state") not in ("running", "exited") or len(ids) != 2):
            return result.uncertain("rex_unconfirmed")
        return result.confirmed()
