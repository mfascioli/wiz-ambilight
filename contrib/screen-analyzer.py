#!/usr/bin/env python3
"""Screen sidecar (S4a-1): grab the desktop and write `visual-signal.json`.

Linux-first screen capture feeding the Director's VisualSignal contract
(docs/screen-director.md §2.1/§3.1): each tick the helper grabs one frame
and atomically replaces `<runtime>/visual-signal.json` with the zone
colours (`all/left/right/top/bottom/thirds`, the same shape the Lua
analyser emits) plus full-grid luma statistics, so a future consumer
(§2.3 seam in `run_sync`, stage S6) cannot tell whether zones came from
mpv or from the screen. This helper is NOT wired into the core yet.

Backends:
  * `grim`  — wlroots Wayland, one `grim -t ppm -` subprocess per grab
    with a timeout-kill; monitor enumeration (best-effort, S4a-2) pins
    `-o <name>` so grim cannot stitch outputs together.
  * `portal` — generic Wayland via the separate `contrib/portal-helper.py`
    (system python with PyGObject/GStreamer, run as a child process).
  * `x11`   — ffmpeg `x11grab` streaming when ffmpeg offers the device
    (preferred, §3.1), else libX11/libXrandr via ctypes, grabbing ONE
    sampled cell at a time (`XGetImage` 1x1 per cell, never a full frame
    in Python). The ctypes/Xlib code lives only in this sidecar process
    — never in the sync core — so an X I/O error can at worst kill this
    helper, which the consumer then sees as an expired/invalid signal (§7).

Deferred (named explicitly instead of silently falling back): Windows
ImageGrab/gdigrab and macOS screencapture-BMP (S4a-3).

Privacy/local-only: frames never leave the machine. This process opens
no sockets and no network connections at all — only the local `grim`
subprocess and the local X11 socket via ctypes.

Stdlib only, like `contrib/lux-bridge.py` (which this file mirrors for
the runtime-dir import and the tmp+replace atomic write pattern).
"""

import argparse
import collections
import ctypes
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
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
ENUMERATION_TIMEOUT_S = 3.0   # per wlroots enumeration probe (§3.1)
ENUMERATION_TTL_S = 30.0      # cached monitor list lifetime (§3.1)
FFMPEG_WIDTH = 320            # x11grab thumbnail width (§3.4 mailbox size)
FFMPEG_PROBE_TIMEOUT_S = 5.0
PORTAL_PROBE_TIMEOUT_S = 5.0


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
# wlroots monitor enumeration (best-effort per tool, §3.1, S4a-2)
# --------------------------------------------------------------------------
#
# grim without `-o` may stitch every output into one tall/wide image.
# When the user did not name a monitor we therefore enumerate outputs
# (swaymsg/wlr-randr/niri/hyprctl, first tool that answers wins), pin
# the primary/first one with `-o`, and cache the list for 30 s. This is
# strictly best-effort: enumeration is a shell-out to whichever tool the
# compositor happens to ship, output formats are assumed below (each
# parser documented at its definition and tolerant: anything unexpected
# parses to []), and any failure simply means grim runs without `-o`
# exactly as before this sub-stage. An explicit --monitor never
# enumerates at all.

def _as_int(value, default=0):
    try:
        return int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        return default


def _as_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _decode(data) -> str:
    if isinstance(data, bytes):
        return data.decode("utf-8", "replace")
    return str(data or "")


def _subprocess_runner(argv, timeout):
    """Default probe runner: (returncode, stdout); argv list, never shell."""
    result = subprocess.run(argv, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=timeout,
                            check=False)
    return result.returncode, result.stdout or b""


def _monitor_entry(name, x, y, width, height, primary):
    name = str(name or "").strip()
    width, height = _as_int(width), _as_int(height)
    if not name or width <= 0 or height <= 0:
        return None
    return {"name": name, "x": _as_int(x), "y": _as_int(y),
            "width": width, "height": height, "primary": bool(primary)}


def parse_sway_outputs(text):
    """`swaymsg -t get_outputs` JSON -> monitors.

    Assumed shape: a list of output objects with `name`, optional
    `primary`, `active`, and geometry under `rect {x,y,width,height}`
    (fallbacks: top-level x/y/width/height, then `current_mode`).
    Inactive outputs are skipped.
    """
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    monitors = []
    for obj in data:
        if not isinstance(obj, dict) or obj.get("active") is False:
            continue
        rect = obj.get("rect") if isinstance(obj.get("rect"), dict) else {}
        mode = obj.get("current_mode") if isinstance(obj.get("current_mode"), dict) else {}
        entry = _monitor_entry(
            obj.get("name"),
            rect.get("x", obj.get("x", 0)),
            rect.get("y", obj.get("y", 0)),
            rect.get("width", obj.get("width", mode.get("width", 0))),
            rect.get("height", obj.get("height", mode.get("height", 0))),
            obj.get("primary"),
        )
        if entry:
            monitors.append(entry)
    return monitors


