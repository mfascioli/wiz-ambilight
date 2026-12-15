"""Tests for contrib/screen-analyzer.py (S4a-1 sidecar, deterministic).

No display is required: frame processing, the PPM parser, session
detection, the grim command builder and the atomic writer are all pure
or filesystem-local. The two real-capture integration tests run only
when the host actually provides grim/a DISPLAY and skip otherwise.
"""

import importlib.util
import io
import json
import math
import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "screen_analyzer", ROOT / "contrib" / "screen-analyzer.py"
)
sa = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sa)

HELPER_SPEC = importlib.util.spec_from_file_location(
    "portal_helper", ROOT / "contrib" / "portal-helper.py"
)
portal = importlib.util.module_from_spec(HELPER_SPEC)
HELPER_SPEC.loader.exec_module(portal)


def make_rgb(w, h, pixel):
    """Packed RGB24 buffer; pixel(x, y) -> (r, g, b)."""
    data = bytearray()
    for y in range(h):
        for x in range(w):
            data += bytes(pixel(x, y))
    return bytes(data)


def luma(r, g, b):
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


class FrameToPayloadTests(unittest.TestCase):
    def test_solid_color_zones_and_stats(self):
        color = (200, 100, 50)
        zones, stats, w, h = sa.frame_to_payload(make_rgb(160, 90, lambda _x, _y: color), 160, 90)
        self.assertEqual((w, h), (160, 90))
        for name in ("all", "left", "right", "top", "bottom"):
            self.assertEqual(zones[name], list(color))
        self.assertEqual(zones["thirds"], [list(color)] * 3)
        expected = luma(*color)
        self.assertAlmostEqual(stats["mean"], expected, places=9)
        self.assertAlmostEqual(stats["std"], 0.0, places=9)
        self.assertEqual(stats["p95"], math.floor(expected + 0.5))
        self.assertEqual(stats["zero_frac"], 0.0)

    def test_split_left_red_right_blue(self):
        def pixel(x, _y):
            return (255, 0, 0) if x < 80 else (0, 0, 255)
        zones, _stats, _w, _h = sa.frame_to_payload(make_rgb(160, 90, pixel), 160, 90)
        self.assertEqual(zones["left"], [255, 0, 0])
        self.assertEqual(zones["right"], [0, 0, 255])

    def test_total_black(self):
        zones, stats, _w, _h = sa.frame_to_payload(
            make_rgb(64, 48, lambda _x, _y: (0, 0, 0)), 64, 48)
        self.assertEqual(zones["all"], [0, 0, 0])
        self.assertEqual(stats["mean"], 0.0)
        self.assertEqual(stats["std"], 0.0)
        self.assertEqual(stats["p95"], 0)
        self.assertEqual(stats["zero_frac"], 1.0)

    def test_gradient_matches_manual_calculation(self):
        # 8x8: grid targets 80, so step is 1 and every pixel is a cell.
        values = [((i * 37) % 256) for i in range(64)]
        rgb = make_rgb(8, 8, lambda x, y: (values[y * 8 + x],) * 3)
        _zones, stats, _w, _h = sa.frame_to_payload(rgb, 8, 8)
        n = len(values)
        mean = sum(values) / n  # equal-channel luma == the gray value
        var = sum((v - mean) ** 2 for v in values) / n
        ordered = sorted(values)
        need = math.ceil(0.95 * n)
        p95 = ordered[need - 1]
        zero_frac = sum(1 for v in values if v < 0.5) / n
        self.assertAlmostEqual(stats["mean"], mean, places=9)
        self.assertAlmostEqual(stats["std"], math.sqrt(max(0.0, var)), places=9)
        self.assertEqual(stats["p95"], p95)
        self.assertAlmostEqual(stats["zero_frac"], zero_frac, places=12)

    def test_letterbox_zones_are_cropped_but_stats_are_pre_crop(self):
        color = (10, 200, 100)
        def pixel(_x, y):
            return (0, 0, 0) if y < 20 or y >= 80 else color
        zones, stats, _w, _h = sa.frame_to_payload(make_rgb(160, 100, pixel), 160, 100)
        # Sampled grid is 80x50 (step 2): 10 black rows top + 10 bottom,
        # within the 30% trim cap, so zones see only the interior colour.
        self.assertEqual(zones["all"], list(color))
        color_luma = luma(*color)
        self.assertAlmostEqual(stats["zero_frac"], 0.4, places=9)
        self.assertAlmostEqual(stats["mean"], color_luma * 0.6, places=9)

    def test_stride_padding_is_honoured(self):
        color = (12, 34, 56)
        w, h, stride = 16, 12, 16 * 3 + 8
        buf = bytearray()
        for y in range(h):
            for x in range(w):
                buf += bytes(color)
            buf += b"\xee" * (stride - w * 3)
        zones, _stats, _w, _h = sa.frame_to_payload(bytes(buf), w, h, stride=stride)
        self.assertEqual(zones["all"], list(color))

    def test_tiny_and_degenerate_frames(self):
        with self.assertRaises(ValueError):
            sa.frame_to_payload(bytes([0, 0, 0]), 1, 1)
        with self.assertRaises(ValueError):
            sa.frame_to_payload(bytes(3 * 3 * 3), 3, 3)
        with self.assertRaises(ValueError):  # truncated buffer
            sa.frame_to_payload(bytes(10), 8, 8)


class PpmParserTests(unittest.TestCase):
    def test_valid_simple(self):
        raster = bytes([255, 0, 0, 0, 255, 0])
        rgb, w, h = sa.parse_ppm(b"P6\n2 1\n255\n" + raster)
        self.assertEqual((rgb, w, h), (raster, 2, 1))

    def test_valid_with_comments(self):
        raster = bytes([1, 2, 3])
        rgb, w, h = sa.parse_ppm(b"P6\n# a comment\n1 # x\n1\n255\n" + raster)
        self.assertEqual((rgb, w, h), (raster, 1, 1))

    def test_maxval_other_than_255_is_invalid(self):
        with self.assertRaises(ValueError):
            sa.parse_ppm(b"P6\n1 1\n65535\n" + bytes(6))

    def test_truncated_raster_is_invalid(self):
        with self.assertRaises(ValueError):
            sa.parse_ppm(b"P6\n2 2\n255\n" + bytes(5))

    def test_bad_magic_is_invalid(self):
        with self.assertRaises(ValueError):
            sa.parse_ppm(b"P3\n1 1\n255\n" + bytes(3))
        with self.assertRaises(ValueError):
            sa.parse_ppm(b"")


