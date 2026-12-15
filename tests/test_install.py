"""Tests for the Windows-safe Lua install and Launch script handling."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mpv_ambilight as m  # noqa: E402
import paths  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def _find_lua(*names):
    for name in names:
        exe = shutil.which(name)
        if exe:
            return exe
    return None


def _lua_runtime():
    return _find_lua("lua", "lua5.4", "lua5.3", "lua5.2", "lua5.1", "luajit")


def _lua_compiler():
    return _find_lua("luac", "luac5.4", "luac5.3", "luac5.2", "luac5.1")


def _extract_replacement_source():
    """Return the real replace_file + write_json block from the Lua script."""
    source = (ROOT / "lua" / "wiz_ambilight.lua").read_text(encoding="utf-8")
    start = source.index("local function replace_file(tmp, path)")
    stop = source.index("local function ensure_parent_dir", start)
    return source[start:stop]


def _extract_grid_stats_source():
    """Return the real grid_stats_finish block from the Lua script (S3)."""
    source = (ROOT / "lua" / "wiz_ambilight.lua").read_text(encoding="utf-8")
    start = source.index("local function grid_stats_finish")
    stop = source.index("-- Grab the current video frame and compute zone averages.", start)
    return source[start:stop]


class MpvScriptsPathTests(unittest.TestCase):
    def test_windows_uses_appdata_mpv_scripts(self):
        with mock.patch.dict(
            os.environ,
            {"APPDATA": r"C:\Users\tester\AppData\Roaming"},
            clear=True,
        ), mock.patch.object(paths, "is_windows", return_value=True):
            self.assertEqual(
                m.installed_script_path(),
                Path(r"C:\Users\tester\AppData\Roaming")
                / "mpv"
                / "scripts"
                / "wiz_ambilight.lua",
            )

    def test_windows_falls_back_to_userprofile(self):
        with mock.patch.dict(
            os.environ,
            {"APPDATA": "", "USERPROFILE": r"C:\Users\tester"},
            clear=True,
        ), mock.patch.object(paths, "is_windows", return_value=True):
            self.assertEqual(
                m.installed_script_path(),
                Path(r"C:\Users\tester")
                / "AppData"
                / "Roaming"
                / "mpv"
                / "scripts"
                / "wiz_ambilight.lua",
            )

    def test_posix_honours_xdg_config_home(self):
        with mock.patch.dict(
            os.environ, {"XDG_CONFIG_HOME": "/home/tester/.config"}, clear=True
        ), mock.patch.object(paths, "is_windows", return_value=False):
            self.assertEqual(
                m.installed_script_path(),
                Path("/home/tester/.config")
                / "mpv"
                / "scripts"
                / "wiz_ambilight.lua",
            )

    def test_posix_defaults_to_home_config(self):
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
            paths, "is_windows", return_value=False
        ), mock.patch.object(
            paths.Path, "home", return_value=Path("/home/tester")
        ):
            self.assertEqual(
                m.installed_script_path(),
                Path("/home/tester/.config")
                / "mpv"
                / "scripts"
                / "wiz_ambilight.lua",
            )

    def test_paths_with_spaces_are_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "config with spaces"
            with mock.patch.dict(
                os.environ, {"XDG_CONFIG_HOME": str(base)}, clear=True
            ), mock.patch.object(paths, "is_windows", return_value=False):
                self.assertEqual(
                    m.installed_script_path(),
                    base / "mpv" / "scripts" / "wiz_ambilight.lua",
                )


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "config with spaces"
        self.env = mock.patch.dict(
            os.environ, {"XDG_CONFIG_HOME": str(self.home)}, clear=True
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.windows = mock.patch.object(paths, "is_windows", return_value=False)
        self.windows.start()
        self.addCleanup(self.windows.stop)
        self.source = Path(self.tmp.name) / "wiz_ambilight.lua"
        self.source.write_text("-- source v1\n", encoding="utf-8")
        self.lua = mock.patch.object(m, "LUA_SCRIPT", self.source)
        self.lua.start()
        self.addCleanup(self.lua.stop)

    def destination(self):
        return m.installed_script_path()

    def test_install_copies_and_creates_directories(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            io.StringIO()
        ):
            code = m.install_lua_script(False)
        self.assertEqual(code, 0)
        self.assertEqual(
            self.destination().read_text(encoding="utf-8"), "-- source v1\n"
        )

    def test_identical_script_is_already_installed(self):
        self.destination().parent.mkdir(parents=True)
        self.destination().write_text("-- source v1\n", encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = m.install_lua_script(False)
        self.assertEqual(code, 0)
        self.assertIn("already installed", out.getvalue())

    def test_existing_different_script_is_refused_without_force(self):
        self.destination().parent.mkdir(parents=True)
        self.destination().write_text("-- old\n", encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = m.install_lua_script(False)
        self.assertEqual(code, 1)
        self.assertIn("already exists", err.getvalue())
        self.assertEqual(
            self.destination().read_text(encoding="utf-8"), "-- old\n"
        )

    def test_force_replaces_existing_script(self):
        self.destination().parent.mkdir(parents=True)
        self.destination().write_text("-- old\n", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            io.StringIO()
        ):
            code = m.install_lua_script(True)
        self.assertEqual(code, 0)
        self.assertEqual(
            self.destination().read_text(encoding="utf-8"), "-- source v1\n"
        )

    def test_missing_source_is_reported(self):
        self.source.unlink()
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = m.install_lua_script(False)
        self.assertEqual(code, 1)
        self.assertIn("missing", err.getvalue())

    def test_unwritable_destination_parent_is_reported(self):
        with mock.patch.object(m.Path, "mkdir", side_effect=OSError("denied")):
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
                err
            ):
                code = m.install_lua_script(False)
        self.assertEqual(code, 1)
        self.assertIn("cannot create", err.getvalue())

    def test_failed_copy_keeps_the_previous_script(self):
        self.destination().parent.mkdir(parents=True)
        self.destination().write_text("-- old\n", encoding="utf-8")
        with mock.patch.object(m.shutil, "copyfile", side_effect=OSError("denied")):
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
                err
            ):
                code = m.install_lua_script(True)
        self.assertEqual(code, 1)
        self.assertIn("cannot write", err.getvalue())
        self.assertEqual(
            self.destination().read_text(encoding="utf-8"), "-- old\n"
        )

    def test_lua_status_detects_missing_installed_and_stale(self):
        self.assertEqual(m.lua_script_status(), (False, False))
        self.destination().parent.mkdir(parents=True)
        self.destination().write_text("-- source v1\n", encoding="utf-8")
        self.assertEqual(m.lua_script_status(), (True, False))
        self.destination().write_text("-- old\n", encoding="utf-8")
        self.assertEqual(m.lua_script_status(), (True, True))


class LaunchScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.runtime = Path(self.tmp.name) / "runtime with spaces"
        self.runtime.mkdir()
        self.source = Path(self.tmp.name) / "wiz_ambilight.lua"
        self.source.write_text("-- lua\n", encoding="utf-8")
        self.lua = mock.patch.object(m, "LUA_SCRIPT", self.source)
        self.lua.start()
        self.addCleanup(self.lua.stop)
        self.windows = mock.patch.object(m, "shared_is_windows", return_value=True)
        self.windows.start()
        self.addCleanup(self.windows.stop)

    def test_windows_copies_the_script_without_symlink_privileges(self):
        link = self.runtime / "wiz_ambilight_run_123.lua"
        with mock.patch.object(
            Path, "symlink_to", side_effect=OSError("no privilege")
        ) as symlink:
            m.materialize_launcher_script(link)
        symlink.assert_not_called()
        self.assertTrue(link.is_file())
        self.assertFalse(link.is_symlink())
        self.assertEqual(link.read_text(encoding="utf-8"), "-- lua\n")

    @unittest.skipIf(os.name == "nt", "POSIX symlink behavior is not available on Windows")
    def test_posix_keeps_the_symlink(self):
        link = self.runtime / "wiz_ambilight_run_123.lua"
        with mock.patch.object(m, "shared_is_windows", return_value=False):
            m.materialize_launcher_script(link)
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(), self.source.resolve())

    def test_posix_branch_uses_symlink_without_copying(self):
        link = self.runtime / "wiz_ambilight_run_123.lua"
        with mock.patch.object(
            m, "shared_is_windows", return_value=False
        ), mock.patch.object(Path, "symlink_to") as symlink:
            m.materialize_launcher_script(link)
        symlink.assert_called_once()

    def test_unique_instance_identity(self):
        first = self.runtime / "wiz_ambilight_run_111.lua"
        second = self.runtime / "wiz_ambilight_run_222.lua"
        m.materialize_launcher_script(first)
        m.materialize_launcher_script(second)
        self.assertNotEqual(first.name, second.name)
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())
        first.unlink()
        second.unlink()

    def test_stale_launcher_script_is_replaced(self):
        link = self.runtime / "wiz_ambilight_run_123.lua"
        link.write_text("-- stale\n", encoding="utf-8")
        m.materialize_launcher_script(link)
        self.assertEqual(link.read_text(encoding="utf-8"), "-- lua\n")

    def test_run_launcher_cleans_up_on_startup_failure(self):
        args = SimpleNamespace(
            state=None,
            media=[],
            mpv=None,
            verbose=False,
            fps=10,
            edge=0.14,
            no_bars=False,
            sampling="auto",
            sample_grid=80,
            sample_block=1,
            capture="video",
            react="color",
            react_eq=[],
            react_eq_adaptive=True,
            react_eq_enabled=True,
        )
        with mock.patch.object(m, "runtime_dir", return_value=self.runtime), mock.patch.object(
            m.subprocess, "Popen", side_effect=FileNotFoundError
        ), contextlib.redirect_stderr(io.StringIO()):
            code = m.run_launcher(args, ["127.0.0.1"], ["all"], [])
        self.assertEqual(code, 1)
        self.assertFalse(any(self.runtime.glob("wiz_ambilight_run_*.lua")))
        self.assertFalse(any(self.runtime.glob("state-*.json")))

    def test_run_launcher_uses_one_unique_instance_and_cleans_up(self):
        captured = {}

        class FakeProc:
            returncode = 0

            def poll(self):
                return 0

            def terminate(self):
                pass

            def wait(self, timeout=None):
                return 0

        def fake_popen(command, env=None):
            captured["command"] = command
            captured["env"] = env
            return FakeProc()

        def fake_run_sync(args, lights, zones, state_path, stop_check):
            captured["state_path"] = state_path

        args = SimpleNamespace(
            state=None,
            media=[],
            mpv=None,
            verbose=False,
            fps=10,
            edge=0.14,
            no_bars=False,
            sampling="auto",
            sample_grid=80,
            sample_block=1,
            capture="video",
            react="color",
            react_eq=[],
            react_eq_adaptive=True,
            react_eq_enabled=True,
        )
        with mock.patch.object(m, "runtime_dir", return_value=self.runtime), mock.patch.object(
            m.subprocess, "Popen", side_effect=fake_popen
        ), mock.patch.object(m, "run_sync", side_effect=fake_run_sync):
            code = m.run_launcher(args, ["127.0.0.1"], ["all"], [])
        self.assertEqual(code, 0)
        self.assertFalse(any(self.runtime.glob("wiz_ambilight_run_*.lua")))
        config = json.loads(captured["env"]["WIZ_AMBILIGHT_CONFIG"])
        self.assertTrue(config["script"].startswith("wiz_ambilight_run_"))
        self.assertEqual(Path(config["path"]), captured["state_path"])
        self.assertIn("--script=", captured["command"][1])


class LuaReplacementSourceTests(unittest.TestCase):
    """Static regression guard. Lua runtime execution is not available here."""

    def test_lua_has_a_windows_backup_and_rollback_path(self):
        source = (ROOT / "lua" / "wiz_ambilight.lua").read_text(encoding="utf-8")
        self.assertIn("local function replace_file(tmp, path)", source)
        self.assertIn('PATH_SEPARATOR ~= "\\\\"', source)
        self.assertIn('path .. ".bak"', source)
        self.assertIn("os.rename(backup, path)", source)
        # POSIX keeps the single atomic rename.
        self.assertIn("return os.rename(tmp, path) ~= nil", source)
        # Windows moves the old file aside and restores it on failure.
        self.assertIn("if not os.rename(tmp, path) then", source)

    def test_lua_write_json_uses_the_replacement_helper(self):
        source = (ROOT / "lua" / "wiz_ambilight.lua").read_text(encoding="utf-8")
        self.assertIn("if not replace_file(tmp, path) then", source)
        # A failed write never leaves a partial document behind.
        self.assertIn("os.remove(tmp)", source)


class LuaRuntimeTests(unittest.TestCase):
    """Exercise the real Lua replacement code when an interpreter exists.

    Neither mpv nor Lua is installed on every machine, so these skip with a
    clear message instead of failing the suite. The algorithm is extracted
    verbatim from the script; only ``utils.file_info`` and ``PATH_SEPARATOR``
    are stubbed, because mpv provides them.
    """

    def test_script_compiles(self):
        compiler = _lua_compiler()
        if compiler:
            result = subprocess.run(
                [compiler, "-p", str(ROOT / "lua" / "wiz_ambilight.lua")],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return
        runtime = _lua_runtime()
        if not runtime:
            self.skipTest("no Lua compiler or interpreter available")
        script = str(ROOT / "lua" / "wiz_ambilight.lua")
        result = subprocess.run(
            [runtime, "-e", f"assert(loadfile([[{script}]]))"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_repeated_writes_and_failure_preservation(self):
        runtime = _lua_runtime()
        if not runtime:
            self.skipTest("no Lua interpreter available")
        body = _extract_replacement_source()
        harness = """
