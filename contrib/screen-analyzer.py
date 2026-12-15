#!/usr/bin/env python3
"""Screen sidecar (S4a-1): grab the desktop and write `visual-signal.json`.

Linux-first screen capture feeding the Director's VisualSignal contract
(docs/screen-director.md §2.1/§3.1): each tick the helper grabs one frame
and atomically replaces `<runtime>/visual-signal.json` with the zone
colours (`all/left/right/top/bottom/thirds`, the same shape the Lua
analyser emits) plus full-grid luma statistics, so a future consumer
(§2.3 seam in `run_sync`, stage S6) cannot tell whether zones came from
mpv or from the screen. This helper is NOT wired into the core yet.

Backends (this sub-stage only):
  * `grim`  — wlroots Wayland, one `grim -t ppm -` subprocess per grab
    with a timeout-kill.
  * `x11`   — libX11/libXrandr via ctypes, grabbing ONE sampled cell at a
    time (`XGetImage` 1x1 per cell, never a full frame in Python). The
    ctypes/Xlib code lives only in this sidecar process — never in the
    sync core — so an X I/O error can at worst kill this helper, which
    the consumer then sees as an expired/invalid signal (§7).

Deferred (named explicitly instead of silently falling back): the XDG
Desktop Portal ScreenCast helper for generic Wayland (S4a-2), ffmpeg
`x11grab`, Windows ImageGrab/gdigrab and macOS screencapture-BMP.

Privacy/local-only: frames never leave the machine. This process opens
no sockets and no network connections at all — only the local `grim`
subprocess and the local X11 socket via ctypes.

Stdlib only, like `contrib/lux-bridge.py` (which this file mirrors for
the runtime-dir import and the tmp+replace atomic write pattern).
"""

import argparse
import ctypes
import json
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from paths import runtime_dir as shared_runtime_dir

# Lua analyser defaults mirrored by frame_to_payload (lua/wiz_ambilight.lua
# S table: grid_x=80 sampled columns target, edge=0.14 edge-band fraction,
# bar_luma=16.0 letterbox-bar threshold in 8-bit luma).
GRID_TARGET_X = 80
EDGE_FRACTION = 0.14
BAR_LUMA = 16.0
MAX_TRIM_FRACTION = 0.30  # never trim more than 30% per side (Lua crop)
MIN_FRAME_SIZE = 4        # Lua analyze() rejects w < 4 or h < 4 outright

TTL_S = 2.0               # visual-signal.json time-to-live stamped per frame
GRIM_TIMEOUT_S = 5.0      # a hung grim is killed and counts as invalid
ERROR_MAX_CHARS = 160


class GrabError(Exception):
    """A grab failed; the frame is written invalid with this message."""


def runtime_dir() -> Path:
    return shared_runtime_dir()


# --------------------------------------------------------------------------
# Pure frame processing (mirrors Lua analyze() + S3 grid stats, one pass)
# --------------------------------------------------------------------------

def grid_geometry(w: int, h: int):
    """Sampled-grid geometry for a w x h frame (Lua formulas).

    gx targets GRID_TARGET_X columns; gy keeps the aspect ratio (at
    least 2 rows). Cell (xx, yy) is sampled at its centre pixel.
    Returns (nx, ny, stepx, stepy).
    """
    if w < MIN_FRAME_SIZE or h < MIN_FRAME_SIZE:
        raise ValueError("frame too small")
    gx = min(GRID_TARGET_X, w)
    gy = min(max(2, math.floor(GRID_TARGET_X * h / w + 0.5)), h)
    stepx = max(1, math.floor(w / gx))
    stepy = max(1, math.floor(h / gy))
    nx = math.floor((w - 1) / stepx) + 1
    ny = math.floor((h - 1) / stepy) + 1
    return nx, ny, stepx, stepy


