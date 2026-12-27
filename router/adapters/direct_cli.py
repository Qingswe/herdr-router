"""Explicit local command with the task on UTF-8 stdin, never in argv."""

from dataclasses import replace
import os
from pathlib import Path
import shutil
import subprocess

from . import processes
from .base import Adapter, DispatchRequest, DispatchResult


class DirectCLIAdapter(Adapter):
    name = "direct_cli"

    def _resolve(self, request, result):
        executable = shutil.which(self.config["argv"][0])
        if not executable or not Path(request.cwd).is_dir():
            return result.denied("cli_or_cwd_unavailable")
        # CreateProcess can route batch files through cmd.exe even with shell=False.
        if os.name == "nt" and Path(executable).suffix.lower() in (".cmd", ".bat"):
            return result.denied("native_executable_required")
        return replace(result, target_ref={"executable": executable, "cwd": request.cwd})

    def _send(self, request: DispatchRequest, result: DispatchResult) -> DispatchResult:
        argv = [result.target_ref["executable"], *self.config["argv"][1:], *request.args]
        try:
            completed = subprocess.run(argv, input=request.prompt.encode(), cwd=request.cwd,
                                       timeout=self.config.get("timeout_s", 60), shell=False,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       **processes.hidden())
        except subprocess.TimeoutExpired:
            return result.uncertain("cli_timeout")
        except (ValueError, OSError):
            return result.denied("cli_start_failed")
        if completed.returncode != 0:
            return result.uncertain("cli_nonzero_exit")
        return result.confirmed()
