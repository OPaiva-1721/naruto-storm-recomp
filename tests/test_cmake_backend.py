"""The cmake backend is exercised with a real CMake/Ninja/C toolchain.

Skipped when no toolchain is available. The test generates a tiny source port
whose executable prints the scene selected by ``RECOMPKIT_SCENE``, so it proves
configure -> build -> run -> matrix end to end without any game data.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from recompkit.context import make_context
from recompkit.errors import KitError
from recompkit.manifest import load_backend, load_port
from recompkit.matrix import run_matrix
from recompkit.stages import run_stage

from fixtures import make_workspace

TOOLS = ("cmake", "ninja", "gcc")
FALLBACK_DIRS = (
    Path("C:/msys64/ucrt64/bin"),
    Path("C:/msys64/mingw64/bin"),
)

CMAKE_LISTS = """cmake_minimum_required(VERSION 3.15)
project(recompkit_fixture C)
add_executable(hello main.c)
"""

MAIN_C = """#include <stdio.h>
#include <stdlib.h>

int main(void) {
    const char *scene = getenv("RECOMPKIT_SCENE");
    if (!scene) {
        scene = "interactive";
    }
    printf("scene=%s\\n", scene);
    return 0;
}
"""


def find_toolchain() -> str | None:
    """Directory needed on PATH, or None when the tools are already on PATH.

    Returns "" when every tool is already resolvable; the fallback directory
    when one has to be prepended; None when no complete toolchain exists.
    """
    if all(shutil.which(tool) for tool in TOOLS):
        return ""
    for directory in FALLBACK_DIRS:
        if directory.is_dir() and all((directory / f"{tool}.exe").is_file() for tool in TOOLS):
            return str(directory)
    return None


class CmakeBackendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        toolchain = find_toolchain()
        if toolchain is None:
            raise unittest.SkipTest("CMake, Ninja and gcc are not available")
        cls.toolchain = toolchain
        cls.saved_path = os.environ.get("PATH", "")
        if toolchain:
            os.environ["PATH"] = toolchain + os.pathsep + cls.saved_path

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "toolchain", None):
            os.environ["PATH"] = cls.saved_path

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        exe = "hello.exe" if os.name == "nt" else "hello"
        paths_extra = f'source = "source"\nbinary = "{{work}}/build/{exe}"'
        make_workspace(self.root, backend="cmake", paths_extra=paths_extra)
        source = self.root / "source"
        source.mkdir()
        (source / "CMakeLists.txt").write_text(CMAKE_LISTS, encoding="utf-8")
        (source / "main.c").write_text(MAIN_C, encoding="utf-8")
        self.exe = exe
        self.ctx = self._ctx()

    def _ctx(self):
        port = load_port(self.root, "demo")
        return make_context(self.root, port, load_backend(self.root, port.backend_name))

    def _run(self, ctx, name, **kwargs):
        kwargs.setdefault("log", lambda _: None)
        return run_stage(ctx, ctx.backend.stage(name), **kwargs)

    def test_configure_build_run_and_cache_invalidation(self):
        first = self._run(self.ctx, "configure")
        self.assertEqual(first["status"], "ran")
        cache = self.ctx.work / "build" / "CMakeCache.txt"
        self.assertTrue(cache.is_file())

        built = self._run(self.ctx, "build")
        self.assertEqual(built["status"], "ran")
        binary = self.ctx.work / "build" / self.exe
        self.assertTrue(binary.is_file())

        self.assertEqual(self._run(self.ctx, "configure")["status"], "cached")
        self.assertEqual(self._run(self.ctx, "build")["status"], "cached")

        # Touch the source: configure and build are both invalidated.
        main_c = self.root / "source" / "main.c"
        main_c.write_text(MAIN_C.replace("return 0;", "return 0; /* edited */"),
                          encoding="utf-8")
        self.assertEqual(self._run(self.ctx, "configure")["status"], "ran")
        self.assertEqual(self._run(self.ctx, "build")["status"], "ran")

        ran = self._run(self.ctx, "run")
        self.assertEqual(ran["status"], "ran")
        log = (self.ctx.work / "logs" / "run.log").read_text(encoding="utf-8")
        self.assertIn("scene=interactive", log)

    def test_matrix_runs_the_binary_per_scene(self):
        self._run(self.ctx, "configure")
        self._run(self.ctx, "build")
        result = run_matrix(self.ctx, run_id="cmake-run", no_record=True,
                            log=lambda _: None)
        report = result["report"]
        self.assertEqual(report["stage"], "run")
        self.assertEqual([row["scene"] for row in report["scenes"]],
                         ["boot", "battle"])
        self.assertEqual(report["failed"], [])
        for scene in ("boot", "battle"):
            self.assertEqual(report["scenes"][0 if scene == "boot" else 1]["result"],
                             "pass")
            log = (self.ctx.work / "logs" / "run.log").read_text(encoding="utf-8")
            self.assertIn(f"scene={scene}", log)
        self.assertTrue(result["path"].is_file())
        self.assertEqual(json.loads(result["path"].read_text(encoding="utf-8")),
                         report)

    def test_requires_source_directory(self):
        port_file = self.root / "ports" / "demo" / "port.toml"
        port_file.write_text(port_file.read_text(encoding="utf-8").replace(
            'source = "source"\n', ""), encoding="utf-8")
        ctx = self._ctx()
        with self.assertRaises(KitError) as exc:
            self._run(ctx, "configure")
        self.assertIn("{source}", exc.exception.message)


if __name__ == "__main__":
    unittest.main()