def _round255(value: float) -> int:
    # floor(v + 0.5), NOT round(): Python rounds banker's (126.5 -> 126)
    # while Lua analyze() uses floor(x + 0.5) (126.5 -> 127); keep 1 LSB
    # parity with the Lua zones.
    return max(0, min(255, int(math.floor(value + 0.5))))


def _finish_grid_stats(total, sumsq, zeros, hist, n):
    """Reduce one-pass cell accumulators (S3 definitions).

    Population mean/std over the full sampled grid, zero_frac = share of
    cells with luma < 0.5 (rounding to 0 in 8 bits), p95 by nearest-rank:
    the smallest histogram bin whose cumulative count reaches
    ceil(0.95 * n). Returns None for n == 0 (mirrors Lua grid_stats_finish;
    unreachable via frame_to_payload because w/h < 4 already raised).
    """
    if not n or n <= 0:
        return None
    mean = total / n
    var = sumsq / n - mean * mean
    if var < 0:
        var = 0.0
    need = math.ceil(0.95 * n)
    acc, p95 = 0, 255
    for b in range(256):
        acc += hist[b]
        if acc >= need:
            p95 = b
            break
    return {
        "mean": mean,
        "std": math.sqrt(var),
        "p95": p95,
        "zero_frac": zeros / n,
    }


def frame_to_payload(rgb: bytes, w: int, h: int, stride=None):
    """Process one packed RGB24 frame -> (zones, grid_stats, w, h).

    Mirrors the Lua `analyze()`: centre-point sampling per grid cell (the
    sidecar samples the screen; no block-average), letterbox/pillarbox
    crop by per-row/column mean luma (BAR_LUMA threshold, at most 30%
    trimmed per side), zones with the Lua EDGE_FRACTION bands, and grid
    stats accumulated in the SAME single pass over the sampled cells
    (histogram + sum + sum of squares + zero count, pre-crop, so bars
    count toward the stats but not toward the zones).
    """
    nx, ny, stepx, stepy = grid_geometry(w, h)
    if stride is None:
        stride = w * 3
    if stride < w * 3:
        raise ValueError("stride smaller than packed RGB row")
    if len(rgb) < stride * (h - 1) + w * 3:
        raise ValueError("truncated frame buffer")

    reds, greens, blues = [], [], []
    row_luma = [0.0] * ny
    col_luma = [0.0] * nx
    hist = [0] * 256
    total = sumsq = 0.0
    zeros = 0
    halfx, halfy = stepx // 2, stepy // 2

    for yy in range(ny):
        y = min(h - 1, yy * stepy + halfy)
        base_row = y * stride
        row_sum = 0.0
        for xx in range(nx):
            x = min(w - 1, xx * stepx + halfx)
            off = base_row + x * 3
            r, g, b = rgb[off], rgb[off + 1], rgb[off + 2]
            reds.append(r)
            greens.append(g)
            blues.append(b)
            luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
            bucket = math.floor(luma + 0.5)
            if bucket < 0:
                bucket = 0
            elif bucket > 255:
                bucket = 255
            hist[bucket] += 1
            total += luma
            sumsq += luma * luma
            if luma < 0.5:
                zeros += 1
            row_sum += luma
            col_luma[xx] += luma
        row_luma[yy] = row_sum / nx
    col_luma = [value / ny for value in col_luma]

    # Crop letterbox / pillarbox bars from the border, outside-in only,
    # never more than 30% per side (Lua: dark scenes stay safe).
    max_trim_y = max(1, math.floor(ny * MAX_TRIM_FRACTION))
    max_trim_x = max(1, math.floor(nx * MAX_TRIM_FRACTION))
    y0, y1, x0, x1 = 0, ny - 1, 0, nx - 1
    if BAR_LUMA > 0:
        while y0 < max_trim_y and row_luma[y0] < BAR_LUMA:
            y0 += 1
        while y1 > ny - 1 - max_trim_y and row_luma[y1] < BAR_LUMA:
            y1 -= 1
        while x0 < max_trim_x and col_luma[x0] < BAR_LUMA:
            x0 += 1
        while x1 > nx - 1 - max_trim_x and col_luma[x1] < BAR_LUMA:
            x1 -= 1
    if y1 <= y0:
        y0, y1 = 0, ny - 1
    if x1 <= x0:
        x0, x1 = 0, nx - 1

    def zone(xa, ya, xb, yb):
        if xb < xa:
            xb = xa
        if yb < ya:
            yb = ya
        sr = sg = sb = count = 0
        for yy in range(ya, yb + 1):
            base = yy * nx
            for xx in range(xa, xb + 1):
                i = base + xx
                sr += reds[i]
                sg += greens[i]
                sb += blues[i]
                count += 1
        if count == 0:
            return [0, 0, 0]
        return [_round255(sr / count), _round255(sg / count), _round255(sb / count)]

    cw = x1 - x0 + 1
    ch = y1 - y0 + 1
    ec = max(1, math.floor(cw * EDGE_FRACTION))
    er = max(1, math.floor(ch * EDGE_FRACTION))
    third = max(1, math.floor(cw / 3))
    zones = {
        "all": zone(x0, y0, x1, y1),
        "left": zone(x0, y0, x0 + ec - 1, y1),
        "right": zone(x1 - ec + 1, y0, x1, y1),
        "top": zone(x0, y0, x1, y0 + er - 1),
        "bottom": zone(x0, y1 - er + 1, x1, y1),
        "thirds": [
            zone(x0, y0, x0 + third - 1, y1),
            zone(x0 + third, y0, x1 - third, y1),
            zone(x1 - third + 1, y0, x1, y1),
        ],
    }
    stats = _finish_grid_stats(total, sumsq, zeros, hist, nx * ny)
    return zones, stats, w, h


