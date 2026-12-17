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

MARKER_WITH_GRANDCHILD = (
    "import pathlib, subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
    "pathlib.Path(sys.argv[1]).write_text(str(child.pid))\n"
    "time.sleep(0.3)\n"
    "pathlib.Path(sys.argv[2]).write_text('done')\n"
    "time.sleep(60)\n"
)

EARLY_EXIT_CHILD = (
    "import os, pathlib, sys, time\n"
    "pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))\n"
    "time.sleep(0.5)\n"
    "pathlib.Path(sys.argv[2]).write_text('done')\n"
    "time.sleep(60)\n"
)

EARLY_EXIT_LAUNCHER = (
    "import subprocess, sys\n"
    "subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2], sys.argv[3]])\n"
)


def _wait_dead(pid: int, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while process_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    return not process_alive(pid)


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
        self.assertTrue(_wait_dead(child_pid), "grandchild survived the timeout")

    def test_no_timeout_waits_for_exit(self):
        log = self.dir / "no-timeout.log"
        code = run_owned(
            [sys.executable, "-c", "print('interactive done')"],
            cwd=self.dir, env=os.environ.copy(), log_path=log, timeout=None,
        )
        self.assertEqual(code, 0)
        self.assertIn("interactive done", log.read_text(encoding="utf-8", errors="replace"))

    def test_done_paths_stop_the_tree_when_markers_appear(self):
        pid_file = self.dir / "child.pid"
        marker = self.dir / "frame" / "complete"
        marker.parent.mkdir()
        log = self.dir / "markers.log"
        started = time.monotonic()
        code = run_owned(
            [sys.executable, "-c", MARKER_WITH_GRANDCHILD, str(pid_file), str(marker)],
            cwd=self.dir, env=os.environ.copy(), log_path=log,
            timeout=30, done_paths=[marker],
        )
        elapsed = time.monotonic() - started
        self.assertEqual(code, 0)
        self.assertTrue(marker.is_file())
        self.assertLess(elapsed, 15, "capture markers did not stop the tree promptly")
        self.assertTrue(pid_file.is_file(), "grandchild never started")
        self.assertTrue(_wait_dead(int(pid_file.read_text().strip())),
                        "grandchild survived marker completion")

    def test_done_paths_keep_tree_alive_after_launcher_exits(self):
        pid_file = self.dir / "child.pid"
        marker = self.dir / "frame" / "complete"
        marker.parent.mkdir()
        log = self.dir / "early-exit.log"
        started = time.monotonic()
        code = run_owned(
            [sys.executable, "-c", EARLY_EXIT_LAUNCHER, EARLY_EXIT_CHILD,
             str(pid_file), str(marker)],
            cwd=self.dir, env=os.environ.copy(), log_path=log,
            timeout=30, done_paths=[marker],
        )
        elapsed = time.monotonic() - started
        self.assertEqual(code, 0)
        self.assertTrue(marker.is_file(), "tree was released before the marker appeared")
        self.assertGreaterEqual(elapsed, 0.4)
        self.assertLess(elapsed, 15)
        self.assertTrue(pid_file.is_file(), "child never started")
        self.assertTrue(_wait_dead(int(pid_file.read_text().strip())),
                        "child survived marker completion")

    def test_done_paths_timeout_terminates_the_tree(self):
        marker = self.dir / "never.complete"
        log = self.dir / "marker-timeout.log"
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            run_owned(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                cwd=self.dir, env=os.environ.copy(), log_path=log,
                timeout=0.5, done_paths=[marker],
            )
        self.assertLess(time.monotonic() - started, 15)


if __name__ == "__main__":
    unittest.main()