class SessionDetectionTests(unittest.TestCase):
    @staticmethod
    def exists_in(*paths):
        owned = set(paths)
        return lambda path: path in owned

    def test_wayland_with_socket(self):
        env = {"WAYLAND_DISPLAY": "wayland-1", "XDG_RUNTIME_DIR": "/run/user/1000"}
        self.assertEqual(sa.detect_session(env, self.exists_in("/run/user/1000/wayland-1")),
                         "wayland")

    def test_wayland_without_socket_falls_to_x11(self):
        env = {"WAYLAND_DISPLAY": "wayland-1", "XDG_RUNTIME_DIR": "/run/user/1000",
               "DISPLAY": ":0"}
        self.assertEqual(sa.detect_session(env, self.exists_in("/tmp/.X11-unix/X0")),
                         "x11")

    def test_wayland_socket_probed_when_var_missing(self):
        env = {"XDG_RUNTIME_DIR": "/run/user/1000"}
        self.assertEqual(sa.detect_session(env, self.exists_in("/run/user/1000/wayland-0")),
                         "wayland")

    def test_none(self):
        self.assertEqual(sa.detect_session({}, lambda _p: False), "none")

    def test_xwayland_trap_prefers_wayland(self):
        env = {"WAYLAND_DISPLAY": "wayland-0", "XDG_RUNTIME_DIR": "/run/user/1000",
               "DISPLAY": ":0"}
        both = self.exists_in("/run/user/1000/wayland-0", "/tmp/.X11-unix/X0")
        self.assertEqual(sa.detect_session(env, both), "wayland")

    def test_display_with_screen_number_parses(self):
        env = {"DISPLAY": "host.example:10.0"}
        self.assertEqual(sa.detect_session(env, self.exists_in("/tmp/.X11-unix/X10")),
                         "x11")


class BackendSelectionTests(unittest.TestCase):
    def test_grim_command_builder(self):
        self.assertEqual(sa.grim_command(""), ["grim", "-t", "ppm", "-"])
        self.assertEqual(sa.grim_command("DP-1"),
                         ["grim", "-o", "DP-1", "-t", "ppm", "-"])

    # Linux selection cases pin platform="linux": this test host is
    # Windows (win32), where the same calls now dispatch to the
    # Windows route by design (S4a-3 platform dispatch tests below).
    LINUX = {"platform": "linux"}

    def test_auto_order(self):
        lin = self.LINUX
        self.assertEqual(sa.resolve_backend("auto", "wayland", True, **lin), "grim")
        self.assertEqual(sa.resolve_backend("auto", "x11", False, **lin), "x11")
        # S4a-2: wayland without grim falls to the portal helper when a
        # capable system python exists; with neither, one clear error.
        self.assertEqual(
            sa.resolve_backend("auto", "wayland", False,
                               portal_available=True, **lin),
            "portal")
        with self.assertRaisesRegex(sa.GrabError, "no usable Wayland backend"):
            sa.resolve_backend("auto", "wayland", False, **lin)
        with self.assertRaisesRegex(sa.GrabError, "no graphical session found"):
            sa.resolve_backend("auto", "none", True, **lin)

    def test_explicit_backend_never_cascades(self):
        lin = self.LINUX
        with self.assertRaises(sa.GrabError):
            sa.resolve_backend("grim", "x11", True, **lin)
        with self.assertRaises(sa.GrabError):
            sa.resolve_backend("grim", "wayland", False, **lin)
        with self.assertRaises(sa.GrabError):
            sa.resolve_backend("x11", "wayland", True, **lin)
        self.assertEqual(sa.resolve_backend("x11", "x11", False, **lin), "x11")
        self.assertEqual(sa.resolve_backend("grim", "wayland", True, **lin), "grim")
        # Explicit portal without a capable interpreter: clear error,
        # never a silent cascade to grim/x11.
        with self.assertRaisesRegex(
                sa.GrabError,
                "portal helper unavailable: no python with "
                "PyGObject/GStreamer pipewiresrc found"):
            sa.resolve_backend("portal", "wayland", True,
                               portal_available=False, **lin)
        with self.assertRaises(sa.GrabError):
            sa.resolve_backend("portal", "x11", True,
                               portal_available=True, **lin)
        self.assertEqual(
            sa.resolve_backend("portal", "wayland", False,
                               portal_available=True, **lin),
            "portal")


class PixelDecodeTests(unittest.TestCase):
    def test_extract_rgb_standard_masks(self):
        self.assertEqual(sa.extract_rgb(0x112233, 0xFF0000, 0x00FF00, 0x0000FF), (0x11, 0x22, 0x33))

    def test_extract_rgb_swapped_masks_and_partial_range(self):
        # BGRX layout: channels live under swapped masks.
        self.assertEqual(sa.extract_rgb(0x332211, 0x0000FF, 0x00FF00, 0xFF0000),
                         (0x11, 0x22, 0x33))
        # 5-bit channel scaled to 8 bits.
        r, _g, _b = sa.extract_rgb(31 << 10, 31 << 10, 0, 0)
        self.assertEqual(r, 255)


class AtomicWriteTests(unittest.TestCase):
    def test_payload_contract_and_monotone_seq_no_tmp_residual(self):
        zones = {"all": [1, 2, 3], "left": [1, 2, 3], "right": [1, 2, 3],
                 "top": [1, 2, 3], "bottom": [1, 2, 3],
                 "thirds": [[1, 2, 3]] * 3}
        stats = {"mean": 1.0, "std": 0.5, "p95": 2, "zero_frac": 0.25}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "visual-signal.json"
            sa.write_payload(path, sa.make_payload(5, "grim", "", True,
                                                   w=80, h=45, zones=zones,
                                                   grid_stats=stats))
            first = json.loads(path.read_text(encoding="utf-8"))
            sa.write_payload(path, sa.make_payload(6, "grim", "", False,
                                                   error="boom"))
            second = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(list(path.parent.glob("*.tmp")), [])
        for payload in (first, second):
            self.assertEqual(
                set(payload),
                {"version", "source", "seq", "ts", "ttl_s", "valid", "backend",
                 "monitor", "w", "h", "zones", "grid_stats", "error"})
        self.assertEqual(first["version"], 1)
        self.assertEqual(first["source"], "screen")
        self.assertEqual(first["ttl_s"], 2.0)
        self.assertTrue(first["valid"])
        self.assertEqual(first["zones"], zones)
        self.assertEqual(first["grid_stats"], stats)
        self.assertIsNone(first["error"])
        self.assertEqual(second["seq"] - first["seq"], 1)
        self.assertFalse(second["valid"])
        self.assertIsNone(second["zones"])
        self.assertIsNone(second["grid_stats"])
        self.assertEqual(second["error"], "boom")


