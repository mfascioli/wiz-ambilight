"""Tests for the local web panel (no bulbs, no browser)."""

import ctypes
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mpv_ambilight as m  # noqa: E402
import paths  # noqa: E402
import webui  # noqa: E402


def make_config(**overrides):
    config = {
        "layout": "auto",
        "style": "hue",
        "brightness": 100,
        "mode": "attach",
        "media": "",
        "dry_run": False,
        "lights": {},
    }
    config.update(overrides)
    return config


class PathContractTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.windows = mock.patch.object(paths, "is_windows", return_value=True)
        self.windows_mock = self.windows.start()
        self.home = mock.patch.object(paths.Path, "home", return_value=Path("C:/Users/tester"))
        self.home.start()
        self.mkdir = mock.patch.object(paths.Path, "mkdir")
        self.mkdir.start()
        # Directory creation is a platform seam (POSIX mkdir / Windows
        # ACLs); these tests assert resolved paths only.
        self.ensure = mock.patch.object(
            paths, "_ensure_app_directory", side_effect=lambda path: path
        )
        self.ensure.start()

    def tearDown(self):
        self.ensure.stop()
        self.mkdir.stop()
        self.home.stop()
        self.windows.stop()
        self.env.stop()

    def test_windows_defaults_use_native_application_directories(self):
        os.environ["APPDATA"] = r"C:\Users\tester\AppData\Roaming"
        os.environ["LOCALAPPDATA"] = r"C:\Users\tester\AppData\Local"
        self.assertEqual(
            paths.config_dir(),
            Path(r"C:\Users\tester\AppData\Roaming") / "wiz-ambilight",
        )
        self.assertEqual(
            paths.runtime_dir(),
            Path(r"C:\Users\tester\AppData\Local") / "wiz-ambilight",
        )

    def test_xdg_runtime_and_config_override_windows_defaults(self):
        os.environ["XDG_CONFIG_HOME"] = r"C:\custom config"
        os.environ["XDG_RUNTIME_DIR"] = r"C:\custom runtime"
        os.environ["APPDATA"] = r"C:\ignored"
        os.environ["LOCALAPPDATA"] = r"C:\ignored"
        self.assertEqual(paths.config_dir(), Path(r"C:\custom config") / "wiz-ambilight")
        self.assertEqual(paths.runtime_dir(), Path(r"C:\custom runtime") / "wiz-ambilight")

    def test_empty_xdg_variables_fall_back_to_windows_defaults(self):
        os.environ["XDG_CONFIG_HOME"] = ""
        os.environ["XDG_RUNTIME_DIR"] = ""
        os.environ["APPDATA"] = r"C:\Users\tester\AppData\Roaming"
        os.environ["LOCALAPPDATA"] = r"C:\Users\tester\AppData\Local"
        self.assertEqual(
            paths.config_dir(),
            Path(r"C:\Users\tester\AppData\Roaming") / "wiz-ambilight",
        )
        self.assertEqual(
            paths.runtime_dir(),
            Path(r"C:\Users\tester\AppData\Local") / "wiz-ambilight",
        )

    def test_posix_fallbacks_remain_unchanged(self):
        self.windows_mock.return_value = False
        self.assertEqual(paths.config_dir(), Path("C:/Users/tester") / ".config" / "wiz-ambilight")
        self.assertEqual(paths.runtime_dir(), Path("/tmp") / "wiz-ambilight")

    def test_empty_windows_variables_use_home_fallbacks(self):
        os.environ["APPDATA"] = ""
        os.environ["LOCALAPPDATA"] = ""
        os.environ["USERPROFILE"] = r"C:\Users\tester"
        expected = Path(r"C:\Users\tester") / "AppData"
        self.assertEqual(paths.config_dir(), expected / "Roaming" / "wiz-ambilight")
        self.assertEqual(paths.runtime_dir(), expected / "Local" / "wiz-ambilight")

    def test_windows_home_drive_fallback_is_supported(self):
        os.environ["LOCALAPPDATA"] = ""
        os.environ["HOMEDRIVE"] = "C:"
        os.environ["HOMEPATH"] = r"\Users\tester"
        self.assertEqual(
            paths.runtime_dir(),
            Path(r"C:\Users\tester") / "AppData" / "Local" / "wiz-ambilight",
        )

    def test_windows_home_failure_is_explicit(self):
        with self.assertRaisesRegex(RuntimeError, "cannot resolve the Windows home"):
            paths.runtime_dir()

    def test_runtime_creation_failure_identifies_the_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["LOCALAPPDATA"] = tmp
            with mock.patch.object(
                paths, "_ensure_app_directory", side_effect=OSError("denied")
            ):
                with self.assertRaisesRegex(
                    RuntimeError, "could not create runtime directory"
                ):
                    paths.runtime_dir()

    def test_panel_and_core_use_the_same_runtime_resolver(self):
        os.environ["LOCALAPPDATA"] = r"C:\Users\tester\AppData\Local"
        self.assertEqual(webui.runtime_dir(), m.runtime_dir())

    def test_explicit_config_file_overrides_are_preserved(self):
        os.environ["WIZ_AMBILIGHT_GUI_CONFIG"] = r"C:\private config\lights.json"
        os.environ["WIZ_AMBILIGHT_SCENES_CONFIG"] = r"C:\private config\scenes.json"
        self.assertEqual(webui.config_path(), Path(r"C:\private config\lights.json"))
        self.assertEqual(webui.scenes_path(), Path(r"C:\private config\scenes.json"))

    def test_runtime_directory_is_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["LOCALAPPDATA"] = tmp
            self.ensure.stop()
            self.mkdir.stop()
            try:
                path = paths.runtime_dir()
                self.assertTrue(path.is_dir())
            finally:
                self.mkdir.start()
                self.ensure.start()


class LuaPathContractTests(unittest.TestCase):
    def test_lua_mirrors_python_runtime_precedence(self):
        source = (
            Path(__file__).resolve().parents[1] / "lua" / "wiz_ambilight.lua"
        ).read_text(encoding="utf-8")
        for fragment in (
            'local base = env("XDG_RUNTIME_DIR")',
            'base = env("LOCALAPPDATA")',
            '"/AppData/Local"',
            '"/tmp"',
            '"/" .. APP_NAME',
            'gsub("\\\\", "/")',
            'value ~= ""',
            'cannot resolve the Windows home directory',
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, source)
        self.assertNotIn('"mkdir", "-p"', source)
        self.assertIn("output directory does not exist", source)


class NormalizeTests(unittest.TestCase):
    def test_defaults(self):
        config = webui.normalize_config({}, m)
        self.assertEqual(config["style"], "hue")
        self.assertEqual(config["layout"], "auto")
        self.assertEqual(config["brightness"], 100)
        self.assertEqual(config["mode"], "attach")
        self.assertEqual(config["lights"], {})
        self.assertEqual(config["groups"], {})
        self.assertEqual(config["colors"], [])

    def test_rejects_bad_values(self):
        config = webui.normalize_config(
            {"style": "nope", "layout": "diagonal", "mode": "hack", "brightness": "x"},
            m,
        )
        self.assertEqual(config["style"], "hue")
        self.assertEqual(config["layout"], "auto")
        self.assertEqual(config["mode"], "attach")
        self.assertEqual(config["brightness"], 100)

    def test_director_defaults(self):
        config = webui.normalize_config({}, m)
        self.assertFalse(config["director_enabled"])
        self.assertEqual(config["director_sensitivity"], 1.0)
        self.assertEqual(config["director_rate_hz"], 2)
        self.assertTrue(config["director_effects"])
        for key in (
            "director_effect_breathing",
            "director_effect_candle",
            "director_effect_heartbeat",
            "director_effect_suspense",
            "director_effect_beat",
            "director_effect_flash",
        ):
            self.assertTrue(config[key], key)
        self.assertEqual(config["video_source"], "mpv")
        self.assertEqual(config["screen_monitor"], "")
        self.assertEqual(config["screen_fps"], 2)
        self.assertEqual(config["audio_source"], "mpv")
        self.assertFalse(config["director_audio_analyzer"])

    def test_director_sensitivity_clamps_like_other_floats(self):
        # The file's float pattern clamps into range (2.5 -> 2.0);
        # non-finite/non-numeric fall back to the neutral 1.0.
        norm = lambda value: webui.normalize_config(
            {"director_sensitivity": value}, m)["director_sensitivity"]
        self.assertEqual(norm(2.5), 2.0)
        self.assertEqual(norm(-1), 0.0)
        self.assertEqual(norm(1.5), 1.5)
        self.assertEqual(norm(float("nan")), 1.0)
        self.assertEqual(norm(float("inf")), 1.0)
        self.assertEqual(norm(float("-inf")), 1.0)
        self.assertEqual(norm("bad"), 1.0)
        self.assertEqual(norm(None), 1.0)

    def test_director_rate_and_screen_fps_clamp(self):
        norm_rate = lambda value: webui.normalize_config(
            {"director_rate_hz": value}, m)["director_rate_hz"]
        self.assertEqual(norm_rate(0), 1)
        self.assertEqual(norm_rate(99), 5)
        self.assertEqual(norm_rate("x"), 2)
        norm_fps = lambda value: webui.normalize_config(
            {"screen_fps": value}, m)["screen_fps"]
        self.assertEqual(norm_fps(0), 1)
        self.assertEqual(norm_fps(99), 5)
        self.assertEqual(norm_fps(None), 2)

    def test_screen_monitor_rules(self):
        norm = lambda value: webui.normalize_config(
            {"screen_monitor": value}, m)["screen_monitor"]
        self.assertEqual(norm("-foo"), "")            # leading dash rejected
        self.assertEqual(norm("x" * 65), "")          # > 64 rejected, not truncated
        self.assertEqual(norm("y" * 64), "y" * 64)    # exactly 64 kept
        self.assertEqual(norm("DP-1"), "DP-1")
        self.assertEqual(norm("My Monitor 1"), "My Monitor 1")  # spaces kept
        self.assertEqual(norm("bad\tname"), "")       # non-printable rejected
        self.assertEqual(norm(None), "")
        self.assertEqual(norm(3), "3")
        # S5a review trim: surrounding whitespace goes before validation.
        self.assertEqual(norm("  DISPLAY1  "), "DISPLAY1")
        self.assertEqual(norm("  -foo "), "")         # dash after trim rejected

    def test_source_enums_fall_back_to_defaults(self):
        config = webui.normalize_config(
            {"video_source": "projector", "audio_source": "microphone"}, m)
        self.assertEqual(config["video_source"], "mpv")
        self.assertEqual(config["audio_source"], "mpv")
        config = webui.normalize_config(
            {"video_source": "screen", "audio_source": "system"}, m)
        self.assertEqual(config["video_source"], "screen")
        self.assertEqual(config["audio_source"], "system")

    def test_director_bools_and_old_config_migration(self):
        # Old saved config without any S5a keys: defaults, nothing broken.
        old = {"style": "hue", "lights": {"192.0.2.11": {"enabled": True}}}
        config = webui.normalize_config(old, m)
        self.assertFalse(config["director_enabled"])
        self.assertEqual(config["video_source"], "mpv")
        config = webui.normalize_config(
            {"director_enabled": 1, "director_effect_beat": 0,
             "director_audio_analyzer": 1}, m)
        self.assertTrue(config["director_enabled"])
        self.assertFalse(config["director_effect_beat"])
        self.assertTrue(config["director_audio_analyzer"])

    def test_clamps_brightness(self):
        self.assertEqual(webui.normalize_config({"brightness": 2}, m)["brightness"], 10)
        self.assertEqual(webui.normalize_config({"brightness": 900}, m)["brightness"], 100)

    def test_vibrance_defaults_and_clamps(self):
        self.assertEqual(webui.normalize_config({}, m)["vibrance"], 1.0)
        self.assertEqual(webui.normalize_config({"vibrance": 0.5}, m)["vibrance"], 0.5)
        self.assertEqual(webui.normalize_config({"vibrance": 9}, m)["vibrance"], 2.0)
        self.assertEqual(webui.normalize_config({"vibrance": -1}, m)["vibrance"], 0.0)
        self.assertEqual(webui.normalize_config({"vibrance": "x"}, m)["vibrance"], 1.0)

    def test_white_leds_is_a_boolean(self):
        self.assertFalse(webui.normalize_config({}, m)["white_leds"])
        self.assertTrue(webui.normalize_config({"white_leds": 1}, m)["white_leds"])
        self.assertFalse(webui.normalize_config({"white_leds": 0}, m)["white_leds"])

    def test_audio_dynamics_defaults_and_clamps(self):
        config = webui.normalize_config({}, m)
        self.assertEqual(config["react_threshold"], m.AUDIO_THRESHOLD_DB)
        self.assertEqual(config["react_attack"], 1.0)
        self.assertEqual(config["react_release"], 55.0)
        self.assertEqual(config["react_punch"], m.AUDIO_PUNCH)
        self.assertEqual(
            webui.normalize_config({"react_threshold": -99}, m)["react_threshold"],
            -36.0,
        )
        self.assertEqual(
            webui.normalize_config({"react_threshold": -40}, m)["react_threshold"],
            -36.0,
        )
        self.assertEqual(
            webui.normalize_config({"react_threshold": 4}, m)["react_threshold"],
            0.0,
        )
        self.assertEqual(
            webui.normalize_config({"react_attack": -1}, m)["react_attack"], 0.0
        )
        self.assertEqual(
            webui.normalize_config({"react_release": 1}, m)["react_release"], 20.0
        )
        self.assertEqual(
            webui.normalize_config({"react_punch": 9}, m)["react_punch"], 4.0
        )
        self.assertEqual(
            webui.normalize_config({"react_punch": "x"}, m)["react_punch"], 3.0
        )

    def test_sampling_defaults_and_normalization(self):
        config = webui.normalize_config({}, m)
        self.assertEqual(config["sampling"], "auto")
        self.assertEqual(config["sampling_fps"], 15)
        self.assertEqual(config["sampling_grid"], 80)
        self.assertEqual(config["sampling_block"], 1)
        self.assertEqual(config["sampling_capture"], "auto")

        bad = webui.normalize_config(
            {
                "sampling": "ultra",
                "sampling_fps": 99,
                "sampling_grid": 5,
                "sampling_block": 9,
                "sampling_capture": "gpu",
            },
            m,
        )
        self.assertEqual(bad["sampling"], "auto")
        self.assertEqual(bad["sampling_fps"], 30)
        self.assertEqual(bad["sampling_grid"], 24)
        self.assertEqual(bad["sampling_block"], 4)
        self.assertEqual(bad["sampling_capture"], "auto")

    def test_known_sampling_profiles_survive(self):
        for profile in ("auto", "manual", *m.SAMPLING_PROFILES):
            with self.subTest(profile=profile):
                self.assertEqual(
                    webui.normalize_config({"sampling": profile}, m)["sampling"], profile
                )

    def test_reaction_defaults_and_normalization(self):
        config = webui.normalize_config({}, m)
        self.assertEqual(config["react"], "color")
        self.assertEqual(config["react_amount"], 0.8)
        self.assertEqual(config["react_target"], 0.45)
        self.assertFalse(config["auto_lux"])
        self.assertEqual(config["lux_target"], 50.0)
        self.assertEqual(config["react_profile"], "balanced")
        self.assertEqual(config["react_eq_bands"], m.DEFAULT_EQ_BANDS)
        self.assertEqual(len(config["react_eq"]), m.DEFAULT_EQ_BANDS)
        self.assertEqual(config["react_eq"][0]["gain"], 0.0)
        self.assertEqual(
            [band["freq"] for band in config["react_eq"]],
            [round(freq, 2) for freq in m.default_eq_freqs(m.DEFAULT_EQ_BANDS)],
        )
        self.assertEqual(
            config["react_bands"], list(m.BAND_COLOR_PALETTE[: m.DEFAULT_EQ_BANDS])
        )
        self.assertEqual(config["react_auto"], "off")
        self.assertEqual(config["react_active_bands"], False)
        self.assertEqual(config["react_eq_enabled"], True)
        self.assertEqual(config["react_eq_scale"], 100.0)
        self.assertEqual(config["react_eq_adaptive"], True)
        self.assertEqual(config["react_comp_enabled"], True)
        off = webui.normalize_config(
            {
                "react_eq_enabled": False,
                "react_eq_scale": 500,
                "react_eq_adaptive": False,
                "react_comp_enabled": False,
            },
            m,
        )
        self.assertFalse(off["react_eq_enabled"])
        self.assertEqual(off["react_eq_scale"], m.EQ_SCALE_MAX)
        self.assertFalse(off["react_eq_adaptive"])
        self.assertFalse(off["react_comp_enabled"])
        self.assertEqual(config["react_color_mode"], "bands")
        self.assertEqual(config["react_color_a"], m.DEFAULT_AUDIO_COLOR_A)
        self.assertEqual(config["react_color_b"], m.DEFAULT_AUDIO_COLOR_B)
        self.assertEqual(
            config["react_color_range"],
            [color.lower() for color in m.DEFAULT_AUDIO_COLOR_RANGE],
        )

        bad = webui.normalize_config(
            {
                "react": "strobe",
                "react_amount": 9,
                "react_target": "x",
                "auto_lux": 1,
                "react_profile": "extreme",
                "react_bands": ["#FF0000"],
                "react_eq_bands": 99,
                "react_auto": "neon",
                "react_color_mode": "neon",
                "react_color_a": "nope",
                "react_color_b": "#ABCDEF",
                "react_color_range": ["#FF0000", "nope", "#00FF00"],
            },
            m,
        )
        self.assertEqual(bad["react"], "color")
        self.assertEqual(bad["react_amount"], 1.0)
        self.assertEqual(bad["react_target"], 0.45)
        self.assertTrue(bad["auto_lux"])
        self.assertEqual(bad["react_profile"], "balanced")
        self.assertEqual(bad["react_eq_bands"], m.MAX_BANDS)
        self.assertEqual(len(bad["react_eq"]), m.MAX_BANDS)
        self.assertEqual(bad["react_auto"], "off")
        self.assertEqual(bad["react_bands"][0], "#ff0000")
        self.assertEqual(
            bad["react_bands"][1:], list(m.BAND_COLOR_PALETTE[1 : m.MAX_BANDS])
        )
        self.assertEqual(bad["react_color_mode"], "bands")
        self.assertEqual(bad["react_color_a"], m.DEFAULT_AUDIO_COLOR_A)
        self.assertEqual(bad["react_color_b"], "#abcdef")
        self.assertEqual(bad["react_color_range"][0], "#ff0000")
        self.assertEqual(
            bad["react_color_range"][1],
            m.DEFAULT_AUDIO_COLOR_RANGE[1].lower(),
        )
        self.assertEqual(bad["react_color_range"][2], "#00ff00")
        self.assertEqual(
            bad["react_color_range"][3:],
            [color.lower() for color in m.DEFAULT_AUDIO_COLOR_RANGE[3:]],
        )

        self.assertEqual(
            webui.normalize_config({"react_amount": -3}, m)["react_amount"], 0.0
        )
        self.assertEqual(
            webui.normalize_config({"react_target": 2}, m)["react_target"], 0.95
        )
        self.assertEqual(
            webui.normalize_config({"lux_target": 0}, m)["lux_target"], 1.0
        )
        self.assertEqual(
            webui.normalize_config({"lux_target": 99999}, m)["lux_target"],
            m.LUX_TARGET_MAX,
        )
        self.assertEqual(
            webui.normalize_config({"lux_target": "x"}, m)["lux_target"],
            m.LUX_TARGET,
        )

    def test_every_reaction_survives_normalization(self):
        for reaction in m.REACTIONS:
            with self.subTest(reaction=reaction):
                self.assertEqual(
                    webui.normalize_config({"react": reaction}, m)["react"], reaction
                )

    def test_groups_and_saved_colors_are_normalized(self):
        config = webui.normalize_config(
            {
                "lights": {"10.0.0.1": {}, "10.0.0.2": {}},
                "groups": {
                    "Desk": ["10.0.0.1", "10.0.0.9", "10.0.0.1"],
                    "Empty": [],
                    "  ": ["10.0.0.2"],
                    7: [],
                },
                "colors": [
                    "#ABCDEF",
                    "red",
                    "#abcdef",
                    {"hex": "#123456", "brightness": 35},
                    {"hex": "#12345", "brightness": 70},
                    {"hex": "#654321", "brightness": 900},
                    {"hex": "#abcdef", "brightness": 55},
                    {"brightness": 20},
                ],
            },
            m,
        )
        self.assertEqual(config["groups"], {"Desk": ["10.0.0.1"]})
        self.assertEqual(config["group_colors"], {"Desk": m.GROUP_COLOR_PALETTE[0]})
        self.assertEqual(config["group_dims"], {"Desk": 100})
        decorated = webui.normalize_config(
            {
                "lights": {"10.0.0.1": {}, "10.0.0.2": {}},
                "groups": {"Desk": ["10.0.0.1"], "Wall": ["10.0.0.2"]},
                "group_colors": {"Desk": "#ABCDEF", "Wall": "nope"},
                "group_dims": {"Desk": 42, "Wall": 900},
            },
            m,
        )
        self.assertEqual(decorated["group_colors"]["Desk"], "#abcdef")
        self.assertEqual(decorated["group_colors"]["Wall"], m.GROUP_COLOR_PALETTE[1])
        self.assertEqual(decorated["group_dims"], {"Desk": 42, "Wall": 100})
        self.assertEqual(
            config["colors"],
            [
                {"hex": "#abcdef", "brightness": 55},
                {"hex": "#123456", "brightness": 35},
                {"hex": "#654321", "brightness": 100},
            ],
        )

    def test_light_fields(self):
        config = webui.normalize_config(
            {
                "lights": {
                    "192.168.1.5": {
                        "name": "x" * 90,
                        "enabled": 0,
                        "zone": "sideways",
                        "mac": "D8:A0:11:54:F8:18",
                    },
                    "not-an-ip": {"name": "ignored"},
                }
            },
            m,
        )
        light = config["lights"]["192.168.1.5"]
        self.assertEqual(len(light["name"]), 40)
        self.assertFalse(light["enabled"])
        self.assertEqual(light["zone"], "")
        self.assertEqual(light["mac"], "d8a01154f818")
        self.assertNotIn("not-an-ip", config["lights"])

    def test_control_characters_are_stripped_from_names(self):
        config = webui.normalize_config(
            {"lights": {"192.168.1.5": {"name": "Sofa\n\x00glow"}}}, m
        )
        self.assertEqual(config["lights"]["192.168.1.5"]["name"], "Sofaglow")