def parse_wlr_randr(text):
    """`wlr-randr` text -> monitors.

    Assumed shape: blank-line-separated blocks; first line is
    `<name> "<description>"`, then indented `Enabled: yes|no`,
    `Position: X,Y` and a `Modes:` list whose lines look like
    `1920x1080 px, refresh ... (preferred, current)`. The current mode
    (else the first listed) gives the size. wlr-randr exposes no
    primary concept, so every entry is primary=False and the first
    enabled output is the one pinned.
    """
    monitors = []
    for block in re.split(r"\n[ \t]*\n", text or ""):
        lines = [line for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        name = lines[0].split()[0].strip('"')
        if any(line.strip().lower().startswith("enabled:")
               and "no" in line.split(":", 1)[1].lower() for line in lines):
            continue
        pos = re.search(r"Position:\s*(-?\d+)\s*,\s*(-?\d+)", block)
        modes = re.findall(r"(\d+)x(\d+)\s+px", block)
        current = re.search(r"(\d+)x(\d+)\s+px[^\n]*\bcurrent\b", block)
        size = current.groups() if current else (modes[0] if modes else (0, 0))
        entry = _monitor_entry(name,
                               int(pos.group(1)) if pos else 0,
                               int(pos.group(2)) if pos else 0,
                               size[0], size[1], False)
        if entry:
            monitors.append(entry)
    return monitors


def parse_niri_outputs(text):
    """`niri msg -j outputs` JSON -> monitors.

    Assumed shape: an object keyed by output name; each value carries
    `logical {x,y,width,height}` (already scale-adjusted) and `modes`
    with `current_mode_id` (fallback: preferred mode, else first).
    niri exposes no primary concept; the first output is pinned.
    A bare list of the same objects is tolerated too.
    """
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return []
    items = []
    if isinstance(data, dict):
        items = [(key, value) for key, value in data.items()
                 if isinstance(value, dict)]
    elif isinstance(data, list):
        items = [("", value) for value in data if isinstance(value, dict)]
    monitors = []
    for key, info in items:
        logical = info.get("logical") if isinstance(info.get("logical"), dict) else {}
        modes = [m for m in (info.get("modes") or []) if isinstance(m, dict)]
        current_id = info.get("current_mode_id")
        mode = {}
        if isinstance(current_id, int) and 0 <= current_id < len(modes):
            mode = modes[current_id]
        else:
            mode = next((m for m in modes if m.get("preferred")),
                        modes[0] if modes else {})
        entry = _monitor_entry(
            info.get("name") or key,
            logical.get("x", info.get("x", 0)),
            logical.get("y", info.get("y", 0)),
            logical.get("width", mode.get("width", 0)),
            logical.get("height", mode.get("height", 0)),
            False,
        )
        if entry:
            monitors.append(entry)
    return monitors


def parse_hyprctl_monitors(text):
    """`hyprctl -j monitors` JSON -> monitors.

    Assumed shape: a list with `name`, mode `width`/`height`, logical
    `x`/`y` and `scale`; logical size is mode/scale. Hyprland marks no
    explicit primary, so the focused monitor counts as primary.
    """
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    monitors = []
    for obj in data:
        if not isinstance(obj, dict):
            continue
        scale = _as_float(obj.get("scale"), 1.0) or 1.0
        entry = _monitor_entry(
            obj.get("name"), obj.get("x", 0), obj.get("y", 0),
            round(_as_int(obj.get("width")) / scale),
            round(_as_int(obj.get("height")) / scale),
            obj.get("primary") or obj.get("focused"),
        )
        if entry:
            monitors.append(entry)
    return monitors


_WLROOTS_PROBES = (
    ("swaymsg", ["swaymsg", "-t", "get_outputs"], parse_sway_outputs),
    ("wlr-randr", ["wlr-randr"], parse_wlr_randr),
    ("niri", ["niri", "msg", "-j", "outputs"], parse_niri_outputs),
    ("hyprctl", ["hyprctl", "-j", "monitors"], parse_hyprctl_monitors),
)

_WLROOTS_CACHE = {"at": None, "monitors": []}


def wlroots_monitors(now=None, runner=None, which=None, cache=None,
                     ttl=ENUMERATION_TTL_S):
    """Enumerate wlroots outputs (timeout 3 s/tool), cached for `ttl`.

    Probes run swaymsg -> wlr-randr -> niri -> hyprctl; the first tool
    on PATH that answers with a non-empty parse wins. A failed probe
    round refreshes the timestamp too, so a missing tool is re-probed
    at most once per TTL instead of on every frame. `now`/`runner`/
    `which` are injectable for deterministic tests.
    """
    if now is None:
        now = time.monotonic()
    if runner is None:
        runner = _subprocess_runner
    if which is None:
        which = shutil.which
    if cache is None:
        cache = _WLROOTS_CACHE
    if cache.get("at") is not None and now - cache["at"] < ttl:
        return list(cache.get("monitors") or [])
    found = []
    for tool, argv, parser in _WLROOTS_PROBES:
        if not which(tool):
            continue
        try:
            returncode, stdout = runner(argv, timeout=ENUMERATION_TIMEOUT_S)
        except Exception:
            continue
        if returncode != 0:
            continue
        found = parser(_decode(stdout))
        if found:
            break
    cache["at"] = now
    cache["monitors"] = list(found)
    return list(found)


def primary_or_first_name(monitors) -> str:
    """Name of the primary monitor, else the first; '' when unknown."""
    for monitor in monitors or []:
        if monitor.get("primary"):
            return monitor.get("name") or ""
    return monitors[0].get("name") or "" if monitors else ""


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
        try:
            self._x11.XGetInputFocus(
                self._display, ctypes.byref(focus), ctypes.byref(revert)
            )
        except (ctypes.ArgumentError, TypeError) as error:
            raise GrabError(f"XGetInputFocus failed: {error}") from None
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

    def select_monitor(self, name: str = ""):
        """Public monitor selection (reused by the ffmpeg x11grab path
        for geometry; same {name,x,y,w,h,primary} entries as monitors())."""
        return self._select_monitor(name)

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
# Backend: ffmpeg x11grab (preferred X11 path when present, §3.1)
# --------------------------------------------------------------------------

def ffmpeg_has_x11grab(devices_text) -> bool:
    """True when `ffmpeg -devices` output lists an `x11grab` device.

    Pure token check: ffmpeg device lines are a flags column followed
    by the device name (`DE x11grab X11 screen capture`), so the bare
    token must appear in some line.
    """
    for line in _decode(devices_text).splitlines():
        if "x11grab" in line.split():
            return True
    return False


def ffmpeg_x11grab_available(runner=None, which=None) -> bool:
    """Probe `ffmpeg -hide_banner -devices` for x11grab (injectable)."""
    if which is None:
        which = shutil.which
    if runner is None:
        runner = _subprocess_runner
    if not which("ffmpeg"):
        return False
    try:
        returncode, stdout = runner(["ffmpeg", "-hide_banner", "-devices"],
                                     timeout=FFMPEG_PROBE_TIMEOUT_S)
    except Exception:
        return False
    return returncode == 0 and ffmpeg_has_x11grab(stdout)


def ffmpeg_scaled_height(gw: int, gh: int) -> int:
    """Thumbnail height for a gw x gh monitor scaled to FFMPEG_WIDTH.

    Deterministic even height: max(2, round(320*gh/gw/2)*2).
    """
    if gw <= 0 or gh <= 0:
        raise ValueError(f"invalid monitor geometry {gw}x{gh}")
    return max(2, round(FFMPEG_WIDTH * gh / gw / 2) * 2)


def ffmpeg_x11grab_command(fps, display, x, y, gw, gh):
    """ffmpeg argv for one x11grab region stream (pure builder).

    Raw RGB24 frames of FFMPEG_WIDTH x scaled height on stdout; x11grab
    needs even dimensions, hence the even scaled height.

    Negative monitor offsets raise GrabError: x11grab cannot express
    them (`:0+-1920,0` is invalid), so construction falls back to the
    ctypes grabber, which handles negative origins fine.
    """
    if x < 0 or y < 0:
        raise GrabError(
            f"ffmpeg x11grab cannot handle negative offsets ({x},{y}); "
            "falling back to ctypes X11")
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "x11grab",
        "-framerate", str(int(fps)),
        "-video_size", f"{int(gw)}x{int(gh)}",
        "-i", f"{display}+{int(x)},{int(y)}",
        "-vf", f"scale={FFMPEG_WIDTH}:{ffmpeg_scaled_height(gw, gh)},format=rgb24",
        "-f", "rawvideo", "-",
    ]