class AbiStructureTests(unittest.TestCase):
    """ctypes layouts pinned by field name/order (platform-independent).

    No sizeof asserts: Windows is LLP64 and the sidecar only runs on
    Linux (LP64), so sizes legitimately differ between this host and
    the target — the field ORDER is the ABI contract that must hold.
    """

    def test_ximage_data_is_void_pointer(self):
        fields = dict(sa._XImage._fields_)
        # c_char_p would return a NUL-truncated bytes copy of the pixel
        # data instead of its address, breaking every _grab_pixel read.
        self.assertIs(fields["data"], sa.ctypes.c_void_p)

    def test_xrr_monitor_info_field_order(self):
        names = [name for name, _type in sa._XRRMonitorInfo._fields_]
        types = dict(sa._XRRMonitorInfo._fields_)
        height_at = names.index("height")
        # Real Xrandr.h order: ... height, mwidth, mheight, outputs.
        self.assertEqual(names[height_at + 1:height_at + 4],
                         ["mwidth", "mheight", "outputs"])
        self.assertIs(types["mwidth"], sa.ctypes.c_int)
        self.assertIs(types["mheight"], sa.ctypes.c_int)

    def test_round255_matches_lua_floor_plus_half(self):
        # Lua: floor(x + 0.5); Python round() is banker's (126.5 -> 126).
        self.assertEqual(sa._round255(126.5), 127)
        self.assertEqual(sa._round255(127.5), 128)
        self.assertEqual(sa._round255(0.4), 0)
        self.assertEqual(sa._round255(255.9), 255)
        self.assertEqual(sa._round255(-3.0), 0)