# --------------------------------------------------------------------------
# Output contract (§2.1): atomic visual-signal.json
# --------------------------------------------------------------------------

def make_payload(seq, backend, monitor, valid, w=0, h=0, zones=None,
                 grid_stats=None, error=None):
    """One visual-signal.json payload (version 1, source 'screen')."""
    return {
        "version": 1,
        "source": "screen",
        "seq": int(seq),
        "ts": time.monotonic(),
        "ttl_s": TTL_S,
        "valid": bool(valid),
        "backend": backend,
        "monitor": monitor or "",
        "w": int(w),
        "h": int(h),
        "zones": zones,
        "grid_stats": grid_stats,
        "error": error,
    }


def write_payload(path: Path, payload: dict) -> None:
    """Atomically replace `path` with the payload JSON.

    Same tmp+replace pattern as lux-bridge `write_lux()`: write a sibling
    temporary file, then `os.replace` swaps it in one step so a polling
    consumer never sees a half-written file.
    """
    text = json.dumps(payload, separators=(",", ":")) + "\n"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        if os.name == "nt":
            with open(tmp, "w", encoding="utf-8") as handle:
                handle.write(text)
        else:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------
# Backend: grim (wlroots) + pure PPM P6 parser
# --------------------------------------------------------------------------

def grim_command(monitor: str = ""):
    """The grim argv for one PPM grab (pure builder, testable)."""
    command = ["grim"]
    if monitor:
        command += ["-o", monitor]
    command += ["-t", "ppm", "-"]
    return command