def read_exact(stream, count: int) -> bytes:
    """Read up to `count` bytes, looping over short reads; b'' only at EOF."""
    chunks = []
    remaining = count
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _terminate(process) -> None:
    """Terminate a child (never leave orphans); kill if it ignores SIGTERM."""
    if process is None:
        return
    try:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except Exception:
                process.kill()
                process.wait()
    except Exception:
        pass


class _FfmpegStreamGrabber:
    """Common exact-size rawvideo frame reader over a ffmpeg child.

    Subclasses spawn their child and set _width/_height/_proc/_stdout;
    EOF on the pipe is a GrabError (invalid frame) and close()
    terminates the child so no ffmpeg process is left behind.
    """

    _width = 0
    _height = 0
    _proc = None
    _stdout = None

    def grab(self, monitor: str = ""):
        """Next exact-size frame -> (rgb, width, height); GrabError on EOF."""
        need = self._width * self._height * 3
        data = read_exact(self._stdout, need)
        if len(data) < need:
            code = self._proc.poll() if self._proc is not None else None
            raise GrabError(f"ffmpeg stream EOF (exit {code})")
        return data, self._width, self._height

    def close(self) -> None:
        _terminate(self._proc)
        self._proc = None
        self._stdout = None


def _spawn_ffmpeg(argv, label="ffmpeg"):
    """Spawn a streaming ffmpeg child (argv list, never shell)."""
    try:
        return subprocess.Popen(argv, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL)
    except OSError as error:
        raise GrabError(f"{label} spawn failed: {error}") from None


class FfmpegX11Grabber(_FfmpegStreamGrabber):
    """Streaming ffmpeg x11grab source (one child, frames on demand).

    Monitor geometry comes from the existing ctypes enumeration (a
    throwaway X11Grabber), the child then streams fixed-size rawvideo
    frames: exactly FFMPEG_WIDTH * scaled_height * 3 bytes each. EOF or
    a dead child is a GrabError (invalid frame), and close() terminates
    the child so no ffmpeg process is left behind.
    """

    def __init__(self, monitor: str = "", fps=2, env=None, popen=None):
        if env is None:
            env = os.environ
        display = env.get("DISPLAY") or ":0"
        probe = X11Grabber()
        try:
            chosen = probe.select_monitor(monitor)
        finally:
            probe.close()
        gw, gh = int(chosen["w"]), int(chosen["h"])
        if gw < MIN_FRAME_SIZE or gh < MIN_FRAME_SIZE:
            raise GrabError(f"monitor too small ({gw}x{gh})")
        self._width = FFMPEG_WIDTH
        self._height = ffmpeg_scaled_height(gw, gh)
        self._proc = None
        self._stdout = None
        if popen is not None:
            try:
                self._proc = popen(
                    ffmpeg_x11grab_command(fps, display, chosen["x"], chosen["y"], gw, gh),
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL)
            except OSError as error:
                raise GrabError(f"ffmpeg spawn failed: {error}") from None
        else:
            self._proc = _spawn_ffmpeg(
                ffmpeg_x11grab_command(fps, display, chosen["x"], chosen["y"], gw, gh))
        self._stdout = self._proc.stdout


# --------------------------------------------------------------------------
# Backend: portal ScreenCast via contrib/portal-helper.py (§3.1, S4a-2)
# --------------------------------------------------------------------------

PORTAL_PROBE_CODE = (
    "import gi; gi.require_version('Gst','1.0'); "
    "from gi.repository import Gst; "
    "assert Gst.Registry.get().find_element('pipewiresrc')"
)
PORTAL_HELPER_NAME = "portal-helper.py"
PORTAL_HEADER_LIMIT = 4096       # max framed-header line bytes (overflow => desync)
PORTAL_MAX_WIDTH = 1920          # sanity bounds checked before any raster read
PORTAL_MAX_HEIGHT = 1080


class _StreamDesyncError(GrabError):
    """Portal stream framing is lost (oversize header/dimensions).

    The caller terminates the helper: once the byte stream desyncs no
    later frame boundary can be trusted. No automatic respawn in this
    sub-stage — grabs stay invalid until the analyzer restarts.
    """


def portal_interpreter_candidates(which=None):
    """System-python candidates for the portal helper, de-duplicated."""
    if which is None:
        which = shutil.which
    candidates = []
    for candidate in (sys.executable, "/usr/bin/python3", which("python3")):
        if candidate and candidate not in candidates:
            candidates.append(candidate)
    return candidates


def find_portal_interpreter(runner=None, candidates=None):
    """First candidate python with gi/Gst pipewiresrc, else None.

    Probe (timeout 5 s): `import gi; gi.require_version('Gst','1.0');
    from gi.repository import Gst; assert Gst.Registry.get().
    find_element('pipewiresrc')`. The sync's own python usually lacks
    gi, hence the system-python candidates.
    """
    if runner is None:
        runner = _subprocess_runner
    if candidates is None:
        candidates = portal_interpreter_candidates()
    for candidate in candidates:
        try:
            returncode, _stdout = runner(
                [candidate, "-c", PORTAL_PROBE_CODE],
                timeout=PORTAL_PROBE_TIMEOUT_S)
        except Exception:
            continue
        if returncode == 0:
            return candidate
    return None


def portal_helper_command(interpreter, helper_path):
    """Helper argv. The restore token NEVER appears here (nor in env
    values that get logged): it travels only inside the helper via the
    PORTAL_TOKEN_FILE path and its own 0600 file."""
    return [interpreter, str(helper_path)]


def read_portal_frame(stream):
    """One framed portal frame -> (rgb, w, h).

    Wire format (helper writes, analyzer reads): one JSON header line
    {'w':int,'h':int,'format':'RGB'} + '\n', then exactly w*h*3 bytes.
    EOF/truncation/bad header are GrabError (invalid frame). The header
    read is bounded (PORTAL_HEADER_LIMIT) and dimensions are sanity
    checked BEFORE any raster byte is read (1..1920 x 1..1080, so
    w*h*3 <= 1920*1080*3 by construction); violations raise
    _StreamDesyncError so the grabber terminates the helper instead of
    trying to resync a lost stream.
    """
    header = stream.readline(PORTAL_HEADER_LIMIT + 1)
    if not header:
        raise GrabError("portal helper EOF (no frame header)")
    if len(header) > PORTAL_HEADER_LIMIT:
        raise _StreamDesyncError("portal frame header overflow (stream desync)")
    try:
        meta = json.loads(_decode(header).strip())
    except ValueError:
        raise GrabError("invalid portal frame header") from None
    if not isinstance(meta, dict) or meta.get("format") != "RGB":
        raise GrabError("invalid portal frame header")
    w, h = _as_int(meta.get("w")), _as_int(meta.get("h"))
    if not (1 <= w <= PORTAL_MAX_WIDTH and 1 <= h <= PORTAL_MAX_HEIGHT):
        raise _StreamDesyncError(
            f"invalid portal frame size {w}x{h} (stream desync)")
    data = read_exact(stream, w * h * 3)
    if len(data) < w * h * 3:
        raise GrabError("truncated portal frame")
    return data, w, h


