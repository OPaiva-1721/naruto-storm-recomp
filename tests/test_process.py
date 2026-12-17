import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from recompkit.process import run_owned

SPAWN_GRANDCHILD = (
    "import pathlib, subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
    "pathlib.Path(sys.argv[1]).write_text(str(child.pid))\n"
    "time.sleep(60)\n"
)


def _alive_windows(pid: int) -> bool:
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        status = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(status)):
            return False
        return status.value == 259  # STILL_ACTIVE
    finally:
        kernel.CloseHandle(handle)


def process_alive(pid: int) -> bool:
    if os.name == "nt":
        return _alive_windows(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class OwnedRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_captures_output_and_exit_code(self):
        log = self.dir / "logs" / "ok.log"
        code = run_owned(
            [sys.executable, "-c", "import sys; print('hello'); sys.exit(0)"],
            cwd=self.dir, env=os.environ.copy(), log_path=log, timeout=20,
        )
        self.assertEqual(code, 0)
        text = log.read_text(encoding="utf-8", errors="replace")
        self.assertIn("hello", text)

    def test_nonzero_exit_code_is_reported(self):
        log = self.dir / "fail.log"
        code = run_owned(
            [sys.executable, "-c", "import sys; sys.exit(7)"],
            cwd=self.dir, env=os.environ.copy(), log_path=log, timeout=20,
        )
        self.assertEqual(code, 7)

    def test_timeout_kills_the_whole_tree(self):
        pid_file = self.dir / "child.pid"
        log = self.dir / "run.log"
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            run_owned(
                [sys.executable, "-c", SPAWN_GRANDCHILD, str(pid_file)],
                cwd=self.dir, env=os.environ.copy(), log_path=log, timeout=1.5,
            )
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 15, "timeout did not return promptly")
        self.assertTrue(pid_file.is_file(), "grandchild never started")
        child_pid = int(pid_file.read_text().strip())
        deadline = time.monotonic() + 5
        while process_alive(child_pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(process_alive(child_pid), "grandchild survived the timeout")


if __name__ == "__main__":
    unittest.main()
