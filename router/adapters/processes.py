"""Platform-specific options for child processes owned by the router."""

import os
import subprocess

if os.name == "nt":
    import ctypes

    _kernel = ctypes.WinDLL("kernel32")
    _kernel.CreateJobObjectW.restype = ctypes.c_void_p
    _kernel.AssignProcessToJobObject.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    _kernel.TerminateJobObject.argtypes = (ctypes.c_void_p, ctypes.c_uint)


def hidden() -> dict:
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def process_group(*, detached: bool = False) -> dict:
    if os.name != "nt":
        return {"start_new_session": True}
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    if detached:
        flags |= subprocess.DETACHED_PROCESS
    return {"creationflags": flags}


def track_children(process):
    """Keep an owned Windows job for hosts that deny taskkill /T.

    Descendants inherit membership, so they can be stopped even if Git exits
    first. Some enclosing jobs disallow nesting. In that case use taskkill.
    """
    if os.name != "nt" or not isinstance(getattr(process, "_handle", None), int):
        return None
    handle = _kernel.CreateJobObjectW(None, None)
    if not handle:
        return None
    job = subprocess.Handle(handle)
    if _kernel.AssignProcessToJobObject(job, process._handle):
        return job
    job.Close()
    return None


def terminate_job(job) -> None:
    _kernel.TerminateJobObject(job, 1)


def kill_tree(pid: int) -> bool:
    """Ask Windows to terminate the specified process and all its descendants."""
    try:
        result = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=5, **hidden())
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0