class PortalGrabber:
    """Live portal helper child: framed RGB frames on its stdout.

    The helper is launched with PORTAL_TOKEN_FILE in its environment
    (the token file path only — never the token itself). A helper that
    exits (fatal error line on its stderr, exit 3) surfaces here as an
    invalid frame; close() terminates the child.

    stderr is drained continuously by a daemon thread into a bounded
    deque (last ~50 lines): a chatty helper can never deadlock on a
    full stderr pipe, and the fatal detail is there when it dies. The
    thread is a daemon, so it always ends with this process.
    """

    def __init__(self, interpreter, helper_path, token_file=None, popen=None):
        env = dict(os.environ)
        if token_file:
            env["PORTAL_TOKEN_FILE"] = str(token_file)
        try:
            self._proc = (popen or subprocess.Popen)(
                portal_helper_command(interpreter, helper_path),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL, env=env)
        except OSError as error:
            raise GrabError(f"portal helper spawn failed: {error}") from None
        self._stderr_lines = collections.deque(maxlen=50)
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr, name="portal-helper-stderr", daemon=True)
        self._stderr_thread.start()

    def _drain_stderr(self) -> None:
        try:
            while True:
                raw = self._proc.stderr.readline()
                if not raw:
                    return
                text = raw.decode("utf-8", "replace").strip()
                if text:
                    self._stderr_lines.append(text)
        except (OSError, ValueError):
            return

    def _stderr_detail(self) -> str:
        for line in reversed(list(self._stderr_lines)):
            try:
                detail = json.loads(line).get("error", "")
            except (ValueError, AttributeError):
                continue
            if detail:
                return detail
        return self._stderr_lines[-1] if self._stderr_lines else ""

    def grab(self, monitor: str = ""):
        try:
            return read_portal_frame(self._proc.stdout)
        except _StreamDesyncError:
            # Framing lost: terminate the helper (no respawn here);
            # subsequent grabs keep failing until the analyzer restarts.
            _terminate(self._proc)
            raise
        except GrabError as error:
            code = self._proc.poll()
            if code is not None:
                self._stderr_thread.join(timeout=1)
                detail = self._stderr_detail()
                raise GrabError(
                    f"portal helper exited {code}: {detail or error}") from None
            raise

    def close(self) -> None:
        _terminate(self._proc)
        thread = getattr(self, "_stderr_thread", None)
        if thread is not None:
            thread.join(timeout=1)
        if self._proc is not None:
            for pipe in (self._proc.stdout, self._proc.stderr):
                try:
                    if pipe is not None:
                        pipe.close()
                except Exception:
                    pass
        self._proc = None


# --------------------------------------------------------------------------
# Windows backend (§3.2, D1: Pillow ImageGrab if importable, else gdigrab)
# --------------------------------------------------------------------------

def ffmpeg_has_gdigrab(devices_text) -> bool:
    """True when `ffmpeg -devices` lists a `gdigrab` device (token-exact)."""
    for line in _decode(devices_text).splitlines():
        if "gdigrab" in line.split():
            return True
    return False


def ffmpeg_gdigrab_available(runner=None, which=None) -> bool:
    if which is None:
        which = shutil.which
    if runner is None:
        runner = _subprocess_runner
    if not which("ffmpeg"):
        return False
    try:
        returncode, stdout = runner(["ffmpeg", "-hide_banner", "-devices"],
                                     timeout=FFMPEG_PROBE_TIMEOUT_S)
    except Exception:
        return False
    return returncode == 0 and ffmpeg_has_gdigrab(stdout)


def probe_windows_kind(find_spec=None, which=None, runner=None):
    """'imagegrab' | 'gdigrab' | None for this Windows host (D1 order).

    Pillow is OPTIONAL and probed lazily (find_spec only, never imported
    here): the analyzer on Linux/macOS and the core never import it.
    """
    if find_spec is None:
        find_spec = importlib.util.find_spec
    try:
        if find_spec("PIL.ImageGrab") is not None:
            return "imagegrab"
    except Exception:
        pass
    if ffmpeg_gdigrab_available(runner=runner, which=which):
        return "gdigrab"
    return None


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", _RECT),
                ("rcWork", _RECT), ("dwFlags", ctypes.c_ulong),
                ("szDevice", ctypes.c_wchar * 32)]


def enumerate_windows_monitors():
    """Windows monitors via EnumDisplayMonitors/GetMonitorInfoW.

    Best-effort: any failure (non-Windows host, ctypes error) returns
    [] and the caller falls back to the virtual-screen metrics. Each
    entry: {name (\\\\.\\DISPLAYn), x, y, w, h (rcMonitor), primary};
    when no monitor flags itself primary, the one containing (0,0) is
    promoted, else the first.
    """
    try:
        user32 = ctypes.windll.user32
        results = []
        callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.POINTER(_RECT), ctypes.c_long)

        def callback(hmonitor, _hdc, _rect, _data):
            info = _MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(info)
            if user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
                rc = info.rcMonitor
                results.append({
                    "name": info.szDevice or "",
                    "x": int(rc.left), "y": int(rc.top),
                    "w": int(rc.right - rc.left), "h": int(rc.bottom - rc.top),
                    "primary": bool(info.dwFlags & 0x00000001),
                })
            return 1

        callback_ref = callback_type(callback)
        user32.EnumDisplayMonitors(None, None, callback_ref, 0)
        if results and not any(m["primary"] for m in results):
            for monitor in results:
                if (monitor["x"] <= 0 < monitor["x"] + monitor["w"]
                        and monitor["y"] <= 0 < monitor["y"] + monitor["h"]):
                    monitor["primary"] = True
                    break
        return results
    except Exception:
        return []


def windows_virtual_screen():
    """Fallback single 'monitor': the whole virtual desktop (SM_CX/Y/X/Y)."""
    entry = {"name": "", "x": 0, "y": 0, "w": 0, "h": 0, "primary": True}
    try:
        user32 = ctypes.windll.user32
        entry["w"] = int(user32.GetSystemMetrics(76))   # SM_CXVIRTUALSCREEN
        entry["h"] = int(user32.GetSystemMetrics(77))   # SM_CYVIRTUALSCREEN
        entry["x"] = int(user32.GetSystemMetrics(78))   # SM_XVIRTUALSCREEN
        entry["y"] = int(user32.GetSystemMetrics(79))   # SM_YVIRTUALSCREEN
    except Exception:
        pass
    return entry


