"""Windows DACL tests: real ACLs inspected through platform_acl.

These run only on Windows. POSIX mode assertions live in the existing
suites (``test_webui.py`` / ``test_lux.py``) and stay exact there; on
Windows privacy is a DACL property and is asserted as one.
"""

import ctypes
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from ctypes import wintypes
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import platform_acl as acl  # noqa: E402
import mpv_ambilight as core  # noqa: E402
import paths  # noqa: E402
import webui  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "lux_bridge", ROOT / "contrib" / "lux-bridge.py"
)
bridge = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bridge)

FAKE_SID = "S-1-5-21-1-2-3-9999"

if os.name == "nt":
    _advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.DWORD),
    ]
    _advapi.SetFileSecurityW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
else:
    # The test classes below skip off Windows, but this module must still
    # import cleanly there (ctypes.WinDLL does not exist on POSIX).
    _advapi = None
    _kernel = None


def set_sddl(path, sddl):
    """Replace a fixture object's DACL (test setup only, real Win32)."""
    descriptor = ctypes.c_void_p()
    size = wintypes.DWORD()
    if not _advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, 1, ctypes.byref(descriptor), ctypes.byref(size)
    ):
        raise AssertionError(ctypes.FormatError(ctypes.get_last_error()))
    try:
        if not _advapi.SetFileSecurityW(str(path), 0x04 | 0x80000000, descriptor):
            raise AssertionError(ctypes.FormatError(ctypes.get_last_error()))
    finally:
        _kernel.LocalFree(descriptor)


def broad_directory(parent: Path, name: str = "broad") -> Path:
    """A user-owned directory that also grants Authenticated Users."""
    directory = parent / name
    directory.mkdir()
    user = acl.current_user_sid()
    set_sddl(
        directory,
        "D:(A;OICI;FA;;;S-1-5-11)"
        f"(A;OICI;FA;;;{user})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)",
    )
    return directory


def snapshot(path):
    info = acl.inspect_dacl(path)
    return (
        info.protected,
        info.owner_sid,
        tuple((e.sid, e.access_mask, e.ace_type, e.ace_flags) for e in info.entries),
    )


@unittest.skipUnless(os.name == "nt", "Windows DACL tests")
class PrivateDaclAsserts(unittest.TestCase):
    def assertPrivate(self, path, *, is_directory=False):
        info = acl.verify_private_dacl(path, is_directory=is_directory)
        sids = {entry.sid for entry in info.entries}
        self.assertTrue(sids.isdisjoint(acl.BROAD_SIDS), sids)
        self.assertTrue(
            acl.is_current_user_owner(info.owner_sid),
            f"unexpected owner {info.owner_sid}",
        )
        # Directory ACEs must inherit to objects created inside.
        if is_directory:
            for entry in info.entries:
                self.assertTrue(entry.ace_flags & 0x01, entry)
                self.assertTrue(entry.ace_flags & 0x02, entry)
        else:
            for entry in info.entries:
                self.assertEqual(entry.ace_flags & 0x03, 0, entry)
        return info