local PATH_SEPARATOR = "\\\\"
local utils = {
    file_info = function(p)
        local f = io.open(p, "r")
        if f then
            f:close()
            return { is_file = true }
        end
        return nil
    end,
}
__BODY__
local dir = arg[1]
local path = dir .. "/state.json"

-- Repeated writes must keep working: this is the Windows bug.
assert(write_json(path, '{"n":1}'), "first write failed")
assert(write_json(path, '{"n":2}'), "second write failed")
assert(write_json(path, '{"n":3}'), "third write failed")
local f = assert(io.open(path, "r"))
local text = f:read("*a")
f:close()
assert(text == '{"n":3}', "unexpected content: " .. tostring(text))

-- A failed backup rename must leave the last valid state in place.
local real_rename = os.rename
os.rename = function(a, b)
    if b:sub(-4) == ".bak" then
        return nil, "simulated"
    end
    return real_rename(a, b)
end
assert(not write_json(path, '{"n":4}'), "write should have failed")
os.rename = real_rename
f = assert(io.open(path, "r"))
text = f:read("*a")
f:close()
assert(text == '{"n":3}', "last valid state lost: " .. tostring(text))

-- A failed install must roll the backup back.
os.rename = function(a, b)
    if a:sub(-4) == ".tmp" then
        return nil, "simulated"
    end
    return real_rename(a, b)