def select_windows_monitor(monitors, requested=""):
    """Pure Windows monitor selection over an enumerated list.

    Empty request: flagged primary, else the monitor containing (0,0),
    else the first. A 1-based numeric string selects by index. Any
    other string must match a device name exactly — an explicit miss
    is a clear GrabError, never a guess.
    """
    if not monitors:
        raise GrabError("no Windows monitors available")
    if not requested:
        for monitor in monitors:
            if monitor.get("primary"):
                return monitor
        for monitor in monitors:
            if (monitor.get("x", 0) <= 0 < monitor.get("x", 0) + monitor.get("w", 0)
                    and monitor.get("y", 0) <= 0
                    < monitor.get("y", 0) + monitor.get("h", 0)):
                return monitor
        return monitors[0]
    if str(requested).isdigit():
        index = int(requested)
        if 1 <= index <= len(monitors):
            return monitors[index - 1]
        raise GrabError(
            f"monitor index {requested} out of range 1..{len(monitors)}")
    for monitor in monitors:
        if monitor.get("name") == requested:
            return monitor
    available = ", ".join(m.get("name") or "(unnamed)" for m in monitors)
    raise GrabError(f"monitor {requested!r} not found (available: {available})")


def _windows_monitors_or_fallback(monitors):
    if monitors:
        return monitors
    return [windows_virtual_screen()]


class WindowsImageGrabGrabber:
    """Pillow ImageGrab source (Windows D1 primary, lazily imported).

    `PIL.ImageGrab` is imported only here, only on the Windows route —
    never at analyzer top level and never on Linux/macOS. grab() takes
    the chosen monitor's bbox in virtual-desktop coordinates (no
    all_screens stitching), converts to RGB and returns packed bytes.
    """

    def __init__(self, monitor: str = "", monitors=None, image_grab=None):
        if image_grab is None:
            try:
                image_grab = importlib.import_module("PIL.ImageGrab")
            except Exception as error:
                raise GrabError(
                    f"Pillow ImageGrab unavailable: {error}") from None
        self._image_grab = image_grab
        chosen = select_windows_monitor(
            _windows_monitors_or_fallback(
                monitors if monitors is not None
                else enumerate_windows_monitors()), monitor)
        self._bbox = (int(chosen["x"]), int(chosen["y"]),
                      int(chosen["x"] + chosen["w"]),
                      int(chosen["y"] + chosen["h"]))

    def grab(self, monitor: str = ""):
        try:
            image = self._image_grab.grab(bbox=self._bbox)
            if getattr(image, "mode", None) != "RGB":
                image = image.convert("RGB")
            width, height = (int(v) for v in image.size)
            data = image.tobytes()
        except GrabError:
            raise
        except Exception as error:
            raise GrabError(f"ImageGrab failed: {_short_error(error)}") from None
        if width <= 0 or height <= 0 or len(data) != width * height * 3:
            raise GrabError("ImageGrab returned a malformed frame")
        return data, width, height

    def close(self) -> None:
        pass


def windows_gdigrab_command(fps, x, y, gw, gh):
    """ffmpeg gdigrab argv (pure builder).

    Negative offsets are normal on a Windows virtual desktop; they are
    separate argv values (`-offset_x -1920`), so no `':0+-1920'` style
    parsing problem exists here.
    """
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "gdigrab",
        "-framerate", str(int(fps)),
        "-offset_x", str(int(x)),
        "-offset_y", str(int(y)),
        "-video_size", f"{int(gw)}x{int(gh)}",
        "-i", "desktop",
        "-vf", f"scale={FFMPEG_WIDTH}:{ffmpeg_scaled_height(gw, gh)},format=rgb24",
        "-f", "rawvideo", "-",
    ]


class WindowsGdigrabGrabber(_FfmpegStreamGrabber):
    """Streaming ffmpeg gdigrab source (exact-size rawvideo frames)."""

    def __init__(self, monitor: str = "", fps=2, monitors=None, popen=None):
        chosen = select_windows_monitor(
            _windows_monitors_or_fallback(
                monitors if monitors is not None
                else enumerate_windows_monitors()), monitor)
        gw, gh = int(chosen["w"]), int(chosen["h"])
        if gw < MIN_FRAME_SIZE or gh < MIN_FRAME_SIZE:
            raise GrabError(f"monitor too small ({gw}x{gh})")
        self._width = FFMPEG_WIDTH
        self._height = ffmpeg_scaled_height(gw, gh)
        if popen is not None:
            try:
                self._proc = popen(
                    windows_gdigrab_command(fps, chosen["x"], chosen["y"], gw, gh),
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL)
            except OSError as error:
                raise GrabError(f"ffmpeg spawn failed: {error}") from None
        else:
            self._proc = _spawn_ffmpeg(
                windows_gdigrab_command(fps, chosen["x"], chosen["y"], gw, gh))
        self._stdout = self._proc.stdout


# --------------------------------------------------------------------------
# macOS backend (§3.3, D1: screencapture BMP first, AVFoundation second)
# --------------------------------------------------------------------------

SCREENCAPTURE_PATH = "/usr/sbin/screencapture"


def ffmpeg_has_avfoundation(devices_text) -> bool:
    """True when `ffmpeg -devices` lists `avfoundation` (token-exact)."""
    for line in _decode(devices_text).splitlines():
        if "avfoundation" in line.split():
            return True
    return False


def ffmpeg_avfoundation_available(runner=None, which=None) -> bool:
    if which is None:
        which = shutil.which
    if runner is None:
        runner = _subprocess_runner
    if not which("ffmpeg"):
        return False
    try:
        returncode, stdout = runner(["ffmpeg", "-hide_banner", "-devices"],
                                     timeout=FFMPEG_PROBE_TIMEOUT_S)
    except Exception:
        return False
    return returncode == 0 and ffmpeg_has_avfoundation(stdout)


def probe_macos_kind(which=None, runner=None):
    """'screencapture' | 'avfoundation' | None for this macOS host."""
    if which is None:
        which = shutil.which
    if which("screencapture") or Path(SCREENCAPTURE_PATH).exists():
        return "screencapture"
    if ffmpeg_avfoundation_available(runner=runner, which=which):
        return "avfoundation"
    return None