@unittest.skipUnless(os.name == "nt", "Windows DACL tests")
class AppDirectoryTests(PrivateDaclAsserts):
    def test_new_runtime_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}, clear=True):
                runtime = paths.runtime_dir()
            self.assertTrue(runtime.is_dir())
            self.assertPrivate(runtime, is_directory=True)

    def test_new_configuration_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"APPDATA": tmp}, clear=True):
                target = webui.config_path()
                webui.write_json(target, {"lights": {}})
            self.assertPrivate(target.parent, is_directory=True)
            self.assertPrivate(target)

    def test_existing_broad_directory_is_tightened(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = broad_directory(Path(tmp), "wiz-ambilight")
            secured = acl.ensure_app_directory(directory)
            self.assertPrivate(secured, is_directory=True)

    def test_tightening_preserves_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = broad_directory(Path(tmp), "wiz-ambilight")
            owner_before = acl.inspect_dacl(directory).owner_sid
            acl.ensure_app_directory(directory)
            self.assertEqual(acl.inspect_dacl(directory).owner_sid, owner_before)
            file_path = directory / "lights.json"
            file_path.write_text("{}", encoding="utf-8")
            owner_before = acl.inspect_dacl(file_path).owner_sid
            acl.secure_existing_file(file_path)
            self.assertEqual(acl.inspect_dacl(file_path).owner_sid, owner_before)
            self.assertPrivate(file_path)

    def test_refuses_directory_owned_by_another_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = acl.ensure_app_directory(Path(tmp) / "wiz-ambilight")
            before = snapshot(directory)
            # Simulate a foreign owner: neither the (patched) user SID nor
            # Administrators-with-membership may match the real owner,
            # which may be either depending on the host.
            with mock.patch.object(
                acl, "current_user_sid", return_value=FAKE_SID
            ), mock.patch.object(acl, "_user_is_administrator", return_value=False):
                with self.assertRaises(PermissionError):
                    acl.ensure_app_directory(directory)
            self.assertEqual(snapshot(directory), before)

    def test_administrators_group_ownership_counts_only_for_admins(self):
        # CI runners stamp new files with the Administrators group as
        # owner; that is the current user's own ownership only when the
        # user really is an administrator.
        user = acl.current_user_sid()
        with mock.patch.object(acl, "_user_is_administrator", return_value=True):
            self.assertTrue(acl.is_current_user_owner(user))
            self.assertTrue(acl.is_current_user_owner(acl.ADMINISTRATORS_SID))
            self.assertFalse(acl.is_current_user_owner(FAKE_SID))
        with mock.patch.object(acl, "_user_is_administrator", return_value=False):
            self.assertFalse(acl.is_current_user_owner(acl.ADMINISTRATORS_SID))
            self.assertTrue(acl.is_current_user_owner(user))
        self.assertFalse(acl.is_current_user_owner(None))

    def test_refuses_file_owned_by_another_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            file_path = Path(tmp) / "lights.json"
            file_path.write_text("{}", encoding="utf-8")
            before = snapshot(file_path)
            with mock.patch.object(
                acl, "current_user_sid", return_value=FAKE_SID
            ), mock.patch.object(acl, "_user_is_administrator", return_value=False):
                with self.assertRaises(PermissionError):
                    acl.secure_existing_file(file_path)
            self.assertEqual(snapshot(file_path), before)

    def test_no_broad_principals_after_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = acl.ensure_app_directory(Path(tmp) / "wiz-ambilight")
            info = acl.inspect_dacl(directory)
            self.assertEqual(
                {entry.sid for entry in info.entries},
                {
                    acl.current_user_sid(),
                    acl.SYSTEM_SID,
                    acl.ADMINISTRATORS_SID,
                },
            )

    def test_secure_existing_file_not_widened_when_tightened(self):
        with tempfile.TemporaryDirectory() as tmp:
            file_path = Path(tmp) / "lights.json"
            file_path.write_text("{}", encoding="utf-8")
            set_sddl(
                file_path,
                f"D:P(A;;FA;;;{acl.current_user_sid()})",
            )
            acl.secure_existing_file(file_path)
            entries = acl.inspect_dacl(file_path).entries
            self.assertEqual(
                [entry.sid for entry in entries], [acl.current_user_sid()]
            )


@unittest.skipUnless(os.name == "nt", "Windows DACL tests")
class CustomPathTests(PrivateDaclAsserts):
    def test_file_private_in_broad_parent_parent_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = broad_directory(Path(tmp))
            before = snapshot(parent)
            target = parent / "lights.json"
            webui.write_json(target, {"lights": {}})
            self.assertPrivate(target)
            self.assertEqual(snapshot(parent), before)
            self.assertEqual(json.loads(target.read_text()), {"lights": {}})

    def test_temp_dacl_verified_before_replace(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "lights.json"
            captured = {}
            original_replace = Path.replace

            def spy_replace(self_path, destination):
                captured["temp"] = acl.inspect_dacl(self_path)
                return original_replace(self_path, destination)

            with mock.patch.object(Path, "replace", spy_replace):
                webui.write_json(target, {"lights": {}})
            temp_info = captured["temp"]
            self.assertTrue(temp_info.protected)
            self.assertEqual(
                {entry.sid for entry in temp_info.entries},
                {
                    acl.current_user_sid(),
                    acl.SYSTEM_SID,
                    acl.ADMINISTRATORS_SID,
                },
            )
            # ...and the destination kept exactly that DACL.
            self.assertPrivate(target)

    def test_private_temp_file_is_private_before_first_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp) / "lux.json.1.tmp"
            with acl.open_private_temp_file(tmp_path) as handle:
                self.assertPrivate(tmp_path)
                handle.write(b"{}")
            self.assertTrue(acl.inspect_dacl(tmp_path).protected)

    def test_existing_sensitive_file_is_secured(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = broad_directory(Path(tmp))
            target = parent / "scenes.json"
            target.write_text("{}", encoding="utf-8")
            acl.secure_existing_file(target)
            self.assertPrivate(target)

    def test_scenes_round_trip_uses_a_dacl_on_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scenes.json"
            with mock.patch.dict(
                os.environ, {"WIZ_AMBILIGHT_SCENES_CONFIG": str(path)}
            ):
                saved = webui.save_scenes(
                    {"Movie": {"192.168.1.5": {"dimming": 50, "r": 1, "g": 2, "b": 3}}}
                )
                self.assertEqual(webui.load_scenes(), saved)
            self.assertPrivate(path)

    def test_failure_leaves_no_permissive_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "lights.json"
            with mock.patch.object(
                acl, "open_private_temp_file", side_effect=OSError(5, "denied")
            ):
                with self.assertRaises(OSError):
                    webui.write_json(target, {"lights": {}})
            self.assertFalse(target.exists())
            self.assertFalse(list(Path(tmp).glob("*.tmp")))

    def test_failure_preserves_existing_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "lights.json"
            webui.write_json(target, {"lights": {"a": 1}})
            before_content = target.read_text(encoding="utf-8")
            before_acl = snapshot(target)
            with mock.patch.object(
                acl, "open_private_temp_file", side_effect=OSError(5, "denied")
            ):
                with self.assertRaises(OSError):
                    webui.write_json(target, {"lights": {"b": 2}})
            self.assertEqual(target.read_text(encoding="utf-8"), before_content)
            self.assertEqual(snapshot(target), before_acl)

    def test_missing_intermediate_directory_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "missing" / "deeper" / "lights.json"
            with self.assertRaises(acl.PlatformAclError):
                webui.write_json(target, {"lights": {}})
            self.assertFalse((Path(tmp) / "missing").exists())


@unittest.skipUnless(os.name == "nt", "Windows DACL tests")
class LuaStateDirectoryTests(PrivateDaclAsserts):
    def test_state_path_in_protected_runtime_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}, clear=True):
                runtime = paths.runtime_dir()
            acl.require_private_directory_for_state(runtime)
            core.require_state_directory_on_windows(runtime / "state-1.json")
            state = runtime / "state-1.json"
            state.write_text("{}", encoding="utf-8")  # what Lua's io.open does
            sids = {entry.sid for entry in acl.inspect_dacl(state).entries}
            self.assertTrue(sids.isdisjoint(acl.BROAD_SIDS), sids)

    def test_state_path_in_unprotected_directory_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = broad_directory(Path(tmp))
            with self.assertRaises(acl.PlatformAclError) as caught:
                acl.require_private_directory_for_state(parent)
            self.assertIn(str(parent), str(caught.exception))
            with self.assertRaises(acl.PlatformAclError):
                core.require_state_directory_on_windows(parent / "state.json")

    def test_lua_backup_keeps_the_state_dacl(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = acl.ensure_app_directory(Path(tmp) / "wiz-ambilight")
            state = runtime / "state-1.json"
            tmp_path = runtime / "state-1.json.tmp"
            with acl.open_private_temp_file(tmp_path) as handle:
                handle.write(b'{"n": 1}')
            os.replace(tmp_path, state)
            before = snapshot(state)
            # The Stage 4.3 Windows dance: rename to .bak, install, drop.
            os.rename(state, Path(str(state) + ".bak"))
            self.assertEqual(snapshot(Path(str(state) + ".bak")), before)

    def test_reparse_point_paths_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "real"
            real.mkdir()
            link = Path(tmp) / "link"
            made = False
            try:
                os.symlink(real, link, target_is_directory=True)
                made = link.exists()
            except OSError:
                result = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(link), str(real)],
                    capture_output=True,
                    text=True,
                )
                made = result.returncode == 0 and link.exists()
            if not made:
                self.skipTest("cannot create a junction on this host")
            before = snapshot(real)
            with self.assertRaises(acl.PlatformAclError):
                acl.ensure_app_directory(link)
            with self.assertRaises(acl.PlatformAclError):
                acl.ensure_directory_for_write(link / "child")
            dangling = Path(tmp) / "state.json"
            (real / "state.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(acl.PlatformAclError):
                acl.secure_existing_file(link / "state.json")
            self.assertFalse(dangling.exists())
            self.assertEqual(snapshot(real), before)


@unittest.skipUnless(os.name == "nt", "Windows DACL tests")
class LuxAndStatsTests(PrivateDaclAsserts):
    def test_lux_bridge_output_is_protected(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = broad_directory(Path(tmp))
            target = parent / "lux.json"
            bridge.write_lux(target, 42.5)
            self.assertPrivate(target)
            self.assertEqual(json.loads(target.read_text()), {"lux": 42.5})
            bridge.write_lux(target, 10.0)
            self.assertPrivate(target)
            self.assertFalse(list(parent.glob("*.tmp")))

    def test_stats_writer_inherits_verified_runtime_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = acl.ensure_app_directory(Path(tmp) / "wiz-ambilight")
            self.assertTrue(acl.is_verified_directory(runtime))
            stats = runtime / "stats-1.json"
            core.write_json_atomic(stats, {"pid": 1})
            sids = {entry.sid for entry in acl.inspect_dacl(stats).entries}
            self.assertTrue(sids.isdisjoint(acl.BROAD_SIDS), sids)
            self.assertIn(acl.current_user_sid(), sids)

    def test_stats_writer_outside_verified_directory_secures_temp(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = broad_directory(Path(tmp))
            stats = parent / "stats-1.json"
            core.write_json_atomic(stats, {"pid": 1})
            self.assertPrivate(stats)


if __name__ == "__main__":
    unittest.main()