def parse_ppm(data: bytes):
    """Parse a binary PPM (P6) -> (rgb, w, h); ValueError when invalid.

    `#` comments are honoured anywhere whitespace separates header
    tokens. Only maxval 255 is accepted (8-bit samples map 1:1 to our
    RGB24 pipeline); any other maxval is invalid with a clear error.
    Exactly one whitespace byte separates maxval from the raster, and a
    truncated raster is invalid.
    """
    pos, end = 0, len(data)

    def token():
        nonlocal pos
        while pos < end:
            byte = data[pos]
            if byte == 0x23:  # '#': comment to end of line
                while pos < end and data[pos] not in (0x0A, 0x0D):
                    pos += 1
            elif byte in b" \t\r\n":
                pos += 1
            else:
                break
        start = pos
        while pos < end and data[pos] not in b" \t\r\n#":
            pos += 1
        return data[start:pos]

    magic = token()
    if magic != b"P6":
        raise ValueError(f"invalid PPM magic {magic!r} (expected P6)")
    try:
        w = int(token())
        h = int(token())
        maxval = int(token())
    except ValueError:
        raise ValueError("invalid PPM header (non-numeric size/maxval)") from None
    if w <= 0 or h <= 0:
        raise ValueError(f"invalid PPM size {w}x{h}")
    if maxval != 255:
        raise ValueError(f"unsupported PPM maxval {maxval} (only 255)")
    # Exactly one whitespace byte between maxval and the raster.
    if pos >= end:
        raise ValueError("truncated PPM (no raster)")
    pos += 1
    raster = data[pos:pos + w * h * 3]
    if len(raster) < w * h * 3:
        raise ValueError("truncated PPM raster")
    return bytes(raster), w, h


def grab_grim(monitor: str = ""):
    """Grab one frame via grim -> (rgb, w, h); GrabError on any failure.

    `subprocess.run(timeout=...)` kills and reaps the child when the
    timeout expires, so a hung grabber cannot wedge the loop.
    """
    try:
        result = subprocess.run(
            grim_command(monitor),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=GRIM_TIMEOUT_S,
            check=False,
        )
    except FileNotFoundError:
        raise GrabError("grim not found on PATH") from None
    except subprocess.TimeoutExpired:
        raise GrabError("grim timed out (killed)") from None
    if result.returncode != 0:
        detail = (result.stderr or b"").decode("utf-8", "replace").strip()
        raise GrabError(detail[:ERROR_MAX_CHARS] or f"grim exited {result.returncode}")
    try:
        return parse_ppm(result.stdout or b"")
    except ValueError as error:
        raise GrabError(str(error)) from None


# --------------------------------------------------------------------------
# Backend: X11 via ctypes (sidecar process only — never the core)
# --------------------------------------------------------------------------

_ZPIXMAP = 2
_X_LSB_FIRST = 0
_ALL_PLANES = ctypes.c_ulong(~0).value


class _XImage(ctypes.Structure):
    """Prefix of XImage (Xlib.h) up to the channel masks.

    Only the leading fields are read (geometry, data pointer, byte
    order, bits_per_pixel, red/green/blue masks); the trailing function
    pointers are never touched, so their omission is safe — field
    offsets are fixed by the fields above them.
    """

    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int),
        # c_void_p, NOT c_char_p: ctypes would hand back a bytes copy
        # truncated at the first NUL instead of the address string_at needs.
        ("data", ctypes.c_void_p),
        ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
    ]


class _XRRMonitorInfo(ctypes.Structure):
    """XRRMonitorInfo (Xrandr.h): name atom + geometry + output list."""

    _fields_ = [
        ("name", ctypes.c_ulong),
        ("primary", ctypes.c_int),
        ("automatic", ctypes.c_int),
        ("noutput", ctypes.c_int),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        # mwidth/mheight sit between height and outputs in the real
        # Xrandr.h layout (sizeof 56 on LP64); without them the array
        # stride is wrong from the second monitor on. Never read.
        ("mwidth", ctypes.c_int),
        ("mheight", ctypes.c_int),
        ("outputs", ctypes.c_void_p),
    ]


def _extract_channel(pixel: int, mask: int) -> int:
    if not mask:
        return 0
    shift = (mask & -mask).bit_length() - 1
    top = mask >> shift
    value = (pixel & mask) >> shift
    return (value * 255 + top // 2) // top if top else 0


def extract_rgb(pixel: int, red_mask: int, green_mask: int, blue_mask: int):
    """Decode one XImage pixel word to (r, g, b) via its channel masks."""
    return (
        _extract_channel(pixel, red_mask),
        _extract_channel(pixel, green_mask),
        _extract_channel(pixel, blue_mask),
    )


_XErrorHandler = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
_XIOErrorHandler = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)