class DiscoveryMergeTests(unittest.TestCase):
    def test_range_order_migrates_old_and_invalid_entries(self):
        config = webui.normalize_config(
            {
                "lights": {
                    "10.0.0.8": {},
                    "10.0.0.2": {"range_order": 4},
                    "10.0.0.3": {"range_order": 4},
                    "10.0.0.4": {"range_order": "bad"},
                }
            },
            m,
        )
        orders = [entry["range_order"] for entry in config["lights"].values()]
        self.assertEqual(config["lights"]["10.0.0.2"]["range_order"], 4)
        self.assertEqual(len(orders), len(set(orders)))
        self.assertTrue(all(isinstance(order, int) and order >= 0 for order in orders))

    def test_new_bulb_is_added(self):
        config = make_config()
        webui.merge_discovered(
            config,
            {"192.168.1.9": {"model": "ESP24", "firmware": "1.38", "mac": "aabbccddeeff"}},
        )
        self.assertIn("192.168.1.9", config["lights"])
        self.assertEqual(config["lights"]["192.168.1.9"]["model"], "ESP24")

    def test_mac_migration_keeps_name_and_zone(self):
        config = make_config(
            lights={
                "192.168.1.5": {
                    "name": "Sofa",
                    "enabled": False,
                    "zone": "left",
                    "model": "",
                    "mac": "d8a01154f818",
                    "firmware": "",
                    "range_order": 3,
                }
            }
        )
        webui.merge_discovered(
            config,
            {"192.168.1.42": {"model": "ESP24", "mac": "d8a01154f818"}},
        )
        self.assertNotIn("192.168.1.5", config["lights"])
        moved = config["lights"]["192.168.1.42"]
        self.assertEqual(moved["name"], "Sofa")
        self.assertEqual(moved["zone"], "left")
        self.assertFalse(moved["enabled"])
        self.assertEqual(moved["range_order"], 3)

    def test_new_bulb_is_appended_without_reordering_existing_lights(self):
        config = make_config(
            lights={
                "10.0.0.2": {"range_order": 7},
                "10.0.0.1": {"range_order": 2},
            }
        )
        webui.merge_discovered(
            config,
            {"10.0.0.9": {"model": "ESP24", "mac": "aabbccddeeff"}},
        )
        self.assertEqual(config["lights"]["10.0.0.1"]["range_order"], 2)
        self.assertEqual(config["lights"]["10.0.0.2"]["range_order"], 7)
        self.assertEqual(config["lights"]["10.0.0.9"]["range_order"], 8)


class ZoneTests(unittest.TestCase):
    def test_zones_follow_layout(self):
        config = make_config(
            lights={
                "10.0.0.1": {"enabled": True},
                "10.0.0.2": {"enabled": True},
            }
        )
        self.assertEqual(webui.effective_zones(config, m), ["left", "right"])

    def test_explicit_zone_wins(self):
        config = make_config(
            lights={
                "10.0.0.1": {"enabled": True, "zone": "top"},
                "10.0.0.2": {"enabled": True, "zone": ""},
            }
        )
        self.assertEqual(webui.effective_zones(config, m), ["top", "right"])

    def test_disabled_lights_are_skipped(self):
        config = make_config(
            lights={
                "10.0.0.1": {"enabled": False},
                "10.0.0.2": {"enabled": True},
            }
        )
        self.assertEqual(webui.effective_zones(config, m), ["all"])

    def test_duplicate_zones_are_preserved(self):
        self.assertEqual(m.split_list("left,left,right"), ["left", "left", "right"])
        self.assertEqual(m.parse_lights("left,left,right"), ["left", "right"])