def parse_bmp(data: bytes):
    """Parse a BMP still -> (rgb top-down bytes, w, h) (pure, one pass).

    BITMAPFILEHEADER magic 'BM', BITMAPINFOHEADER >= 40 bytes,
    planes == 1, bpp 24 or 32, compression == 0 (BI_RGB). Rows are
    padded to a multiple of 4 bytes; a negative height means top-down,
    otherwise rows are stored bottom-up and flipped. 24bpp BGR and
    32bpp BGRx (alpha ignored) both become packed RGB. Anything else
    (bad magic, truncated, wrong bpp/compression) is a ValueError.
    """
    import struct

    if len(data) < 54:
        raise ValueError("truncated BMP (shorter than headers)")
    if data[0:2] != b"BM":
        raise ValueError("invalid BMP magic (expected 'BM')")
    pixel_offset = struct.unpack_from("<I", data, 10)[0]
    header_size = struct.unpack_from("<I", data, 14)[0]
    if header_size < 40:
        raise ValueError(f"unsupported BMP info header size {header_size}")
    width = struct.unpack_from("<i", data, 18)[0]
    raw_height = struct.unpack_from("<i", data, 22)[0]
    planes = struct.unpack_from("<H", data, 26)[0]
    bpp = struct.unpack_from("<H", data, 28)[0]
    compression = struct.unpack_from("<I", data, 30)[0]
    if planes != 1:
        raise ValueError(f"invalid BMP planes {planes}")
    if bpp not in (24, 32):
        raise ValueError(f"unsupported BMP bits-per-pixel {bpp}")
    if compression != 0:
        raise ValueError(f"unsupported BMP compression {compression}")
    if width <= 0 or raw_height == 0:
        raise ValueError(f"invalid BMP dimensions {width}x{raw_height}")
    top_down = raw_height < 0
    height = abs(raw_height)
    bytes_per_pixel = bpp // 8
    row_stride = ((width * bytes_per_pixel + 3) // 4) * 4
    if pixel_offset < 14 + header_size:
        raise ValueError("invalid BMP pixel data offset")
    # Allocation bound: declared dimensions come from an untrusted
    # header; prove the raster fits BEFORE allocating w*h*3 bytes (a
    # corrupt 100000x100000 header must not try to allocate ~30 GB).
    if pixel_offset + height * row_stride > len(data):
        raise ValueError("truncated BMP raster (declared size exceeds data)")
    out = bytearray(width * height * 3)
    for out_y in range(height):
        src_y = out_y if top_down else height - 1 - out_y
        row_start = pixel_offset + src_y * row_stride
        row_end = row_start + width * bytes_per_pixel
        if row_end > len(data):
            raise ValueError("truncated BMP raster")
        dst = out_y * width * 3
        for x in range(width):
            src = row_start + x * bytes_per_pixel
            out[dst] = data[src + 2]
            out[dst + 1] = data[src + 1]
            out[dst + 2] = data[src]
            dst += 3
    return bytes(out), width, height


def parse_system_profiler(text):
    """`system_profiler SPDisplaysDataType` text -> display list.

    Assumed shape (tolerant): display names are lines indented 8
    spaces ending in ':' under a `Displays:` section; entries carry
    `Resolution: W x H ...`, optionally `UI Looks like: W x H ...`
    (preferred logical size when present) and `Main Display: Yes`.
    Returns [{name,x:0,y:0,width,height,primary}] in listed order;
    x/y are not in this output and stay 0 (index/name is what the
    macOS grabbers consume).
    """
    displays = []
    current = None

    def flush():
        if current is not None and current.get("name"):
            displays.append(current)

    for line in _decode(text).splitlines():
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" "))
        if indent == 8 and stripped.endswith(":") and ":" not in stripped[:-1]:
            flush()
            current = {"name": stripped[:-1].strip(), "x": 0, "y": 0,
                       "width": 0, "height": 0, "primary": False}
            continue
        if current is None:
            continue
        if stripped.startswith("Resolution:"):
            found = re.search(r"(\d+)\s*x\s*(\d+)", stripped)
            if found:
                current["width"], current["height"] = (
                    int(found.group(1)), int(found.group(2)))
        elif stripped.startswith("UI Looks like:"):
            found = re.search(r"(\d+)\s*x\s*(\d+)", stripped)
            if found:
                current["width"], current["height"] = (
                    int(found.group(1)), int(found.group(2)))
        elif stripped.startswith("Main Display:"):
            current["primary"] = stripped.split(":", 1)[1].strip().lower() == "yes"
    flush()
    return displays


def enumerate_macos_displays(runner=None, timeout=10.0):
    """Best-effort display list via system_profiler; [] on any failure."""
    if runner is None:
        runner = _subprocess_runner
    try:
        returncode, stdout = runner(["system_profiler", "SPDisplaysDataType"],
                                     timeout=timeout)
    except Exception:
        return []
    if returncode != 0:
        return []
    return parse_system_profiler(stdout)


def macos_display_index(displays, requested="") -> int:
    """1-based screencapture -D index: by name, by main, else 1/first.

    An explicit (non-empty) display NAME must resolve: with no
    enumeration available, or no enumerated display carrying that
    name, this raises GrabError instead of silently grabbing display
    1 (a typo must never capture the wrong screen). An empty request
    keeps the forgiving fallback (main -> first -> -D 1), and a
    numeric request stays a direct index, enumeration or not.
    """
    if not requested:
        if not displays:
            return 1
        for index, display in enumerate(displays, start=1):
            if display.get("primary"):
                return index
        return 1
    if str(requested).isdigit():
        index = int(requested)
        if index >= 1:
            return index
        raise GrabError(f"invalid monitor index {requested!r}")
    if not displays:
        raise GrabError(
            f"cannot resolve display name without enumeration: {requested!r}")
    for index, display in enumerate(displays, start=1):
        if display.get("name") == requested:
            return index
    raise GrabError(f"display name not found: {requested}")


class MacScreencaptureGrabber:
    """`screencapture -x -t bmp` stills parsed with stdlib (§3.3).

    Without the Screen Recording TCC permission the output file may be
    missing (invalid frame here) or genuinely black (a usable but
    black frame — the consumer's §7 detector decides); either way the
    error stays short and the tmp file is always removed.
    """

    def __init__(self, monitor: str = "", displays=None, runner=None,
                 screencapture_path=SCREENCAPTURE_PATH, timeout=15.0):
        if displays is None:
            displays = enumerate_macos_displays()
        self._index = macos_display_index(displays, monitor)
        self._path = screencapture_path
        self._timeout = timeout
        self._runner = runner

    def _run_capture(self, argv):
        if self._runner is not None:
            return self._runner(argv, timeout=self._timeout)
        result = subprocess.run(argv, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                timeout=self._timeout, check=False)
        return result.returncode

    def grab(self, monitor: str = ""):
        tmp_dir = runtime_dir()
        tmp = tmp_dir / f"screen-analyzer-{os.getpid()}.bmp"
        argv = [self._path, "-x", "-t", "bmp", "-D", str(self._index), str(tmp)]
        try:
            try:
                self._run_capture(argv)  # exit code never trusted alone
            except Exception as error:
                raise GrabError(
                    f"screencapture failed: {_short_error(error)}") from None
            if not tmp.is_file():
                raise GrabError(
                    "screencapture produced no file (TCC permission?)")
            try:
                rgb, w, h = parse_bmp(tmp.read_bytes())
            except ValueError as error:
                raise GrabError(f"invalid screencapture BMP: {error}") from None
            return rgb, w, h
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    def close(self) -> None:
        pass