class WlrootsEnumerationParserTests(unittest.TestCase):
    def test_swaymsg_json_primary_and_inactive_filtered(self):
        text = json.dumps([
            {"name": "HDMI-A-1", "active": True, "primary": True,
             "rect": {"x": 1920, "y": 0, "width": 1680, "height": 1050}},
            {"name": "DP-1", "active": True,
             "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080}},
            {"name": "DP-2", "active": False,
             "rect": {"x": 0, "y": 0, "width": 640, "height": 480}},
        ])
        monitors = sa.parse_sway_outputs(text)
        self.assertEqual([m["name"] for m in monitors], ["HDMI-A-1", "DP-1"])
        self.assertTrue(monitors[0]["primary"])
        self.assertEqual((monitors[0]["x"], monitors[0]["width"]), (1920, 1680))
        self.assertEqual(sa.primary_or_first_name(monitors), "HDMI-A-1")

    def test_wlr_randr_text_current_mode_and_disabled(self):
        text = (
            'DP-1 "Dell U2415"\n'
            "  Enabled: yes\n"
            "  Modes:\n"
            "    1920x1200 px, refresh 59.950000Hz (preferred)\n"
            "    1920x1080 px, refresh 60.000000Hz (current)\n"
            "  Position: 1680,0\n"
            "\n"
            'HDMI-A-1 "Old"\n'
            "  Enabled: no\n"
            "  Modes:\n"
            "    640x480 px, refresh 60.000000Hz (current)\n"
            "  Position: 0,0\n"
        )
        monitors = sa.parse_wlr_randr(text)
        self.assertEqual(len(monitors), 1)
        self.assertEqual(monitors[0]["name"], "DP-1")
        self.assertEqual((monitors[0]["width"], monitors[0]["height"]), (1920, 1080))
        self.assertEqual((monitors[0]["x"], monitors[0]["y"]), (1680, 0))
        self.assertEqual(sa.primary_or_first_name(monitors), "DP-1")

    def test_niri_json_logical_and_current_mode(self):
        text = json.dumps({
            "DP-1": {"name": "DP-1",
                     "modes": [{"width": 3840, "height": 2160, "preferred": True},
                               {"width": 2560, "height": 1440}],
                     "current_mode_id": 1,
                     "logical": {"x": 0, "y": 0, "width": 2560, "height": 1440}},
            "HDMI-A-1": {"name": "HDMI-A-1",
                         "modes": [{"width": 1920, "height": 1080}],
                         "current_mode_id": 0,
                         "logical": {"x": 2560, "y": 0, "width": 1920, "height": 1080}},
        })
        monitors = sa.parse_niri_outputs(text)
        self.assertEqual([m["name"] for m in monitors], ["DP-1", "HDMI-A-1"])
        self.assertEqual((monitors[0]["width"], monitors[0]["x"]), (2560, 0))
        self.assertEqual(monitors[1]["x"], 2560)

    def test_hyprctl_json_scale_and_focused_primary(self):
        text = json.dumps([
            {"id": 0, "name": "DP-1", "width": 3840, "height": 2160,
             "x": 0, "y": 0, "scale": 2.0, "focused": True},
            {"id": 1, "name": "HDMI-A-1", "width": 1920, "height": 1080,
             "x": 1920, "y": 0, "scale": 1.0, "focused": False},
        ])
        monitors = sa.parse_hyprctl_monitors(text)
        self.assertEqual((monitors[0]["width"], monitors[0]["height"]), (1920, 1080))
        self.assertTrue(monitors[0]["primary"])
        self.assertEqual(sa.primary_or_first_name(monitors), "DP-1")

    def test_garbage_parses_to_empty(self):
        for parser in (sa.parse_sway_outputs, sa.parse_wlr_randr,
                       sa.parse_niri_outputs, sa.parse_hyprctl_monitors):
            self.assertEqual(parser("not json at all {{{"), [])
            self.assertEqual(parser(""), [])

    def test_cache_ttl_with_injected_clock_and_runner(self):
        calls = []
        sway = json.dumps([{"name": "DP-1", "active": True, "primary": True,
                            "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080}}])

        def runner(argv, timeout):
            calls.append(argv)
            self.assertEqual(timeout, 3.0)
            return 0, sway.encode()

        cache = {"at": None, "monitors": []}
        which = lambda name: "/usr/bin/" + name  # noqa: E731
        first = sa.wlroots_monitors(now=100.0, runner=runner, which=which, cache=cache)
        self.assertEqual(len(first), 1)
        self.assertEqual(len(calls), 1)  # swaymsg won immediately
        second = sa.wlroots_monitors(now=110.0, runner=runner, which=which, cache=cache)
        self.assertEqual(second, first)
        self.assertEqual(len(calls), 1)  # inside TTL: no re-probe
        sa.wlroots_monitors(now=131.0, runner=runner, which=which, cache=cache)
        self.assertEqual(len(calls), 2)  # TTL expired: refreshed

    def test_cache_caches_failure_within_ttl(self):
        calls = []

        def runner(argv, timeout):
            calls.append(argv)
            return 1, b""

        cache = {"at": None, "monitors": []}
        which = lambda _name: "/usr/bin/x"  # noqa: E731
        self.assertEqual(
            sa.wlroots_monitors(now=0.0, runner=runner, which=which, cache=cache), [])
        self.assertEqual(len(calls), 4)  # all four tools probed once
        self.assertEqual(
            sa.wlroots_monitors(now=10.0, runner=runner, which=which, cache=cache), [])
        self.assertEqual(len(calls), 4)  # failure cached for the TTL


class FfmpegX11GrabTests(unittest.TestCase):
    DEVICES_WITH = (
        "Devices:\n"
        " D  alsa            ALSA audio output\n"
        " DE fbdev          Linux framebuffer\n"
        " DE x11grab        X11 screen capture\n"
    )

    def test_has_x11grab_detection(self):
        self.assertTrue(sa.ffmpeg_has_x11grab(self.DEVICES_WITH))
        self.assertFalse(sa.ffmpeg_has_x11grab("Devices:\n DE fbdev only\n"))
        self.assertFalse(sa.ffmpeg_has_x11grab(""))

    def test_command_builder_and_even_height(self):
        command = sa.ffmpeg_x11grab_command(3, ":0", 1920, 0, 1920, 1080)
        self.assertEqual(command[:3], ["ffmpeg", "-hide_banner", "-loglevel"])
        self.assertIn("-f", command)
        self.assertIn("x11grab", command)
        self.assertEqual(command[command.index("-framerate") + 1], "3")
        self.assertEqual(command[command.index("-video_size") + 1], "1920x1080")
        self.assertEqual(command[command.index("-i") + 1], ":0+1920,0")
        self.assertEqual(command[command.index("-vf") + 1],
                         "scale=320:180,format=rgb24")  # 1920x1080 -> 180
        self.assertEqual(sa.ffmpeg_scaled_height(1000, 333), 106)
        self.assertEqual(sa.ffmpeg_scaled_height(640, 480), 240)

    def test_negative_offset_raises_for_ctypes_fallback(self):
        with self.assertRaises(sa.GrabError):
            sa.ffmpeg_x11grab_command(2, ":0", -1920, 0, 1920, 1080)
        with self.assertRaises(sa.GrabError):
            sa.ffmpeg_x11grab_command(2, ":0", 0, -1080, 1920, 1080)

    def test_frame_reader_exact_frames_then_eof(self):
        frame = bytes(range(12))
        stream = io.BytesIO(frame + frame + b"short")
        fake = sa.FfmpegX11Grabber.__new__(sa.FfmpegX11Grabber)
        fake._width, fake._height = 2, 2
        fake._stdout = stream

        class Proc:
            def poll(self):
                return None
        fake._proc = Proc()
        rgb, w, h = fake.grab()
        self.assertEqual((rgb, w, h), (frame, 2, 2))
        rgb, _w, _h = fake.grab()
        self.assertEqual(rgb, frame)
        with self.assertRaises(sa.GrabError):  # truncated tail -> invalid
            fake.grab()


class PortalFramingAndTokenTests(unittest.TestCase):
    def test_frame_roundtrip_through_helper_encoder(self):
        rgb = bytes([10, 20, 30] * 4)
        stream = io.BytesIO(portal.encode_frame(2, 2, rgb)
                            + portal.encode_frame(2, 2, rgb))
        first = sa.read_portal_frame(stream)
        second = sa.read_portal_frame(stream)
        self.assertEqual(first, (rgb, 2, 2))
        self.assertEqual(second, (rgb, 2, 2))
        with self.assertRaises(sa.GrabError):  # clean EOF: no more frames
            sa.read_portal_frame(stream)

    def test_truncated_and_bad_frames_are_invalid(self):
        rgb = bytes([1, 2, 3] * 4)
        encoded = portal.encode_frame(2, 2, rgb)
        with self.assertRaises(sa.GrabError):  # raster cut short
            sa.read_portal_frame(io.BytesIO(encoded[:-3]))
        with self.assertRaises(sa.GrabError):  # header is not JSON
            sa.read_portal_frame(io.BytesIO(b"not json\n" + rgb))
        with self.assertRaises(sa.GrabError):  # wrong format tag
            sa.read_portal_frame(io.BytesIO(
                b'{"w":2,"h":2,"format":"BGR"}\n' + rgb))

    def test_token_file_roundtrip_and_posix_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "portal-token.json"
            self.assertIsNone(portal.read_stored_token(path))
            portal.write_stored_token(path, "secret-token-value")
            self.assertEqual(portal.read_stored_token(path), "secret-token-value")
            if os.name != "nt":
                mode = stat.S_IMODE(path.stat().st_mode)
                self.assertEqual(mode, 0o600)

    def test_token_never_in_helper_argv(self):
        command = sa.portal_helper_command("/usr/bin/python3",
                                           Path("/x/portal-helper.py"))
        self.assertEqual(command, ["/usr/bin/python3", str(Path("/x/portal-helper.py"))])
        self.assertNotIn("secret-token-value", " ".join(command))
        # Through PortalGrabber the token also never reaches argv or env:
        # only the token FILE path is passed (PORTAL_TOKEN_FILE).
        captured = {}

        class FakeProc:
            stdout = io.BytesIO(b"")
            stderr = io.BytesIO(b"")

            def poll(self):
                return 3

        def fake_popen(argv, **kwargs):
            captured["argv"] = argv
            captured["env"] = kwargs.get("env") or {}
            return FakeProc()

        grabber = sa.PortalGrabber("/usr/bin/python3", "/x/portal-helper.py",
                                   Path("/run/user/1000/portal-token.json"),
                                   popen=fake_popen)
        self.assertNotIn("secret-token-value", " ".join(captured["argv"]))
        self.assertEqual(captured["env"].get("PORTAL_TOKEN_FILE"),
                         str(Path("/run/user/1000/portal-token.json")))
        self.assertNotIn("secret-token-value",
                         " ".join(captured["env"].values()))
        grabber._proc.poll = None  # keep close() a no-op in this fake

    def test_retry_without_token_decision(self):
        retry = portal.may_retry_without_token
        # Only Start + portal response code 2 (error, e.g. invalid
        # stored token), first time only.
        self.assertTrue(retry("Start", 2, False))
        self.assertFalse(retry("Start", 2, True))    # already retried once
        self.assertFalse(retry("Start", 1, False))   # user cancelled picker
        self.assertFalse(retry("Start", 0, False))   # not a failure at all
        self.assertFalse(retry("CreateSession", 2, False))
        self.assertFalse(retry("SelectSources", 2, False))
        self.assertFalse(retry("OpenPipeWireRemote", 2, False))
        # Timeouts carry no response code and never retry, any stage.
        for stage in ("CreateSession", "SelectSources", "Start",
                      "OpenPipeWireRemote"):
            self.assertFalse(retry(stage, None, False))

    def test_choose_cursor_mode(self):
        self.assertEqual(portal.choose_cursor_mode([0, 1, 2]), 0)
        self.assertEqual(portal.choose_cursor_mode([1, 2]), 1)
        self.assertEqual(portal.choose_cursor_mode([2]), 2)
        self.assertEqual(portal.choose_cursor_mode([]), 0)
        self.assertEqual(portal.choose_cursor_mode(None), 0)
        # AvailableCursorModes is a 'u' bitmask: unpack() yields an int.
        self.assertEqual(portal.choose_cursor_mode(3), 0)   # bits 0+1
        self.assertEqual(portal.choose_cursor_mode(2), 1)   # bit 1 only
        self.assertEqual(portal.choose_cursor_mode(4), 2)   # bit 2 only
        self.assertEqual(portal.choose_cursor_mode(7), 0)   # bits 0+1+2
        self.assertEqual(portal.choose_cursor_mode(0), 0)   # empty -> default
        # bool is not a valid bitmask (documented decision): invalid -> 0.
        self.assertEqual(portal.choose_cursor_mode(True), 0)
        self.assertEqual(portal.choose_cursor_mode(False), 0)
        # Defensive iteration: a string's characters are not modes.
        self.assertEqual(portal.choose_cursor_mode("12"), 0)
        self.assertEqual(portal.choose_cursor_mode([True, 1]), 1)
        self.assertEqual(portal.choose_cursor_mode([True]), 0)

    def test_oversize_portal_header_desyncs_without_reading_raster(self):
        class ExplodingStream:
            def readline(self, _limit=-1):
                return b'{"w":100000,"h":2,"format":"RGB"}\n'

            def read(self, _n=-1):
                raise AssertionError("raster must not be read")

        with self.assertRaises(sa._StreamDesyncError):
            sa.read_portal_frame(ExplodingStream())

    def test_portal_header_overflow_is_invalid(self):
        stream = io.BytesIO(b"x" * 5000 + b"\n" + bytes(12))
        with self.assertRaises(sa._StreamDesyncError):
            sa.read_portal_frame(stream)

    def test_stream_source_serial_vs_node(self):
        self.assertEqual(
            portal.stream_source_description(42, {"pipewire-serial": 777}),
            "target-object=777")
        self.assertEqual(portal.stream_source_description(42, {}), "path=42")
        self.assertEqual(portal.stream_source_description(42, None), "path=42")

    def test_interpreter_detection_first_ok_wins(self):
        seen = []

        def runner(argv, timeout):
            seen.append(argv)
            self.assertEqual(argv[0], seen[-1][0])
            self.assertIn("pipewiresrc", argv[2])
            return (0, b"") if argv[0] == "/fake/py2" else (1, b"")

        found = sa.find_portal_interpreter(
            runner=runner, candidates=["/fake/py1", "/fake/py2", "/fake/py3"])
        self.assertEqual(found, "/fake/py2")

    def test_stderr_drain_prevents_deadlock_with_chatty_helper(self):
        # Fake helper: floods stderr (>64 KiB would fill an undrained
        # pipe and deadlock), then streams framed frames forever.
        script = (
            "import sys, time\n"
            "sys.stderr.write(('x' * 100 + '\\n') * 3000)\n"
            "sys.stderr.flush()\n"
            "frame = b'{\"w\":2,\"h\":2,\"format\":\"RGB\"}\\n' + bytes([7, 8, 9] * 4)\n"
            "while True:\n"
            "    sys.stdout.buffer.write(frame)\n"
            "    sys.stdout.buffer.flush()\n"
            "    time.sleep(0.01)\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            helper_path = Path(tmp) / "fake-helper.py"
            helper_path.write_text(script, encoding="utf-8")
            grabber = sa.PortalGrabber(sys.executable, helper_path, None)
            try:
                rgb, w, h = grabber.grab()
                self.assertEqual((w, h), (2, 2))
                self.assertEqual(rgb, bytes([7, 8, 9] * 4))
                rgb2, _w, _h = grabber.grab()  # still streaming
                self.assertEqual(rgb2, rgb)
            finally:
                grabber.close()

    def test_lazy_portal_probe_not_run_on_grim_route(self):
        calls = {"probe": 0}

        def fake_find():
            calls["probe"] += 1
            return "/usr/bin/python3"

        tiny = make_rgb(16, 12, lambda _x, _y: (1, 2, 3))
        with tempfile.TemporaryDirectory() as tmp:
            args = sa.parse_args(["--backend", "auto", "--once",
                                  "--out", str(Path(tmp) / "vs.json")])
            with mock.patch.object(sa.sys, "platform", "linux"), \
                 mock.patch.object(sa, "detect_session", return_value="wayland"), \
                 mock.patch.object(sa.shutil, "which",
                                   return_value="/usr/bin/grim"), \
                 mock.patch.object(sa, "find_portal_interpreter",
                                   side_effect=fake_find), \
                 mock.patch.object(sa, "grab_grim",
                                   return_value=(tiny, 16, 12)) as grim:
                rc = sa.run(args)
        self.assertEqual(rc, 0)
        self.assertEqual(calls["probe"], 0)  # grim route never probes gi
        grim.assert_called_once_with("")

    def test_lazy_portal_probe_runs_once_when_portal_selected(self):
        calls = {"probe": 0}

        def fake_find():
            calls["probe"] += 1
            return "/nonexistent/python3"

        with tempfile.TemporaryDirectory() as tmp:
            args = sa.parse_args(["--backend", "auto", "--once",
                                  "--out", str(Path(tmp) / "vs.json")])
            with mock.patch.object(sa.sys, "platform", "linux"), \
                 mock.patch.object(sa, "detect_session", return_value="wayland"), \
                 mock.patch.object(sa.shutil, "which", return_value=None), \
                 mock.patch.object(sa, "find_portal_interpreter",
                                   side_effect=fake_find):
                rc = sa.run(args)
        self.assertEqual(rc, 2)  # helper spawn fails -> invalid payload
        self.assertEqual(calls["probe"], 1)

    def test_interpreter_detection_none_ok(self):
        def runner(_argv, _timeout):
            return 1, b""

        self.assertIsNone(sa.find_portal_interpreter(
            runner=runner, candidates=["/fake/py1", "/fake/py2"]))


def make_bmp(width, height, pixels_topdown, bpp=24, top_down=False):
    """Synthetic BMP builder; pixels_topdown rows are (r,g,b) tuples."""
    import struct

    bytes_per_pixel = bpp // 8
    row_stride = ((width * bytes_per_pixel + 3) // 4) * 4
    stored_height = -height if top_down else height
    pixel_bytes = bytearray()
    rows = list(range(height)) if top_down else list(reversed(range(height)))
    for y in rows:
        row = bytearray()
        for x in range(width):
            r, g, b = pixels_topdown[y][x]
            row += bytes([b, g, r] + ([255] if bpp == 32 else []))
        row += b"\x00" * (row_stride - len(row))
        pixel_bytes += row
    header_size = 40
    offset = 14 + header_size
    file_header = b"BM" + struct.pack("<IHHI", offset + len(pixel_bytes), 0, 0, offset)
    info_header = struct.pack(
        "<IiiHHIIiiII", header_size, width, stored_height, 1, bpp, 0,
        len(pixel_bytes), 2835, 2835, 0, 0)
    return bytes(file_header + info_header + pixel_bytes)


class BmpParserTests(unittest.TestCase):
    PIXELS = [[(255, 0, 0), (0, 255, 0)],          # top row
              [(0, 0, 255), (255, 255, 255)]]      # bottom row

    def test_24bpp_bottom_up_with_padding(self):
        rgb, w, h = sa.parse_bmp(make_bmp(2, 2, self.PIXELS, bpp=24))
        self.assertEqual((w, h), (2, 2))
        flat = bytes([c for row in self.PIXELS for px in row for c in px])
        self.assertEqual(rgb, flat)  # flipped back to top-down RGB

    def test_32bpp_top_down_ignores_alpha(self):
        rgb, w, h = sa.parse_bmp(make_bmp(2, 2, self.PIXELS, bpp=32, top_down=True))
        flat = bytes([c for row in self.PIXELS for px in row for c in px])
        self.assertEqual((rgb, w, h), (flat, 2, 2))

    def test_huge_declared_dimensions_rejected_before_allocation(self):
        # Corrupt header claiming 100000x100000 over a tiny buffer: the
        # size pre-check must reject it as ValueError, never attempting
        # a ~30 GB output allocation (MemoryError).
        import struct

        patched = bytearray(make_bmp(2, 2, self.PIXELS, bpp=24))
        struct.pack_into("<i", patched, 18, 100000)
        struct.pack_into("<i", patched, 22, 100000)
        with self.assertRaises(ValueError):
            sa.parse_bmp(bytes(patched))

    def test_invalid_bmps(self):
        good = make_bmp(2, 2, self.PIXELS, bpp=24)
        with self.assertRaises(ValueError):  # bad magic
            sa.parse_bmp(b"ZZ" + good[2:])
        with self.assertRaises(ValueError):  # truncated raster
            sa.parse_bmp(good[:-4])
        with self.assertRaises(ValueError):  # truncated header
            sa.parse_bmp(good[:20])
        # bpp 8: patch the bpp field in an otherwise valid file.
        import struct
        patched = bytearray(good)
        struct.pack_into("<H", patched, 28, 8)
        with self.assertRaises(ValueError):
            sa.parse_bmp(bytes(patched))
        # compression != 0 (BI_RGB only)
        patched = bytearray(good)
        struct.pack_into("<I", patched, 30, 1)
        with self.assertRaises(ValueError):
            sa.parse_bmp(bytes(patched))


class MacEnumerationTests(unittest.TestCase):
    SAMPLE = """
Graphics/Displays:

    Apple M1:

      Chipset Model: Apple M1
      Displays:

        DELL U2415:

          Resolution: 1920 x 1200
          UI Looks like: 1920 x 1125 @ 60 Hz
          Mirror: Off
          Online: Yes

        Color LCD:

          Display Type: Built-in Retina LCD
          Resolution: 2560 x 1600 Retina
          Main Display: Yes
          Mirror: Off
          Online: Yes
"""

    def test_parse_main_display_second_and_logical_size(self):
        displays = sa.parse_system_profiler(self.SAMPLE)
        self.assertEqual([d["name"] for d in displays], ["DELL U2415", "Color LCD"])
        self.assertFalse(displays[0]["primary"])
        self.assertTrue(displays[1]["primary"])  # main is SECOND here
        self.assertEqual((displays[0]["width"], displays[0]["height"]), (1920, 1125))
        self.assertEqual((displays[1]["width"], displays[1]["height"]), (2560, 1600))

    def test_display_index_selection(self):
        displays = sa.parse_system_profiler(self.SAMPLE)
        self.assertEqual(sa.macos_display_index(displays, ""), 2)  # main
        self.assertEqual(sa.macos_display_index(displays, "DELL U2415"), 1)
        self.assertEqual(sa.macos_display_index(displays, "Color LCD"), 2)
        self.assertEqual(sa.macos_display_index([], ""), 1)  # fallback -D 1
        self.assertEqual(sa.macos_display_index(displays, "9"), 9)

    def test_explicit_display_name_must_resolve(self):
        displays = sa.parse_system_profiler(self.SAMPLE)
        with self.assertRaisesRegex(sa.GrabError, "display name not found"):
            sa.macos_display_index(displays, "No Such Display")
        with self.assertRaisesRegex(
                sa.GrabError, "cannot resolve display name without enumeration"):
            sa.macos_display_index([], "Color LCD")
        # Empty request keeps the forgiving fallback (covered above too).
        self.assertEqual(sa.macos_display_index([], ""), 1)
        # Numeric requests stay direct indexes even without enumeration.
        self.assertEqual(sa.macos_display_index([], "3"), 3)


class WindowsMonitorSelectionTests(unittest.TestCase):
    MONITORS = [
        {"name": r"\\.\DISPLAY1", "x": 0, "y": 0, "w": 1920, "h": 1080, "primary": True},
        {"name": r"\\.\DISPLAY2", "x": -1920, "y": 0, "w": 1920, "h": 1080, "primary": False},
    ]

    def test_primary_by_flag_and_origin(self):
        self.assertEqual(sa.select_windows_monitor(self.MONITORS, "")["name"],
                         r"\\.\DISPLAY1")
        no_flag = [dict(m, primary=False) for m in self.MONITORS]
        self.assertEqual(sa.select_windows_monitor(no_flag, "")["name"],
                         r"\\.\DISPLAY1")  # contains (0,0)
        shuffled = [self.MONITORS[1], dict(self.MONITORS[0], primary=False)]
        self.assertEqual(sa.select_windows_monitor(shuffled, "")["name"],
                         r"\\.\DISPLAY1")

    def test_by_name_and_index(self):
        self.assertEqual(
            sa.select_windows_monitor(self.MONITORS, r"\\.\DISPLAY2")["x"], -1920)
        self.assertEqual(sa.select_windows_monitor(self.MONITORS, "2")["name"],
                         r"\\.\DISPLAY2")
        self.assertEqual(sa.select_windows_monitor(self.MONITORS, "1")["name"],
                         r"\\.\DISPLAY1")

    def test_explicit_missing_name_is_clear_error(self):
        with self.assertRaises(sa.GrabError):
            sa.select_windows_monitor(self.MONITORS, r"\\.\DISPLAY9")
        with self.assertRaises(sa.GrabError):
            sa.select_windows_monitor(self.MONITORS, "7")

    def test_probe_windows_kind_fake(self):
        def no_pil(_name):
            return None

        def which_ffmpeg(_name):
            return "/usr/bin/ffmpeg"

        def runner_gdigrab(_argv, timeout):
            return 0, b" DE gdigrab  GDI screen capture\n"

        self.assertEqual(
            sa.probe_windows_kind(find_spec=no_pil, which=which_ffmpeg,
                                  runner=runner_gdigrab), "gdigrab")

        def runner_none(_argv, _timeout):
            return 1, b""

        self.assertIsNone(
            sa.probe_windows_kind(find_spec=no_pil, which=lambda _n: None,
                                  runner=runner_none))
        self.assertEqual(
            sa.probe_windows_kind(find_spec=lambda _n: object(),
                                  which=lambda _n: None,
                                  runner=runner_none), "imagegrab")

    def test_gdigrab_builder_negative_offsets_separate_argv(self):
        command = sa.windows_gdigrab_command(2, -1920, 0, 1920, 1080)
        self.assertEqual(command[command.index("-offset_x") + 1], "-1920")
        self.assertEqual(command[command.index("-offset_y") + 1], "0")
        self.assertEqual(command[command.index("-video_size") + 1], "1920x1080")
        self.assertEqual(command[command.index("-vf") + 1],
                         "scale=320:180,format=rgb24")
        self.assertEqual(command[command.index("-i") + 1], "desktop")


class WindowsImageGrabFakeTests(unittest.TestCase):
    def _install_fake_pil(self, grab):
        import types

        pil = types.ModuleType("PIL")
        image_grab = types.ModuleType("PIL.ImageGrab")
        image_grab.grab = grab
        saved = {key: sys.modules.get(key) for key in ("PIL", "PIL.ImageGrab")}
        sys.modules["PIL"] = pil
        sys.modules["PIL.ImageGrab"] = image_grab
        return saved

    def _restore(self, saved):
        for key, value in saved.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value

    def test_fake_imagegrab_payload_zones(self):
        seen = {}

        class FakeImage:
            mode = "RGB"
            size = (16, 12)

            def tobytes(self):
                row = bytes([255, 0, 0] * 8 + [0, 0, 255] * 8)
                return row * 12

        def grab(bbox=None, **_kw):
            seen["bbox"] = bbox
            return FakeImage()

        saved = self._install_fake_pil(grab)
        try:
            grabber = sa.WindowsImageGrabGrabber(
                "", monitors=[{"name": r"\\.\DISPLAY1", "x": 0, "y": 0,
                               "w": 16, "h": 12, "primary": True}])
            rgb, w, h = grabber.grab()
        finally:
            self._restore(saved)
        self.assertEqual(seen["bbox"], (0, 0, 16, 12))
        self.assertEqual((w, h), (16, 12))
        zones, stats, _w, _h = sa.frame_to_payload(rgb, w, h)
        self.assertEqual(zones["left"], [255, 0, 0])
        self.assertEqual(zones["right"], [0, 0, 255])
        self.assertIsNotNone(stats)

    def test_fake_imagegrab_raising_becomes_grab_error(self):
        def grab(bbox=None):
            raise RuntimeError("no desktop")

        saved = self._install_fake_pil(grab)
        try:
            grabber = sa.WindowsImageGrabGrabber(
                "", monitors=[{"name": r"\\.\DISPLAY1", "x": 0, "y": 0,
                               "w": 2, "h": 2, "primary": True}])
            with self.assertRaises(sa.GrabError):
                grabber.grab()
        finally:
            self._restore(saved)


class AvFoundationTests(unittest.TestCase):
    DEVICES = (
        "[AVFoundation indev @ 0x7f9] [0] FaceTime HD Camera\n"
        "[AVFoundation indev @ 0x7f9] [2] Capture screen 1\n"
        "[AVFoundation indev @ 0x7f9] [3] Capture screen 2\n"
    )

    def test_parse_and_select_by_name(self):
        devices = sa.parse_avfoundation_devices(self.DEVICES)
        self.assertEqual(devices, [(0, "FaceTime HD Camera"),
                                   (2, "Capture screen 1"),
                                   (3, "Capture screen 2")])
        self.assertEqual(sa.select_avfoundation_device(devices, ""), 2)
        self.assertEqual(
            sa.select_avfoundation_device(devices, "Capture screen 2"), 3)
        with self.assertRaises(sa.GrabError):
            sa.select_avfoundation_device(devices, "No such device")

    def test_builder_with_resolved_index_and_geometry(self):
        command = sa.macos_avfoundation_command(2, 3, 1920, 1080)
        self.assertEqual(command[command.index("-i") + 1], "3:none")
        self.assertEqual(command[command.index("-vf") + 1],
                         "scale=320:180,format=rgb24")
        # No enumerated geometry: declared fallback height 180.
        fallback = sa.macos_avfoundation_command(2, 3)
        self.assertEqual(fallback[fallback.index("-vf") + 1],
                         "scale=320:180,format=rgb24")


class PlatformDispatchTests(unittest.TestCase):
    def test_win32_routes_to_windows(self):
        self.assertEqual(
            sa.resolve_backend("auto", "none", False, platform="win32",
                               windows_kind="imagegrab"), "windows-imagegrab")
        self.assertEqual(
            sa.resolve_backend("auto", "none", False, platform="win32",
                               windows_kind="gdigrab"), "windows-gdigrab")
        self.assertEqual(
            sa.resolve_backend("windows", "none", False, platform="win32",
                               windows_kind="gdigrab"), "windows-gdigrab")
        with self.assertRaises(sa.GrabError):
            sa.resolve_backend("auto", "none", False, platform="win32",
                               windows_kind=None)
        with self.assertRaises(sa.GrabError):  # explicit linux backend on win32
            sa.resolve_backend("grim", "wayland", True, platform="win32")

    def test_darwin_routes_to_macos(self):
        self.assertEqual(
            sa.resolve_backend("auto", "none", False, platform="darwin",
                               macos_kind="screencapture"), "macos-screencapture")
        self.assertEqual(
            sa.resolve_backend("macos", "none", False, platform="darwin",
                               macos_kind="avfoundation"), "macos-avfoundation")
        with self.assertRaises(sa.GrabError):
            sa.resolve_backend("x11", "x11", False, platform="darwin")

    def test_linux_intact_and_cross_platform_explicit_errors(self):
        self.assertEqual(
            sa.resolve_backend("auto", "wayland", True, platform="linux"), "grim")
        with self.assertRaises(sa.GrabError):
            sa.resolve_backend("windows", "none", False, platform="linux")
        with self.assertRaises(sa.GrabError):
            sa.resolve_backend("macos", "none", False, platform="linux")
        with self.assertRaises(sa.GrabError):
            sa.resolve_backend("windows", "none", False, platform="darwin")


class RealCaptureIntegrationTests(unittest.TestCase):
    """Only when the host provides a real graphical session."""

    def test_grim_once_when_available(self):
        if not shutil.which("grim") or os.environ.get("WAYLAND_DISPLAY") is None:
            self.skipTest("no grim/Wayland session on this host")
        rgb, w, h = sa.grab_grim("")
        zones, stats, w, h = sa.frame_to_payload(rgb, w, h)
        self.assertEqual(zones["all"] is not None, True)
        self.assertIsNotNone(stats)

    def test_x11_grab_when_display_available(self):
        if not os.environ.get("DISPLAY") or os.name == "nt":
            self.skipTest("no DISPLAY/X11 session on this host")
        try:
            grabber = sa.X11Grabber()
        except sa.GrabError as error:
            self.skipTest(f"libX11 unavailable here: {error}")
        try:
            with grabber:
                rgb, w, h = grabber.grab("")
        except sa.GrabError as error:
            self.skipTest(f"live X11 capture unavailable here: {error}")
        zones, stats, _w, _h = sa.frame_to_payload(rgb, w, h)
        self.assertIsNotNone(zones["all"])
        self.assertIsNotNone(stats)

    def test_portal_helper_when_interpreter_available(self):
        interpreter = sa.find_portal_interpreter()
        if not interpreter or os.environ.get("WAYLAND_DISPLAY") is None:
            self.skipTest("no gi/GStreamer system python or Wayland on this host")
        helper = ROOT / "contrib" / "portal-helper.py"
        grabber = sa.PortalGrabber(interpreter, helper, None)
        try:
            rgb, w, h = grabber.grab()
        finally:
            grabber.close()
        zones, stats, _w, _h = sa.frame_to_payload(rgb, w, h)
        self.assertIsNotNone(zones["all"])
        self.assertIsNotNone(stats)

    def test_windows_imagegrab_real_once_when_pil_present(self):
        import importlib.util as _ilu
        if sys.platform != "win32" or _ilu.find_spec("PIL.ImageGrab") is None:
            self.skipTest("no Pillow ImageGrab on this host")
        grabber = sa.WindowsImageGrabGrabber("")
        rgb, w, h = grabber.grab()
        zones, stats, _w, _h = sa.frame_to_payload(rgb, w, h)
        self.assertIsNotNone(zones["all"])
        self.assertIsNotNone(stats)

    def test_windows_gdigrab_real_when_ffmpeg_present(self):
        if sys.platform != "win32" or not sa.ffmpeg_gdigrab_available():
            self.skipTest("no ffmpeg gdigrab on this host")
        grabber = sa.WindowsGdigrabGrabber("", 2)
        try:
            rgb, w, h = grabber.grab()
        finally:
            grabber.close()
        zones, stats, _w, _h = sa.frame_to_payload(rgb, w, h)
        self.assertIsNotNone(zones["all"])
        self.assertIsNotNone(stats)

    def test_ffmpeg_x11grab_when_available(self):
        if not os.environ.get("DISPLAY") or not sa.ffmpeg_x11grab_available():
            self.skipTest("no ffmpeg x11grab/DISPLAY on this host")
        grabber = sa.FfmpegX11Grabber("", 2)
        try:
            rgb, w, h = grabber.grab()
        finally:
            grabber.close()
        zones, stats, _w, _h = sa.frame_to_payload(rgb, w, h)
        self.assertIsNotNone(zones["all"])
        self.assertIsNotNone(stats)


if __name__ == "__main__":
    unittest.main()
