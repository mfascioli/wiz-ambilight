"""Tests for contrib/screen-analyzer.py (S4a-1 sidecar, deterministic).

No display is required: frame processing, the PPM parser, session
detection, the grim command builder and the atomic writer are all pure
or filesystem-local. The two real-capture integration tests run only
when the host actually provides grim/a DISPLAY and skip otherwise.
"""

import importlib.util
import json
import math
import os
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "screen_analyzer", ROOT / "contrib" / "screen-analyzer.py"
)
sa = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sa)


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

    def test_auto_order(self):
        self.assertEqual(sa.resolve_backend("auto", "wayland", True), "grim")
        self.assertEqual(sa.resolve_backend("auto", "x11", False), "x11")
        with self.assertRaisesRegex(sa.GrabError, "portal backend not implemented yet \\(S4a-2\\)"):
            sa.resolve_backend("auto", "wayland", False)
        with self.assertRaisesRegex(sa.GrabError, "no graphical session found"):
            sa.resolve_backend("auto", "none", True)

    def test_explicit_backend_never_cascades(self):
        with self.assertRaises(sa.GrabError):
            sa.resolve_backend("grim", "x11", True)
        with self.assertRaises(sa.GrabError):
            sa.resolve_backend("grim", "wayland", False)
        with self.assertRaises(sa.GrabError):
            sa.resolve_backend("x11", "wayland", True)
        self.assertEqual(sa.resolve_backend("x11", "x11", False), "x11")
        self.assertEqual(sa.resolve_backend("grim", "wayland", True), "grim")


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
        with grabber:
            rgb, w, h = grabber.grab("")
        zones, stats, _w, _h = sa.frame_to_payload(rgb, w, h)
        self.assertIsNotNone(zones["all"])
        self.assertIsNotNone(stats)


if __name__ == "__main__":
    unittest.main()