def parse_avfoundation_devices(stderr_text):
    """AVFoundation device list -> [(index, name)] in listed order.

    Assumed lines (ffmpeg -list_devices): `[AVFoundation indev @ ...]
    [<idx>] <name>`, screens named like `Capture screen 1`. Indices
    are NOT stable across runs, hence resolution by name upstream.
    """
    devices = []
    for line in _decode(stderr_text).splitlines():
        found = re.search(r"\[(\d+)\]\s+(.+?)\s*$", line)
        if not found:
            continue
        name = found.group(2).strip().strip('"')
        if name:
            devices.append((int(found.group(1)), name))
    return devices


def select_avfoundation_device(devices, requested=""):
    """Capture-device index: by exact name, else first screen/first."""
    if not devices:
        raise GrabError("no AVFoundation capture devices listed")
    if requested:
        if str(requested).isdigit():
            wanted = int(requested)
            for index, _name in devices:
                if index == wanted:
                    return wanted
            raise GrabError(f"AVFoundation device index {requested} not found")
        for index, name in devices:
            if name == requested:
                return index
        available = ", ".join(name for _i, name in devices)
        raise GrabError(
            f"AVFoundation device {requested!r} not found (available: {available})")
    for index, name in devices:
        if name.startswith("Capture screen"):
            return index
    return devices[0][0]


def macos_avfoundation_command(fps, index, gw=0, gh=0):
    """ffmpeg AVFoundation argv (pure builder).

    Exact-size frames need a known height: from the system_profiler
    geometry when enumerated, else the declared fallback scale=320:180.
    """
    height = ffmpeg_scaled_height(gw, gh) if gw and gh else 180
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "avfoundation",
        "-framerate", str(int(fps)),
        "-i", f"{int(index)}:none",
        "-vf", f"scale={FFMPEG_WIDTH}:{height},format=rgb24",
        "-f", "rawvideo", "-",
    ]


class MacAvFoundationGrabber(_FfmpegStreamGrabber):
    """Streaming ffmpeg AVFoundation source (§3.3 second route)."""

    def __init__(self, monitor: str = "", fps=2, displays=None,
                 runner=None, popen=None):
        if runner is None:
            def runner(argv, timeout=5.0):  # noqa: F811 - local capture
                result = subprocess.run(
                    argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    timeout=timeout, check=False)
                return (result.returncode, result.stdout or b"",
                        result.stderr or b"")
        try:
            _rc, _out, err = runner(
                ["ffmpeg", "-hide_banner", "-list_devices", "true",
                 "-f", "avfoundation", "-i", "dummy"], timeout=5.0)
        except Exception as error:
            raise GrabError(
                f"AVFoundation device listing failed: {_short_error(error)}"
            ) from None
        index = select_avfoundation_device(parse_avfoundation_devices(err),
                                           monitor)
        if displays is None:
            displays = enumerate_macos_displays()
        gw = gh = 0
        for display in displays or []:
            if not monitor or display.get("name") == monitor \
                    or display.get("primary"):
                gw = _as_int(display.get("width"))
                gh = _as_int(display.get("height"))
                break
        self._width = FFMPEG_WIDTH
        self._height = ffmpeg_scaled_height(gw, gh) if gw and gh else 180
        argv = macos_avfoundation_command(fps, index, gw, gh)
        if popen is not None:
            try:
                self._proc = popen(argv, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL,
                                   stdin=subprocess.DEVNULL)
            except OSError as error:
                raise GrabError(f"ffmpeg spawn failed: {error}") from None
        else:
            self._proc = _spawn_ffmpeg(argv)
        self._stdout = self._proc.stdout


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


def _resolve_windows_backend(requested: str, kind) -> str:
    """Windows dispatch (D1): ImageGrab if importable, else gdigrab."""
    if requested == "windows":
        if kind == "imagegrab":
            return "windows-imagegrab"
        if kind == "gdigrab":
            return "windows-gdigrab"
        raise GrabError(
            "windows backend unavailable: Pillow ImageGrab not importable "
            "and ffmpeg gdigrab not found")
    if requested == "auto":
        if kind == "imagegrab":
            return "windows-imagegrab"
        if kind == "gdigrab":
            return "windows-gdigrab"
        raise GrabError(
            "no usable Windows backend: install Pillow (ImageGrab) or "
            "ffmpeg with gdigrab")
    raise GrabError(
        f"{requested} backend requested but not applicable on Windows "
        "(use --backend windows or auto)")


def _resolve_macos_backend(requested: str, kind) -> str:
    """macOS dispatch (D1): screencapture BMP first, AVFoundation second."""
    if requested == "macos":
        if kind == "screencapture":
            return "macos-screencapture"
        if kind == "avfoundation":
            return "macos-avfoundation"
        raise GrabError(
            "macos backend unavailable: screencapture binary missing and "
            "ffmpeg avfoundation not found")
    if requested == "auto":
        if kind == "screencapture":
            return "macos-screencapture"
        if kind == "avfoundation":
            return "macos-avfoundation"
        raise GrabError(
            "no usable macOS backend: screencapture binary missing and "
            "ffmpeg avfoundation not found")
    raise GrabError(
        f"{requested} backend requested but not applicable on macOS "
        "(use --backend macos or auto)")


def resolve_backend(requested: str, session: str, grim_available: bool,
                    portal_available: bool = False, platform=None,
                    windows_kind=None, macos_kind=None) -> str:
    """Platform dispatch: win32/darwin route to their sub-backends.

    Linux (anything else) keeps the §3.1 session logic exactly;
    explicit `windows`/`macos` requests on the wrong OS are a clear
    error, never a silent cascade. `platform` is injectable for tests
    (default: sys.platform, resolved at call time).
    """
    plat = platform if platform is not None else sys.platform
    if plat == "win32":
        return _resolve_windows_backend(requested, windows_kind)
    if plat == "darwin":
        return _resolve_macos_backend(requested, macos_kind)
    if requested == "windows":
        raise GrabError(
            "windows backend requested but this host is not Windows "
            f"(platform={plat})")
    if requested == "macos":
        raise GrabError(
            "macos backend requested but this host is not macOS "
            f"(platform={plat})")
    return _resolve_linux_backend(requested, session, grim_available,
                                  portal_available=portal_available)