class X11Grabber:
    """Per-cell X11 grabber, isolated in this sidecar process.

    Error handlers are installed BEFORE any X request (a bad request
    must never crash undisciplined): both handlers only set flags. The
    X I/O handler is the documented exception — by Xlib design an I/O
    error handler must not return (Xlib calls exit), so a dead X server
    kills this helper process; the consumer sees an expired signal.
    That process isolation is the accepted design (§3.1).
    """

    def __init__(self):
        self._error = False
        self._io_error = False

        def on_error(_display, _event):
            self._error = True
            return 0

        def on_io_error(_display):
            self._io_error = True
            return 0  # unreachable in practice: Xlib exits after this

        # Keep references alive for the grabber's lifetime.
        self._on_error = _XErrorHandler(on_error)
        self._on_io_error = _XIOErrorHandler(on_io_error)
        try:
            self._x11 = ctypes.CDLL("libX11.so.6")
        except OSError as error:
            raise GrabError(f"libX11 unavailable: {error}") from None
        x11 = self._x11
        x11.XSetErrorHandler.argtypes = [_XErrorHandler]
        x11.XSetErrorHandler.restype = _XErrorHandler
        x11.XSetIOErrorHandler.argtypes = [_XIOErrorHandler]
        x11.XSetIOErrorHandler.restype = _XIOErrorHandler
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x11.XCloseDisplay.restype = ctypes.c_int
        x11.XGetInputFocus.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int)]
        x11.XGetInputFocus.restype = ctypes.c_int
        x11.XQueryTree.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_uint)]
        x11.XQueryTree.restype = ctypes.c_int
        x11.XGetGeometry.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]
        x11.XGetGeometry.restype = ctypes.c_int
        x11.XGetImage.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
            ctypes.c_uint, ctypes.c_uint, ctypes.c_ulong, ctypes.c_int]
        x11.XGetImage.restype = ctypes.c_void_p
        x11.XDestroyImage.argtypes = [ctypes.c_void_p]
        x11.XGetAtomName.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XGetAtomName.restype = ctypes.c_void_p
        x11.XFree.argtypes = [ctypes.c_void_p]
        # Install handlers before the first request of any kind.
        x11.XSetErrorHandler(self._on_error)
        x11.XSetIOErrorHandler(self._on_io_error)
        # None: libX11 reads $DISPLAY itself (None when DISPLAY is unset).
        self._display = x11.XOpenDisplay(None)
        self._root = None
        self._monitors = None
        if not self._display:
            raise GrabError("XOpenDisplay failed (no DISPLAY/session?)")
        try:
            self._root = self._find_root_window()
        except GrabError:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def close(self) -> None:
        if getattr(self, "_display", None):
            try:
                self._x11.XCloseDisplay(self._display)
            except Exception:
                pass
            self._display = None

    # -- internals ---------------------------------------------------------

    def _check_error(self, where: str) -> None:
        if self._io_error:
            raise GrabError(f"X I/O error during {where} (sidecar process died)")
        if self._error:
            self._error = False
            raise GrabError(f"X error during {where}")

    def _find_root_window(self) -> int:
        """Root window via XQueryTree walk-up from the focus window.

        Avoids Screen struct access (Display/Screen layouts are ABI
        internals); the root is the ancestor whose parent is 0.
        """
        focus = ctypes.c_ulong(0)
        revert = ctypes.c_int(0)
        self._x11.XGetInputFocus(self._display, ctypes.byref(focus), ctypes.byref(revert))
        self._check_error("XGetInputFocus")
        window = focus.value
        for _ in range(64):
            if not window:
                break
            root_ret = ctypes.c_ulong(0)
            parent = ctypes.c_ulong(0)
            children = ctypes.c_void_p(None)
            count = ctypes.c_uint(0)
            status = self._x11.XQueryTree(
                self._display, window, ctypes.byref(root_ret),
                ctypes.byref(parent), ctypes.byref(children), ctypes.byref(count))
            if children.value:
                self._x11.XFree(children.value)
                children.value = None
            if not status:
                break
            if parent.value == 0:
                return window
            window = parent.value
        if window:
            return window
        raise GrabError("could not determine the X root window")

    def _root_geometry(self):
        root_ret = ctypes.c_ulong(0)
        x, y = ctypes.c_int(0), ctypes.c_int(0)
        w, h = ctypes.c_uint(0), ctypes.c_uint(0)
        border, depth = ctypes.c_uint(0), ctypes.c_uint(0)
        status = self._x11.XGetGeometry(
            self._display, self._root, ctypes.byref(root_ret),
            ctypes.byref(x), ctypes.byref(y), ctypes.byref(w), ctypes.byref(h),
            ctypes.byref(border), ctypes.byref(depth))
        self._check_error("XGetGeometry")
        if not status or not w.value or not h.value:
            raise GrabError("XGetGeometry failed for the root window")
        return {"name": "", "x": x.value, "y": y.value,
                "w": int(w.value), "h": int(h.value), "primary": True}

    def monitors(self):
        """Monitor list via Xrandr, with root-geometry fallback.

        Each entry: {name, x, y, w, h, primary}. Without libXrandr (or
        when it fails) the fallback is a single unnamed entry covering
        the root window — selection by name then simply has no names.
        """
        if self._monitors is not None:
            return self._monitors
        result = None
        try:
            xrandr = ctypes.CDLL("libXrandr.so.2")
            xrandr.XRRGetMonitors.argtypes = [
                ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_int)]
            xrandr.XRRGetMonitors.restype = ctypes.c_void_p
            xrandr.XRRFreeMonitors.argtypes = [ctypes.c_void_p]
            count = ctypes.c_int(0)
            ptr = xrandr.XRRGetMonitors(
                self._display, self._root, ctypes.byref(count))
            if ptr and count.value > 0:
                infos = ctypes.cast(ptr, ctypes.POINTER(_XRRMonitorInfo))
                result = []
                try:
                    for i in range(count.value):
                        info = infos[i]
                        name = ""
                        if info.name:
                            raw = self._x11.XGetAtomName(self._display, info.name)
                            if raw:
                                name = ctypes.cast(
                                    raw, ctypes.c_char_p).value.decode(
                                        "utf-8", "replace")
                                self._x11.XFree(raw)
                        result.append({
                            "name": name, "x": info.x, "y": info.y,
                            "w": info.width, "h": info.height,
                            "primary": bool(info.primary),
                        })
                finally:
                    # Free even when enumeration raises midway; the happy
                    # path order (free after the loop) is unchanged.
                    xrandr.XRRFreeMonitors(ptr)
                self._check_error("XRRGetMonitors")
        except GrabError:
            raise
        except Exception:
            result = None
        self._monitors = result or [self._root_geometry()]
        return self._monitors

    def _select_monitor(self, name: str):
        monitors = self.monitors()
        if name:
            for monitor in monitors:
                if monitor["name"] == name:
                    return monitor
            available = ", ".join(m["name"] or "(unnamed)" for m in monitors)
            raise GrabError(f"monitor {name!r} not found (available: {available})")
        for monitor in monitors:
            if monitor.get("primary"):
                return monitor
        return monitors[0]

    def grab(self, monitor: str = ""):
        """Grab the sampled cells of one monitor -> (packed_rgb, nx, ny).

        One 1x1 `XGetImage` per sampled cell (never a full frame in
        Python); the packed cell buffer is then processed by
        `frame_to_payload` with w=nx, h=ny.
        """
        chosen = self._select_monitor(monitor)
        mw, mh = chosen["w"], chosen["h"]
        if mw < MIN_FRAME_SIZE or mh < MIN_FRAME_SIZE:
            raise GrabError(f"monitor too small ({mw}x{mh})")
        nx, ny, stepx, stepy = grid_geometry(mw, mh)
        packed = bytearray()
        for yy in range(ny):
            cy = chosen["y"] + min(mh - 1, yy * stepy + stepy // 2)
            for xx in range(nx):
                cx = chosen["x"] + min(mw - 1, xx * stepx + stepx // 2)
                packed += bytes(self._grab_pixel(cx, cy))
        return bytes(packed), nx, ny

    def _grab_pixel(self, x: int, y: int):
        ptr = self._x11.XGetImage(
            self._display, self._root, x, y, 1, 1, _ALL_PLANES, _ZPIXMAP)
        if not ptr:
            self._check_error("XGetImage")
            raise GrabError("XGetImage returned no image")
        image = ctypes.cast(ptr, ctypes.POINTER(_XImage)).contents
        try:
            bpp = image.bits_per_pixel
            if bpp not in (8, 16, 24, 32):
                raise GrabError(f"unsupported XImage bits_per_pixel {bpp}")
            nbytes = bpp // 8
            raw = ctypes.string_at(image.data, nbytes)
            order = "little" if image.byte_order == _X_LSB_FIRST else "big"
            pixel = int.from_bytes(raw, order)
            return extract_rgb(pixel, image.red_mask, image.green_mask,
                               image.blue_mask)
        finally:
            self._x11.XDestroyImage(ptr)
            self._check_error("XGetImage")


# --------------------------------------------------------------------------
# Session discovery (§3.1) — pure and injectable for tests
# --------------------------------------------------------------------------

def detect_session(env=None, path_exists=None) -> str:
    """Return 'wayland' | 'x11' | 'none' from env + socket existence.

    Env vars alone are not proof (§3.1): a session counts only when its
    socket actually exists — `$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY`
    (defaulting to `/run/user/<uid>/wayland-{0,1}` when the variable is
    absent) or `/tmp/.X11-unix/X<n>` for the display number parsed from
    `DISPLAY`. Wayland wins over X11: on a Wayland session `DISPLAY`
    usually names an XWayland server that only sees X11 clients (the
    XWayland trap), so it must never outrank the real session.
    """
    if env is None:
        env = os.environ
    if path_exists is None:
        path_exists = lambda path: Path(path).exists()  # noqa: E731
    runtime = env.get("XDG_RUNTIME_DIR") or "/run/user/{}".format(
        env.get("UID") or (os.getuid() if hasattr(os, "getuid") else "1000"))
    wayland_name = env.get("WAYLAND_DISPLAY")
    candidates = [wayland_name] if wayland_name else ["wayland-0", "wayland-1"]
    for name in candidates:
        if path_exists(f"{runtime}/{name}"):
            return "wayland"
    display = env.get("DISPLAY") or ""
    number = display.rsplit(":", 1)[-1].split(".", 1)[0] if ":" in display else ""
    if number.isdigit() and path_exists(f"/tmp/.X11-unix/X{number}"):
        return "x11"
    return "none"


def resolve_backend(requested: str, session: str, grim_available: bool) -> str:
    """Map --backend + detected session to 'grim' | 'x11' (GrabError if not).

    Explicit backends never cascade silently: asking for `grim` outside
    a Wayland session (or `x11` outside an X11 session) is a clear error,
    not a surprise fallback. Auto order here: wlroots `grim`, then X11;
    generic Wayland without grim names the deferred portal backend
    instead of pretending X11 would capture the Wayland desktop.
    """
    if requested == "grim":
        if session != "wayland":
            raise GrabError(
                "grim requested but no wlroots Wayland session detected "
                f"(session={session}); grim needs a wlroots compositor")
        if not grim_available:
            raise GrabError("grim requested but grim is not on PATH")
        return "grim"
    if requested == "x11":
        if session != "x11":
            raise GrabError(
                "x11 requested but no X11 session detected "
                f"(session={session}); on Wayland DISPLAY is usually "
                "XWayland and would not see the whole desktop")
        return "x11"
    # auto
    if session == "wayland" and grim_available:
        return "grim"
    if session == "wayland":
        raise GrabError(
            "portal backend not implemented yet (S4a-2): install grim for "
            "the wlroots capture route, or run inside an X11 session")
    if session == "x11":
        return "x11"
    raise GrabError("no graphical session found (in-session required)")


# --------------------------------------------------------------------------
# Main loop
# --------------------------------------------------------------------------

def _short_error(error) -> str:
    text = " ".join(str(error).split())
    return text[:ERROR_MAX_CHARS] or error.__class__.__name__


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Grab the screen (grim/X11) and write visual-signal.json "
                    "for the Director. Local only; no network.")
    parser.add_argument("--backend", choices=("auto", "grim", "x11"),
                        default="auto",
                        help="capture backend (default: auto)")
    parser.add_argument("--monitor", default="",
                        help="monitor name (default: backend primary)")
    parser.add_argument("--fps", type=int, default=2,
                        help="grabs per second, clamped to 1..5 (default: 2)")
    parser.add_argument("--out", default=None,
                        help="visual-signal.json path (default: the shared "
                             "wiz-ambilight runtime directory)")
    parser.add_argument("--once", action="store_true",
                        help="grab once, write, exit (0 valid / 2 invalid)")
    args = parser.parse_args(argv)
    args.fps = max(1, min(5, args.fps))
    args.out_path = Path(args.out) if args.out else runtime_dir() / "visual-signal.json"
    return args


def run(args) -> int:
    session = detect_session()
    try:
        backend = resolve_backend(args.backend, session,
                                  shutil.which("grim") is not None)
    except GrabError as error:
        label = args.backend if args.backend in ("grim", "x11") else (
            "grim" if session == "wayland" else "x11")
        payload = make_payload(0, label, args.monitor, False,
                               error=_short_error(error))
        try:
            write_payload(args.out_path, payload)
        except OSError as write_error:
            print(f"screen-analyzer: cannot write {args.out_path}: {write_error}",
                  file=sys.stderr)
        print(f"screen-analyzer: {_short_error(error)}", file=sys.stderr)
        return 2

    grabber = None
    if backend == "x11":
        try:
            grabber = X11Grabber()
        except GrabError as error:
            payload = make_payload(0, backend, args.monitor, False,
                                   error=_short_error(error))
            try:
                write_payload(args.out_path, payload)
            except OSError:
                pass
            print(f"screen-analyzer: {_short_error(error)}", file=sys.stderr)
            return 2

    seq = 0
    interval = 1.0 / args.fps
    next_due = time.monotonic()
    try:
        while True:
            try:
                if backend == "grim":
                    rgb, w, h = grab_grim(args.monitor)
                else:
                    rgb, w, h = grabber.grab(args.monitor)
                zones, stats, w, h = frame_to_payload(rgb, w, h)
                payload = make_payload(seq, backend, args.monitor, True,
                                       w=w, h=h, zones=zones, grid_stats=stats)
            # TypeError included as a safety net: ctypes.ArgumentError
            # inherits from it, so any ctypes misuse degrades to an
            # invalid frame instead of killing the sidecar.
            except (GrabError, ValueError, OSError, TypeError) as error:
                payload = make_payload(seq, backend, args.monitor, False,
                                       error=_short_error(error))
            try:
                write_payload(args.out_path, payload)
            except OSError as error:
                print(f"screen-analyzer: cannot write {args.out_path}: {error}",
                      file=sys.stderr)
                if args.once:
                    return 2
            seq += 1
            if args.once:
                return 0 if payload["valid"] else 2
            next_due += interval
            delay = next_due - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            else:
                next_due = time.monotonic()
    except KeyboardInterrupt:
        return 0
    finally:
        if grabber is not None:
            grabber.close()


def main(argv=None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