class CommandTests(unittest.TestCase):
    def test_attach_command(self):
        config = make_config(
            lights={
                "10.0.0.1": {"enabled": True},
                "10.0.0.2": {"enabled": True},
            }
        )
        argv, ips, zones = webui.build_command(config, m, demo=True)
        self.assertEqual(ips, ["10.0.0.1", "10.0.0.2"])
        self.assertEqual(zones, ["left", "right"])
        self.assertIn("--attach", argv)
        self.assertIn("--dry-run", argv)
        self.assertEqual(argv[argv.index("--zones") + 1], "left,right")
        self.assertEqual(argv[argv.index("--sampling") + 1], "auto")

    def test_range_order_is_transmitted_without_reordering_normal_lights(self):
        config = make_config(
            react_color_mode="range",
            lights={
                "10.0.0.2": {"enabled": True, "range_order": 1},
                "10.0.0.1": {"enabled": True, "range_order": 0},
            },
        )
        argv, ips, _zones = webui.build_command(config, m, demo=True)
        self.assertEqual(ips, ["10.0.0.2", "10.0.0.1"])
        self.assertEqual(
            json.loads(argv[argv.index("--react-range-order") + 1]),
            ["10.0.0.1", "10.0.0.2"],
        )

        config["react_color_mode"] = "single"
        argv, ips, _zones = webui.build_command(config, m, demo=True)
        self.assertEqual(ips, ["10.0.0.2", "10.0.0.1"])
        self.assertNotIn("--react-range-order", argv)

    def test_device_power_flags(self):
        base = make_config(lights={"10.0.0.1": {"enabled": True}})
        argv, _ips, _zones = webui.build_command(base, m, demo=True)
        self.assertNotIn("--no-react-eq", argv)
        self.assertNotIn("--no-react-comp", argv)
        off = make_config(
            lights={"10.0.0.1": {"enabled": True}},
            react_eq_enabled=False,
            react_comp_enabled=False,
        )
        argv, _ips, _zones = webui.build_command(off, m, demo=True)
        self.assertIn("--no-react-eq", argv)
        self.assertIn("--no-react-comp", argv)

    def test_director_flags_only_when_enabled(self):
        config = make_config(
            lights={"10.0.0.1": {"enabled": True}},
            director_enabled=True,
            director_sensitivity=1.5,
            director_rate_hz=3,
        )
        argv, _ips, _zones = webui.build_command(config, m, demo=True)
        self.assertIn("--director", argv)
        self.assertEqual(argv[argv.index("--director-sensitivity") + 1], "1.5")
        self.assertEqual(argv[argv.index("--director-rate-hz") + 1], "3")

        off = make_config(lights={"10.0.0.1": {"enabled": True}})
        argv, _ips, _zones = webui.build_command(off, m, demo=True)
        self.assertNotIn("--director", argv)
        self.assertNotIn("--director-sensitivity", argv)
        self.assertNotIn("--director-rate-hz", argv)

    def test_source_flags_travel_effects_gated_by_director(self):
        # S6: source flags always travel; effect tokens only with the
        # Director on. director_audio_analyzer stays flagless (D3).
        config = make_config(
            lights={"10.0.0.1": {"enabled": True}},
            director_enabled=True,
            video_source="screen",
            screen_monitor="DP-1",
            screen_fps=4,
            audio_source="system",
            director_effects=True,
            director_effect_beat=False,
            director_effect_flash=True,
            director_audio_analyzer=True,
        )
        argv, _ips, _zones = webui.build_command(config, m, demo=True)
        self.assertEqual(argv[argv.index("--video-source") + 1], "screen")
        self.assertEqual(argv[argv.index("--audio-source") + 1], "system")
        self.assertEqual(argv[argv.index("--screen-fps") + 1], "4")
        self.assertEqual(argv[argv.index("--screen-monitor") + 1], "DP-1")
        self.assertIn("--director-effects", argv)
        self.assertIn("--no-director-effect-beat", argv)
        self.assertIn("--director-effect-flash", argv)
        self.assertIn("--director-effect-breathing", argv)
        self.assertNotIn("--director-audio-analyzer", " ".join(argv))

    def test_source_defaults_travel_director_off_has_no_effect_tokens(self):
        config = make_config(lights={"10.0.0.1": {"enabled": True}})
        argv, _ips, _zones = webui.build_command(config, m, demo=True)
        self.assertEqual(argv[argv.index("--video-source") + 1], "mpv")
        self.assertEqual(argv[argv.index("--audio-source") + 1], "mpv")
        self.assertEqual(argv[argv.index("--screen-fps") + 1], "2")
        self.assertNotIn("--screen-monitor", argv)
        self.assertNotIn("--director", argv)
        self.assertNotIn("--director-effects", argv)
        self.assertNotIn("--no-director-effects", argv)
        self.assertFalse([a for a in argv if "director-effect" in a])

    def test_white_leds_flag(self):
        config = make_config(
            white_leds=True,
            lights={"10.0.0.1": {"enabled": True}},
        )
        argv, _ips, _zones = webui.build_command(config, m, demo=True)
        self.assertIn("--white-leds", argv)

        plain, _ips, _zones = webui.build_command(
            make_config(lights={"10.0.0.1": {"enabled": True}}),
            m,
            demo=True,
        )
        self.assertNotIn("--white-leds", plain)

    def test_manual_sampling_passes_every_knob(self):
        config = make_config(
            sampling="manual",
            sampling_fps=12,
            sampling_grid=96,
            sampling_block=3,
            sampling_capture="source",
        )
        config["lights"] = {"10.0.0.1": {"enabled": True}}
        argv, _ips, _zones = webui.build_command(config, m)
        self.assertEqual(argv[argv.index("--fps") + 1], "12")
        self.assertEqual(argv[argv.index("--sample-grid") + 1], "96")
        self.assertEqual(argv[argv.index("--sample-block") + 1], "3")
        self.assertEqual(argv[argv.index("--capture") + 1], "source")

    def test_reaction_flags_are_passed_to_the_sync(self):
        colors = [
            "#010203",
            "#040506",
            "#070809",
            "#0a0b0c",
            "#0d0e0f",
            "#101112",
            "#131415",
            "#161718",
        ]
        eq = [
            {"freq": 80.0, "gain": -6.0, "q": 2.0, "lamp": 0},
            {"freq": 2400.0, "gain": 3.5, "q": 0.8, "lamp": 1},
        ]
        config = make_config(
            react="beat",
            react_amount=0.55,
            react_target=0.6,
            auto_lux=True,
            lux_target=35,
            react_profile="strong",
            react_eq_bands=8,
            react_eq=eq,
            react_bands=colors,
            react_auto="hybrid",
            react_active_bands=True,
            react_color_mode="rainbow",
            react_color_a="#112233",
            react_color_b="#445566",
            react_threshold=-24,
            react_attack=2,
            react_release=60,
            react_punch=3.5,
        )
        config["lights"] = {"10.0.0.1": {"enabled": True}}
        argv, _ips, _zones = webui.build_command(config, m)
        self.assertEqual(argv[argv.index("--react") + 1], "beat")
        self.assertEqual(argv[argv.index("--react-amount") + 1], "0.55")
        self.assertEqual(argv[argv.index("--react-target") + 1], "0.6")
        self.assertIn("--auto-lux", argv)
        self.assertEqual(argv[argv.index("--lux-target") + 1], "35")
        self.assertEqual(argv[argv.index("--react-profile") + 1], "strong")
        self.assertEqual(argv[argv.index("--react-eq-bands") + 1], "8")
        self.assertEqual(argv[argv.index("--react-eq-scale") + 1], "100")
        self.assertNotIn("--no-react-eq-adaptive", argv)
        passed_eq = json.loads(argv[argv.index("--react-eq") + 1])
        self.assertEqual(len(passed_eq), 8)
        by_freq = {band["freq"]: band for band in passed_eq}
        low, high = by_freq[80.0], by_freq[2400.0]
        for band, source in ((low, eq[0]), (high, eq[1])):
            self.assertEqual(band["freq"], source["freq"])
            self.assertEqual(band["gain"], source["gain"])
            self.assertEqual(band["q"], source["q"])
            self.assertEqual(band["lamp"], source["lamp"])
            # Shapes default to a bell at 24 dB/oct when the config omits them.
            self.assertEqual(band["type"], "bell")
            self.assertEqual(band["slope"], m.EQ_DEFAULT_SLOPE)
            self.assertFalse(band["solo"])
        self.assertEqual(argv[argv.index("--react-auto") + 1], "hybrid")
        self.assertIn("--react-active-bands", argv)
        self.assertEqual(
            argv[argv.index("--react-bands") + 1],
            ",".join(colors),
        )
        self.assertEqual(argv[argv.index("--react-color-mode") + 1], "rainbow")
        self.assertEqual(argv[argv.index("--react-color-a") + 1], "#112233")
        self.assertEqual(argv[argv.index("--react-color-b") + 1], "#445566")
        self.assertEqual(
            json.loads(argv[argv.index("--react-color-range") + 1]),
            [color.lower() for color in m.DEFAULT_AUDIO_COLOR_RANGE],
        )
        self.assertEqual(argv[argv.index("--react-threshold") + 1], "-24")
        self.assertEqual(argv[argv.index("--react-attack") + 1], "2")
        self.assertEqual(argv[argv.index("--react-release") + 1], "60")
        self.assertEqual(argv[argv.index("--react-punch") + 1], "3.5")

    def test_eq_shapes_and_solo_reach_the_sync(self):
        config = make_config(
            react="vu",
            react_eq_bands=4,
            react_eq=[
                {"freq": 60, "type": "lowpass", "slope": 48, "gain": 0, "q": 1.4},
                {"freq": 300, "type": "bandpass", "slope": 12, "gain": 0, "q": 2.4},
                {"freq": 2000, "type": "notch", "gain": 0, "q": 4, "solo": True},
                {"freq": 9000, "type": "highpass", "slope": 24, "gain": 0, "q": 1.4},
            ],
        )
        config["lights"] = {"10.0.0.1": {"enabled": True}}
        argv, _ips, _zones = webui.build_command(config, m)
        passed = json.loads(argv[argv.index("--react-eq") + 1])
        self.assertEqual(
            [(band["type"], band["slope"], band["solo"]) for band in passed],
            [
                ("lowpass", 48, False),
                ("bandpass", 12, False),
                ("notch", 24, True),
                ("highpass", 24, False),
            ],
        )

    def test_eq_scale_adaptive_and_enabled_reach_the_sync(self):
        config = make_config(
            react="vu",
            react_eq_bands=2,
            react_eq_scale=150,
            react_eq_adaptive=False,
            react_eq=[
                {"freq": 100, "gain": 6, "enabled": False},
                {"freq": 2000, "gain": 3},
            ],
        )
        config["lights"] = {"10.0.0.1": {"enabled": True}}
        argv, _ips, _zones = webui.build_command(config, m)
        self.assertEqual(argv[argv.index("--react-eq-scale") + 1], "150")
        self.assertIn("--no-react-eq-adaptive", argv)
        passed = json.loads(argv[argv.index("--react-eq") + 1])
        self.assertFalse(passed[0]["enabled"])
        self.assertTrue(passed[1]["enabled"])

    def test_auto_lux_is_opt_in(self):
        config = make_config()
        config["lights"] = {"10.0.0.1": {"enabled": True}}
        argv, _ips, _zones = webui.build_command(config, m)
        self.assertNotIn("--auto-lux", argv)

    def test_vibrance_is_passed_to_the_sync(self):
        config = make_config(vibrance=1.5)
        config["lights"] = {"10.0.0.1": {"enabled": True}}
        argv, _ips, _zones = webui.build_command(config, m)
        self.assertEqual(argv[argv.index("--vibrance") + 1], "1.5")

        old = make_config()
        old.pop("vibrance", None)
        old["lights"] = {"10.0.0.1": {"enabled": True}}
        argv, _ips, _zones = webui.build_command(old, m)
        self.assertEqual(argv[argv.index("--vibrance") + 1], "1")

    def test_reaction_flags_use_defaults_for_old_configs(self):
        config = make_config()
        config.pop("react_profile", None)
        config.pop("react_bands", None)
        config["lights"] = {"10.0.0.1": {"enabled": True}}
        argv, _ips, _zones = webui.build_command(config, m)
        self.assertEqual(argv[argv.index("--react-profile") + 1], "balanced")
        self.assertEqual(
            argv[argv.index("--react-bands") + 1],
            ",".join(m.BAND_COLOR_PALETTE[: m.DEFAULT_EQ_BANDS]),
        )
        self.assertEqual(
            argv[argv.index("--react-eq-bands") + 1],
            str(m.DEFAULT_EQ_BANDS),
        )
        eq = json.loads(argv[argv.index("--react-eq") + 1])
        self.assertEqual(len(eq), m.DEFAULT_EQ_BANDS)
        self.assertEqual(eq[0]["freq"], m.default_eq_freqs(8)[0])
        self.assertEqual(argv[argv.index("--react-auto") + 1], "off")
        self.assertNotIn("--react-active-bands", argv)
        self.assertEqual(argv[argv.index("--react-color-mode") + 1], "bands")
        self.assertEqual(
            argv[argv.index("--react-color-a") + 1], m.DEFAULT_AUDIO_COLOR_A
        )
        self.assertEqual(
            argv[argv.index("--react-color-b") + 1], m.DEFAULT_AUDIO_COLOR_B
        )
        self.assertEqual(
            json.loads(argv[argv.index("--react-color-range") + 1]),
            [color.lower() for color in m.DEFAULT_AUDIO_COLOR_RANGE],
        )
        self.assertEqual(argv[argv.index("--react-threshold") + 1], "-18")
        self.assertEqual(argv[argv.index("--react-attack") + 1], "1")
        self.assertEqual(argv[argv.index("--react-release") + 1], "55")
        self.assertEqual(argv[argv.index("--react-punch") + 1], "3")

    def test_missing_reaction_keys_fall_back_to_color(self):
        config = make_config()
        config.pop("react", None)
        config["lights"] = {"10.0.0.1": {"enabled": True}}
        argv, _ips, _zones = webui.build_command(config, m)
        self.assertEqual(argv[argv.index("--react") + 1], "color")

    def test_launch_command_includes_media(self):
        config = make_config(mode="launch", media="/media/movie.mkv")
        config["lights"] = {"10.0.0.1": {"enabled": True}}
        argv, _ips, _zones = webui.build_command(config, m)
        self.assertEqual(argv[-1], "/media/movie.mkv")
        self.assertNotIn("--attach", argv)

    def test_no_lights_is_an_error(self):
        with self.assertRaises(ValueError):
            webui.build_command(make_config(), m)

    def test_launch_without_media_is_an_error(self):
        config = make_config(mode="launch")
        config["lights"] = {"10.0.0.1": {"enabled": True}}
        with self.assertRaises(ValueError):
            webui.build_command(config, m)

    def test_media_cannot_smuggle_mpv_options(self):
        config = make_config(mode="launch", media="--script=/tmp/evil.lua")
        config["lights"] = {"10.0.0.1": {"enabled": True}}
        with self.assertRaises(ValueError):
            webui.build_command(config, m)

    def test_media_with_control_characters_is_rejected(self):
        config = make_config(mode="launch", media="movie.mkv\n--script=x")
        config["lights"] = {"10.0.0.1": {"enabled": True}}
        with self.assertRaises(ValueError):
            webui.build_command(config, m)

    def test_identify_rejects_unknown_ip(self):
        panel = webui.Panel(m, demo=True)
        with self.assertRaises(ValueError):
            panel.identify("8.8.8.8")
        with self.assertRaises(ValueError):
            panel.set_power("8.8.8.8", True)


class DemoPanelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("WIZ_AMBILIGHT_GUI_CONFIG")
        self.old_scenes = os.environ.get("WIZ_AMBILIGHT_SCENES_CONFIG")
        self.old_runtime = os.environ.get("XDG_RUNTIME_DIR")
        os.environ["WIZ_AMBILIGHT_GUI_CONFIG"] = str(Path(self.tmp.name) / "lights.json")
        os.environ["WIZ_AMBILIGHT_SCENES_CONFIG"] = str(Path(self.tmp.name) / "scenes.json")
        # Keep Session.adopt() away from the panel the developer may be running.
        os.environ["XDG_RUNTIME_DIR"] = self.tmp.name

    def tearDown(self):
        if self.old is None:
            os.environ.pop("WIZ_AMBILIGHT_GUI_CONFIG", None)
        else:
            os.environ["WIZ_AMBILIGHT_GUI_CONFIG"] = self.old
        if self.old_scenes is None:
            os.environ.pop("WIZ_AMBILIGHT_SCENES_CONFIG", None)
        else:
            os.environ["WIZ_AMBILIGHT_SCENES_CONFIG"] = self.old_scenes
        if self.old_runtime is None:
            os.environ.pop("XDG_RUNTIME_DIR", None)
        else:
            os.environ["XDG_RUNTIME_DIR"] = self.old_runtime
        self.tmp.cleanup()

    def test_range_colors_round_trip_through_disk(self):
        colors = [
            "#101010",
            "#202020",
            "#303030",
            "#404040",
            "#505050",
            "#606060",
            "#707070",
            "#808080",
        ]
        saved = webui.save_config(
            make_config(react_color_mode="range", react_color_range=colors),
            m,
        )
        self.assertEqual(saved["react_color_range"], colors)
        path = Path(os.environ["WIZ_AMBILIGHT_GUI_CONFIG"])
        on_disk = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["react_color_range"], colors)
        panel = webui.Panel(m, demo=True)
        self.assertEqual(
            panel.snapshot()["config"]["react_color_range"], colors
        )

    def test_old_lights_config_persists_range_order_migration(self):
        path = Path(os.environ["WIZ_AMBILIGHT_GUI_CONFIG"])
        path.write_text(
            json.dumps(
                {
                    "lights": {
                        "10.0.0.2": {"name": "Second"},
                        "10.0.0.1": {"name": "First"},
                    }
                }
            ),
            encoding="utf-8",
        )
        config = webui.load_config(m)
        self.assertEqual(config["lights"]["10.0.0.2"]["range_order"], 0)
        self.assertEqual(config["lights"]["10.0.0.1"]["range_order"], 1)
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["lights"]["10.0.0.2"]["range_order"], 0)
        self.assertEqual(saved["lights"]["10.0.0.1"]["range_order"], 1)

    def test_range_order_reorders_and_persists_without_changing_light_keys(self):
        webui.save_config(
            make_config(
                lights={
                    "10.0.0.1": {"range_order": 0},
                    "10.0.0.2": {"range_order": 1},
                    "10.0.0.3": {"range_order": 2},
                }
            ),
            m,
        )
        panel = webui.Panel(m)
        original = list(panel.config["lights"])
        order = list(reversed(original))
        panel.reorder_range(order)
        self.assertEqual(
            [
                ip
                for ip, entry in sorted(
                    panel.config["lights"].items(),
                    key=lambda item: item[1]["range_order"],
                )
            ],
            order,
        )
        self.assertEqual(list(panel.config["lights"]), original)
        saved = json.loads(
            Path(os.environ["WIZ_AMBILIGHT_GUI_CONFIG"]).read_text(encoding="utf-8")
        )
        self.assertEqual(
            [
                ip
                for ip, entry in sorted(
                    saved["lights"].items(),
                    key=lambda item: item[1]["range_order"],
                )
            ],
            order,
        )
        with self.assertRaises(ValueError):
            panel.reorder_range([order[0], order[0], order[2]])

    def test_snapshot_shape(self):
        panel = webui.Panel(m, demo=True)
        snapshot = panel.snapshot()
        self.assertTrue(snapshot["demo"])
        self.assertEqual(snapshot["version"], m.VERSION)
        self.assertEqual(len(snapshot["lights"]), len(webui.DEMO_LIGHTS))
        self.assertTrue(all(row["name"] for row in snapshot["lights"]))
        self.assertIn("model", snapshot["lights"][0])
        self.assertEqual(snapshot["session"]["running"], False)
        self.assertIn("hue", snapshot["styles"])
        self.assertIn("fps", snapshot["style_details"]["hue"])
        self.assertEqual(snapshot["config"]["react"], "color")
        self.assertFalse(snapshot["config"]["auto_lux"])
        reactions = {reaction["id"]: reaction for reaction in snapshot["reactions"]}
        self.assertEqual(len(reactions), len(m.REACTIONS))
        self.assertEqual(reactions["beat"]["group"], "audio")
        self.assertEqual(reactions["equalize"]["group"], "video")
        self.assertTrue(reactions["beat"]["audio"])
        self.assertFalse(reactions["cut"]["audio"])
        self.assertTrue(reactions["cut"]["detail"])
        self.assertEqual(
            [profile["id"] for profile in reactions["equalize"]["profiles"]],
            ["soft", "balanced", "strong"],
        )
        self.assertEqual(reactions["color"]["profiles"], [])
        self.assertEqual(
            [band["id"] for band in snapshot["bands"]],
            [f"band-{index + 1}" for index in range(m.DEFAULT_EQ_BANDS)],
        )
        self.assertEqual(
            [band["color"] for band in snapshot["bands"]],
            list(m.BAND_COLOR_PALETTE[: m.DEFAULT_EQ_BANDS]),
        )
        self.assertEqual(len(snapshot["bands"]), m.DEFAULT_EQ_BANDS)
        self.assertEqual(
            snapshot["bands"][0]["label"], m.format_freq(m.default_eq_freqs(8)[0])
        )
        self.assertEqual(snapshot["eq_limits"]["min"], m.MIN_BANDS)
        self.assertEqual(snapshot["eq_limits"]["max"], m.MAX_BANDS)
        self.assertEqual(
            [kind["id"] for kind in snapshot["eq_limits"]["types"]],
            list(m.EQ_BAND_TYPES),
        )
        labels = {
            kind["id"]: kind["label"] for kind in snapshot["eq_limits"]["types"]
        }
        self.assertEqual(labels["highpass"], "Low cut")
        self.assertEqual(labels["lowpass"], "High cut")
        self.assertEqual(
            snapshot["eq_limits"]["slopes"], list(m.EQ_SLOPES)
        )
        self.assertEqual(
            snapshot["eq_limits"]["default_slope"], m.EQ_DEFAULT_SLOPE
        )
        self.assertEqual(
            [mode["id"] for mode in snapshot["auto_modes"]], list(m.AUTO_MODES)
        )
        self.assertEqual(
            [lamp["index"] for lamp in snapshot["lamps"]],
            list(range(len(snapshot["lamps"]))),
        )
        self.assertEqual(
            [mode["id"] for mode in snapshot["color_modes"]],
            list(m.AUDIO_COLOR_MODES),
        )
        self.assertTrue(all(mode["hint"] for mode in snapshot["color_modes"]))
        self.assertEqual(snapshot["config"]["react_color_mode"], "bands")
        self.assertEqual(
            snapshot["config"]["react_color_a"], m.DEFAULT_AUDIO_COLOR_A
        )
        self.assertEqual(
            snapshot["config"]["react_color_b"], m.DEFAULT_AUDIO_COLOR_B
        )
        self.assertEqual(snapshot["config"]["react_profile"], "balanced")
        self.assertEqual(
            snapshot["config"]["react_bands"],
            list(m.BAND_COLOR_PALETTE[: m.DEFAULT_EQ_BANDS]),
        )
        self.assertEqual(snapshot["config"]["react_eq_bands"], m.DEFAULT_EQ_BANDS)
        self.assertEqual(
            len(snapshot["config"]["react_eq"]), m.DEFAULT_EQ_BANDS
        )
        self.assertEqual(snapshot["config"]["react_auto"], "off")
        self.assertEqual(snapshot["config"]["react_active_bands"], False)
        self.assertEqual(
            [group["id"] for group in snapshot["reaction_groups"]], ["video", "audio"]
        )
        self.assertEqual(
            [preset["id"] for preset in snapshot["dynamics"]],
            list(m.AUDIO_PRESETS),
        )
        self.assertTrue(snapshot["dynamics"][0]["hint"])
        self.assertTrue(snapshot["config_path"].endswith("lights.json"))
        self.assertIsInstance(snapshot["network"], list)
        self.assertIn("active", snapshot["crazy"])
        self.assertIn("resources", snapshot)

    def test_lux_readout_is_reported_and_ages_out(self):
        panel = webui.Panel(m, demo=True)
        self.assertIsNone(panel.snapshot()["lux"])
        runtime = Path(self.tmp.name) / "wiz-ambilight"
        runtime.mkdir(parents=True, exist_ok=True)
        path = runtime / "lux.json"
        path.write_text('{"lux": 42.5}', encoding="utf-8")
        lux = panel.snapshot()["lux"]
        self.assertEqual(lux["value"], 42.5)
        self.assertTrue(lux["fresh"])

        old = time.time() - m.LUX_STALE_SECONDS - 1
        os.utime(path, (old, old))
        self.assertFalse(panel.snapshot()["lux"]["fresh"])

        path.write_text("bogus", encoding="utf-8")
        self.assertIsNone(panel.snapshot()["lux"])

    def test_snapshot_reflects_custom_reaction_config(self):
        path = Path(os.environ["WIZ_AMBILIGHT_GUI_CONFIG"])
        colors = [
            "#010203",
            "#040506",
            "#070809",
            "#0a0b0c",
            "#0d0e0f",
            "#101112",
            "#131415",
            "#161718",
        ]
        eq = [
            {"freq": 80, "gain": -6, "q": 2.0, "lamp": 0},
            {"freq": 2400, "gain": 4.5, "q": 0.8, "lamp": 2},
        ]
        path.write_text(
            json.dumps(
                {
                    "react": "vu",
                    "react_profile": "strong",
                    "react_bands": colors,
                    "react_eq_bands": 8,
                    "react_eq": eq,
                    "react_auto": "hybrid",
                    "react_active_bands": True,
                    "react_color_mode": "level",
                    "react_color_a": "#224466",
                    "react_color_b": "#88aacc",
                    "react_color_range": [
                        "#101010",
                        "#202020",
                        "#303030",
                        "#404040",
                        "#505050",
                        "#606060",
                        "#707070",
                        "#808080",
                    ],
                }
            ),
            encoding="utf-8",
        )
        panel = webui.Panel(m, demo=True)
        snapshot = panel.snapshot()
        self.assertEqual(snapshot["config"]["react"], "vu")
        self.assertEqual(snapshot["config"]["react_profile"], "strong")
        self.assertEqual([band["color"] for band in snapshot["bands"]], colors)
        self.assertEqual(snapshot["config"]["react_auto"], "hybrid")
        self.assertTrue(snapshot["config"]["react_active_bands"])
        bands = snapshot["config"]["react_eq"]
        self.assertEqual(len(bands), 8)
        by_freq = {band["freq"]: band for band in bands}
        self.assertEqual(by_freq[80.0]["gain"], -6.0)
        self.assertEqual(by_freq[80.0]["q"], 2.0)
        self.assertEqual(by_freq[80.0]["lamp"], 0)
        self.assertEqual(by_freq[2400.0]["gain"], 4.5)
        self.assertEqual(by_freq[2400.0]["q"], 0.8)
        self.assertEqual(by_freq[2400.0]["lamp"], 2)
        self.assertEqual(snapshot["config"]["react_color_mode"], "level")
        self.assertEqual(snapshot["config"]["react_color_a"], "#224466")
        self.assertEqual(snapshot["config"]["react_color_b"], "#88aacc")
        self.assertEqual(
            snapshot["config"]["react_color_range"],
            [
                "#101010",
                "#202020",
                "#303030",
                "#404040",
                "#505050",
                "#606060",
                "#707070",
                "#808080",
            ],
        )

    def test_mpv_pid_comes_from_a_fresh_state_file(self):
        panel = webui.Panel(m, demo=True)
        path = webui.runtime_dir() / "state-check.json"
        path.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
        try:
            # Attach mode has no parent link, so the Lua pid is the only source.
            self.assertEqual(panel._mpv_pid(None, None), os.getpid())

            stale = time.time() - 3600
            os.utime(path, (stale, stale))
            self.assertIsNone(panel._mpv_pid(None, None))
        finally:
            path.unlink(missing_ok=True)

    def test_meter_reads_the_live_audio_state(self):
        panel = webui.Panel(m, demo=True)
        path = webui.runtime_dir() / "state-meter.json"
        path.write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "audio": {
                        "rms": -30.0,
                        "peak": -6.0,
                        "bands": [-30.0, -24.0, -12.0, -18.0, -40.0],
                    },
                }
            ),
            encoding="utf-8",
        )
        try:
            meter = panel.meter()
            self.assertTrue(meter["active"])
            self.assertAlmostEqual(meter["db"], -14.0)
            self.assertEqual(meter["ceiling"], m.AUDIO_CEILING_DB)
            self.assertEqual(meter["window"], m.AUDIO_WINDOW_DB)
            self.assertEqual(len(meter["bands"]), 5)
            self.assertEqual(meter["bands"][2], -12.0)
        finally:
            path.unlink(missing_ok=True)
        self.assertFalse(panel.meter()["active"])

    def test_resources_payload_is_well_formed(self):
        panel = webui.Panel(m, demo=True)
        resources = panel.resources()
        for key in (
            "at",
            "available",
            "cores",
            "cpu",
            "ram_mb",
            "cpu_wiz",
            "ram_wiz",
            "cpu_mpv",
            "ram_mpv",
            "mpv_pid",
            "network_bps",
            "udp_kbps",
            "capture_fps",
            "capture_w",
            "capture_h",
            "video_w",
            "video_h",
        ):
            self.assertIn(key, resources)
        self.assertIsNone(resources["network_bps"])
        self.assertIsNone(resources["udp_kbps"])
        self.assertIsNone(resources["mpv_pid"])
        self.assertIsNone(resources["capture_fps"])
        self.assertIsNone(resources["video_w"])
        self.assertGreaterEqual(resources["cores"], 1)
        if Path("/proc").is_dir():
            self.assertTrue(resources["available"])
            self.assertGreater(resources["ram_mb"], 0)
            self.assertGreaterEqual(resources["processes"], 1)

    def test_udp_is_measured_only_while_a_sync_is_running(self):
        panel = webui.Panel(m, demo=True)
        # Idle means "not measured", so the chart can show a dash instead of a
        # misleading flat zero.
        self.assertIsNone(panel.resources()["udp_kbps"])

        panel.session.snapshot = lambda: {"running": True, "pid": 999999}
        panel._sync_stats = lambda pid: {
            "pid": pid,
            "at": time.time(),
            "tx_bps": 2048.0,
        }
        resources = panel.resources()
        self.assertEqual(resources["network_bps"], 2048.0)
        self.assertEqual(resources["udp_kbps"], 2.0)
        self.assertTrue(resources["network_ready"])

        # A dry run is still a running sync, so its zero is a real reading.
        panel._sync_stats = lambda pid: {
            "pid": pid,
            "at": time.time(),
            "tx_bps": 0.0,
        }
        resources = panel.resources()
        self.assertEqual(resources["network_bps"], 0.0)
        self.assertEqual(resources["udp_kbps"], 0.0)
        self.assertTrue(resources["network_ready"])

    def test_snapshot_director_demo_synthesis(self):
        panel = webui.Panel(m, demo=True)
        block = panel.snapshot()["director"]
        self.assertIsNotNone(block)
        known_moods = {"calm", "action", "party", "horror", "romance",
                       "drama", "suspense", "idle", "comedy", "sad"}
        self.assertIn(block["mood"], known_moods)
        for key in ("confidence", "intensity", "amount_scale",
                    "reaction_pref", "continuous_effect", "transient",
                    "video_valid", "audio_valid"):
            self.assertIn(key, block)

    def test_snapshot_director_null_without_sync_or_demo(self):
        panel = webui.Panel(m, demo=False)
        self.assertIsNone(panel.snapshot()["director"])

    def test_snapshot_director_passthrough_from_fresh_stats(self):
        panel = webui.Panel(m, demo=False)
        pid = 424242
        director = {
            "mood": "party", "confidence": 0.9, "intensity": 0.8,
            "amount_scale": 1.1, "reaction_pref": "equalize",
            "continuous_effect": "heartbeat", "transient": ["beat_pulse"],
            "video_valid": True, "audio_valid": True,
        }
        stats_path = webui.runtime_dir() / f"stats-{pid}.json"
        stats_path.write_text(json.dumps(
            {"pid": pid, "at": time.time(), "director": director}),
            encoding="utf-8")
        panel.session.snapshot = lambda: {"running": True, "pid": pid}
        self.assertEqual(panel.snapshot()["director"], director)

    def test_snapshot_director_stale_stats_read_as_null(self):
        panel = webui.Panel(m, demo=False)
        pid = 424243
        stats_path = webui.runtime_dir() / f"stats-{pid}.json"
        stats_path.write_text(json.dumps({
            "pid": pid, "at": time.time() - 30.0,
            "director": {"mood": "party"},
        }), encoding="utf-8")
        panel.session.snapshot = lambda: {"running": True, "pid": pid}
        self.assertIsNone(panel.snapshot()["director"])

    def test_light_update_is_in_memory_only(self):
        panel = webui.Panel(m, demo=True)
        panel.set_light("192.0.2.11", {"name": "Desk", "zone": "left"})
        self.assertEqual(panel.config["lights"]["192.0.2.11"]["name"], "Desk")
        self.assertEqual(panel.config["lights"]["192.0.2.11"]["zone"], "left")
        self.assertFalse(Path(os.environ["WIZ_AMBILIGHT_GUI_CONFIG"]).exists())

    def test_delete_light_removes_row_and_group_membership(self):
        panel = webui.Panel(m, demo=True)
        # The two demo walls share the Walls group, so forgetting one leaves
        # the other behind and forgetting both drops the now-empty group.
        first, second = "192.0.2.11", "192.0.2.12"
        snapshot = panel.delete_light(first)
        ips = [row["ip"] for row in snapshot["lights"]]
        self.assertNotIn(first, ips)
        self.assertNotIn(first, panel.live)
        self.assertEqual(panel.config["groups"]["Walls"], [second])
        self.assertIn("Walls", panel.config["group_colors"])
        self.assertIn("Walls", panel.config["group_dims"])
        self.assertEqual(len(ips), len(webui.DEMO_LIGHTS) - 1)
        panel.delete_light(second)
        self.assertNotIn("Walls", panel.config["groups"])
        self.assertNotIn("Walls", panel.config["group_colors"])
        self.assertNotIn("Walls", panel.config["group_dims"])
        with self.assertRaises(ValueError):
            panel.delete_light(first)

    def test_demo_is_dry_run(self):
        panel = webui.Panel(m, demo=True)
        argv, _ips, _zones = webui.build_command(panel.config, m, demo=panel.demo)
        self.assertIn("--dry-run", argv)

    def test_snapshot_has_hex_and_scene_catalog(self):
        panel = webui.Panel(m, demo=True)
        snapshot = panel.snapshot()
        self.assertTrue(snapshot["lights"][0]["hex"].startswith("#"))
        self.assertIn(3, [scene["id"] for scene in snapshot["wiz_scenes"]])
        # Demo mode ships its own library instead of the user's scenes file.
        self.assertEqual(
            [scene["name"] for scene in snapshot["scenes"]],
            sorted(webui.DEMO_SCENES),
        )

    def test_control_sets_color_and_brightness(self):
        panel = webui.Panel(m, demo=True)
        ip = sorted(panel.config["lights"])[0]
        snapshot = panel.control("all", {"hex": "#123456", "brightness": 40})
        row = next(row for row in snapshot["lights"] if row["ip"] == ip)
        self.assertEqual(row["hex"], "#123456")
        self.assertEqual(row["dimming"], 40)
        self.assertTrue(row["state"])

    def test_white_temperature_and_color_are_exclusive(self):
        panel = webui.Panel(m, demo=True)
        ip = sorted(panel.config["lights"])[0]
        panel.control(ip, {"hex": "#123456"})
        snapshot = panel.control(ip, {"temp": 2700})
        row = next(row for row in snapshot["lights"] if row["ip"] == ip)
        self.assertEqual(row["temp"], 2700)
        self.assertIsNone(row["hex"])
        snapshot = panel.control(ip, {"hex": "#00ff00"})
        row = next(row for row in snapshot["lights"] if row["ip"] == ip)
        self.assertEqual(row["hex"], "#00ff00")
        self.assertIsNone(row["temp"])

    def test_control_power_off_is_per_light(self):
        panel = webui.Panel(m, demo=True)
        first, second = sorted(panel.config["lights"])[:2]
        snapshot = panel.control(first, {"power": False})
        rows = {row["ip"]: row for row in snapshot["lights"]}
        self.assertFalse(rows[first]["state"])
        self.assertNotEqual(rows[second]["state"], False)

    def test_groups_target_their_lights(self):
        panel = webui.Panel(m, demo=True)
        first, second, third = "192.0.2.11", "192.0.2.12", "192.0.2.14"
        panel.set_group({"name": "Test", "ips": [first, second, "8.8.8.8"]})
        self.assertEqual(panel.config["groups"]["Test"], [first, second])
        self.assertEqual(panel.config["group_dims"]["Test"], 100)
        self.assertIn("Test", panel.config["group_colors"])

        panel.control("all", {"power": True})
        snapshot = panel.control("group:Test", {"power": False})
        rows = {row["ip"]: row for row in snapshot["lights"]}
        self.assertFalse(rows[first]["state"])
        self.assertFalse(rows[second]["state"])
        self.assertTrue(rows[third]["state"])

        panel.set_group({"name": "Test", "dim": 40, "color": "#ABCDEF"})
        self.assertEqual(panel.config["group_dims"]["Test"], 40)
        self.assertEqual(panel.config["group_colors"]["Test"], "#abcdef")

        panel.set_group({"name": "Office", "previous": "Test", "ips": [first]})
        self.assertEqual(panel.config["groups"]["Office"], [first])
        self.assertNotIn("Test", panel.config["groups"])
        self.assertEqual(panel.config["group_dims"]["Office"], 40)
        self.assertEqual(panel.config["group_colors"]["Office"], "#abcdef")

        panel.set_group({"name": "Office", "delete": True})
        self.assertNotIn("Office", panel.config["groups"])
        self.assertNotIn("Office", panel.config["group_dims"])
        with self.assertRaises(ValueError):
            panel.control("group:Office", {"power": True})
        with self.assertRaises(ValueError):
            panel.set_group({"name": "Empty", "ips": []})
        with self.assertRaises(ValueError):
            panel.set_group({"name": "Bad", "ips": [first], "color": "red"})

    def test_group_assignment_moves_one_bulb_and_drops_empty_groups(self):
        panel = webui.Panel(m, demo=True)
        first, second, third = "192.0.2.11", "192.0.2.12", "192.0.2.13"
        panel.set_group({"name": "Test", "ips": [first, second]})
        panel.set_group({"name": "Wall", "ips": [third]})
        panel.assign_light_group({"ip": first, "group": "Wall"})
        self.assertEqual(panel.config["groups"]["Test"], [second])
        self.assertEqual(panel.config["groups"]["Wall"], [third, first])
        panel.assign_light_group({"ip": second, "group": ""})
        self.assertNotIn("Test", panel.config["groups"])
        self.assertEqual(panel.config["groups"]["Wall"], [third, first])
        panel.assign_light_group({"ip": third, "group": "Wall"})
        self.assertEqual(panel.config["groups"]["Wall"], [third, first])
        with self.assertRaises(ValueError):
            panel.assign_light_group({"ip": "8.8.8.8", "group": "Wall"})
        with self.assertRaises(ValueError):
            panel.assign_light_group({"ip": first, "group": "Nope"})

    def test_saving_a_group_moves_bulbs_out_of_other_groups(self):
        panel = webui.Panel(m, demo=True)
        first, second = "192.0.2.11", "192.0.2.12"
        panel.set_group({"name": "Test", "ips": [first]})
        panel.set_group({"name": "Wall", "ips": [second]})
        panel.set_group({"name": "Wall", "ips": [first, second]})
        self.assertEqual(panel.config["groups"]["Wall"], [first, second])
        self.assertNotIn("Test", panel.config["groups"])
        self.assertNotIn("Test", panel.config["group_colors"])
        self.assertIn("Wall", panel.config["group_colors"])
        self.assertIn("Wall", panel.config["group_dims"])

    def test_saved_colors_store_hex_and_brightness(self):
        panel = webui.Panel(m, demo=True)
        panel.save_color({"hex": "#ABCDEF"})
        panel.save_color({"hex": "#abcdef", "brightness": 35})
        self.assertEqual(
            [color for color in panel.config["colors"] if color["hex"] == "#abcdef"],
            [{"hex": "#abcdef", "brightness": 35}],
        )
        panel.save_color({"hex": "#123456", "brightness": 70})
        self.assertIn({"hex": "#123456", "brightness": 70}, panel.config["colors"])
        panel.save_color({"hex": "#abcdef", "remove": True})
        self.assertNotIn("#abcdef", [color["hex"] for color in panel.config["colors"]])
        self.assertIn({"hex": "#123456", "brightness": 70}, panel.config["colors"])
        with self.assertRaises(ValueError):
            panel.save_color({"hex": "red"})
        with self.assertRaises(ValueError):
            panel.save_color({"hex": "#ffffff", "brightness": "bright"})

    def test_control_scene_and_speed(self):
        panel = webui.Panel(m, demo=True)
        ip = sorted(panel.config["lights"])[0]
        panel.control(ip, {"scene": 4, "speed": 80})
        self.assertEqual(panel.live[ip]["sceneId"], 4)
        self.assertEqual(panel.live[ip]["speed"], 80)

    def test_control_rejects_bad_input(self):
        panel = webui.Panel(m, demo=True)
        cases = [
            {"hex": "nope"},
            {"hex": "#ff8800", "temp": 3000},
            {"speed": 50},
            {"power": False, "brightness": 20},
            {},
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    panel.control("all", payload)
        with self.assertRaises(ValueError):
            panel.control("8.8.8.8", {"brightness": 20})

    def test_scene_lifecycle(self):
        panel = webui.Panel(m, demo=True)
        panel.control("all", {"hex": "#00ff00", "brightness": 70})
        snapshot = panel.save_scene("Test scene")
        saved = next(scene for scene in snapshot["scenes"] if scene["name"] == "Test scene")
        self.assertEqual(saved["count"], len(webui.DEMO_LIGHTS))

        panel.control("all", {"hex": "#0000ff"})
        snapshot = panel.apply_scene("Test scene")
        row = snapshot["lights"][0]
        self.assertEqual(row["hex"], "#00ff00")
        self.assertEqual(row["dimming"], 70)

        panel.delete_scene("Test scene")
        self.assertNotIn("Test scene", [scene["name"] for scene in panel.snapshot()["scenes"]])
        with self.assertRaises(ValueError):
            panel.delete_scene("Test scene")

    def test_scene_can_target_one_group(self):
        panel = webui.Panel(m, demo=True)
        first, second, third = sorted(panel.config["lights"])[:3]
        panel.set_group({"name": "Desk", "ips": [first, second]})
        panel.control("all", {"hex": "#00ff00", "brightness": 70})
        panel.save_scene("Movie night")
        panel.control("all", {"hex": "#0000ff"})
        snapshot = panel.apply_scene("Movie night", "group:Desk")
        rows = {row["ip"]: row for row in snapshot["lights"]}
        self.assertEqual(rows[first]["hex"], "#00ff00")
        self.assertEqual(rows[second]["hex"], "#00ff00")
        self.assertEqual(rows[third]["hex"], "#0000ff")
        with self.assertRaises(ValueError):
            panel.apply_scene("Movie night", "group:Nope")

    def test_scene_needs_a_name(self):
        panel = webui.Panel(m, demo=True)
        panel.control("all", {"brightness": 50})
        with self.assertRaises(ValueError):
            panel.save_scene("   ")

    def test_demo_reports_metered_watts(self):
        panel = webui.Panel(m, demo=True)
        rows = {row["ip"]: row for row in panel.light_rows()}
        self.assertEqual(rows["192.0.2.11"]["power"], 4.2)
        self.assertEqual(rows["192.0.2.12"]["power"], 3.8)
        # The white fixture has no metering, so the panel shows no watts.
        self.assertIsNone(rows["192.0.2.13"]["power"])


class MixPanelTests(unittest.TestCase):
    """Stage 0: the panel writes the bus and exposes one track per lamp."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("WIZ_AMBILIGHT_GUI_CONFIG")
        self.old_scenes = os.environ.get("WIZ_AMBILIGHT_SCENES_CONFIG")
        self.old_runtime = os.environ.get("XDG_RUNTIME_DIR")
        os.environ["WIZ_AMBILIGHT_GUI_CONFIG"] = str(
            Path(self.tmp.name) / "lights.json"
        )
        os.environ["WIZ_AMBILIGHT_SCENES_CONFIG"] = str(
            Path(self.tmp.name) / "scenes.json"
        )
        os.environ["XDG_RUNTIME_DIR"] = self.tmp.name

    def tearDown(self):
        if self.old is None:
            os.environ.pop("WIZ_AMBILIGHT_GUI_CONFIG", None)
        else:
            os.environ["WIZ_AMBILIGHT_GUI_CONFIG"] = self.old
        if self.old_scenes is None:
            os.environ.pop("WIZ_AMBILIGHT_SCENES_CONFIG", None)
        else:
            os.environ["WIZ_AMBILIGHT_SCENES_CONFIG"] = self.old_scenes
        if self.old_runtime is None:
            os.environ.pop("XDG_RUNTIME_DIR", None)
        else:
            os.environ["XDG_RUNTIME_DIR"] = self.old_runtime
        self.tmp.cleanup()

    def make_panel(self):
        panel = webui.Panel(m)
        panel.config["lights"] = {
            "10.0.0.2": {"name": "Desk", "enabled": True, "zone": "left"},
            "10.0.0.3": {"name": "Sofa", "enabled": False, "zone": "right"},
        }
        panel.config["groups"] = {"Desk": ["10.0.0.2"]}
        return panel

    def mix_file(self) -> Path:
        return Path(self.tmp.name) / "wiz-ambilight" / "mix.json"

    def test_snapshot_has_one_track_per_light(self):
        panel = self.make_panel()
        snapshot = panel.snapshot()
        self.assertEqual(
            [track["ip"] for track in snapshot["tracks"]],
            ["10.0.0.2", "10.0.0.3"],
        )
        track = snapshot["tracks"][0]
        self.assertEqual(track["name"], "Desk")
        self.assertEqual(track["group"], "Desk")
        self.assertEqual(track["zone"], "left")
        self.assertTrue(track["enabled"])
        self.assertEqual(track["level"], 100)
        self.assertIsNone(track["hold"])
        self.assertFalse(track["mute"])
        self.assertFalse(track["solo"])
        self.assertIsNone(snapshot["mix_error"])

    def test_group_dyn_round_trips_through_the_mix(self):
        panel = self.make_panel()
        dyn = {
            "threshold": -30.0,
            "attack": 10.0,
            "release": 250.0,
            "punch": 2.0,
            "auto": "off",
            "enabled": True,
        }
        panel.update_mix({"groups": {"Desk": {"dyn": dyn}}})
        mix = panel.get_mix()["mix"]
        self.assertEqual(mix["groups"]["Desk"]["dyn"], dyn)
        on_disk = json.loads(self.mix_file().read_text(encoding="utf-8"))
        self.assertEqual(on_disk["groups"]["Desk"]["dyn"], dyn)

    def test_group_dyn_null_returns_to_inheriting_global(self):
        panel = self.make_panel()
        complete = {
            "threshold": -30.0,
            "attack": 1.0,
            "release": 55.0,
            "punch": 3.0,
            "auto": "off",
            "enabled": True,
        }
        panel.update_mix({"groups": {"Desk": {"dyn": complete}}})
        panel.update_mix({"groups": {"Desk": {"dyn": None}}})
        self.assertIsNone(panel.get_mix()["mix"]["groups"]["Desk"]["dyn"])

    def test_invalid_group_dyn_is_rejected(self):
        panel = self.make_panel()
        complete = {
            "threshold": -30.0,
            "attack": 1.0,
            "release": 55.0,
            "punch": 3.0,
            "auto": "off",
            "enabled": True,
        }
        with self.assertRaises(ValueError):
            panel.update_mix({"groups": {"Desk": {"dyn": {**complete, "threshold": 5}}}})
        with self.assertRaises(ValueError):
            panel.update_mix({"groups": {"Desk": {"dyn": {**complete, "auto": "bogus"}}}})
        # Incomplete objects are rejected, never merged with global values.
        with self.assertRaises(ValueError):
            panel.update_mix({"groups": {"Desk": {"dyn": {"threshold": -30.0}}}})
        # A dyn write for a group that no longer exists is rejected too:
        # a late flush can never resurrect a renamed/deleted group here.
        with self.assertRaises(ValueError):
            panel.update_mix({"groups": {"Nope": {"dyn": complete}}})

    def test_concurrent_group_dyn_updates_both_survive(self):
        # Server side of write ordering: update_mix is a locked
        # read-modify-write, so overlapping requests for different
        # groups cannot lose each other's update.
        panel = self.make_panel()
        panel.config["groups"]["Studio"] = ["10.0.0.3"]
        base = {
            "threshold": -30.0,
            "attack": 10.0,
            "release": 250.0,
            "punch": 2.0,
            "auto": "off",
            "enabled": True,
        }
        barrier = threading.Barrier(2)
        errors = []

        def write(name, dyn):
            try:
                barrier.wait(timeout=5)
                panel.update_mix({"groups": {name: {"dyn": dyn}}})
            except Exception as exc:  # collected and asserted below
                errors.append(exc)

        threads = [
            threading.Thread(target=write, args=("Desk", base)),
            threading.Thread(
                target=write, args=("Studio", {**base, "threshold": -12.0})
            ),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])
        groups = panel.get_mix()["mix"]["groups"]
        self.assertEqual(groups["Desk"]["dyn"], base)
        self.assertEqual(groups["Studio"]["dyn"]["threshold"], -12.0)

    def test_group_rename_preserves_dyn_and_delete_prunes_it(self):
        panel = self.make_panel()
        complete = {
            "threshold": -30.0,
            "attack": 1.0,
            "release": 55.0,
            "punch": 3.0,
            "auto": "off",
            "enabled": True,
        }
        panel.update_mix({"groups": {"Desk": {"dyn": complete}}})
        panel.set_group({"name": "Office", "previous": "Desk"})
        mix = panel.get_mix()["mix"]
        self.assertEqual(mix["groups"]["Office"]["dyn"], complete)
        self.assertNotIn("Desk", mix["groups"])
        panel.set_group({"name": "Office", "delete": True})
        self.assertEqual(panel.get_mix()["mix"]["groups"], {})

    def test_group_eq_round_trips_through_the_mix(self):
        panel = self.make_panel()
        eq = {"scale": 150.0, "gains": {"f247.00|bell|24|1.40": -3.5}}
        panel.update_mix({"groups": {"Desk": {"eq": eq}}})
        mix = panel.get_mix()["mix"]
        self.assertEqual(mix["groups"]["Desk"]["eq"], eq)
        on_disk = json.loads(self.mix_file().read_text(encoding="utf-8"))
        self.assertEqual(on_disk["groups"]["Desk"]["eq"], eq)

    def test_group_eq_null_returns_to_inheriting_global(self):
        panel = self.make_panel()
        eq = {"scale": 90.0, "gains": {}}
        panel.update_mix({"groups": {"Desk": {"eq": eq}}})
        panel.update_mix({"groups": {"Desk": {"eq": None}}})
        self.assertIsNone(panel.get_mix()["mix"]["groups"]["Desk"]["eq"])

    def test_invalid_group_eq_is_rejected(self):
        panel = self.make_panel()
        complete = {"scale": 100.0, "gains": {"f247.00|bell|24|1.40": -3.5}}
        with self.assertRaises(ValueError):
            panel.update_mix({"groups": {"Desk": {"eq": {}}}})
        with self.assertRaises(ValueError):
            panel.update_mix(
                {"groups": {"Desk": {"eq": {**complete, "scale": 201}}}}
            )
        with self.assertRaises(ValueError):
            panel.update_mix(
                {
                    "groups": {
                        "Desk": {
                            "eq": {
                                "scale": 100.0,
                                "gains": {"f247.00|bell|24|1.40": 99.0},
                            }
                        }
                    }
                }
            )
        # An eq write for a group that no longer exists is rejected too.
        with self.assertRaises(ValueError):
            panel.update_mix({"groups": {"Nope": {"eq": complete}}})

    def test_concurrent_group_eq_updates_both_survive(self):
        panel = self.make_panel()
        panel.config["groups"]["Studio"] = ["10.0.0.3"]
        base = {"scale": 120.0, "gains": {"f247.00|bell|24|1.40": -3.5}}
        barrier = threading.Barrier(2)
        errors = []

        def write(name, eq):
            try:
                barrier.wait(timeout=5)
                panel.update_mix({"groups": {name: {"eq": eq}}})
            except Exception as exc:  # collected and asserted below
                errors.append(exc)

        threads = [
            threading.Thread(target=write, args=("Desk", base)),
            threading.Thread(
                target=write, args=("Studio", {**base, "scale": 60.0})
            ),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])
        groups = panel.get_mix()["mix"]["groups"]
        self.assertEqual(groups["Desk"]["eq"], base)
        self.assertEqual(groups["Studio"]["eq"]["scale"], 60.0)

    def test_group_rename_preserves_eq_and_delete_prunes_it(self):
        panel = self.make_panel()
        eq = {"scale": 130.0, "gains": {"f247.00|bell|24|1.40": 2.5}}
        panel.update_mix({"groups": {"Desk": {"eq": eq}}})
        panel.set_group({"name": "Office", "previous": "Desk"})
        mix = panel.get_mix()["mix"]
        self.assertEqual(mix["groups"]["Office"]["eq"], eq)
        self.assertNotIn("Desk", mix["groups"])
        panel.set_group({"name": "Office", "delete": True})
        self.assertEqual(panel.get_mix()["mix"]["groups"], {})

    def test_eq_and_dynamics_config_changes_restart_a_running_sync(self):
        panel = self.make_panel()
        panel.session.running = lambda: True
        with mock.patch.object(panel, "restart") as restart:
            panel.update_config(
                {
                    "react_eq_scale": 150,
                    "react_eq_adaptive": False,
                    "react_eq_enabled": False,
                    "react_threshold": -24,
                    "react_attack": 8,
                    "react_release": 120,
                    "react_punch": 3.5,
                    "react_comp_enabled": False,
                }
            )
        restart.assert_called_once_with()
        self.assertEqual(panel.config["react_eq_scale"], 150.0)
        self.assertFalse(panel.config["react_eq_adaptive"])
        self.assertFalse(panel.config["react_eq_enabled"])
        self.assertEqual(panel.config["react_threshold"], -24.0)
        self.assertEqual(panel.config["react_attack"], 8.0)
        self.assertEqual(panel.config["react_release"], 120.0)
        self.assertEqual(panel.config["react_punch"], 3.5)
        self.assertFalse(panel.config["react_comp_enabled"])

    def test_update_mix_writes_a_valid_file(self):
        panel = self.make_panel()
        result = panel.update_mix({"tracks": {"10.0.0.2": {"gain": 0.5}}})
        self.assertIsNone(result["error"])
        mix = m.read_mix(self.mix_file())
        entry = mix["tracks"]["10.0.0.2"]
        self.assertEqual(entry["gain"], 0.5)
        self.assertEqual(entry["group"], "Desk")
        # Every configured lamp is present, so a group fader reaches lamps
        # whose track was never touched.
        self.assertIn("10.0.0.3", mix["tracks"])

    def test_the_engine_bus_sees_the_panel_write(self):
        panel = self.make_panel()
        panel.update_mix({"tracks": {"10.0.0.2": {"gain": 0.5}}})
        bus = m.MixBus(self.mix_file())
        bus.refresh(0.0)
        self.assertEqual(bus.mix["tracks"]["10.0.0.2"]["gain"], 0.5)

    def test_corrupt_mix_keeps_the_last_valid_panel_bus(self):
        panel = self.make_panel()
        panel.update_mix(
            {
                "tracks": {"10.0.0.2": {"gain": 0.5}},
                "master": {"gain": 0.75},
            }
        )
        path = self.mix_file()
        path.write_text("{not valid json", encoding="utf-8")
        broken = panel.get_mix()
        self.assertIsNotNone(broken["error"])
        self.assertEqual(broken["mix"]["tracks"]["10.0.0.2"]["gain"], 0.5)
        self.assertEqual(broken["mix"]["master"]["gain"], 0.75)

        panel.update_mix({"tracks": {"10.0.0.3": {"gain": 0.25}}})
        recovered = m.read_mix(path)
        self.assertEqual(recovered["tracks"]["10.0.0.2"]["gain"], 0.5)
        self.assertEqual(recovered["tracks"]["10.0.0.3"]["gain"], 0.25)
        self.assertEqual(recovered["master"]["gain"], 0.75)

    def test_update_mix_persists_master_and_the_engine_reads_it(self):
        panel = self.make_panel()
        result = panel.update_mix({"master": {"gain": 0.5, "mute": True}})
        self.assertIsNone(result["error"])
        bus = m.MixBus(self.mix_file())
        bus.refresh(0.0)
        self.assertEqual(bus.mix["master"], {"gain": 0.5, "mute": True})

    def test_a_rejected_patch_leaves_the_file_untouched(self):
        panel = self.make_panel()
        panel.update_mix({"tracks": {"10.0.0.2": {"gain": 0.5}}})
        before = self.mix_file().read_text(encoding="utf-8")
        with self.assertRaises(ValueError):
            panel.update_mix({"tracks": {"10.0.0.2": {"gain": 9}}})
        self.assertEqual(self.mix_file().read_text(encoding="utf-8"), before)

    def test_update_mix_keeps_a_hold_when_the_fader_moves(self):
        panel = self.make_panel()
        panel.update_mix(
            {"tracks": {"10.0.0.2": {"hold": {"rgb": [232, 163, 92], "dim": 62}}}}
        )
        panel.update_mix({"tracks": {"10.0.0.2": {"gain": 0.5}}})
        entry = panel.get_mix()["mix"]["tracks"]["10.0.0.2"]
        self.assertEqual(entry["hold"], {"rgb": [232, 163, 92], "dim": 62})
        self.assertEqual(entry["gain"], 0.5)

    def test_update_mix_labels_the_held_track_and_clears_it_on_release(self):
        panel = self.make_panel()
        panel.update_mix(
            {
                "tracks": {
                    "10.0.0.2": {
                        "hold": {"rgb": [1, 2, 3], "dim": 50},
                        "clip": "Gel",
                    }
                }
            }
        )
        mix = panel.get_mix()["mix"]
        self.assertEqual(mix["tracks"]["10.0.0.2"]["clip"], "Gel")
        self.assertEqual(mix["clip"], {"name": "Gel", "native": False})
        track = next(
            item for item in panel.snapshot()["tracks"] if item["ip"] == "10.0.0.2"
        )
        self.assertEqual(track["clip"], "Gel")
        panel.update_mix({"tracks": {"10.0.0.2": {"hold": None}}})
        mix = panel.get_mix()["mix"]
        self.assertIsNone(mix["tracks"]["10.0.0.2"]["clip"])
        self.assertIsNone(mix["clip"])

    def test_a_clip_without_a_hold_never_reaches_the_bus(self):
        panel = self.make_panel()
        panel.update_mix({"tracks": {"10.0.0.2": {"clip": "Ghost"}}})
        mix = panel.get_mix()["mix"]
        self.assertIsNone(mix["tracks"]["10.0.0.2"]["clip"])
        self.assertIsNone(mix["clip"])

    def test_the_global_clip_from_an_older_client_labels_the_holds(self):
        panel = self.make_panel()
        panel.update_mix(
            {
                "tracks": {"10.0.0.2": {"hold": {"rgb": [1, 2, 3], "dim": 50}}},
                "clip": {"name": "Legacy", "native": False},
            }
        )
        mix = panel.get_mix()["mix"]
        self.assertEqual(mix["tracks"]["10.0.0.2"]["clip"], "Legacy")
        self.assertEqual(mix["clip"], {"name": "Legacy", "native": False})

    def test_update_mix_rejects_invalid_input(self):
        panel = self.make_panel()
        cases = [
            {"tracks": {"8.8.8.8": {"gain": 0.5}}},
            {"tracks": {"10.0.0.2": {"gain": 9}}},
            {"tracks": {"10.0.0.2": {"hold": {"rgb": [1, 2, 3], "dim": 1}}}},
            {"groups": {"Nope": {"gain": 0.5}}},
            {"groups": {"Desk": {"gain": "loud"}}},
            {"tracks": []},
            "not an object",
        ]
        for patch in cases:
            with self.subTest(patch=patch):
                with self.assertRaises(ValueError):
                    panel.update_mix(patch)

    def test_group_fader_reaches_every_member(self):
        panel = self.make_panel()
        panel.config["groups"] = {"Desk": ["10.0.0.2", "10.0.0.3"]}
        panel.update_mix({"groups": {"Desk": {"gain": 0.5}}})
        mix = panel.get_mix()["mix"]
        self.assertEqual(mix["groups"]["Desk"]["gain"], 0.5)
        for ip in ("10.0.0.2", "10.0.0.3"):
            self.assertEqual(mix["tracks"][ip]["group"], "Desk")

    def test_group_bus_values_persist_without_touching_tracks(self):
        panel = self.make_panel()
        panel.update_mix(
            {
                "tracks": {
                    "10.0.0.2": {
                        "hold": {"rgb": [10, 20, 30], "dim": 60},
                        "clip": "Cinema",
                        "gain": 0.5,
                    }
                },
                "groups": {
                    "Desk": {
                        "gain": 0.5,
                        "hue": 120,
                        "mute": True,
                        "solo": True,
                    }
                },
            }
        )
        mix = panel.get_mix()["mix"]
        self.assertEqual(
            mix["groups"]["Desk"],
            {
                "gain": 0.5,
                "hue": 120.0,
                "sat": 1.0,
                "mute": True,
                "solo": True,
                "dyn": None,
                "eq": None,
            },
        )
        self.assertEqual(mix["tracks"]["10.0.0.2"]["hold"]["rgb"], [10, 20, 30])
        self.assertEqual(mix["tracks"]["10.0.0.2"]["clip"], "Cinema")
        self.assertEqual(mix["tracks"]["10.0.0.2"]["gain"], 0.5)

    def test_color_shaper_values_persist_on_the_track(self):
        panel = self.make_panel()
        panel.update_mix(
            {
                "tracks": {
                    "10.0.0.2": {
                        "hue": 120,
                        "sat": 1.5,
                        "gain": 0.4,
                    }
                }
            }
        )
        track = panel.get_mix()["mix"]["tracks"]["10.0.0.2"]
        self.assertEqual(track["hue"], 120.0)
        self.assertEqual(track["sat"], 1.5)
        self.assertEqual(track["gain"], 0.4)

    def test_group_rename_carries_the_bus_values(self):
        panel = self.make_panel()
        panel.update_mix({"groups": {"Desk": {"gain": 0.5}}})
        panel.set_group({"name": "Studio", "previous": "Desk"})
        mix = panel.get_mix()["mix"]
        self.assertEqual(mix["groups"]["Studio"]["gain"], 0.5)
        self.assertNotIn("Desk", mix["groups"])
        self.assertEqual(mix["tracks"]["10.0.0.2"]["group"], "Studio")

    def test_reassigning_a_light_updates_its_bus_group(self):
        panel = self.make_panel()
        panel.config["groups"] = {"Desk": ["10.0.0.2"], "Shelf": ["10.0.0.3"]}
        panel.update_mix({})
        panel.assign_light_group({"ip": "10.0.0.3", "group": "Desk"})
        mix = panel.get_mix()["mix"]
        self.assertEqual(mix["tracks"]["10.0.0.3"]["group"], "Desk")
        self.assertNotIn("Shelf", mix["groups"])

    def test_invalid_mix_file_is_reported_not_applied(self):
        panel = self.make_panel()
        self.mix_file().parent.mkdir(parents=True, exist_ok=True)
        self.mix_file().write_text(
            '{"tracks": {"10.0.0.2": {"gain": "loud"}}}', encoding="utf-8"
        )
        snapshot = panel.snapshot()
        self.assertIsNotNone(snapshot["mix_error"])
        self.assertEqual(snapshot["tracks"][0]["level"], 100)

    def test_apply_scene_targets_one_light(self):
        panel = webui.Panel(m, demo=True)
        first, second = sorted(panel.config["lights"])[:2]
        panel.control(first, {"hex": "#00ff00", "brightness": 70})
        panel.control(second, {"hex": "#0000ff", "brightness": 40})
        panel.save_scene("Split")
        panel.control("all", {"hex": "#ffffff"})
        snapshot = panel.apply_scene("Split", first)
        rows = {row["ip"]: row for row in snapshot["lights"]}
        self.assertEqual(rows[first]["hex"], "#00ff00")
        self.assertEqual(rows[second]["hex"], "#ffffff")
        with self.assertRaises(ValueError):
            panel.apply_scene("Split", "8.8.8.8")

    def test_apply_scene_writes_a_hold_while_the_sync_runs(self):
        panel = webui.Panel(m, demo=True)
        ip = sorted(panel.config["lights"])[0]
        panel.control(ip, {"hex": "#00ff00", "brightness": 70})
        panel.save_scene("Clip")
        panel.control(ip, {"hex": "#0000ff", "brightness": 100})
        panel.session.running = lambda: True
        snapshot = panel.apply_scene("Clip", ip)
        track = next(row for row in snapshot["tracks"] if row["ip"] == ip)
        self.assertEqual(track["hold"], {"rgb": [0, 255, 0], "dim": 70})
        clip = panel.get_mix()["mix"]["clip"]
        self.assertEqual(clip, {"name": "Clip", "native": False})
        # No direct send: the panel's live cache keeps the blue it last saw.
        self.assertEqual(panel.live[ip]["b"], 255)
        self.assertEqual(panel.live[ip]["g"], 0)

    def test_native_scene_is_refused_while_the_sync_runs(self):
        panel = webui.Panel(m, demo=True)
        ip = sorted(panel.config["lights"])[0]
        panel.control(ip, {"scene": 4, "speed": 80})
        panel.save_scene("Native")
        panel.session.running = lambda: True
        with self.assertRaises(ValueError):
            panel.apply_scene("Native", ip)
        self.assertIsNone(panel.get_mix()["mix"]["clip"])

    def test_white_scene_is_refused_while_the_sync_runs(self):
        panel = webui.Panel(m, demo=True)
        ip = sorted(panel.config["lights"])[0]
        panel.control(ip, {"temp": 3000, "brightness": 40})
        panel.save_scene("White")
        panel.session.running = lambda: True
        with self.assertRaises(ValueError):
            panel.apply_scene("White", ip)

    def test_a_mixed_scene_is_refused_whole_while_the_sync_runs(self):
        panel = webui.Panel(m, demo=True)
        ip = sorted(panel.config["lights"])[0]
        panel.control(ip, {"hex": "#00ff00", "brightness": 70})
        # The demo set includes white-only lamps, so this scene mixes both.
        panel.save_scene("Mixed")
        panel.session.running = lambda: True
        with self.assertRaises(ValueError):
            panel.apply_scene("Mixed", "all")
        mix = panel.get_mix()["mix"]
        self.assertIsNone(mix["clip"])
        self.assertEqual(mix["tracks"], {})

    def test_releasing_one_clip_leaves_the_other_lamps_held(self):
        panel = webui.Panel(m, demo=True)
        first, second = sorted(panel.config["lights"])[:2]
        panel.update_mix(
            {
                "tracks": {
                    first: {"hold": {"rgb": [0, 255, 0], "dim": 70}},
                    second: {"hold": {"rgb": [0, 0, 255], "dim": 40}},
                },
                "clip": {"name": "Both", "native": False},
            }
        )
        panel.update_mix({"tracks": {first: {"hold": None}}})
        mix = panel.get_mix()["mix"]
        self.assertIsNone(mix["tracks"][first]["hold"])
        self.assertEqual(
            mix["tracks"][second]["hold"], {"rgb": [0, 0, 255], "dim": 40}
        )
        self.assertIsNotNone(mix["clip"])
        panel.update_mix({"tracks": {second: {"hold": None}}})
        self.assertIsNone(panel.get_mix()["mix"]["clip"])

    def test_saving_a_scene_does_not_touch_the_holds(self):
        panel = webui.Panel(m, demo=True)
        ip = sorted(panel.config["lights"])[0]
        panel.control(ip, {"hex": "#00ff00", "brightness": 70})
        panel.save_scene("Clip")
        panel.session.running = lambda: True
        panel.apply_scene("Clip", ip)
        # The live source moves on while the clip keeps the hold.
        panel.control(ip, {"hex": "#0000ff", "brightness": 100})
        before = panel.get_mix()["mix"]
        panel.save_scene("Later")
        self.assertEqual(panel.get_mix()["mix"], before)
        # Capture is WYSIWYG: the held green, not the source blue.
        captured = panel.scenes["Later"][ip]
        self.assertEqual(
            (captured["r"], captured["g"], captured["b"]), (0, 255, 0)
        )
        self.assertEqual(captured["dimming"], 70)

    def test_capture_recomputes_hold_with_shaper_group_and_master(self):
        panel = webui.Panel(m, demo=True)
        panel.config["lights"] = {
            "10.0.0.2": {"name": "Desk", "enabled": True, "zone": "left"},
            "10.0.0.3": {"name": "Sofa", "enabled": False, "zone": "right"},
        }
        panel.config["groups"] = {"Desk": ["10.0.0.2"]}
        ip = "10.0.0.2"
        panel.control(ip, {"hex": "#112233", "brightness": 90})
        panel.update_mix(
            {
                "tracks": {
                    ip: {
                        "hold": {"rgb": [200, 80, 20], "dim": 80},
                        "hue": 30,
                        "sat": 1.4,
                        "gain": 0.5,
                    }
                },
                "groups": {"Desk": {"hue": 60, "sat": 0.8, "gain": 0.5}},
                "master": {"gain": 0.5, "mute": False},
            }
        )
        before = json.loads(json.dumps(panel.get_mix()["mix"]))
        panel.save_scene("Effective")
        captured = panel.scenes["Effective"][ip]
        track = before["tracks"][ip]
        group = before["groups"]["Desk"]
        expected = m.apply_mix(
            tuple(track["hold"]["rgb"]),
            track["hold"]["dim"],
            track,
            group,
            before["master"],
        )
        self.assertEqual(
            (captured["r"], captured["g"], captured["b"], captured["dimming"]),
            (*expected[0], expected[1]),
        )
        self.assertEqual(panel.get_mix()["mix"], before)

    def test_capture_of_master_or_group_silence_saves_an_off_scene(self):
        panel = webui.Panel(m, demo=True)
        panel.config["lights"] = {
            "10.0.0.2": {"name": "Desk", "enabled": True, "zone": "left"},
            "10.0.0.3": {"name": "Sofa", "enabled": False, "zone": "right"},
        }
        panel.config["groups"] = {"Desk": ["10.0.0.2"]}
        ip = "10.0.0.2"
        panel.control(ip, {"hex": "#112233", "brightness": 90})
        panel.update_mix(
            {
                "tracks": {ip: {"hold": {"rgb": [200, 80, 20], "dim": 80}}},
                "groups": {"Desk": {"mute": True}},
            }
        )
        before = json.loads(json.dumps(panel.get_mix()["mix"]))
        panel.save_scene("Muted")
        self.assertEqual(panel.scenes["Muted"][ip], {"state": False})
        self.assertEqual(panel.get_mix()["mix"], before)

    def test_capture_of_an_unheld_lamp_keeps_the_processed_reading(self):
        panel = webui.Panel(m, demo=True)
        ip = sorted(panel.config["lights"])[0]
        # The sync already applied the gain; the live reading is post-mix.
        panel.control(ip, {"hex": "#00ff00", "brightness": 25})
        panel.update_mix({"tracks": {ip: {"gain": 0.5}}})
        panel.save_scene("Live")
        captured = panel.scenes["Live"][ip]
        self.assertEqual(captured["dimming"], 25)
        self.assertEqual(
            (captured["r"], captured["g"], captured["b"]), (0, 255, 0)
        )

    def test_each_lamp_keeps_its_own_clip_reference(self):
        panel = webui.Panel(m, demo=True)
        first, second = sorted(panel.config["lights"])[:2]
        panel.control(first, {"hex": "#00ff00", "brightness": 70})
        panel.save_scene("First")
        panel.control(second, {"hex": "#0000ff", "brightness": 40})
        panel.save_scene("Second")
        panel.session.running = lambda: True
        panel.apply_scene("First", first)
        panel.apply_scene("Second", second)
        mix = panel.get_mix()["mix"]
        self.assertEqual(mix["tracks"][first]["clip"], "First")
        self.assertEqual(mix["tracks"][second]["clip"], "Second")
        # Two owners: the global summary is no longer a single name.
        self.assertIsNone(mix["clip"])
        # A partial stop clears only that lamp's reference.
        panel.update_mix({"tracks": {first: {"hold": None}}})
        mix = panel.get_mix()["mix"]
        self.assertIsNone(mix["tracks"][first]["clip"])
        self.assertEqual(mix["tracks"][second]["clip"], "Second")
        self.assertEqual(mix["clip"], {"name": "Second", "native": False})
        # A reload rebuilds the same references from the document.
        reloaded = m.normalize_mix(json.loads(json.dumps(mix)))
        self.assertEqual(reloaded["tracks"][second]["clip"], "Second")
        self.assertEqual(reloaded["clip"], {"name": "Second", "native": False})

    def test_direct_scene_releases_the_clip_hold(self):
        panel = webui.Panel(m, demo=True)
        ip = sorted(panel.config["lights"])[0]
        panel.control(ip, {"hex": "#00ff00", "brightness": 70})
        panel.save_scene("Clip")
        panel.session.running = lambda: True
        panel.apply_scene("Clip", ip)
        self.assertIsNotNone(panel.get_mix()["mix"]["clip"])
        panel.session.running = lambda: False
        panel.apply_scene("Clip", ip)
        mix = panel.get_mix()["mix"]
        self.assertIsNone(mix["tracks"][ip]["hold"])
        self.assertIsNone(mix["clip"])

    def test_direct_scene_keeps_a_hold_on_another_lamp(self):
        panel = webui.Panel(m, demo=True)
        first, second = sorted(panel.config["lights"])[:2]
        panel.control(first, {"hex": "#00ff00", "brightness": 70})
        panel.control(second, {"hex": "#0000ff", "brightness": 40})
        panel.save_scene("Both")
        panel.session.running = lambda: True
        panel.apply_scene("Both", first)
        panel.apply_scene("Both", second)
        panel.session.running = lambda: False
        panel.apply_scene("Both", first)
        mix = panel.get_mix()["mix"]
        self.assertIsNone(mix["tracks"][first]["hold"])
        self.assertIsNotNone(mix["tracks"][second]["hold"])
        self.assertIsNotNone(mix["clip"])

    def test_apply_scene_rejects_a_light_missing_from_the_scene(self):
        panel = webui.Panel(m, demo=True)
        first, second = sorted(panel.config["lights"])[:2]
        saved = panel.live.pop(second)
        panel.save_scene("Partial")
        panel.live[second] = saved
        with self.assertRaises(ValueError):
            panel.apply_scene("Partial", second)
        snapshot = panel.apply_scene("Partial", first)
        self.assertTrue(snapshot["lights"])


class PowerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vars = {}
        for key, value in {
            "WIZ_AMBILIGHT_GUI_CONFIG": str(Path(self.tmp.name) / "lights.json"),
            "WIZ_AMBILIGHT_SCENES_CONFIG": str(Path(self.tmp.name) / "scenes.json"),
            "XDG_RUNTIME_DIR": self.tmp.name,
        }.items():
            self.vars[key] = os.environ.get(key)
            os.environ[key] = value

    def tearDown(self):
        for key, value in self.vars.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def test_milliwatts_and_pilot_pc_become_watts(self):
        self.assertEqual(webui._milliwatts_to_watts(4200), 4.2)
        self.assertIsNone(webui._milliwatts_to_watts(-1))
        self.assertIsNone(webui._milliwatts_to_watts(True))
        self.assertEqual(webui._pilot_watts({"pc": 3800}), 3.8)
        self.assertIsNone(webui._pilot_watts({"r": 1}))

    def test_getpower_reading_lands_on_the_light_row(self):
        panel = webui.Panel(m)
        panel.config["lights"]["10.0.0.9"] = {"enabled": True}
        panel.live = {"10.0.0.9": {"state": True}}
        with mock.patch.object(
            m,
            "query_lights",
            return_value={"10.0.0.9": {"power": 4200}},
        ):
            panel._poll_power(["10.0.0.9"])
        rows = {row["ip"]: row for row in panel.light_rows()}
        self.assertEqual(rows["10.0.0.9"]["power"], 4.2)

    def test_a_silent_device_stops_being_asked(self):
        panel = webui.Panel(m)
        panel.live = {"10.0.0.9": {"state": True}}
        with mock.patch.object(m, "query_lights", return_value={}):
            for _ in range(webui.POWER_ATTEMPTS):
                panel._poll_power(["10.0.0.9"])
        self.assertIn("10.0.0.9", panel._no_power)
        with mock.patch.object(m, "query_lights") as query:
            panel._power_at = 0.0
            panel.maybe_power()
        query.assert_not_called()

    def test_deep_scan_gives_power_another_chance(self):
        panel = webui.Panel(m)
        panel._no_power.add("10.0.0.9")
        panel._power_misses["10.0.0.9"] = 3
        with mock.patch.object(m, "discover_lights", return_value={}):
            with mock.patch.object(m, "query_lights", return_value={}):
                panel.scan(deep=True)
        self.assertNotIn("10.0.0.9", panel._no_power)
        self.assertEqual(panel._power_misses, {})


class SceneNormalizeTests(unittest.TestCase):
    def test_clamps_and_drops_invalid_entries(self):
        clean = webui.normalize_scenes(
            {
                " Movie ": {
                    "192.168.1.5": {"dimming": 999, "temp": 100, "r": "x"},
                    "bad": {"dimming": 50},
                    "192.168.1.6": {"state": False},
                    "192.168.1.7": {},
                }
            }
        )
        self.assertEqual(list(clean), ["Movie"])
        entry = clean["Movie"]["192.168.1.5"]
        self.assertEqual(entry["dimming"], 100)
        self.assertEqual(entry["temp"], 2200)
        self.assertNotIn("r", entry)
        self.assertNotIn("bad", clean["Movie"])
        self.assertEqual(clean["Movie"]["192.168.1.6"], {"state": False})
        self.assertNotIn("192.168.1.7", clean["Movie"])

    def test_scene_modes_are_exclusive(self):
        clean = webui.normalize_scenes(
            {
                "Mixed": {
                    "192.168.1.5": {
                        "sceneId": 4,
                        "r": 1,
                        "g": 2,
                        "b": 3,
                        "temp": 3000,
                        "speed": 80,
                    }
                },
                "Partial": {"192.168.1.6": {"r": 10, "temp": 2700}},
                "Stringy": {"192.168.1.7": {"state": "false", "dimming": 40}},
            }
        )
        self.assertEqual(clean["Mixed"]["192.168.1.5"], {"sceneId": 4, "speed": 80})
        self.assertEqual(clean["Partial"]["192.168.1.6"], {"temp": 2700})
        self.assertEqual(clean["Stringy"]["192.168.1.7"], {"dimming": 40})

    @unittest.skipIf(os.name == "nt", "Windows privacy is asserted through DACLs")
    def test_round_trip_is_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = os.environ.get("WIZ_AMBILIGHT_SCENES_CONFIG")
            path = Path(tmp) / "scenes.json"
            os.environ["WIZ_AMBILIGHT_SCENES_CONFIG"] = str(path)
            try:
                saved = webui.save_scenes(
                    {"Movie": {"192.168.1.5": {"dimming": 50, "r": 1, "g": 2, "b": 3}}}
                )
                self.assertEqual(webui.load_scenes(), saved)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            finally:
                if old is None:
                    os.environ.pop("WIZ_AMBILIGHT_SCENES_CONFIG", None)
                else:
                    os.environ["WIZ_AMBILIGHT_SCENES_CONFIG"] = old


class PanelDeliveryTests(unittest.TestCase):
    """The panel must say when a bulb never answered a manual command."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vars = {}
        for key, value in {
            "WIZ_AMBILIGHT_GUI_CONFIG": str(Path(self.tmp.name) / "lights.json"),
            "WIZ_AMBILIGHT_SCENES_CONFIG": str(Path(self.tmp.name) / "scenes.json"),
            "XDG_RUNTIME_DIR": self.tmp.name,
        }.items():
            self.vars[key] = os.environ.get(key)
            os.environ[key] = value
        self.panel = webui.Panel(m)
        self.panel.config["lights"] = {
            "10.0.0.5": {
                "name": "Desk",
                "enabled": True,
                "zone": "",
                "model": "ESP24_SHRGBC_01",
                "mac": "",
                "firmware": "",
            }
        }

    def tearDown(self):
        for key, value in self.vars.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def test_silent_bulb_gets_a_warning_and_goes_offline(self):
        with mock.patch.object(m, "send_commands", return_value={}), mock.patch.object(
            m, "query_lights", return_value={}
        ), mock.patch.object(
            m, "local_ipv4_networks", return_value=[("10.0.0.2", 24)]
        ):
            snapshot = self.panel.control("all", {"power": True})
        self.assertIn("10.0.0.5", snapshot["warning"])
        self.assertIn("10.0.0.2/24", snapshot["warning"])
        self.assertEqual([row["online"] for row in snapshot["lights"]], [False])

    def test_acknowledged_bulb_is_online_and_quiet(self):
        with mock.patch.object(
            m, "send_commands", return_value={"10.0.0.5": {"success": True}}
        ), mock.patch.object(m, "local_ipv4_networks", return_value=[("10.0.0.2", 24)]):
            snapshot = self.panel.control("all", {"power": True})
        self.assertNotIn("warning", snapshot)
        self.assertEqual([row["online"] for row in snapshot["lights"]], [True])

    def test_a_get_pilot_reply_counts_as_reachable(self):
        with mock.patch.object(m, "send_commands", return_value={}), mock.patch.object(
            m, "query_lights", return_value={"10.0.0.5": {"state": True, "dimming": 55}}
        ), mock.patch.object(m, "local_ipv4_networks", return_value=[("10.0.0.2", 24)]):
            snapshot = self.panel.control("all", {"brightness": 55})
        self.assertNotIn("warning", snapshot)
        self.assertEqual(snapshot["lights"][0]["dimming"], 55)


class CrazyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vars = {}
        for key, value in {
            "WIZ_AMBILIGHT_GUI_CONFIG": str(Path(self.tmp.name) / "lights.json"),
            "WIZ_AMBILIGHT_SCENES_CONFIG": str(Path(self.tmp.name) / "scenes.json"),
            "XDG_RUNTIME_DIR": self.tmp.name,
        }.items():
            self.vars[key] = os.environ.get(key)
            os.environ[key] = value

    def tearDown(self):
        for key, value in self.vars.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def test_crazy_streams_then_stops(self):
        panel = webui.Panel(m, demo=True)
        panel.start_crazy(seconds=2)
        thread = panel._crazy_thread
        self.assertTrue(panel.crazy_status()["active"])
        self.assertLessEqual(panel.crazy_status()["remaining"], 2.0)
        panel.stop_crazy()
        thread.join(timeout=1.0)
        self.assertFalse(panel.crazy_status()["active"])

    def test_crazy_toggle_stops_an_active_run(self):
        panel = webui.Panel(m, demo=True)
        panel.start_crazy(seconds=2)
        thread = panel._crazy_thread
        snapshot = panel.crazy({})
        self.assertFalse(snapshot["crazy"]["active"])
        thread.join(timeout=1.0)

    def test_crazy_refuses_to_fight_the_sync(self):
        panel = webui.Panel(m, demo=True)
        with mock.patch.object(panel.session, "running", return_value=True):
            with self.assertRaises(ValueError):
                panel.start_crazy()


class ScanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vars = {}
        for key, value in {
            "WIZ_AMBILIGHT_GUI_CONFIG": str(Path(self.tmp.name) / "lights.json"),
            "WIZ_AMBILIGHT_SCENES_CONFIG": str(Path(self.tmp.name) / "scenes.json"),
            "XDG_RUNTIME_DIR": self.tmp.name,
        }.items():
            self.vars[key] = os.environ.get(key)
            os.environ[key] = value

    def tearDown(self):
        for key, value in self.vars.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def test_manual_scan_is_deep(self):
        panel = webui.Panel(m)
        found = {"10.0.0.9": {"state": True}}
        with mock.patch.object(m, "discover_lights", return_value=found) as discover:
            with mock.patch.object(m, "query_lights", return_value={}):
                count = panel.scan()
        self.assertEqual(count, 1)
        discover.assert_called_once_with(timeout=2.5, deep=True)

    def test_background_scan_stays_light(self):
        panel = webui.Panel(m)
        found = {"10.0.0.9": {"state": True}}
        with mock.patch.object(m, "discover_lights", return_value=found) as discover:
            with mock.patch.object(m, "query_lights", return_value={}):
                panel.scan(deep=False)
        discover.assert_called_once_with(timeout=1.8, deep=False)


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("WIZ_AMBILIGHT_GUI_CONFIG")
        self.old_scenes = os.environ.get("WIZ_AMBILIGHT_SCENES_CONFIG")
        self.old_runtime = os.environ.get("XDG_RUNTIME_DIR")
        os.environ["WIZ_AMBILIGHT_GUI_CONFIG"] = str(Path(self.tmp.name) / "lights.json")
        os.environ["WIZ_AMBILIGHT_SCENES_CONFIG"] = str(Path(self.tmp.name) / "scenes.json")
        os.environ["XDG_RUNTIME_DIR"] = self.tmp.name
        self.panel = webui.Panel(m, demo=True)
        self.server = webui.make_server(self.panel, 0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        if self.old is None:
            os.environ.pop("WIZ_AMBILIGHT_GUI_CONFIG", None)
        else:
            os.environ["WIZ_AMBILIGHT_GUI_CONFIG"] = self.old
        if self.old_scenes is None:
            os.environ.pop("WIZ_AMBILIGHT_SCENES_CONFIG", None)
        else:
            os.environ["WIZ_AMBILIGHT_SCENES_CONFIG"] = self.old_scenes
        if self.old_runtime is None:
            os.environ.pop("XDG_RUNTIME_DIR", None)
        else:
            os.environ["XDG_RUNTIME_DIR"] = self.old_runtime
        self.tmp.cleanup()

    def request(self, path, payload=None, headers=None):
        data = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request(self.base + path, data=data, headers=headers or {})
        return urllib.request.urlopen(request, timeout=5)

    def auth_headers(self, extra=None):
        headers = {
            "Content-Type": "application/json",
            "Origin": self.base,
            "X-Wiz-Token": self.panel.token,
        }
        headers.update(extra or {})
        return headers

    def test_index_and_state(self):
        with self.request("/") as response:
            self.assertIn(b"Wiz Ambilight", response.read())
        with self.request("/api/state") as response:
            snapshot = json.loads(response.read())
        self.assertTrue(snapshot["demo"])

    def test_index_embeds_the_token(self):
        with self.request("/") as response:
            body = response.read()
        self.assertIn(self.panel.token.encode(), body)
        self.assertNotIn(b"__WIZ_TOKEN__", body)
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertIn("default-src 'none'", response.headers["Content-Security-Policy"])
        self.assertIn("font-src 'self'", response.headers["Content-Security-Policy"])

    def test_serves_the_bundled_font(self):
        with self.request("/fonts/Inter-Variable.woff2") as response:
            body = response.read()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Content-Type"], "font/woff2")
        self.assertGreater(len(body), 50_000)
        self.assertEqual(body[:4], b"wOF2")

    def test_stylesheet_uses_the_mpv_config_palette(self):
        with self.request("/style.css") as response:
            css = response.read().decode()
        self.assertIn("--amber: #fcbe11", css)

    def test_config_post(self):
        with self.request(
            "/api/config", {"brightness": 55}, self.auth_headers()
        ) as response:
            snapshot = json.loads(response.read())
        self.assertEqual(snapshot["config"]["brightness"], 55)

    def test_delete_light_endpoint(self):
        ip = sorted(self.panel.config["lights"])[0]
        with self.request(
            "/api/light/delete", {"ip": ip}, self.auth_headers()
        ) as response:
            snapshot = json.loads(response.read())
        self.assertNotIn(ip, [row["ip"] for row in snapshot["lights"]])
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/api/light/delete", {"ip": ip}, self.auth_headers())
        caught.exception.close()
        self.assertEqual(caught.exception.code, 400)

    def test_rejects_missing_token(self):
        headers = {"Content-Type": "application/json", "Origin": self.base}
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/api/config", {"brightness": 55}, headers)
        caught.exception.close()
        self.assertEqual(caught.exception.code, 403)

    def test_rejects_wrong_origin(self):
        headers = self.auth_headers({"Origin": "http://evil.example"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/api/config", {"brightness": 55}, headers)
        caught.exception.close()
        self.assertEqual(caught.exception.code, 403)

    def test_rejects_wrong_host(self):
        headers = self.auth_headers({"Host": "evil.example"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/api/config", {"brightness": 55}, headers)
        caught.exception.close()
        self.assertEqual(caught.exception.code, 403)

    def test_get_rejects_wrong_host(self):
        headers = {"Host": "evil.example"}
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/api/state", headers=headers)
        caught.exception.close()
        self.assertEqual(caught.exception.code, 403)

    def test_rejects_non_json(self):
        headers = self.auth_headers({"Content-Type": "text/plain"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/api/config", {"brightness": 55}, headers)
        caught.exception.close()
        self.assertEqual(caught.exception.code, 415)

    def test_control_endpoint(self):
        with self.request(
            "/api/control",
            {"target": "all", "hex": "#abcdef", "brightness": 55},
            self.auth_headers(),
        ) as response:
            snapshot = json.loads(response.read())
        self.assertEqual(snapshot["lights"][0]["hex"], "#abcdef")
        self.assertEqual(snapshot["lights"][0]["dimming"], 55)

    def test_control_endpoint_rejects_bad_hex(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/api/control", {"hex": "nope"}, self.auth_headers())
        caught.exception.close()
        self.assertEqual(caught.exception.code, 400)

    def test_mix_endpoint(self):
        ip = sorted(self.panel.config["lights"])[0]
        with self.request("/api/mix") as response:
            payload = json.loads(response.read())
        self.assertEqual(payload["mix"]["version"], m.MIX_VERSION)
        self.assertIsNone(payload["error"])
        with self.request(
            "/api/mix",
            {"tracks": {ip: {"gain": 0.5}}},
            self.auth_headers(),
        ) as response:
            payload = json.loads(response.read())
        self.assertEqual(payload["mix"]["tracks"][ip]["gain"], 0.5)
        self.assertEqual(payload["mix"]["tracks"][ip]["group"], "Walls")

    def test_mix_endpoint_needs_a_token(self):
        headers = {"Content-Type": "application/json", "Origin": self.base}
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/api/mix", {"tracks": {}}, headers)
        caught.exception.close()
        self.assertEqual(caught.exception.code, 403)

    def test_mix_endpoint_rejects_invalid_values(self):
        ip = sorted(self.panel.config["lights"])[0]
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request(
                "/api/mix",
                {"tracks": {ip: {"gain": 9}}},
                self.auth_headers(),
            )
        caught.exception.close()
        self.assertEqual(caught.exception.code, 400)

    def test_group_and_color_endpoints(self):
        ips = sorted(self.panel.config["lights"])[:2]
        with self.request(
            "/api/group",
            {"name": "Desk", "ips": ips},
            self.auth_headers(),
        ) as response:
            snapshot = json.loads(response.read())
        self.assertEqual(snapshot["config"]["groups"]["Desk"], ips)

        with self.request(
            "/api/color", {"hex": "#ABCDEF", "brightness": 45}, self.auth_headers()
        ) as response:
            snapshot = json.loads(response.read())
        self.assertIn(
            {"hex": "#abcdef", "brightness": 45}, snapshot["config"]["colors"]
        )

        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/api/color", {"hex": "nope"}, self.auth_headers())
        caught.exception.close()
        self.assertEqual(caught.exception.code, 400)

    def test_scene_endpoints(self):
        with self.request(
            "/api/control", {"hex": "#112233"}, self.auth_headers()
        ) as response:
            json.loads(response.read())
        with self.request(
            "/api/scene/save", {"name": "Test"}, self.auth_headers()
        ) as response:
            snapshot = json.loads(response.read())
        self.assertIn("Test", [scene["name"] for scene in snapshot["scenes"]])

        with self.request(
            "/api/scene/apply", {"name": "Test"}, self.auth_headers()
        ) as response:
            snapshot = json.loads(response.read())
        self.assertEqual(snapshot["lights"][0]["hex"], "#112233")

        with self.request(
            "/api/scene/delete", {"name": "Test"}, self.auth_headers()
        ) as response:
            snapshot = json.loads(response.read())
        self.assertNotIn("Test", [scene["name"] for scene in snapshot["scenes"]])

    def test_scene_endpoints_need_token(self):
        headers = {"Content-Type": "application/json", "Origin": self.base}
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/api/scene/save", {"name": "Test"}, headers)
        caught.exception.close()
        self.assertEqual(caught.exception.code, 403)

    def test_unknown_asset_is_404(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/../mpv_ambilight.py")
        caught.exception.close()
        self.assertEqual(caught.exception.code, 404)


@unittest.skipUnless(os.name == "nt", "Windows file picker")
class WindowsPickerTests(unittest.TestCase):
    def test_dialog_struct_is_the_win32_layout(self):
        # The ctypes mirror must match OPENFILENAMEW (152 bytes on
        # 64-bit Windows); a wrong layout would corrupt the call.
        captured = {}

        def fake(dialog):
            captured["size"] = dialog.lStructSize
            captured["sizeof"] = ctypes.sizeof(dialog)
            captured["flags"] = dialog.Flags
            captured["filter"] = dialog.lpstrFilter
            return False

        with mock.patch.object(webui, "_get_open_file_name", fake):
            self.assertEqual(webui.pick_file(), "")
        self.assertEqual(captured["size"], captured["sizeof"])
        self.assertGreaterEqual(captured["sizeof"], 88)
        self.assertTrue(captured["flags"] & 0x00001000)  # FILEMUSTEXIST
        self.assertTrue(captured["flags"] & 0x00080000)  # EXPLORER
        self.assertIn("Video files", captured["filter"])
        self.assertIn("*.mkv", captured["filter"])

    def test_selected_path_is_returned(self):
        def fake(dialog):
            chosen = ctypes.create_unicode_buffer(r"C:\videos\movie.mkv")
            ctypes.memmove(
                dialog.lpstrFile, chosen, (len(r"C:\videos\movie.mkv")) * 2
            )
            return True

        with mock.patch.object(webui, "_get_open_file_name", fake):
            self.assertEqual(webui.pick_file(), r"C:\videos\movie.mkv")


class ConfigPermissionTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "Windows privacy is asserted through DACLs")
    def test_config_file_is_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sub" / "lights.json"
            webui.write_json(path, {"lights": {}})
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)


if __name__ == "__main__":
    unittest.main()
