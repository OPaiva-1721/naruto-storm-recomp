"""Run a command under a process-tree harness.

A port launcher frequently spawns the real game process and exits; killing the
direct child on timeout would leave the game running. On Windows the child is
started suspended, assigned to a Job Object and only then resumed, so every
descendant is terminated together. On POSIX the child gets its own session and
the whole process group is signalled.

With ``done_paths`` the harness also waits for completion markers: the tree is
kept alive until every marker exists (even if the direct child already exited
successfully), then terminated and reported as success. That is how capture
stages stop a running game once its frames are on disk.

Only processes this harness starts are ever touched.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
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
    done_paths: Sequence[str | os.PathLike[str]] = (),
) -> int:
    """Run ``command``, capture output to ``log_path`` and own its whole tree.

    With ``done_paths``, the tree is terminated and ``0`` returned once all
    marker paths exist; a clean exit of the direct child before that does not
    release the tree. Without markers the call returns when the direct child
    exits. Raises ``subprocess.TimeoutExpired`` after terminating the tree.
    """
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    markers = tuple(Path(path) for path in done_paths)
    if os.name == "nt":
        return _run_windows(command, cwd, env, log_path, timeout, markers)
    return _run_posix(command, cwd, env, log_path, timeout, markers)


def _markers_present(markers: tuple[Path, ...]) -> bool:
    return bool(markers) and all(marker.exists() for marker in markers)


def _wait_step(deadline: float | None) -> float | None:
    """Seconds to pause before the next poll; raises TimeoutError at deadline."""
    if deadline is None:
        return 0.05
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return min(0.05, remaining)


def _run_windows(
    command: Sequence[str],
    cwd: str | os.PathLike[str],
    env: Mapping[str, str] | None,
    log_path: Path,
    timeout: float | None,
    markers: tuple[Path, ...],
) -> int:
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
    completed = False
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
            deadline = None if timeout is None else time.monotonic() + timeout
            while True:
                if _markers_present(markers):
                    completed = True
                    break
                code = proc.poll()
                if code is not None and (not markers or code != 0):
                    break
                try:
                    time.sleep(_wait_step(deadline))
                except TimeoutError:
                    timed_out = True
                    break
    finally:
        kernel.TerminateJobObject(job, 0)
        kernel.CloseHandle(job)
        if proc is not None:
            try:
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001 - best effort cleanup
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except Exception:  # noqa: BLE001 - best effort cleanup
                    pass
    if timed_out:
        raise subprocess.TimeoutExpired([str(c) for c in command], timeout or 0)
    return 0 if completed else code


def _run_posix(
    command: Sequence[str],
    cwd: str | os.PathLike[str],
    env: Mapping[str, str] | None,
    log_path: Path,
    timeout: float | None,
    markers: tuple[Path, ...],
) -> int:
    proc: subprocess.Popen[bytes] | None = None
    timed_out = False
    completed = False
    code = -1
    with log_path.open("ab") as output:
        output.write(_header(command))
        output.flush()
        proc = subprocess.Popen(
            [str(c) for c in command], cwd=str(cwd), env=dict(env) if env else None,
            stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
        )
        try:
            deadline = None if timeout is None else time.monotonic() + timeout
            while True:
                if _markers_present(markers):
                    completed = True
                    break
                code = proc.poll()
                if code is not None and (not markers or code != 0):
                    break
                try:
                    time.sleep(_wait_step(deadline))
                except TimeoutError:
                    timed_out = True
                    break
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001 - best effort cleanup
                pass
    if timed_out:
        raise subprocess.TimeoutExpired([str(c) for c in command], timeout or 0)
    return 0 if completed else code