def _resolve_linux_backend(requested: str, session: str, grim_available: bool,
                           portal_available: bool = False) -> str:
    """Map --backend + detected session to a backend (GrabError if not).

    Returns 'grim' | 'x11' | 'portal'. Explicit backends never cascade
    silently: asking for `grim` outside a Wayland/wlroots session (or
    `x11` outside an X11 session, or `portal` without a usable system
    python) is a clear error, not a surprise fallback. Auto order
    (§3.1): on Wayland, wlroots `grim` then the portal ScreenCast
    helper; on X11, `x11` (which internally prefers ffmpeg x11grab and
    falls back to the ctypes grabber — same backend, declared order).
    """
    if requested == "grim":
        if session != "wayland":
            raise GrabError(
                "grim requested but no wlroots Wayland session detected "
                f"(session={session}); grim needs a wlroots compositor")
        if not grim_available:
            raise GrabError("grim requested but grim is not on PATH")
        return "grim"
    if requested == "portal":
        if session != "wayland":
            raise GrabError(
                "portal requested but no Wayland session detected "
                f"(session={session}); the ScreenCast portal needs Wayland")
        if not portal_available:
            raise GrabError(
                "portal helper unavailable: no python with "
                "PyGObject/GStreamer pipewiresrc found")
        return "portal"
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
    if session == "wayland" and portal_available:
        return "portal"
    if session == "wayland":
        raise GrabError(
            "no usable Wayland backend: grim not found and portal helper "
            "unavailable (no python with PyGObject/GStreamer pipewiresrc "
            "found); install grim (wlroots) or PyGObject/GStreamer")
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
    parser.add_argument("--backend",
                        choices=("auto", "grim", "x11", "portal",
                                 "windows", "macos"),
                        default="auto",
                        help="capture backend (default: auto per platform; "
                             "x11 prefers ffmpeg x11grab, falls back to "
                             "ctypes; windows/macos are explicit-only "
                             "outside their own OS)")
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


def _portal_token_file():
    """Analyzer-side token file path handed to the helper via env.

    Only the PATH travels in the environment; the token itself lives
    exclusively in this 0600 file, written/read by the helper.
    """
    configured = os.environ.get("PORTAL_TOKEN_FILE")
    if configured:
        return Path(configured)
    try:
        return runtime_dir() / "portal-token.json"
    except Exception:
        return Path("/tmp") / "wiz-ambilight" / "portal-token.json"


def run(args) -> int:
    platform = sys.platform
    session = detect_session() if platform not in ("win32", "darwin") else "none"
    grim_available = shutil.which("grim") is not None
    # Lazy portal probe: gi/Gst interpreter probing costs up to 3
    # subprocesses x 5 s, so it runs only when portal can actually be
    # selected (explicit portal, or auto on Wayland without grim).
    # The grim route never probes.
    portal_interpreter = None
    if args.backend == "portal" or (
            args.backend == "auto" and session == "wayland"
            and not grim_available):
        portal_interpreter = find_portal_interpreter()
    windows_kind = macos_kind = None
    if platform == "win32" and args.backend in ("auto", "windows"):
        windows_kind = probe_windows_kind()
    if platform == "darwin" and args.backend in ("auto", "macos"):
        macos_kind = probe_macos_kind()
    try:
        backend = resolve_backend(
            args.backend, session, grim_available,
            portal_available=portal_interpreter is not None,
            platform=platform, windows_kind=windows_kind,
            macos_kind=macos_kind)
    except GrabError as error:
        if args.backend in ("grim", "x11", "portal", "windows", "macos"):
            label = args.backend
        elif platform == "win32":
            label = "windows-imagegrab"
        elif platform == "darwin":
            label = "macos-screencapture"
        else:
            label = "grim" if session == "wayland" else "x11"
        payload = make_payload(0, label, args.monitor, False,
                               error=_short_error(error))
        try:
            write_payload(args.out_path, payload)
        except OSError as write_error:
            print(f"screen-analyzer: cannot write {args.out_path}: {write_error}",
                  file=sys.stderr)
        print(f"screen-analyzer: {_short_error(error)}", file=sys.stderr)
        return 2

    def startup_failure(error, label):
        payload = make_payload(0, label, args.monitor, False,
                               error=_short_error(error))
        try:
            write_payload(args.out_path, payload)
        except OSError:
            pass
        print(f"screen-analyzer: {_short_error(error)}", file=sys.stderr)
        return 2

    payload_backend = backend
    grabber = None
    ffmpeg_grabber = None
    portal_grabber = None
    platform_grabber = None
    if backend in ("windows-imagegrab", "windows-gdigrab",
                   "macos-screencapture", "macos-avfoundation"):
        try:
            if backend == "windows-imagegrab":
                platform_grabber = WindowsImageGrabGrabber(args.monitor)
            elif backend == "windows-gdigrab":
                platform_grabber = WindowsGdigrabGrabber(args.monitor, args.fps)
            elif backend == "macos-screencapture":
                platform_grabber = MacScreencaptureGrabber(args.monitor)
            else:
                platform_grabber = MacAvFoundationGrabber(args.monitor, args.fps)
        except (GrabError, OSError, TypeError) as error:
            return startup_failure(error, backend)
    if backend == "portal":
        helper_path = Path(__file__).resolve().parent / PORTAL_HELPER_NAME
        try:
            portal_grabber = PortalGrabber(portal_interpreter, helper_path,
                                           _portal_token_file())
        except GrabError as error:
            return startup_failure(error, backend)
    if backend == "x11":
        if ffmpeg_x11grab_available():
            # ffmpeg x11grab is the preferred X11 path (§3.1); ctypes is
            # the in-backend fallback if the child cannot start.
            try:
                ffmpeg_grabber = FfmpegX11Grabber(args.monitor, args.fps)
                payload_backend = "ffmpeg-x11grab"
            except (GrabError, OSError, TypeError) as error:
                print(f"screen-analyzer: ffmpeg x11grab unavailable "
                      f"({_short_error(error)}); using ctypes X11",
                      file=sys.stderr)
                ffmpeg_grabber = None
        if ffmpeg_grabber is None:
            try:
                grabber = X11Grabber()
            except GrabError as error:
                return startup_failure(error, backend)

    seq = 0
    interval = 1.0 / args.fps
    next_due = time.monotonic()
    try:
        while True:
            try:
                if backend == "grim":
                    effective = args.monitor or primary_or_first_name(
                        wlroots_monitors())
                    rgb, w, h = grab_grim(effective)
                elif backend == "portal":
                    rgb, w, h = portal_grabber.grab()
                elif platform_grabber is not None:
                    rgb, w, h = platform_grabber.grab()
                elif payload_backend == "ffmpeg-x11grab":
                    rgb, w, h = ffmpeg_grabber.grab()
                else:
                    rgb, w, h = grabber.grab(args.monitor)
                zones, stats, w, h = frame_to_payload(rgb, w, h)
                payload = make_payload(seq, payload_backend, args.monitor, True,
                                       w=w, h=h, zones=zones, grid_stats=stats)
            # TypeError included as a safety net: ctypes.ArgumentError
            # inherits from it, so any ctypes misuse degrades to an
            # invalid frame instead of killing the sidecar.
            except (GrabError, ValueError, OSError, TypeError) as error:
                payload = make_payload(seq, payload_backend, args.monitor, False,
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
        for source in (grabber, ffmpeg_grabber, portal_grabber, platform_grabber):
            if source is not None:
                try:
                    source.close()
                except Exception:
                    pass


def main(argv=None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
