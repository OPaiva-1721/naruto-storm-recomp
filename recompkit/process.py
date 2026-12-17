"""Run a command under a process-tree harness.

A port launcher frequently spawns the real game process and exits; killing the
direct child on timeout would leave the game running. On Windows the child is
started suspended, assigned to a Job Object and only then resumed, so every
descendant is terminated together. On POSIX the child gets its own session and
the whole process group is signalled.

Only processes this harness starts are ever touched.
"""

from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path
from typing import Mapping, Sequence


def _header(command: Sequence[str]) -> bytes:
    if os.name == "nt":
        text = subprocess.list2cmdline([str(c) for c in command])
    else:
        text = " ".join(str(c) for c in command)
    return f"\n$ {text}\n".encode("utf-8", errors="replace")


def run_owned(
    command: Sequence[str],
    *,
    cwd: str | os.PathLike[str],
    env: Mapping[str, str] | None = None,
    log_path: str | os.PathLike[str],
    timeout: float | None = None,
) -> int:
    """Run ``command``, capture output to ``log_path`` and own its whole tree.

    Raises ``subprocess.TimeoutExpired`` after terminating the tree.
    """
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        return _run_windows(command, cwd, env, log_path, timeout)
    return _run_posix(command, cwd, env, log_path, timeout)


def _run_windows(command: Sequence[str], cwd, env, log_path: Path, timeout: float | None) -> int:
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    for name, argtypes in (
        ("AssignProcessToJobObject", [wintypes.HANDLE, wintypes.HANDLE]),
        ("TerminateJobObject", [wintypes.HANDLE, wintypes.UINT]),
        ("CloseHandle", [wintypes.HANDLE]),
    ):
        getattr(kernel, name).argtypes = argtypes

    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())

    proc: subprocess.Popen[bytes] | None = None
    timed_out = False
    code = -1
    try:
        with log_path.open("ab") as output:
            output.write(_header(command))
            output.flush()
            # CREATE_SUSPENDED = 0x4: the process cannot spawn anything before
            # it is assigned to the job object.
            proc = subprocess.Popen(
                [str(c) for c in command], cwd=str(cwd), env=dict(env) if env else None,
                stdout=output, stderr=subprocess.STDOUT, creationflags=0x4,
            )
            if not kernel.AssignProcessToJobObject(job, int(proc._handle)):
                raise ctypes.WinError(ctypes.get_last_error())
            ntdll = ctypes.WinDLL("ntdll")
            ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
            ntdll.NtResumeProcess.restype = ctypes.c_long
            if ntdll.NtResumeProcess(int(proc._handle)) != 0:
                raise OSError("could not resume game process")
            try:
                code = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
    finally:
        kernel.TerminateJobObject(job, 0)
        kernel.CloseHandle(job)
        if proc is not None:
            try:
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001 - best effort cleanup
                pass
    if timed_out:
        raise subprocess.TimeoutExpired([str(c) for c in command], timeout or 0)
    return code


def _run_posix(command: Sequence[str], cwd, env, log_path: Path, timeout: float | None) -> int:
    proc: subprocess.Popen[bytes] | None = None
    timed_out = False
    code = -1
    with log_path.open("ab") as output:
        output.write(_header(command))
        output.flush()
        proc = subprocess.Popen(
            [str(c) for c in command], cwd=str(cwd), env=dict(env) if env else None,
            stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
        )
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
    if timed_out:
        raise subprocess.TimeoutExpired([str(c) for c in command], timeout or 0)
    return code