end
assert(not write_json(path, '{"n":5}'), "write should have failed")
os.rename = real_rename
f = assert(io.open(path, "r"))
text = f:read("*a")
f:close()
assert(text == '{"n":3}', "rollback lost the state: " .. tostring(text))

print("OK")
""".replace("__BODY__", body)
        with tempfile.TemporaryDirectory() as tmp:
            harness_path = Path(tmp) / "harness.lua"
            harness_path.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [runtime, str(harness_path), tmp],
                capture_output=True,
                text=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OK", result.stdout)

    def test_grid_stats_finish_values(self):
        # S3: the real grid_stats_finish, fed histograms built in-harness
        # from synthetic luma arrays exactly as analyze() accumulates them.
        runtime = _lua_runtime()
        if not runtime:
            self.skipTest("no Lua interpreter available")
        body = _extract_grid_stats_source()
        harness = """
__BODY__
local function stats_for(lumas)
    local hist, sum, sumsq, zeros = {}, 0, 0, 0
    for _, l in ipairs(lumas) do
        local bin = math.floor(l + 0.5)
        if bin < 0 then bin = 0 elseif bin > 255 then bin = 255 end
        hist[bin] = (hist[bin] or 0) + 1
        sum = sum + l
        sumsq = sumsq + l * l
        if l < 0.5 then zeros = zeros + 1 end
    end
    return grid_stats_finish(sum, sumsq, zeros, hist, #lumas)
end
local function approx(a, b) return math.abs(a - b) < 1e-9 end
local z = stats_for({0, 0, 0, 0})
assert(z.mean == 0 and z.std == 0 and z.p95 == 0 and z.zero_frac == 1, "all-zero case")
local m = stats_for({0, 0, 255, 255})
assert(approx(m.mean, 127.5) and approx(m.std, 127.5) and m.p95 == 255
    and approx(m.zero_frac, 0.5), "bimodal case")
local c = stats_for({10, 10, 10, 10})
assert(approx(c.mean, 10) and approx(c.std, 0) and c.p95 == 10
    and approx(c.zero_frac, 0), "constant case")
local arr = {}
for i = 1, 18 do arr[i] = 0 end
arr[19] = 100
arr[20] = 100
local p = stats_for(arr)
assert(p.p95 == 100, "p95 nearest-rank case: " .. tostring(p.p95))
print("OK")
""".replace("__BODY__", body)
        with tempfile.TemporaryDirectory() as tmp:
            harness_path = Path(tmp) / "harness.lua"
            harness_path.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [runtime, str(harness_path), tmp],
                capture_output=True,
                text=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
