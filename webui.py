"""Local web panel for WiZ Ambilight.

No third-party dependencies: a small ThreadingHTTPServer serves the static
files in ``web/`` and a JSON API, and the panel owns at most one sync process
(``mpv_ambilight.py --attach`` or a media launch). The panel binds to
127.0.0.1 and only accepts JSON POSTs from its own origin.
"""

import colorsys
import json
import math
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from paths import config_dir as shared_config_dir
from paths import runtime_dir as shared_runtime_dir

HERE = Path(__file__).resolve().parent
WEB_DIR = HERE / "web"
SCRIPT = HERE / "mpv_ambilight.py"
DEFAULT_PORT = 8765
# Crazy mode streams a rainbow straight to the bulbs for a short burst. WiZ
# firmware starts dropping datagrams when you go much faster than this, so 20
# updates/s is the practical ceiling, not an arbitrary limit.
CRAZY_HZ = 20.0
CRAZY_MAX_HZ = 20.0
CRAZY_SECONDS = 5.0

CONFIG_KEYS = (
    "layout",
    "style",
    "react",
    "react_amount",
    "react_target",
    "auto_lux",
    "lux_target",
    "react_profile",
    "react_bands",
    "react_eq_bands",
    "react_eq",
    "react_eq_enabled",
    "react_eq_scale",
    "react_eq_adaptive",
    "react_comp_enabled",
    "react_auto",
    "react_active_bands",
    "react_color_mode",
    "react_color_a",
    "react_color_b",
    "react_color_range",
    "react_threshold",
    "react_attack",
    "react_release",
    "react_punch",
    "vibrance",
    "brightness",
    "white_leds",
    "mode",
    "media",
    "dry_run",
    "sampling",
    "sampling_fps",
    "sampling_grid",
    "sampling_block",
    "sampling_capture",
    "groups",
    "group_colors",
    "group_dims",
    "colors",
    # Director + signal sources (S5a). Old configs migrate by defaults in
    # normalize_config; an older webui that does not know these keys drops
    # them on its next save (the CONFIG_KEYS filter below) — declared, the
    # same as every key added before.
    "director_enabled",
    "director_sensitivity",
    "director_rate_hz",
    "director_effects",
    "director_effect_breathing",
    "director_effect_candle",
    "director_effect_heartbeat",
    "director_effect_suspense",
    "director_effect_beat",
    "director_effect_flash",
    "video_source",
    "screen_monitor",
    "screen_fps",
    "audio_source",
    "director_audio_analyzer",
)
DEFAULT_CONFIG = {
    "layout": "auto",
    "style": "hue",
    "react": "color",
    "react_amount": 0.8,
    "react_target": 0.45,
    "auto_lux": False,
    "lux_target": 50.0,
    "react_profile": "balanced",
    "react_bands": [],
    "react_eq_bands": 8,
    "react_eq": [],
    "react_eq_enabled": True,
    "react_eq_scale": 100.0,
    "react_eq_adaptive": True,
    "react_comp_enabled": True,
    "react_auto": "off",
    "react_active_bands": False,
    "react_color_mode": "bands",
    "react_color_a": "#fcbe11",
    "react_color_b": "#38bdf8",
    "react_color_range": [
        "#e53935",
        "#fb8c00",
        "#fdd835",
        "#7cb342",
        "#00acc1",
        "#1e88e5",
        "#5e35b1",
        "#8e24aa",
    ],
    "react_threshold": -18.0,
    "react_attack": 1.0,
    "react_release": 55.0,
    "react_punch": 3.0,
    "vibrance": 1.0,
    "brightness": 100,
    "white_leds": False,
    "mode": "attach",
    "media": "",
    "dry_run": False,
    "sampling": "auto",
    "sampling_fps": 15,
    "sampling_grid": 80,
    "sampling_block": 1,
    "sampling_capture": "auto",
    "groups": {},
    "group_colors": {},
    "group_dims": {},
    "colors": [],
    "lights": {},
    "director_enabled": False,
    "director_sensitivity": 1.0,
    "director_rate_hz": 2,
    "director_effects": True,
    "director_effect_breathing": True,
    "director_effect_candle": True,
    "director_effect_heartbeat": True,
    "director_effect_suspense": True,
    "director_effect_beat": True,
    "director_effect_flash": True,
    "video_source": "mpv",
    "screen_monitor": "",
    "screen_fps": 2,
    "audio_source": "mpv",
    "director_audio_analyzer": False,
}

# Power metering is optional per device: newer firmware puts `pc` in the
# getPilot answer, older metering devices answer getPower, and most bulbs do
# neither. Ask at most every POWER_REFRESH seconds, keep a reading for
# POWER_STALE, and stop asking a device after POWER_ATTEMPTS silent tries.
POWER_REFRESH = 30.0
POWER_STALE = 90.0
POWER_ATTEMPTS = 3

# RFC 5737 TEST-NET-1: documentation addresses, never routed on a LAN.
# The demo fixture is a complete little home — eight bulbs in four groups,
# three saved scenes and six saved colours — so `--demo` opens on a working
# setup instead of an empty rack, and never touches the user's own config.
DEMO_LIGHTS = {
    "192.0.2.11": {
        "model": "ESP24_SHRGBC_01",
        "mac": "d8a01154f818",
        "name": "Left wall",
        "zone": "left",
        "state": True,
        "dimming": 62,
        "r": 255,
        "g": 190,
        "b": 120,
        "pc": 4200,
    },
    "192.0.2.12": {
        "model": "ESP24_SHRGBC_01",
        "mac": "d8a01154fba8",
        "name": "Right wall",
        "zone": "right",
        "state": True,
        "dimming": 48,
        "r": 255,
        "g": 217,
        "b": 168,
        "pc": 3800,
    },
    "192.0.2.13": {
        "model": "ESP15_SHTW_01",
        "mac": "d8a01154a1c2",
        "name": "Shelf lamp",
        "zone": "top",
        "state": False,
        "dimming": 100,
        "temp": 2700,
    },
    "192.0.2.14": {
        "model": "ESP24_SHRGBC_01",
        "mac": "d8a01154c7d1",
        "name": "Bookshelf",
        "zone": "right",
        "state": True,
        "dimming": 44,
        "r": 45,
        "g": 212,
        "b": 191,
        "pc": 2600,
    },
    "192.0.2.15": {
        "model": "ESP15_SHTW_01",
        "mac": "d8a01154d3e9",
        "name": "Desk lamp",
        "zone": "right",
        "state": True,
        "dimming": 70,
        "temp": 4000,
    },
    "192.0.2.16": {
        "model": "ESP24_SHRGBC_01",
        "mac": "d8a01154e5b2",
        "name": "Monitor",
        "zone": "t2",
        "state": True,
        "dimming": 35,
        "r": 124,
        "g": 92,
        "b": 255,
        "pc": 3400,
    },
    "192.0.2.17": {
        "model": "ESP24_SHRGBC_01",
        "mac": "d8a01154f1a4",
        "name": "Floor lamp",
        "zone": "left",
        "state": True,
        "dimming": 58,
        "r": 255,
        "g": 146,
        "b": 39,
        "pc": 5100,
    },
    "192.0.2.18": {
        "model": "ESP15_SHTW_01",
        "mac": "d8a01154f9c6",
        "name": "TV backlight",
        "zone": "t2",
        "state": True,
        "dimming": 50,
        "r": 109,
        "g": 92,
        "b": 255,
        "pc": 3100,
    },
}

DEMO_GROUPS = {
    "Walls": ["192.0.2.11", "192.0.2.12"],
    "Shelf": ["192.0.2.13", "192.0.2.14"],
    "Desk": ["192.0.2.15", "192.0.2.16"],
    "Ambience": ["192.0.2.17", "192.0.2.18"],
}
DEMO_GROUP_COLORS = {
    "Walls": "#fcbe11",
    "Shelf": "#2dd4bf",
    "Desk": "#38bdf8",
    "Ambience": "#a78bfa",
}
DEMO_GROUP_DIMS = {"Walls": 100, "Shelf": 85, "Desk": 90, "Ambience": 80}

DEMO_COLORS = [
    {"hex": "#ffbe78", "brightness": 100},
    {"hex": "#ffd9a8", "brightness": 100},
    {"hex": "#ff9227", "brightness": 90},
    {"hex": "#2dd4bf", "brightness": 100},
    {"hex": "#38bdf8", "brightness": 100},
    {"hex": "#7c5cff", "brightness": 80},
]

DEMO_SCENES = {
    "Warm evening": {
        "192.0.2.11": {"r": 255, "g": 190, "b": 120, "dimming": 58},
        "192.0.2.12": {"r": 255, "g": 217, "b": 168, "dimming": 52},
        "192.0.2.13": {"temp": 2700, "dimming": 40},
        "192.0.2.14": {"r": 255, "g": 180, "b": 94, "dimming": 42},
        "192.0.2.15": {"temp": 2700, "dimming": 48},
        "192.0.2.16": {"r": 255, "g": 122, "b": 89, "dimming": 26},
        "192.0.2.17": {"r": 255, "g": 190, "b": 120, "dimming": 62},
        "192.0.2.18": {"r": 255, "g": 146, "b": 39, "dimming": 44},
    },
    "Focus": {
        "192.0.2.11": {"r": 207, "g": 232, "b": 255, "dimming": 38},
        "192.0.2.12": {"r": 207, "g": 232, "b": 255, "dimming": 38},
        "192.0.2.13": {"temp": 5000, "dimming": 55},
        "192.0.2.14": {"r": 154, "g": 215, "b": 255, "dimming": 30},
        "192.0.2.15": {"temp": 5000, "dimming": 90},
        "192.0.2.16": {"r": 154, "g": 215, "b": 255, "dimming": 30},
        "192.0.2.17": {"r": 207, "g": 232, "b": 255, "dimming": 34},
        "192.0.2.18": {"r": 207, "g": 232, "b": 255, "dimming": 34},
    },
    "Movie night": {
        "192.0.2.11": {"r": 59, "g": 42, "b": 102, "dimming": 20},
        "192.0.2.12": {"r": 59, "g": 42, "b": 102, "dimming": 20},
        "192.0.2.13": {"state": False},
        "192.0.2.14": {"r": 42, "g": 31, "b": 77, "dimming": 15},
        "192.0.2.15": {"state": False},
        "192.0.2.16": {"r": 109, "g": 92, "b": 255, "dimming": 70},
        "192.0.2.17": {"r": 59, "g": 42, "b": 102, "dimming": 18},
        "192.0.2.18": {"state": False},
    },
}


# --------------------------------------------------------------------------- #
# Paths / config
# --------------------------------------------------------------------------- #


def config_dir() -> Path:
    return shared_config_dir()


def config_path() -> Path:
    override = os.environ.get("WIZ_AMBILIGHT_GUI_CONFIG")
    return Path(override) if override else config_dir() / "lights.json"


def scenes_path() -> Path:
    override = os.environ.get("WIZ_AMBILIGHT_SCENES_CONFIG")
    return Path(override) if override else config_dir() / "scenes.json"


def runtime_dir() -> Path:
    return shared_runtime_dir()


def read_json(path: Path, default):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def display_path(path: Path) -> str:
    """Shorten a path inside the home directory to ``~/…`` for display."""
    try:
        relative = path.expanduser().relative_to(Path.home())
    except ValueError:
        return str(path)
    return "~/" + str(relative)


def write_json(path: Path, payload) -> None:
    text = json.dumps(payload, indent=2, sort_keys=True)
    tmp = path.with_name(path.name + ".tmp")
    if os.name == "nt":
        # Windows modes are ignored by the OS, so the temporary file is
        # created with a protected DACL before any data is written;
        # os.replace then installs that same file object (and DACL).
        # The parent is never re-ACLed here: a missing leaf directory is
        # created protected, an existing custom one is left alone.
        import platform_acl

        platform_acl.ensure_directory_for_write(path.parent)
        with platform_acl.open_private_temp_file(tmp) as handle:
            handle.write(text.encode("utf-8"))
        tmp.replace(path)
        return
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp.write_text(text, encoding="utf-8")
    # Not best-effort: if the private mode cannot be established the
    # write must fail instead of leaving a world-readable config behind.
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def secure_known_files_on_windows() -> None:
    """Tighten existing config/runtime files at panel startup (Windows).

    Only application-owned files are touched, ownership is preserved,
    and anything that cannot be verified is reported on stderr instead
    of being claimed private. A no-op on POSIX, where the mode bits
    written by ``write_json`` already carry the guarantee.
    """
    if os.name != "nt":
        return
    import platform_acl

    try:
        config = shared_config_dir()
        if config.is_dir():
            platform_acl.ensure_app_directory(config)
        platform_acl.secure_existing_files(config, platform_acl.CONFIG_FILE_NAMES)
        platform_acl.secure_existing_files(
            shared_runtime_dir(), platform_acl.RUNTIME_FILE_PATTERNS
        )
    except OSError as error:
        print(f"warning: could not verify private files: {error}", file=sys.stderr)


_IP_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")


def _valid_range_order(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _range_order_needs_migration(raw_lights) -> bool:
    if not isinstance(raw_lights, dict) or not raw_lights:
        return False
    seen = set()
    for entry in raw_lights.values():
        value = entry.get("range_order") if isinstance(entry, dict) else None
        if not _valid_range_order(value) or value in seen:
            return True
        seen.add(value)
    return False


def normalize_config(raw, core) -> dict:
    """Return a config that always has the expected shape and sane values."""
    raw = raw if isinstance(raw, dict) else {}
    config = dict(DEFAULT_CONFIG)
    for key in CONFIG_KEYS:
        if key in raw:
            config[key] = raw[key]

    if config["layout"] not in ("auto", *core.LAYOUTS):
        config["layout"] = "auto"
    if config["style"] not in core.STYLES:
        config["style"] = "hue"
    if config["react"] not in core.REACTIONS:
        config["react"] = "color"
    try:
        config["react_amount"] = max(0.0, min(1.0, float(config["react_amount"])))
    except (TypeError, ValueError):
        config["react_amount"] = 0.8
    try:
        config["react_target"] = max(0.05, min(0.95, float(config["react_target"])))
    except (TypeError, ValueError):
        config["react_target"] = 0.45
    try:
        config["lux_target"] = max(
            1.0, min(core.LUX_TARGET_MAX, float(config["lux_target"]))
        )
    except (TypeError, ValueError):
        config["lux_target"] = core.LUX_TARGET
    if config["react_profile"] not in core.PROFILE_LABELS:
        config["react_profile"] = "balanced"
    try:
        eq_bands = int(config["react_eq_bands"])
    except (TypeError, ValueError):
        eq_bands = core.DEFAULT_EQ_BANDS
    eq_bands = max(core.MIN_BANDS, min(core.MAX_BANDS, eq_bands))
    config["react_eq_bands"] = eq_bands
    config["react_eq"] = core.normalize_eq_bands(
        config.get("react_eq"), eq_bands
    )
    config["react_bands"] = [
        core.rgb_to_hex(color)
        for color in core.normalize_band_colors(
            config.get("react_bands"), eq_bands
        )
    ]
    if config["react_auto"] not in core.AUTO_MODES:
        config["react_auto"] = "off"
    config["react_active_bands"] = bool(config.get("react_active_bands"))
    config["react_eq_enabled"] = bool(config.get("react_eq_enabled", True))
    try:
        config["react_eq_scale"] = max(
            core.EQ_SCALE_MIN,
            min(core.EQ_SCALE_MAX, float(config.get("react_eq_scale", core.EQ_SCALE_DEFAULT))),
        )
    except (TypeError, ValueError):
        config["react_eq_scale"] = core.EQ_SCALE_DEFAULT
    config["react_eq_adaptive"] = bool(config.get("react_eq_adaptive", True))
    config["react_comp_enabled"] = bool(config.get("react_comp_enabled", True))
    if config["react_color_mode"] not in core.AUDIO_COLOR_MODES:
        config["react_color_mode"] = "bands"
    for key, fallback in (
        ("react_color_a", core.DEFAULT_AUDIO_COLOR_A),
        ("react_color_b", core.DEFAULT_AUDIO_COLOR_B),
    ):
        config[key] = core.rgb_to_hex(
            core.normalize_audio_color(config.get(key), fallback)
        )
    raw_range = config.get("react_color_range")
    if not isinstance(raw_range, (list, tuple)):
        raw_range = []
    config["react_color_range"] = [
        core.rgb_to_hex(
            core.normalize_audio_color(
                raw_range[index] if index < len(raw_range) else None,
                core.DEFAULT_AUDIO_COLOR_RANGE[index],
            )
        )
        for index in range(core.AUDIO_COLOR_RANGE_STOPS)
    ]
    try:
        config["react_threshold"] = max(
            -36.0, min(0.0, float(config["react_threshold"]))
        )
    except (TypeError, ValueError):
        config["react_threshold"] = -18.0
    try:
        config["react_attack"] = max(0.0, min(200.0, float(config["react_attack"])))
    except (TypeError, ValueError):
        config["react_attack"] = 1.0
    try:
        config["react_release"] = max(
            20.0, min(1000.0, float(config["react_release"]))
        )
    except (TypeError, ValueError):
        config["react_release"] = 55.0
    try:
        config["react_punch"] = max(1.0, min(4.0, float(config["react_punch"])))
    except (TypeError, ValueError):
        config["react_punch"] = 3.0
    try:
        config["vibrance"] = max(0.0, min(2.0, float(config["vibrance"])))
    except (TypeError, ValueError):
        config["vibrance"] = 1.0
    try:
        config["brightness"] = max(10, min(100, int(config["brightness"])))
    except (TypeError, ValueError):
        config["brightness"] = 100
    if config["mode"] not in ("attach", "launch"):
        config["mode"] = "attach"
    config["media"] = str(config["media"] or "")[:4096]
    config["dry_run"] = bool(config["dry_run"])
    config["auto_lux"] = bool(config["auto_lux"])
    config["white_leds"] = bool(config["white_leds"])

    sampling_choices = ("auto", "manual", *getattr(core, "SAMPLING_PROFILES", {}))
    if config["sampling"] not in sampling_choices:
        config["sampling"] = "auto"
    try:
        config["sampling_fps"] = max(1, min(30, int(config["sampling_fps"])))
    except (TypeError, ValueError):
        config["sampling_fps"] = 15
    try:
        config["sampling_grid"] = max(24, min(240, int(config["sampling_grid"])))
    except (TypeError, ValueError):
        config["sampling_grid"] = 80
    try:
        config["sampling_block"] = max(1, min(4, int(config["sampling_block"])))
    except (TypeError, ValueError):
        config["sampling_block"] = 1
    if config["sampling_capture"] not in ("auto", "scaled", "source"):
        config["sampling_capture"] = "auto"

    # Director + sources (S5a). Effect-gate name mapping to director.py
    # (S6 consumes these): breathing -> continuous "breathing",
    # candle -> "candle_flicker", heartbeat -> "heartbeat",
    # suspense -> "suspense_swell" (the PERSISTENT_EFFECTS set);
    # beat -> transient "beat_pulse"; flash -> the shared flash-budget
    # transients "jump_scare" + "cut". director_effects is the master
    # gate and is inert while director_enabled is False.
    config["director_enabled"] = bool(config.get("director_enabled", False))
    # Sensitivity mirrors clamp_director_sensitivity in mpv_ambilight
    # (duplicated minimally: webui does not import the core module for
    # this). The file's float pattern clamps (2.5 -> 2.0); non-finite or
    # non-numeric values fall back to the neutral 1.0 instead of letting
    # min()/max() propagate NaN.
    try:
        _sens = float(config.get("director_sensitivity", 1.0))
    except (TypeError, ValueError):
        _sens = 1.0
    if not math.isfinite(_sens):
        _sens = 1.0
    config["director_sensitivity"] = max(0.0, min(2.0, _sens))
    try:
        config["director_rate_hz"] = max(1, min(5, int(config["director_rate_hz"])))
    except (TypeError, ValueError):
        config["director_rate_hz"] = 2
    for _effect_key in (
        "director_effects",
        "director_effect_breathing",
        "director_effect_candle",
        "director_effect_heartbeat",
        "director_effect_suspense",
        "director_effect_beat",
        "director_effect_flash",
    ):
        config[_effect_key] = bool(config.get(_effect_key, True))
    if config.get("video_source") not in ("mpv", "screen"):
        config["video_source"] = "mpv"
    # Monitor names travel as argv in S6, so they obey the media-path
    # rule: printable, <= 64 chars, never a leading '-'. A violation
    # becomes "" (backend default) — never truncated silently.
    _monitor = str(config.get("screen_monitor") or "").strip()
    if (len(_monitor) > 64 or _monitor.startswith("-")
            or any(not ch.isprintable() for ch in _monitor)):
        _monitor = ""
    config["screen_monitor"] = _monitor
    try:
        config["screen_fps"] = max(1, min(5, int(config["screen_fps"])))
    except (TypeError, ValueError):
        config["screen_fps"] = 2
    if config.get("audio_source") not in ("mpv", "system"):
        config["audio_source"] = "mpv"
    config["director_audio_analyzer"] = bool(
        config.get("director_audio_analyzer", False))

    lights = {}
    raw_lights = raw.get("lights") if isinstance(raw.get("lights"), dict) else {}
    pending_lights = []
    for ip, entry in raw_lights.items():
        ip = str(ip).strip()
        if not _IP_RE.match(ip):
            continue
        entry = entry if isinstance(entry, dict) else {}
        zone = entry.get("zone") or ""
        if zone not in core.ZONE_NAMES:
            zone = ""
        pending_lights.append((ip, entry, zone))

    used_orders = {
        entry.get("range_order")
        for _ip, entry, _zone in pending_lights
        if _valid_range_order(entry.get("range_order"))
    }
    next_order = max(used_orders, default=-1) + 1
    assigned_orders = set()
    for ip, entry, zone in pending_lights:
        requested_order = entry.get("range_order")
        if _valid_range_order(requested_order) and requested_order not in assigned_orders:
            range_order = requested_order
        else:
            while next_order in assigned_orders:
                next_order += 1
            range_order = next_order
            next_order += 1
        assigned_orders.add(range_order)
        lights[ip] = {
            "name": "".join(ch for ch in str(entry.get("name") or "") if ch.isprintable())[:40],
            "enabled": bool(entry.get("enabled", True)),
            "zone": zone,
            "model": str(entry.get("model") or "")[:40],
            "mac": re.sub(r"[^0-9a-f]", "", str(entry.get("mac") or "").lower())[:12],
            "firmware": str(entry.get("firmware") or "")[:20],
            "range_order": range_order,
        }
    config["lights"] = lights

    # Groups are named sets of known bulbs. They steer direct control and the
    # mixer trim, so they never feed the sync command and can change while
    # it runs.
    groups = {}
    raw_groups = raw.get("groups") if isinstance(raw.get("groups"), dict) else {}
    for name, members in raw_groups.items():
        name = "".join(ch for ch in str(name) if ch.isprintable()).strip()[:40]
        if not name or not isinstance(members, (list, tuple)):
            continue
        ips = []
        for ip in members:
            ip = str(ip).strip()
            if ip in lights and ip not in ips:
                ips.append(ip)
        if ips:
            groups[name] = ips
    config["groups"] = groups

    group_colors = {}
    group_dims = {}
    raw_group_colors = (
        raw.get("group_colors") if isinstance(raw.get("group_colors"), dict) else {}
    )
    raw_group_dims = (
        raw.get("group_dims") if isinstance(raw.get("group_dims"), dict) else {}
    )
    for index, name in enumerate(sorted(groups)):
        color = str(raw_group_colors.get(name) or "").strip().lower()
        if not re.fullmatch(r"#[0-9a-f]{6}", color):
            color = core.GROUP_COLOR_PALETTE[index % len(core.GROUP_COLOR_PALETTE)]
        try:
            dim = max(0, min(100, int(raw_group_dims.get(name, 100))))
        except (TypeError, ValueError):
            dim = 100
        group_colors[name] = color
        group_dims[name] = dim
    config["group_colors"] = group_colors
    config["group_dims"] = group_dims

    colors = []
    raw_colors = raw.get("colors") if isinstance(raw.get("colors"), list) else []
    for value in raw_colors:
        if isinstance(value, dict):
            hex_value = str(value.get("hex") or "").strip().lower()
            brightness = value.get("brightness", 100)
        else:
            # Older configs stored bare hex strings.
            hex_value = str(value or "").strip().lower()
            brightness = 100
        if not re.fullmatch(r"#[0-9a-f]{6}", hex_value):
            continue
        try:
            brightness = max(10, min(100, int(brightness)))
        except (TypeError, ValueError):
            brightness = 100
        existing = next((color for color in colors if color["hex"] == hex_value), None)
        if existing is None:
            colors.append({"hex": hex_value, "brightness": brightness})
        else:
            existing["brightness"] = brightness
        if len(colors) >= 12:
            break
    config["colors"] = colors
    return config


def load_config(core) -> dict:
    raw = read_json(config_path(), {})
    clean = normalize_config(raw, core)
    raw_lights = raw.get("lights") if isinstance(raw, dict) else None
    if _range_order_needs_migration(raw_lights):
        write_json(config_path(), clean)
    return clean


def save_config(config: dict, core) -> dict:
    clean = normalize_config(config, core)
    write_json(config_path(), clean)
    return clean


def _clean_scene_params(entry) -> dict:
    if not isinstance(entry, dict):
        return {}
    params = {}
    if isinstance(entry.get("state"), bool):
        params["state"] = entry["state"]
    for key, low, high in (
        ("dimming", 10, 100),
        ("temp", 2200, 6500),
        ("r", 0, 255),
        ("g", 0, 255),
        ("b", 0, 255),
        ("sceneId", 1, 999),
        ("speed", 20, 200),
    ):
        if key not in entry:
            continue
        try:
            params[key] = max(low, min(high, int(entry[key])))
        except (TypeError, ValueError):
            continue
    if "sceneId" in params:
        for key in ("r", "g", "b", "temp"):
            params.pop(key, None)
    elif all(key in params for key in ("r", "g", "b")):
        params.pop("temp", None)
    else:
        for key in ("r", "g", "b"):
            params.pop(key, None)
    return params


def normalize_scenes(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    scenes = {}
    for name, entries in raw.items():
        name = "".join(ch for ch in str(name) if ch.isprintable()).strip()[:40]
        if not name or not isinstance(entries, dict):
            continue
        clean = {}
        for ip, entry in entries.items():
            if _IP_RE.match(str(ip)):
                params = _clean_scene_params(entry)
                if params:
                    clean[str(ip)] = params
        if clean:
            scenes[name] = clean
    return scenes


def load_scenes() -> dict:
    return normalize_scenes(read_json(scenes_path(), {}))


def save_scenes(scenes: dict) -> dict:
    clean = normalize_scenes(scenes)
    write_json(scenes_path(), clean)
    return clean


def merge_discovered(config: dict, found: dict) -> dict:
    """Add new bulbs to the config, migrating entries when an IP changed."""
    by_mac = {}
    for ip, entry in config["lights"].items():
        if entry.get("mac"):
            by_mac[entry["mac"]] = ip

    next_order = max(
        (
            entry.get("range_order", -1)
            for entry in config["lights"].values()
            if _valid_range_order(entry.get("range_order"))
        ),
        default=-1,
    ) + 1
    for ip, info in found.items():
        mac = re.sub(r"[^0-9a-f]", "", str(info.get("mac") or "").lower())[:12]
        old_ip = by_mac.get(mac) if mac else None
        if old_ip and old_ip != ip and old_ip in config["lights"]:
            # DHCP moved the bulb: keep the name/zone, follow the new address.
            config["lights"][ip] = config["lights"].pop(old_ip)
            by_mac[mac] = ip
        entry = config["lights"].setdefault(
            ip,
            {
                "name": "",
                "enabled": True,
                "zone": "",
                "model": "",
                "mac": "",
                "firmware": "",
                "range_order": next_order,
            },
        )
        if entry.get("range_order") == next_order:
            next_order += 1
        entry["model"] = str(info.get("model") or entry.get("model") or "")[:40]
        entry["firmware"] = str(info.get("firmware") or entry.get("firmware") or "")[:20]
        if mac:
            entry["mac"] = mac
    return config


# --------------------------------------------------------------------------- #
# Effective light plan / commands
# --------------------------------------------------------------------------- #


def enabled_lights(config: dict):
    return [
        (ip, entry)
        for ip, entry in config["lights"].items()
        if entry.get("enabled", True)
    ]


def range_lights(config: dict):
    """Enabled bulbs in the user-defined order used only by `range`."""
    indexed = list(enumerate(enabled_lights(config)))
    indexed.sort(
        key=lambda item: (
            item[1][1].get("range_order", item[0]),
            item[0],
        )
    )
    return [pair[0] for _index, pair in indexed]


def effective_zones(config: dict, core):
    """Zones in the same order as the enabled bulbs."""
    pairs = enabled_lights(config)
    defaults = core.zones_for_layout(config["layout"], len(pairs))
    zones = []
    for index, (_ip, entry) in enumerate(pairs):
        zones.append(entry.get("zone") or defaults[index])
    return zones


def build_command(config: dict, core, demo: bool = False):
    """Return (argv, ips, zones) for the sync process."""
    pairs = enabled_lights(config)
    if not pairs:
        raise ValueError("select at least one light")
    if config["mode"] == "launch" and not config["media"].strip():
        raise ValueError("choose a video file or switch to attach mode")

    ips = [ip for ip, _ in pairs]
    zones = effective_zones(config, core)
    sampling = config.get("sampling", "auto")
    eq_count = config.get("react_eq_bands", core.DEFAULT_EQ_BANDS)
    eq_bands = core.normalize_eq_bands(config.get("react_eq"), eq_count)
    eq_colors = [
        core.rgb_to_hex(color)
        for color in core.normalize_band_colors(
            config.get("react_bands"), len(eq_bands)
        )
    ]
    # S6 effect-gate tokens (only gathered when the Director is on, the
    # same guard as the other --director* flags below). director_audio_
    # analyzer deliberately gets NO flag: it stays inert until an
    # analyser build exists for the Director (D3 deferred, declared).
    _effect_flags = []
    if config.get("director_enabled"):
        _effect_flags.append(
            "--director-effects"
            if config.get("director_effects", True)
            else "--no-director-effects"
        )
        for _effect_name, _effect_key in (
            ("breathing", "director_effect_breathing"),
            ("candle", "director_effect_candle"),
            ("heartbeat", "director_effect_heartbeat"),
            ("suspense", "director_effect_suspense"),
            ("beat", "director_effect_beat"),
            ("flash", "director_effect_flash"),
        ):
            _effect_flags.append(
                f"--director-effect-{_effect_name}"
                if config.get(_effect_key, True)
                else f"--no-director-effect-{_effect_name}"
            )
    argv = [
        sys.executable,
        str(SCRIPT),
        "--lights",
        ",".join(ips),
        "--zones",
        ",".join(zones),
        "--style",
        config["style"],
        "--react",
        config.get("react", "color"),
        "--react-amount",
        f"{config.get('react_amount', 0.8):g}",
        "--react-target",
        f"{config.get('react_target', 0.45):g}",
        *(["--auto-lux"] if config.get("auto_lux") else []),
        "--lux-target",
        f"{config.get('lux_target', core.LUX_TARGET):g}",
        "--react-profile",
        config.get("react_profile", "balanced"),
        "--react-bands",
        ",".join(eq_colors),
        "--react-eq-bands",
        str(eq_count),
        "--react-eq",
        json.dumps(
            eq_bands,
            separators=(",", ":"),
        ),
        "--react-eq-scale",
        f"{config.get('react_eq_scale', core.EQ_SCALE_DEFAULT):g}",
        *(
            ["--no-react-eq-adaptive"]
            if not config.get("react_eq_adaptive", True)
            else []
        ),
        "--react-auto",
        config.get("react_auto", "off"),
        *(["--react-active-bands"] if config.get("react_active_bands") else []),
        *(["--no-react-eq"] if not config.get("react_eq_enabled", True) else []),
        *(["--no-react-comp"] if not config.get("react_comp_enabled", True) else []),
        "--react-color-mode",
        config.get("react_color_mode", "bands"),
        "--react-color-a",
        config.get("react_color_a") or core.DEFAULT_AUDIO_COLOR_A,
        "--react-color-b",
        config.get("react_color_b") or core.DEFAULT_AUDIO_COLOR_B,
        "--react-color-range",
        json.dumps(
            config.get("react_color_range")
            or [color.lower() for color in core.DEFAULT_AUDIO_COLOR_RANGE],
            separators=(",", ":"),
        ),
        *(
            [
                "--react-range-order",
                json.dumps(range_lights(config), separators=(",", ":")),
            ]
            if config.get("react_color_mode") == "range"
            else []
        ),
        "--react-threshold",
        f"{config.get('react_threshold', -18.0):g}",
        "--react-attack",
        f"{config.get('react_attack', 1.0):g}",
        "--react-release",
        f"{config.get('react_release', 55.0):g}",
        "--react-punch",
        f"{config.get('react_punch', 3.0):g}",
        "--vibrance",
        f"{config.get('vibrance', 1.0):g}",
        *(["--white-leds"] if config.get("white_leds") else []),
        # S6: source selection always travels (defaults mpv/mpv keep the
        # sync on today's paths); the monitor name only when set.
        # Effect gates travel only with --director (see _effect_flags
        # above). Changing any of these keys restarts the sync by the
        # existing patch rule (keys outside groups/colors restart);
        # that logic is intentionally not touched.
        "--video-source",
        config.get("video_source", "mpv"),
        "--audio-source",
        config.get("audio_source", "mpv"),
        "--screen-fps",
        str(int(config.get("screen_fps", 2))),
        *(
            ["--screen-monitor", config["screen_monitor"]]
            if config.get("screen_monitor")
            else []
        ),
        *(
            [
                "--director",
                "--director-sensitivity",
                f"{config.get('director_sensitivity', 1.0):g}",
                "--director-rate-hz",
                str(int(config.get("director_rate_hz", 2))),
            ]
            if config.get("director_enabled")
            else []
        ),
        *_effect_flags,
        "--brightness",
        str(config["brightness"]),
        "--sampling",
        sampling,
    ]
    if sampling == "manual":
        argv.extend(
            [
                "--fps",
                str(config.get("sampling_fps", 15)),
                "--sample-grid",
                str(config.get("sampling_grid", 80)),
                "--sample-block",
                str(config.get("sampling_block", 1)),
                "--capture",
                config.get("sampling_capture", "auto"),
            ]
        )
    if demo or config["dry_run"]:
        argv.append("--dry-run")
    if config["mode"] == "attach":
        argv.append("--attach")
    else:
        media = config["media"].strip()
        if not media:
            raise ValueError("choose a video file or switch to attach mode")
        # argv is already shell-free. Refuse values that mpv would parse as
        # options (for example --script=evil.lua) so the file field can never
        # turn into an mpv command.
        if media.startswith("-"):
            raise ValueError("media paths cannot start with '-'")
        if any(ord(ch) < 32 for ch in media):
            raise ValueError("invalid media path")
        argv.append(media)
    return argv, ips, zones


# --------------------------------------------------------------------------- #
# Session (the child sync process)
# --------------------------------------------------------------------------- #


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        # os.kill(pid, 0) does not report liveness reliably on Windows.
        # Ask the kernel for the exit code instead: STILL_ACTIVE (259)
        # means running. Access denied means the process exists but is
        # not ours to inspect, which still counts as alive here; the
        # cmdline check downstream stays fail-closed.
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED
        if not handle:
            return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _windows_cmdline(pid: int) -> str:
    """Read another process's command line on Windows, or ``""``.

    There is no ``ps`` there and no shell may be spawned for this, so the
    command line is read from the target's process parameters
    (``NtQueryInformationProcess`` gives the PEB, ``ReadProcessMemory``
    reads its ``CommandLine`` UNICODE_STRING). Standard library only.
    Every failure — no access, a dead PID, an unexpected architecture —
    returns ``""``, which downstream means "do not adopt".
    """
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.ReadProcessMemory.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.ReadProcessMemory.restype = wintypes.BOOL
    kernel32.IsWow64Process2.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.WORD),
        ctypes.POINTER(wintypes.WORD),
    ]
    kernel32.IsWow64Process2.restype = wintypes.BOOL
    ntdll.NtQueryInformationProcess.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    ntdll.NtQueryInformationProcess.restype = wintypes.LONG

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_VM_READ = 0x0010

    class _BasicInformation(ctypes.Structure):
        _fields_ = [
            ("Reserved1", ctypes.c_void_p),
            ("PebBaseAddress", ctypes.c_void_p),
            ("Reserved2", ctypes.c_void_p * 2),
            ("UniqueProcessId", ctypes.c_void_p),
            ("InheritedFromUniqueId", ctypes.c_void_p),
        ]

    def _read(handle, address, size):
        buffer = ctypes.create_string_buffer(size)
        read = ctypes.c_size_t(0)
        if not kernel32.ReadProcessMemory(
            handle, address, buffer, size, ctypes.byref(read)
        ):
            return None
        return buffer.raw[: read.value]

    def _read_pointer(handle, address, size):
        raw = _read(handle, address, size)
        if raw is None or len(raw) < size:
            return None
        return int.from_bytes(raw, "little")

    handle = kernel32.OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, pid
    )
    if not handle:
        return ""
    try:
        process_machine = wintypes.WORD()
        native_machine = wintypes.WORD()
        if not kernel32.IsWow64Process2(
            handle, ctypes.byref(process_machine), ctypes.byref(native_machine)
        ):
            return ""
        # IMAGE_FILE_MACHINE_I386 is the only 32-bit case that matters
        # here; everything else follows the native pointer size.
        is_32bit = process_machine.value == 0x014C
        info = _BasicInformation()
        if ntdll.NtQueryInformationProcess(
            handle, 0, ctypes.byref(info), ctypes.sizeof(info), None
        ) != 0:
            return ""
        peb = info.PebBaseAddress
        if not peb:
            return ""
        if is_32bit:
            params = _read_pointer(handle, peb + 0x10, 4)
            header = _read(handle, params + 0x40, 8) if params else None
            if header is None or len(header) < 8:
                return ""
            length = int.from_bytes(header[0:2], "little")
            buffer_address = int.from_bytes(header[4:8], "little")
        else:
            params = _read_pointer(handle, peb + 0x20, 8)
            header = _read(handle, params + 0x70, 16) if params else None
            if header is None or len(header) < 16:
                return ""
            length = int.from_bytes(header[0:2], "little")
            buffer_address = int.from_bytes(header[8:16], "little")
        if not buffer_address or length == 0 or length > 128 * 1024:
            return ""
        data = _read(handle, buffer_address, length)
        if not data or len(data) < length:
            return ""
        return data.decode("utf-16-le", "replace")
    except (OSError, ctypes.ArgumentError):
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _read_cmdline(pid: int) -> str:
    """Best effort command line for pid, without trusting the PID file.

    Linux exposes ``/proc/<pid>/cmdline``. macOS and the BSDs do not, so fall
    back to ``ps`` with an argument list (never a shell). Windows reads the
    target's process parameters directly (see ``_windows_cmdline``); any
    failure returns ``""`` and the process is not adopted.
    """
    if os.name == "nt":
        return _windows_cmdline(pid)
    proc = Path(f"/proc/{pid}/cmdline")
    if Path("/proc").exists():
        try:
            return proc.read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            return ""
    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip()


def _looks_like_ours(pid: int) -> bool:
    if pid == os.getpid():
        return False
    cmdline = _read_cmdline(pid)
    return str(SCRIPT) in cmdline and "mpv_ambilight" in cmdline


def _stop_process_tree(process, timeout: float) -> None:
    """Stop the child and its group; portable when os.killpg is missing."""
    killpg = getattr(os, "killpg", None)
    try:
        if killpg is not None:
            killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
    except OSError:
        try:
            process.terminate()
        except OSError:
            pass
    try:
        process.wait(timeout=timeout)
        return
    except subprocess.TimeoutExpired:
        pass
    hard = getattr(signal, "SIGKILL", signal.SIGTERM)
    try:
        if killpg is not None:
            killpg(process.pid, hard)
        else:
            process.kill()
    except OSError:
        try:
            process.kill()
        except OSError:
            pass


class Session:
    def __init__(self, panel):
        self.panel = panel
        self.lock = threading.Lock()
        self.process = None
        self.pid = None
        self.started = None
        self.mode = None
        self.adopted = False
        self.log = deque(maxlen=250)

    @property
    def pid_path(self) -> Path:
        return runtime_dir() / "gui-daemon.json"

    def running(self) -> bool:
        with self.lock:
            if self.process is not None:
                return self.process.poll() is None
            if self.pid and _pid_alive(self.pid):
                return True
            return False

    def write_log(self, line: str) -> None:
        line = line.rstrip()
        if not line:
            return
        with self.lock:
            self.log.append(line[:600])

    def snapshot(self) -> dict:
        running = self.running()
        with self.lock:
            return {
                "running": running,
                "pid": self.pid if running else None,
                "mode": self.mode,
                "adopted": self.adopted and running,
                "started": self.started if running else None,
                "log": list(self.log)[-80:],
            }

    def adopt(self) -> None:
        info = read_json(self.pid_path, None)
        if not isinstance(info, dict):
            return
        pid = info.get("pid")
        if isinstance(pid, int) and _pid_alive(pid) and _looks_like_ours(pid):
            self.pid = pid
            self.started = info.get("started")
            self.mode = info.get("mode")
            self.adopted = True
            self.write_log(f"adopted running process {pid}")

    def start(self, argv) -> None:
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                raise ValueError("already running")
            if self.pid and _pid_alive(self.pid):
                raise ValueError("another sync process is already running")
            self.log.clear()
            self.adopted = False
            self.process = subprocess.Popen(
                argv,
                cwd=str(HERE),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
            self.pid = self.process.pid
            self.started = time.time()
            self.mode = "launch" if "--attach" not in argv else "attach"
            threading.Thread(target=self._pump, daemon=True).start()
            write_json(
                self.pid_path,
                {"pid": self.pid, "started": self.started, "mode": self.mode},
            )

    def _pump(self) -> None:
        process = self.process
        if process is None or process.stdout is None:
            return
        try:
            for line in process.stdout:
                self.write_log(line)
        finally:
            code = process.wait()
            self.write_log(f"process exited with code {code}")
            with self.lock:
                if self.process is process:
                    self.process = None
                    self.pid = None
                    self.started = None
                    self.adopted = False
            try:
                self.pid_path.unlink()
            except OSError:
                pass

    def stop(self, timeout: float = 4.0) -> None:
        with self.lock:
            process = self.process
            pid = self.pid
        if process is not None and process.poll() is None:
            _stop_process_tree(process, timeout)
        elif pid and _pid_alive(pid) and _looks_like_ours(pid):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline and _pid_alive(pid):
                time.sleep(0.05)
            if _pid_alive(pid):
                try:
                    os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
                except OSError:
                    pass
        with self.lock:
            self.process = None
            self.pid = None
            self.started = None
            self.adopted = False
        try:
            self.pid_path.unlink()
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# Panel: config + discovery + session + snapshot
# --------------------------------------------------------------------------- #


def crazy_frame(elapsed: float, seconds: float, index: int = 0) -> dict:
    """One crazy-mode frame: fast hue drift plus a brightness sweep.

    The sweep is a cosine so it starts at 10%, peaks at 100% halfway through
    the burst and comes back down, instead of jumping between two levels.
    """
    phase = 0.0 if seconds <= 0 else min(1.0, max(0.0, elapsed / seconds))
    hue = (elapsed * 0.6 + index * 0.11) % 1.0
    r, g, b = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
    level = 10 + 90 * (0.5 - 0.5 * math.cos(2 * math.pi * phase))
    return {
        "r": int(round(r * 255)),
        "g": int(round(g * 255)),
        "b": int(round(b * 255)),
        "dimming": int(round(level)),
    }


def restore_params(info) -> dict:
    """Translate a getPilot result into a setPilot payload.

    Crazy mode uses this to put the bulbs back the way they were. Anything
    that cannot be represented safely is left out; a scene wins over rgb
    because replaying the scene keeps its animation, and an off bulb is simply
    turned off.
    """
    if not isinstance(info, dict):
        return {}
    if info.get("state") is False:
        return {"state": False}
    params = {"state": True}
    if info.get("dimming") is not None:
        try:
            params["dimming"] = max(10, min(100, int(info["dimming"])))
        except (TypeError, ValueError):
            pass
    try:
        scene = int(info.get("sceneId") or 0)
    except (TypeError, ValueError):
        scene = 0
    if scene > 0:
        params["sceneId"] = scene
        return params
    channels = {}
    for key in ("r", "g", "b"):
        try:
            channels[key] = max(0, min(255, int(info.get(key))))
        except (TypeError, ValueError):
            channels = {}
            break
    if len(channels) == 3:
        params.update(channels)
        return params
    if info.get("temp") is not None:
        try:
            params["temp"] = max(2200, min(6500, int(info["temp"])))
        except (TypeError, ValueError):
            pass
    return params


# --------------------------------------------------------------------------- #
# Resource sampling (stdlib only; /proc on Linux, graceful elsewhere)
# --------------------------------------------------------------------------- #


def _sysconf(name: str, default: int) -> int:
    try:
        return int(os.sysconf(name))
    except (AttributeError, ValueError, OSError):
        return default


def _proc_stat(pid: int):
    """Return (ppid, cpu ticks, rss pages) for a Linux process, or None."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return None
    # The comm field can contain spaces and parentheses; everything we need
    # starts after the last ')'.
    end = text.rfind(")")
    if end < 0:
        return None
    fields = text[end + 2 :].split()
    if len(fields) < 22:
        return None
    try:
        return int(fields[1]), int(fields[11]) + int(fields[12]), int(fields[21])
    except ValueError:
        return None


def _proc_table():
    """Every readable process as pid -> (ppid, cpu ticks, rss pages)."""
    if not Path("/proc").is_dir():
        return None
    stats = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        info = _proc_stat(pid)
        if info is not None:
            stats[pid] = info
    return stats


def _descendants(stats, roots):
    """The roots plus every process below them, from one /proc snapshot."""
    children = {}
    for pid, (ppid, _ticks, _rss) in stats.items():
        children.setdefault(ppid, []).append(pid)
    seen = set()
    stack = [pid for pid in roots if isinstance(pid, int) and pid > 0]
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        stack.extend(children.get(pid, ()))
    return {pid: stats[pid] for pid in seen if pid in stats}


def _fresh_state(max_age: float = 4.0):
    """The newest live Lua state file, or None if every file is stale."""
    try:
        paths = list(runtime_dir().glob("state*.json"))
    except OSError:
        return None
    now = time.time()
    newest = None
    for path in paths:
        try:
            modified = path.stat().st_mtime
        except OSError:
            continue
        if now - modified > max_age:
            continue
        data = read_json(path, None)
        if not isinstance(data, dict):
            continue
        pid = data.get("pid")
        if not (isinstance(pid, int) and pid > 0 and _pid_alive(pid)):
            continue
        if newest is None or modified > newest[0]:
            newest = (modified, data)
    return newest[1] if newest else None


def _fresh_state_pid(max_age: float = 4.0):
    """The mpv pid in the newest fresh Lua state file, or None.

    Attach mode has no parent link to follow, so the Lua script writes its own
    pid. Old scripts do not, and a stale file from a closed player is ignored.
    """
    data = _fresh_state(max_age)
    pid = data.get("pid") if data else None
    return pid if isinstance(pid, int) and pid > 0 else None


def _milliwatts_to_watts(value):
    """A getPower/pilot reading in milliwatts as watts, or None."""
    if isinstance(value, bool):
        return None
    try:
        milliwatts = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(milliwatts) or milliwatts < 0:
        return None
    return round(milliwatts / 1000.0, 2)


def _pilot_watts(info: dict):
    """The `pc` reading newer metering firmware puts in getPilot, in watts."""
    return _milliwatts_to_watts((info or {}).get("pc"))


# Demo Director synthesis (S5a): one mood per 20 s slice, constants per
# mood, mirroring the deterministic waveform resources() feeds when the
# process table is missing. Keys mirror director_stats_block
# (mpv_ambilight.py): mood/confidence/intensity/amount_scale/
# reaction_pref/continuous_effect/transient/video_valid/audio_valid.
DEMO_DIRECTOR_MOODS = (
    ("calm", 0.82, 0.35, "breathing", ()),
    ("action", 0.74, 0.80, None, ("beat_pulse",)),
    ("party", 0.88, 0.95, "heartbeat", ("beat_pulse",)),
    ("horror", 0.69, 0.65, None, ("jump_scare",)),
    ("romance", 0.79, 0.30, "breathing", ()),
    ("drama", 0.71, 0.45, "candle_flicker", ()),
    ("suspense", 0.66, 0.55, "suspense_swell", ()),
    ("idle", 0.40, 0.05, None, ()),
)


def _demo_director_block() -> dict:
    """Deterministic demo director block (mood cycles by monotonic time)."""
    mood, confidence, intensity, effect, transient = DEMO_DIRECTOR_MOODS[
        int(time.monotonic() // 20) % len(DEMO_DIRECTOR_MOODS)
    ]
    return {
        "mood": mood,
        "confidence": confidence,
        "intensity": intensity,
        "amount_scale": 1.0,
        "reaction_pref": None,
        "continuous_effect": effect,
        "transient": list(transient),
        "video_valid": True,
        "audio_valid": True,
    }


class Panel:
    def __init__(self, core, port: int = DEFAULT_PORT, demo: bool = False):
        self.core = core
        self.port = port
        self.demo = demo
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.RLock()
        secure_known_files_on_windows()
        self.config = load_config(core)
        self.scenes = load_scenes()
        self.live = {}
        self.reachable = set()
        self.scanned = 0.0
        self._power = {}
        self._power_at = 0.0
        self._power_misses = {}
        self._no_power = set()
        self._power_thread = None
        self._res_lock = threading.Lock()
        self._res_prev = {}
        self._res_prev_time = 0.0
        self._res_cpu = {}
        self._crazy_stop = threading.Event()
        self._crazy_thread = None
        self._crazy_target = "all"
        self._crazy_until = 0.0
        self._crazy_restore = {}
        self._crazy_resume = False
        self._closing = False
        self._mix_cache = None
        self._mix_stamp = None
        self._mix_error = None
        self._mix_memory = None
        self.session = Session(self)
        self.session.adopt()
        if demo:
            self.config["dry_run"] = True
            self.live = json.loads(json.dumps(DEMO_LIGHTS))
            self.reachable = set(self.live)
            # Demo fixtures replace the saved bulbs instead of being merged
            # into them. Mixing both lists made the same hardware appear twice
            # (a real IP and a 192.0.2.x fixture) with blank names. The demo
            # also ships its own groups, colours and scenes, so the panel opens
            # on a complete example and never shows the user's private setup.
            self.config["lights"] = {}
            self.config["groups"] = json.loads(json.dumps(DEMO_GROUPS))
            self.config["group_colors"] = dict(DEMO_GROUP_COLORS)
            self.config["group_dims"] = dict(DEMO_GROUP_DIMS)
            self.config["colors"] = json.loads(json.dumps(DEMO_COLORS))
            self.scenes = normalize_scenes(DEMO_SCENES)
            self._prune_group_meta()
            for range_order, (ip, info) in enumerate(self.live.items()):
                self.config["lights"][ip] = {
                    "name": info.get("name") or "",
                    "enabled": True,
                    "zone": info.get("zone") or "",
                    "model": info.get("model") or "",
                    "mac": info.get("mac") or "",
                    "firmware": info.get("firmware") or "",
                    "range_order": range_order,
                }

    # -- discovery -------------------------------------------------------- #

    def scan(self, deep: bool = True) -> int:
        if self.demo:
            return len(self.live)
        found = self.core.discover_lights(timeout=2.5 if deep else 1.8, deep=deep)
        details = self.core.query_lights(
            sorted(found), timeout=1.2 if deep else 0.7
        )
        live = {}
        for ip, info in found.items():
            system = details.get(ip) or {}
            merged = dict(info)
            merged["model"] = system.get("moduleName")
            merged["firmware"] = system.get("fwVersion")
            merged["mac"] = system.get("mac") or merged.get("mac")
            live[ip] = merged

        with self.lock:
            self.live = live
            self.scanned = time.time()
            if deep:
                self.reachable = set(live)
                # A manual scan may follow a firmware update or a new plug,
                # so give every device another chance to report power.
                self._no_power.clear()
                self._power_misses.clear()
            else:
                # A light scan may miss a bulb that only answers unicast, so it
                # must never take a known bulb offline.
                self.reachable |= set(live)
            before = [ip for ip, _ in enabled_lights(self.config)]
            merge_discovered(self.config, live)
            self._persist()
            after = [ip for ip, _ in enabled_lights(self.config)]
        if after != before and self.session.running():
            self.restart()
        return len(live)

    def maybe_scan(self) -> None:
        if self.demo:
            return
        if time.time() - self.scanned > 12.0:
            try:
                self.scan(deep=False)
            except OSError:
                pass

    def maybe_power(self) -> None:
        """Refresh metered watts in the background, off the request thread.

        `getPilot` often carries `pc` already, so only the devices that leave
        it out are asked, and only until they refuse or stay silent.
        """
        if self.demo:
            return
        now = time.monotonic()
        if now - self._power_at < POWER_REFRESH:
            return
        self._power_at = now
        with self.lock:
            ips = [
                ip
                for ip, info in self.live.items()
                if ip not in self._no_power and _pilot_watts(info) is None
            ]
        if not ips:
            return
        thread = self._power_thread
        if thread is not None and thread.is_alive():
            return
        self._power_thread = threading.Thread(
            target=self._poll_power,
            args=(ips,),
            name="wiz-power",
            daemon=True,
        )
        self._power_thread.start()

    def _poll_power(self, ips) -> None:
        try:
            replies = self.core.query_lights(ips, "getPower", timeout=0.6)
        except OSError:
            return
        now = time.monotonic()
        with self.lock:
            if self._closing:
                return
            for ip in ips:
                watts = _milliwatts_to_watts((replies.get(ip) or {}).get("power"))
                if watts is None:
                    misses = self._power_misses.get(ip, 0) + 1
                    self._power_misses[ip] = misses
                    if misses >= POWER_ATTEMPTS:
                        self._no_power.add(ip)
                        self._power.pop(ip, None)
                    continue
                self._power_misses.pop(ip, None)
                self._power[ip] = (watts, now)

    def _power_watts(self, ip: str, info: dict):
        """The last metered draw for one bulb, in watts, or None."""
        watts = _pilot_watts(info)
        if watts is not None:
            return watts
        entry = self._power.get(ip)
        if entry is None:
            return None
        watts, at = entry
        if time.monotonic() - at > POWER_STALE:
            return None
        return watts

    # -- state ------------------------------------------------------------ #

    def light_rows(self) -> list:
        with self.lock:
            config = self.config
            zones = dict(zip([ip for ip, _ in enabled_lights(config)], effective_zones(config, self.core)))
            rows = []
            for ip, entry in config["lights"].items():
                info = self.live.get(ip) or {}
                rgb = self.core.pilot_rgb(info)
                rows.append(
                    {
                        "ip": ip,
                        "name": entry.get("name") or "",
                        "enabled": bool(entry.get("enabled", True)),
                        "range_order": entry.get("range_order", 0),
                        "zone": entry.get("zone") or "",
                        "effective_zone": zones.get(ip, "all"),
                        "model": info.get("model") or entry.get("model") or "",
                        "mac": info.get("mac") or entry.get("mac") or "",
                        "firmware": info.get("firmware") or entry.get("firmware") or "",
                        "online": ip in self.reachable if not self.demo else True,
                        "state": bool(info.get("state", False)),
                        "dimming": info.get("dimming"),
                        "temp": info.get("temp"),
                        "r": info.get("r"),
                        "g": info.get("g"),
                        "b": info.get("b"),
                        # A white bulb has no RGB values; the panel derives a
                        # warm swatch from `temp` instead of inventing a color.
                        "hex": self.core.rgb_to_hex(rgb) if rgb else None,
                        # Only Direct control shows this, and only when the
                        # firmware meters power; most bulbs do not.
                        "power": self._power_watts(ip, info),
                    }
                )
            rows.sort(key=lambda row: [int(part) for part in row["ip"].split(".")])
            return rows

    def lua_status(self) -> dict:
        installed, stale = self.core.lua_script_status()
        return {
            "installed": installed,
            "stale": stale,
            "path": str(self.core.installed_script_path()),
        }

    def meter(self) -> dict:
        """Live audio levels for the panel's signal timeline.

        The Lua state beats at 30 Hz in audio mode, so this is a cheap read of
        the newest fresh file instead of another mpv round trip. `ceiling` is
        the top of the profile's dB window and `window` its minimum width; the
        panel needs both to draw the light-drive curve in red without
        duplicating the profile table.
        """
        state = _fresh_state()
        audio = state.get("audio") if isinstance(state, dict) else None
        audio = audio if isinstance(audio, dict) else {}
        db = self.core.hot_db(audio.get("rms"), audio.get("peak"))

        def number(value):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None
            return value if math.isfinite(value) else None

        mode = self.config.get("react")
        profiles = self.core.REACTION_PROFILES.get(mode, {})
        profile = profiles.get(self.config.get("react_profile"), {})
        ceiling = profile.get("high", self.core.AUDIO_CEILING_DB)
        window = self.core.AUDIO_WINDOW_DB
        bands = audio.get("bands")
        bands = bands if isinstance(bands, (list, tuple)) else []
        return {
            "at": time.time(),
            "active": db is not None,
            "db": round(db, 1) if db is not None else None,
            "ceiling": number(ceiling),
            "window": number(window),
            "rms": number(audio.get("rms")),
            "peak": number(audio.get("peak")),
            "bands": [number(value) for value in bands[: self.core.MAX_BANDS]],
        }

    def _sync_stats(self, pid):
        """Newest live stats-<pid>.json for the running sync process."""
        if not isinstance(pid, int):
            return None
        try:
            paths = list(runtime_dir().glob("stats-*.json"))
        except OSError:
            return None
        now = time.time()
        newest = None
        for path in paths:
            data = read_json(path, None)
            if not isinstance(data, dict) or data.get("pid") != pid:
                continue
            at = data.get("at")
            if not isinstance(at, (int, float)) or now - at > 6.0:
                continue
            if newest is None or at > newest.get("at", 0):
                newest = data
        return newest

    def _mpv_pid(self, sync_pid, stats):
        """The mpv process that feeds the sync, or None when it cannot be told.

        The Lua script writes its own pid into the state file, which is the only
        link in attach mode. Launch mode also has mpv as a child of the sync,
        so an older installed script still works through the process tree.
        """
        pid = _fresh_state_pid()
        if pid:
            return pid
        if isinstance(sync_pid, int) and stats is not None:
            for child in _descendants(stats, [sync_pid]):
                if child == sync_pid:
                    continue
                argv0 = _read_cmdline(child).split(" ", 1)[0]
                if os.path.basename(argv0).startswith("mpv"):
                    return child
        return None

    def resources(self) -> dict:
        """Per-process CPU and RSS for mpv and the panel, plus WiZ UDP traffic.

        CPU is a share of the whole processor: 100 % means every logical core
        is busy, so two saturated cores on an eight-core machine read 25 %.
        Linux exposes all of this through /proc; elsewhere the function still
        returns a well-formed payload so the chart can say "unavailable".
        """
        session = self.session.snapshot()
        running = bool(session.get("running"))
        sync_pid = session.get("pid") if running else None
        if not isinstance(sync_pid, int):
            sync_pid = None
        stats = _proc_table()
        available = stats is not None
        now = time.monotonic()
        cores = os.cpu_count() or 1
        mpv_pid = self._mpv_pid(sync_pid, stats) if running else None

        cpu_wiz = cpu_mpv = None
        ram_wiz = ram_mpv = None
        processes = 0
        if stats is not None:
            roots = [os.getpid()]
            if sync_pid:
                roots.append(sync_pid)
            wiz = _descendants(stats, roots)
            mpv = _descendants(stats, [mpv_pid]) if mpv_pid else {}
            # In launch mode mpv is a child of the sync; never count it twice.
            wiz = {pid: info for pid, info in wiz.items() if pid not in mpv}
            page_size = _sysconf("SC_PAGE_SIZE", 4096)
            ram_wiz = round(
                sum(info[2] for info in wiz.values()) * page_size / (1024 * 1024), 1
            )
            if mpv:
                ram_mpv = round(
                    sum(info[2] for info in mpv.values()) * page_size / (1024 * 1024), 1
                )
            processes = len(wiz) + len(mpv)
            ticks_wiz = {pid: info[1] for pid, info in wiz.items()}
            ticks_mpv = {pid: info[1] for pid, info in mpv.items()}
            with self._res_lock:
                if self._res_prev and now - self._res_prev_time >= 0.4:
                    elapsed = now - self._res_prev_time
                    clock = _sysconf("SC_CLK_TCK", 100)

                    def share(ticks):
                        shared = ticks.keys() & self._res_prev.keys()
                        delta = sum(max(0, ticks[pid] - self._res_prev[pid]) for pid in shared)
                        return round(delta / clock / elapsed / cores * 100.0, 2)

                    cpu_wiz = share(ticks_wiz)
                    cpu_mpv = share(ticks_mpv) if ticks_mpv else None
                    self._res_cpu = {"wiz": cpu_wiz, "mpv": cpu_mpv}
                else:
                    cpu_wiz = self._res_cpu.get("wiz")
                    cpu_mpv = self._res_cpu.get("mpv") if ticks_mpv else None
                if not self._res_prev or now - self._res_prev_time >= 0.4:
                    self._res_prev = {**ticks_wiz, **ticks_mpv}
                    self._res_prev_time = now

        stats_file = self._sync_stats(sync_pid) if running else None
        # No session means no datagrams to measure, not a measured zero: the
        # chart shows a dash until the sync reports its first stats file. A
        # running dry-run sync still reports a real zero, and the panel labels
        # that case as "dry run".
        network_bps = None
        if stats_file is not None:
            tx_bps = stats_file.get("tx_bps")
            if isinstance(tx_bps, (int, float)) and not isinstance(tx_bps, bool):
                network_bps = round(float(tx_bps), 1)
        udp_kbps = (
            round(network_bps / 1024.0, 2)
            if isinstance(network_bps, (int, float))
            else None
        )

        def number(key):
            value = stats_file.get(key) if stats_file else None
            return value if isinstance(value, (int, float)) else None

        # The demo exists to show the whole panel working, but a Windows box
        # has no /proc and the Activity chart would stay flat. Feed it a small
        # deterministic waveform when the real process table is missing; any
        # platform that can measure still wins over this.
        if stats is None and self.demo:
            phase = time.monotonic()
            cpu_wiz = round(
                2.6 + 1.2 * math.sin(phase / 3.4) + 0.7 * math.sin(phase / 1.2), 2
            )
            ram_wiz = round(124 + 5 * math.sin(phase / 6.8), 1)
            processes = 1
            available = True

        return {
            "at": time.time(),
            "available": available,
            "cores": cores,
            "cpu": cpu_wiz,
            "ram_mb": ram_wiz,
            "cpu_wiz": cpu_wiz,
            "ram_wiz": ram_wiz,
            "cpu_mpv": cpu_mpv,
            "ram_mpv": ram_mpv,
            "mpv_pid": mpv_pid,
            "processes": processes,
            "network_bps": network_bps,
            "udp_kbps": udp_kbps,
            "network_ready": stats_file is not None,
            "capture_fps": number("capture_fps"),
            "capture_w": number("w"),
            "capture_h": number("h"),
            "video_w": number("vw"),
            "video_h": number("vh"),
            "capture": stats_file.get("capture") if stats_file else None,
        }

    def lux_status(self):
        """The optional bridge's latest reading, with its age.

        The panel is only a viewer here: the sync and the bridge own the file
        and the control loop. Returning None is the normal state without a
        sensor, not an error.
        """
        path = runtime_dir() / "lux.json"
        try:
            stat = path.stat()
        except OSError:
            return None
        value = self.core.read_lux(path, max_age=None)
        if value is None:
            return None
        age = max(0.0, time.time() - stat.st_mtime)
        return {
            "value": round(value, 1),
            "age": round(age, 1),
            "fresh": age <= self.core.LUX_STALE_SECONDS,
        }

    def _director_block(self):
        """Snapshot `director` block (S5a), or None.

        Live sync: the `director` block of the freshest stats-<pid>.json
        via _sync_stats (stale >6 s already reads as None there). Demo:
        the deterministic synthesis above, so the panel shows a mood
        without any sync. No sync and no demo: None. The key is not
        mandatory — older clients ignore it.
        """
        session = self.session.snapshot()
        pid = session.get("pid") if session.get("running") else None
        stats = self._sync_stats(pid) if isinstance(pid, int) else None
        block = stats.get("director") if isinstance(stats, dict) else None
        if isinstance(block, dict):
            return dict(block)
        if self.demo:
            return _demo_director_block()
        return None

    def snapshot(self) -> dict:
        with self.lock:
            config = json.loads(json.dumps(self.config))
            scenes = [
                {"name": name, "count": len(entries)}
                for name, entries in sorted(self.scenes.items())
            ]
        pairs = enabled_lights(config)
        eq_bands = config.get("react_eq") or self.core.normalize_eq_bands(
            None, config.get("react_eq_bands", self.core.DEFAULT_EQ_BANDS)
        )
        eq_colors = [
            self.core.rgb_to_hex(color)
            for color in self.core.normalize_band_colors(
                config.get("react_bands"), len(eq_bands)
            )
        ]
        lights = self.light_rows()
        mix, mix_error = self._read_mix()
        return {
            "version": self.core.VERSION,
            "demo": self.demo,
            "config": config,
            "lights": lights,
            "tracks": self._tracks(lights, mix),
            # The Session and the Device View read the clip name and the group
            # buses from here; ``tracks`` already carries the per-lamp state.
            "mix": {"clip": mix.get("clip"), "groups": mix["groups"]},
            "mix_error": mix_error,
            "zones": sorted(self.core.ZONE_NAMES),
            "layouts": ["auto", *self.core.LAYOUTS],
            "styles": list(self.core.STYLES),
            "style_details": {
                name: dict(values) for name, values in self.core.STYLES.items()
            },
            "reactions": [
                {
                    "id": key,
                    "group": details["group"],
                    "label": details["label"],
                    "hint": details["hint"],
                    "detail": details.get("detail", details["hint"]),
                    "audio": key in self.core.AUDIO_REACTIONS,
                    "profiles": [
                        {
                            "id": profile,
                            "label": self.core.PROFILE_LABELS[profile],
                            "hint": values.get("hint", ""),
                        }
                        for profile, values in self.core.REACTION_PROFILES.get(
                            key, {}
                        ).items()
                    ],
                }
                for key, details in self.core.REACTIONS.items()
            ],
            "bands": [
                {
                    "id": f"band-{index + 1}",
                    "label": self.core.format_freq(band["freq"]),
                    "color": color,
                    **band,
                }
                for index, (band, color) in enumerate(
                    zip(eq_bands, eq_colors)
                )
            ],
            "lamps": [
                {
                    "index": index,
                    "ip": ip,
                    "name": entry.get("name") or ip,
                }
                for index, (ip, entry) in enumerate(pairs)
            ],
            "eq_limits": {
                "min": self.core.MIN_BANDS,
                "max": self.core.MAX_BANDS,
                "freq_min": self.core.EQ_FREQ_MIN,
                "freq_max": self.core.EQ_FREQ_MAX,
                "gain": self.core.EQ_GAIN_LIMIT,
                "q_min": self.core.EQ_Q_MIN,
                "q_max": self.core.EQ_Q_MAX,
                "types": [
                    {"id": key, "label": self.core.EQ_TYPE_LABELS[key]}
                    for key in self.core.EQ_BAND_TYPES
                ],
                "slopes": list(self.core.EQ_SLOPES),
                "default_type": "bell",
                "default_slope": self.core.EQ_DEFAULT_SLOPE,
            },
            "auto_modes": [
                {
                    "id": key,
                    "label": label,
                    "hint": self.core.AUTO_HINTS.get(key, ""),
                }
                for key, label in self.core.AUTO_MODES.items()
            ],
            "color_modes": [
                {
                    "id": key,
                    "label": label,
                    "hint": self.core.AUDIO_COLOR_HINTS.get(key, ""),
                }
                for key, label in self.core.AUDIO_COLOR_MODES.items()
            ],
            "reaction_groups": [
                {
                    "id": group,
                    "label": group.capitalize(),
                }
                for group in self.core.REACTION_GROUPS
            ],
            "dynamics": [
                {"id": key, **values}
                for key, values in self.core.AUDIO_PRESETS.items()
            ],
            "scenes": scenes,
            "wiz_scenes": [
                {"id": scene_id, "name": name}
                for scene_id, name in sorted(self.core.WIZ_SCENES.items())
            ],
            "session": self.session.snapshot(),
            "director": self._director_block(),
            "lua": self.lua_status(),
            "lux": self.lux_status(),
            "scanned": self.scanned,
            "network": [
                f"{address}/{prefix}"
                for address, prefix in self.core.local_ipv4_networks()
            ],
            "crazy": self.crazy_status(),
            "resources": self.resources(),
            "config_path": str(config_path()),
            "config_display": display_path(config_path()),
        }

    # -- mix bus ---------------------------------------------------------- #

    def _read_mix(self):
        """Return (mix, error). A missing file is identity; a bad one is flagged.

        The panel never keeps half a mix: an invalid document falls back to
        identity here (and is reported) while the sync keeps its last valid
        copy, so the two never apply a partial bus.
        """
        if self.demo:
            return self._mix_memory or self.core.empty_mix(), None
        path = self.core.mix_path()
        try:
            stat = path.stat()
        except OSError:
            self._mix_cache = None
            self._mix_stamp = None
            self._mix_error = None
            return self.core.empty_mix(), None
        stamp = (stat.st_mtime_ns, stat.st_size)
        if stamp != self._mix_stamp:
            self._mix_stamp = stamp
            try:
                self._mix_cache = self.core.read_mix(path)
                self._mix_error = None
            except (OSError, ValueError) as exc:
                # Keep the last complete bus, matching MixBus's all-or-nothing
                # behaviour. A later panel write must not overwrite valid
                # state merely because a transient or corrupt document was
                # observed.
                self._mix_error = str(exc) or "invalid mix.json"
        return self._mix_cache or self.core.empty_mix(), self._mix_error

    def get_mix(self) -> dict:
        with self.lock:
            mix, error = self._read_mix()
        return {"mix": mix, "path": str(self.core.mix_path()), "error": error}

    def _group_map(self) -> dict:
        with self.lock:
            mapping = {}
            for name, ips in self.config["groups"].items():
                for ip in ips:
                    mapping[ip] = name
            return mapping

    def update_mix(self, patch: dict) -> dict:
        """Merge a partial mix, validate the whole document and write it.

        Only the fields the caller sends change, so a fader can post
        ``{"tracks": {ip: {"gain": 0.5}}}`` without clobbering a clip hold.
        """
        if not isinstance(patch, dict):
            raise ValueError("expected a JSON object")
        with self.lock:
            current, _error = self._read_mix()
            merged = json.loads(json.dumps(current))
            # A clip sent alongside holds labels every lamp it touches. Older
            # clients that only knew the global name keep working this way.
            applied_clip = None
            if patch.get("clip") is not None:
                applied_clip = self.core._normalize_clip(patch["clip"])["name"]
            raw_tracks = patch.get("tracks")
            if raw_tracks is not None:
                if not isinstance(raw_tracks, dict):
                    raise ValueError("tracks must be an object")
                for ip, entry in raw_tracks.items():
                    ip = self._known_ip(ip)
                    if ip not in self.config["lights"]:
                        raise ValueError("light is not configured")
                    if entry is None:
                        merged["tracks"].pop(ip, None)
                        continue
                    if not isinstance(entry, dict):
                        raise ValueError("each track must be an object")
                    target = merged["tracks"].setdefault(ip, {})
                    for field in ("gain", "hue", "sat", "hold", "clip", "mute", "solo"):
                        if field in entry:
                            target[field] = entry[field]
                    if "hold" in entry:
                        if entry["hold"] is None:
                            # The reference only exists while the lamp is held.
                            target["clip"] = None
                        elif "clip" not in entry and applied_clip:
                            target["clip"] = applied_clip
            raw_groups = patch.get("groups")
            if raw_groups is not None:
                if not isinstance(raw_groups, dict):
                    raise ValueError("groups must be an object")
                for name, entry in raw_groups.items():
                    name = str(name)
                    if name not in self.config["groups"]:
                        raise ValueError("unknown group")
                    if entry is None:
                        merged["groups"].pop(name, None)
                        continue
                    if not isinstance(entry, dict):
                        raise ValueError("each group must be an object")
                    target = merged["groups"].setdefault(name, {})
                    for field in ("gain", "hue", "sat", "mute", "solo"):
                        if field in entry:
                            target[field] = entry[field]
                    if "dyn" in entry:
                        # Stage 6.1: per-group Dynamics. null returns the
                        # group to inheriting the global configuration.
                        if entry["dyn"] is None:
                            target.pop("dyn", None)
                        else:
                            target["dyn"] = entry["dyn"]
                    if "eq" in entry:
                        # Stage 6.2 (Tier P): per-group EQ gains. null
                        # returns the group to inheriting the global curve.
                        # Orphan band keys are preserved verbatim here; the
                        # backend normalizer keeps structurally valid
                        # overrides (panel pruning arrives with the 6.2c UI).
                        if entry["eq"] is None:
                            target.pop("eq", None)
                        else:
                            target["eq"] = entry["eq"]
            if "master" in patch:
                entry = patch["master"]
                if not isinstance(entry, dict):
                    raise ValueError("master must be an object")
                target = merged.setdefault("master", {})
                for field in ("gain", "mute"):
                    if field in entry:
                        target[field] = entry[field]
            if "clip" in patch:
                merged.pop("clip", None)
            # The panel config owns membership, so every write stamps it and
            # keeps one entry per configured lamp: a group fader must reach
            # lamps whose track was never touched.
            membership = self._group_map()
            merged["tracks"] = {
                ip: merged["tracks"].get(ip, {}) for ip in self.config["lights"]
            }
            for ip, entry in merged["tracks"].items():
                entry["group"] = membership.get(ip)
            merged["groups"] = {
                name: merged["groups"].get(name, {}) for name in self.config["groups"]
            }
            # normalize_mix enforces the invariant (no clip without a hold)
            # and derives the global summary from the per-track references.
            merged = self.core.normalize_mix(merged)
            if self.demo:
                self._mix_memory = merged
            else:
                write_json(self.core.mix_path(), merged)
                self._mix_stamp = None
        return self.get_mix()

    def _tracks(self, lights, mix) -> list:
        membership = self._group_map()
        tracks = []
        for row in lights:
            ip = row["ip"]
            entry = mix["tracks"].get(ip) or {}
            tracks.append(
                {
                    "ip": ip,
                    "name": row["name"] or ip,
                    "group": membership.get(ip),
                    "zone": row["zone"] or row["effective_zone"],
                    "enabled": row["enabled"],
                    "online": row["online"],
                    "level": int(round(float(entry.get("gain", 1.0)) * 100)),
                    "on": row["state"],
                    "mute": bool(entry.get("mute")),
                    "solo": bool(entry.get("solo")),
                    "hold": entry.get("hold"),
                    "clip": entry.get("clip"),
                    "color": row["hex"],
                    "dimming": row["dimming"],
                    "scene": (self.live.get(ip) or {}).get("sceneId"),
                }
            )
        return tracks

    def _stamp_mix_groups(self, rename=None) -> None:
        """Keep the bus metadata in step when group membership changes.

        The engine resolves a group bus through ``tracks[ip].group``, so a
        reassignment or a rename has to reach the file even when no fader
        moved. A missing file stays missing: identity is the same either way.
        """
        if self.demo:
            if self._mix_memory is None:
                return
        elif not self.core.mix_path().exists():
            return
        patch = {}
        if rename:
            old, new = rename
            if old and old != new:
                mix, _error = self._read_mix()
                if old in mix["groups"]:
                    patch["groups"] = {new: mix["groups"][old]}
        self.update_mix(patch)

    # -- mutations -------------------------------------------------------- #

    def _persist(self) -> None:
        if not self.demo:
            self.config = save_config(self.config, self.core)

    def update_config(self, patch: dict) -> dict:
        if not isinstance(patch, dict):
            raise ValueError("expected a JSON object")
        with self.lock:
            merged = json.loads(json.dumps(self.config))
            for key in CONFIG_KEYS:
                if key in patch:
                    merged[key] = patch[key]
            if isinstance(patch.get("lights"), dict):
                for ip, entry in patch["lights"].items():
                    if ip in merged["lights"] and isinstance(entry, dict):
                        for field in ("name", "enabled", "zone"):
                            if field in entry:
                                merged["lights"][ip][field] = entry[field]
            self.config = normalize_config(merged, self.core)
            if (
                "react_color_range" not in patch
                and ("react_color_a" in patch or "react_color_b" in patch)
            ):
                # The v1.13 panel edits the range palette as two colours;
                # rebuild the eight-stop gradient from the merged pair so
                # its Low/High row keeps driving range mode.
                first = self.core.hex_to_rgb(self.config["react_color_a"])
                second = self.core.hex_to_rgb(self.config["react_color_b"])
                stops = self.core.AUDIO_COLOR_RANGE_STOPS
                self.config["react_color_range"] = [
                    self.core.rgb_to_hex(
                        self.core.blend_oklab(
                            first, second, index / (stops - 1)
                        )
                    )
                    for index in range(stops)
                ]
            if self.demo:
                self.config["dry_run"] = True
            self._persist()
        if "groups" in patch:
            self._stamp_mix_groups()
        if self.session.running() and (
            "lights" in patch
            or any(k in patch for k in CONFIG_KEYS if k not in ("groups", "colors"))
        ):
            self.restart()
        return self.snapshot()

    def set_light(self, ip: str, fields: dict) -> dict:
        with self.lock:
            if ip not in self.config["lights"]:
                raise ValueError("unknown light")
            for field in ("name", "enabled", "zone"):
                if field in fields:
                    self.config["lights"][ip][field] = fields[field]
            self._persist()
        if self.session.running():
            self.restart()
        return self.snapshot()

    def reorder_range(self, order) -> dict:
        """Persist the complete range order without changing normal light order."""
        if not isinstance(order, list):
            raise ValueError("range order must be a list")
        if any(not isinstance(ip, str) for ip in order):
            raise ValueError("range order must contain bulb IP strings")
        with self.lock:
            known = set(self.config["lights"])
            if len(order) != len(known) or set(order) != known:
                raise ValueError("range order must contain every known bulb once")
            for index, ip in enumerate(order):
                self.config["lights"][ip]["range_order"] = index
            self._persist()
        if self.session.running():
            self.restart()
        return self.snapshot()

    def delete_light(self, ip: str) -> dict:
        """Forget one bulb: remove the row and any group membership.

        This only edits `lights.json`; the bulb itself keeps its current
        colour. A later **Scan network** adds a reachable bulb back, so
        deleting is for stale addresses and duplicates, while the inclusion
        switch is the way to keep a bulb out of the sync.
        """
        ip = str(ip or "").strip()
        with self.lock:
            if ip not in self.config["lights"]:
                raise ValueError("unknown light")
            entry = self.config["lights"].pop(ip)
            groups = {}
            for name, members in self.config["groups"].items():
                keep = [member for member in members if member != ip]
                if keep:
                    groups[name] = keep
            self.config["groups"] = groups
            self._prune_group_meta()
            self.live.pop(ip, None)
            self.reachable.discard(ip)
            self._power.pop(ip, None)
            self._no_power.discard(ip)
            self._power_misses.pop(ip, None)
            self._persist()
        self._stamp_mix_groups()
        label = entry.get("name") or ip
        self.session.write_log(f"forgot light {label} ({ip})")
        if self.session.running():
            self.restart()
        return self.snapshot()

    def _prune_group_meta(self) -> None:
        """Keep colour/dim maps aligned with the groups that still exist."""
        groups = self.config.get("groups") or {}
        self.config["group_colors"] = {
            name: color
            for name, color in (self.config.get("group_colors") or {}).items()
            if name in groups
        }
        self.config["group_dims"] = {
            name: dim
            for name, dim in (self.config.get("group_dims") or {}).items()
            if name in groups
        }

    def set_group(self, payload: dict) -> dict:
        """Create, rename, update or delete a mixer group.

        Groups only steer direct control and the mixer, so changing one never
        restarts the sync. A rename is one request: `previous` names the old
        key. Colour and dim travel with the name.
        """
        if not isinstance(payload, dict):
            raise ValueError("expected a JSON object")
        name = "".join(
            ch for ch in str(payload.get("name") or "") if ch.isprintable()
        ).strip()[:40]
        if not name:
            raise ValueError("give the group a name")
        previous = "".join(
            ch for ch in str(payload.get("previous") or "") if ch.isprintable()
        ).strip()[:40]
        with self.lock:
            groups = json.loads(json.dumps(self.config["groups"]))
            colors = json.loads(json.dumps(self.config.get("group_colors") or {}))
            dims = json.loads(json.dumps(self.config.get("group_dims") or {}))
            if payload.get("delete"):
                if name not in groups:
                    raise ValueError("unknown group")
                groups.pop(name, None)
                colors.pop(name, None)
                dims.pop(name, None)
            else:
                # Colour and dim can travel alone for an existing group; only
                # a create or a membership change has to send `ips`.
                has_ips = "ips" in payload
                if has_ips:
                    raw_ips = payload.get("ips")
                    if not isinstance(raw_ips, list):
                        raise ValueError("ips must be a list")
                    members = []
                    for ip in raw_ips:
                        ip = str(ip).strip()
                        if ip in self.config["lights"] and ip not in members:
                            members.append(ip)
                    if not members:
                        raise ValueError("a group needs at least one light")
                else:
                    source = previous if previous in groups else name
                    members = list(groups.get(source) or [])
                    if not members:
                        raise ValueError("a group needs at least one light")
                # A bulb belongs to one group: saving it here moves it out of
                # any other group. A group left empty is dropped with its
                # colour and dim.
                for other in list(groups):
                    if other in (name, previous):
                        continue
                    groups[other] = [
                        member for member in groups[other] if member not in members
                    ]
                    if not groups[other]:
                        groups.pop(other)
                        colors.pop(other, None)
                        dims.pop(other, None)
                if previous and previous != name:
                    groups.pop(previous, None)
                    if previous in colors:
                        colors[name] = colors.pop(previous)
                    if previous in dims:
                        dims[name] = dims.pop(previous)
                groups[name] = members
                raw_color = payload.get("color")
                if raw_color is not None:
                    color = str(raw_color).strip().lower()
                    if not re.fullmatch(r"#[0-9a-f]{6}", color):
                        raise ValueError("use a hex colour like #ff8800")
                    colors[name] = color
                elif name not in colors:
                    palette = self.core.GROUP_COLOR_PALETTE
                    colors[name] = palette[len(colors) % len(palette)]
                if payload.get("dim") is not None:
                    try:
                        dims[name] = max(0, min(100, int(payload["dim"])))
                    except (TypeError, ValueError):
                        raise ValueError("dim must be a number between 0 and 100")
                elif name not in dims:
                    dims[name] = 100
            self.config["groups"] = groups
            self.config["group_colors"] = colors
            self.config["group_dims"] = dims
            self._persist()
        self._stamp_mix_groups((previous, name))
        return self.snapshot()

    def assign_light_group(self, payload: dict) -> dict:
        """Move one bulb into a group, or out of every group.

        A bulb belongs to one group, so the move is one request: the bulb is
        removed from any other group and added to the target. Groups left
        without members are dropped with their colour and dim.
        """
        if not isinstance(payload, dict):
            raise ValueError("expected a JSON object")
        ip = str(payload.get("ip") or "").strip()
        name = "".join(
            ch for ch in str(payload.get("group") or "") if ch.isprintable()
        ).strip()[:40]
        with self.lock:
            if ip not in self.config["lights"]:
                raise ValueError("unknown light")
            groups = json.loads(json.dumps(self.config["groups"]))
            colors = json.loads(json.dumps(self.config.get("group_colors") or {}))
            dims = json.loads(json.dumps(self.config.get("group_dims") or {}))
            if name and name not in groups:
                raise ValueError("unknown group")
            for group_name in list(groups):
                if group_name == name:
                    continue
                if ip in groups[group_name]:
                    groups[group_name] = [
                        member for member in groups[group_name] if member != ip
                    ]
                    if not groups[group_name]:
                        groups.pop(group_name)
                        colors.pop(group_name, None)
                        dims.pop(group_name, None)
            if name and ip not in groups[name]:
                groups[name].append(ip)
            self.config["groups"] = groups
            self.config["group_colors"] = colors
            self.config["group_dims"] = dims
            self._persist()
        self._stamp_mix_groups()
        return self.snapshot()

    def save_color(self, payload: dict) -> dict:
        """Add or remove a saved color without touching the running sync."""
        if not isinstance(payload, dict):
            raise ValueError("expected a JSON object")
        value = str(payload.get("hex") or "").strip().lower()
        if not re.fullmatch(r"#[0-9a-f]{6}", value):
            raise ValueError("use a hex color like #ff8800")
        try:
            brightness = max(10, min(100, int(payload.get("brightness", 100))))
        except (TypeError, ValueError):
            raise ValueError("brightness must be a number between 10 and 100")
        with self.lock:
            colors = [dict(color) for color in self.config["colors"]]
            if payload.get("remove"):
                colors = [color for color in colors if color["hex"] != value]
            else:
                match = next((color for color in colors if color["hex"] == value), None)
                if match is not None:
                    match["brightness"] = brightness
                else:
                    colors.append({"hex": value, "brightness": brightness})
                    colors = colors[-12:]
            self.config["colors"] = colors
            self._persist()
        return self.snapshot()

    def restart(self) -> None:
        was_running = self.session.running()
        self.session.stop()
        if was_running:
            self.start()

    def start(self, argv=None) -> dict:
        self._cancel_crazy()
        with self.lock:
            config = json.loads(json.dumps(self.config))
        if argv is None:
            argv, _ips, _zones = build_command(config, self.core, demo=self.demo)
        self.session.start(argv)
        return self.snapshot()

    def stop(self) -> dict:
        self.session.stop()
        return self.snapshot()

    # -- direct control --------------------------------------------------- #

    def _target_ips(self, target: str):
        target = str(target or "all")
        with self.lock:
            if target.startswith("group:"):
                name = target[len("group:"):]
                ips = list(self.config["groups"].get(name, []))
                if not ips:
                    raise ValueError("unknown group")
                return ips
            if target in ("all", "enabled"):
                pairs = enabled_lights(self.config) if target == "enabled" else None
                if pairs is not None:
                    return [ip for ip, _ in pairs]
                ips = list(self.config["lights"])
                ips.extend(ip for ip in self.live if ip not in self.config["lights"])
                return ips
            return [self._known_ip(target)]

    def _apply_live(self, ip: str, params: dict, power=None) -> None:
        with self.lock:
            info = self.live.setdefault(ip, {})
            if power is False:
                info["state"] = False
                return
            if "r" in params:
                info["r"] = params["r"]
                info["g"] = params.get("g", 0)
                info["b"] = params.get("b", 0)
                info.pop("temp", None)
            if "temp" in params:
                info["temp"] = params["temp"]
                for channel in ("r", "g", "b"):
                    info.pop(channel, None)
            if "dimming" in params:
                info["dimming"] = params["dimming"]
            if "sceneId" in params:
                info["sceneId"] = params["sceneId"]
                if "speed" in params:
                    info["speed"] = params["speed"]
            if params or power is True:
                info["state"] = True

    def _unreachable_note(self, ips) -> str:
        networks = self.core.local_ipv4_networks()
        where = (
            ", ".join(f"{address}/{prefix}" for address, prefix in networks)
            or "no active IPv4 network"
        )
        return (
            f"No reply from {', '.join(ips)}. This computer is on {where}; "
            "check that the bulb is powered and on the same Wi-Fi/VLAN."
        )

    # -- crazy mode ------------------------------------------------------- #

    def crazy_status(self) -> dict:
        thread = self._crazy_thread
        active = (
            thread is not None
            and thread.is_alive()
            and self._crazy_until > time.time()
        )
        return {
            "active": active,
            "remaining": round(max(0.0, self._crazy_until - time.time()), 1)
            if active
            else 0.0,
            "target": self._crazy_target,
            "max_hz": CRAZY_MAX_HZ,
        }

    def _cancel_crazy(self) -> None:
        with self.lock:
            stop = self._crazy_stop
            self._crazy_until = 0.0
        if stop is not None:
            stop.set()

    def stop_crazy(self) -> dict:
        self._cancel_crazy()
        return self.snapshot()

    def start_crazy(self, target: str = "all", seconds=CRAZY_SECONDS, hz=CRAZY_HZ) -> dict:
        """Stream a rainbow and a brightness sweep, then restore the bulbs."""
        resume = False
        if self.session.running():
            # Attach mode can be paused and resumed without losing the movie.
            # Launch mode owns mpv, so stopping it would close the player.
            if self.session.mode == "attach":
                self.session.stop()
                resume = True
            else:
                raise ValueError("stop the player first — crazy mode needs the bulbs")
        ips = self._target_ips(target)
        if not ips:
            raise ValueError("no lights available")
        restore = {}
        if not self.demo:
            # One short getPilot pass, then put the bulbs back after the burst.
            probes = self.core.query_lights(ips, "getPilot", timeout=0.45)
            restore = {
                ip: params
                for ip, info in probes.items()
                if (params := restore_params(info))
            }
        seconds = max(2.0, min(30.0, float(seconds)))
        # Cap the rate: above ~20 updates/s the bulb radio starts losing
        # packets, which looks like stutter rather than more speed.
        hz = max(1.0, min(CRAZY_MAX_HZ, float(hz)))
        self._cancel_crazy()
        stop = threading.Event()
        thread = threading.Thread(
            target=self._crazy_loop,
            args=(ips, seconds, hz, stop, restore),
            name="wiz-crazy",
            daemon=True,
        )
        with self.lock:
            self._crazy_stop = stop
            self._crazy_thread = thread
            self._crazy_target = str(target)
            self._crazy_until = time.time() + seconds
            self._crazy_restore = restore
            self._crazy_resume = resume
        thread.start()
        return self.snapshot()

    def _crazy_loop(self, ips, seconds, hz, stop, restore=None) -> None:
        sender = self.core.WizSender(
            dry_run=self.demo,
            white_leds=bool(self.config.get("white_leds")),
        )
        started = time.monotonic()
        step = 0
        try:
            while not stop.is_set():
                elapsed = time.monotonic() - started
                if elapsed >= seconds:
                    break
                for index, ip in enumerate(ips):
                    params = crazy_frame(elapsed, seconds, index)
                    if step == 0:
                        params["state"] = True
                    sender.set_pilot(ip, params)
                step += 1
                stop.wait(1.0 / hz)
            if not stop.is_set():
                # Never leave a bulb at the dim end of the sweep if the state
                # snapshot was unavailable.
                for ip in ips:
                    sender.set_pilot(ip, {"r": 255, "g": 190, "b": 17, "dimming": 100})
        finally:
            for ip, params in (restore or {}).items():
                sender.set_pilot(ip, params)
            sender.close()
            resume = False
            with self.lock:
                if self._crazy_stop is stop:
                    self._crazy_thread = None
                    self._crazy_until = 0.0
                    self._crazy_restore = {}
                    resume = self._crazy_resume
                    self._crazy_resume = False
            if resume and not self._closing:
                try:
                    self.start()
                except (ValueError, OSError) as exc:
                    self.session.write_log(f"crazy: could not resume the sync: {exc}")

    def crazy(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("expected a JSON object")
        if payload.get("stop") or self.crazy_status()["active"]:
            return self.stop_crazy()
        return self.start_crazy(str(payload.get("target") or "all"))

    def control(self, target: str, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("expected a JSON object")
        ips = self._target_ips(target)
        if not ips:
            raise ValueError("no lights available")

        params = {}
        if payload.get("hex"):
            r, g, b = self.core.hex_to_rgb(payload["hex"])
            params.update({"r": r, "g": g, "b": b})
        if payload.get("temp") is not None:
            if "r" in params:
                raise ValueError("choose a color or a white temperature, not both")
            params["temp"] = max(2200, min(6500, int(payload["temp"])))
        if payload.get("brightness") is not None:
            params["dimming"] = max(10, min(100, int(payload["brightness"])))
        if payload.get("scene") is not None:
            scene_id = int(payload["scene"])
            if not 1 <= scene_id <= 999:
                raise ValueError("scene id out of range")
            params["sceneId"] = scene_id
            if payload.get("speed") is not None:
                params["speed"] = max(20, min(200, int(payload["speed"])))
        if payload.get("speed") is not None and "sceneId" not in params:
            raise ValueError("pick a scene before setting its speed")

        power = payload.get("power")
        if power is not None and not isinstance(power, bool):
            raise ValueError("power must be true or false")
        if power is False and params:
            raise ValueError("turn off cannot be combined with color or brightness")
        if not params and power is None:
            raise ValueError("nothing to change")

        commands = []
        white_leds = bool(self.config.get("white_leds"))
        for ip in ips:
            if power is False:
                commands.append((ip, "setState", {"state": False}))
                continue
            if params:
                outgoing = dict(params)
                if power is True:
                    outgoing["state"] = True
                if white_leds:
                    outgoing = self.core.white_led_params(outgoing)
                commands.append((ip, "setPilot", outgoing))
            else:
                commands.append((ip, "setState", {"state": True}))

        if self.demo:
            for ip, method, outgoing in commands:
                print(f"{ip} {method} {outgoing}", flush=True)
            acked = {ip for ip, _method, _params in commands}
        else:
            acked = set(self.core.send_commands(commands, timeout=0.9))
            silent = [ip for ip, _method, _params in commands if ip not in acked]
            if silent:
                # Not every firmware acknowledges a write. A getPilot reply
                # still proves the bulb is reachable and the packet left here.
                probes = self.core.query_lights(silent, "getPilot", timeout=0.8)
                with self.lock:
                    for ip, info in probes.items():
                        if isinstance(info, dict):
                            self.live.setdefault(ip, {}).update(info)
                acked |= set(probes)

        with self.lock:
            for ip, _method, outgoing in commands:
                if ip not in acked:
                    self.reachable.discard(ip)
                    continue
                self.reachable.add(ip)
                if outgoing.get("state") is False and len(outgoing) == 1:
                    self._apply_live(ip, {}, power=False)
                else:
                    self._apply_live(ip, params, power=power)

        missing = [ip for ip, _method, _params in commands if ip not in acked]
        snapshot = self.snapshot()
        if missing:
            snapshot["warning"] = self._unreachable_note(missing)
        return snapshot

    def _scene_from_live(self):
        """Capture the colour the bulbs are actually showing (WYSIWYG).

        The hold and the track/group shaper run before the capture, so a scene
        saved while a clip plays stores the visible RGB and dimming. The mix is
        only read here: capturing never releases or rewrites a hold.
        """
        entries = {}
        with self.lock:
            mix, _error = self._read_mix()
            membership = self._group_map()
            for ip in self.config["lights"]:
                info = self.live.get(ip)
                if not info:
                    continue
                track = mix["tracks"].get(ip) or {}
                bus = mix["groups"].get(membership.get(ip) or "") or {}
                hold = track.get("hold") or {}
                params = {}
                silenced = bool(mix["master"].get("mute")) or self.core.mix_silenced(
                    track, bus, mix["tracks"], mix["groups"]
                )
                if silenced or hold.get("off"):
                    params = {"state": False}
                elif "state" in info:
                    params["state"] = bool(info["state"])
                if silenced or hold.get("off"):
                    pass
                elif info.get("sceneId") is not None and not hold:
                    params["sceneId"] = int(info["sceneId"])
                    if info.get("speed") is not None:
                        params["speed"] = max(20, min(200, int(info["speed"])))
                    if info.get("dimming") is not None:
                        params["dimming"] = max(10, min(100, int(info["dimming"])))
                else:
                    if hold:
                        # Recompute from the hold so a capture is correct even
                        # before the next poll refreshes the live reading.
                        rgb, dimming, _silent = self.core.apply_mix(
                            tuple(hold["rgb"]),
                            float(hold["dim"]),
                            track,
                            bus,
                            mix["master"],
                        )
                    else:
                        # The live reading already carries the track and bus
                        # shaper; applying them again would compound them.
                        rgb = self.core.pilot_rgb(info)
                        dimming = float(info.get("dimming") or 100)
                    if rgb:
                        for channel, value in zip(("r", "g", "b"), rgb):
                            params[channel] = max(0, min(255, int(round(value))))
                        params["dimming"] = max(10, min(100, int(round(dimming))))
                    elif info.get("temp") is not None:
                        params["temp"] = max(2200, min(6500, int(info["temp"])))
                        if info.get("dimming") is not None:
                            params["dimming"] = max(
                                10, min(100, int(info["dimming"]))
                            )
                    elif info.get("dimming") is not None:
                        params["dimming"] = max(10, min(100, int(info["dimming"])))
                if len(params) > 1 or params.get("state") is False:
                    entries[ip] = params
        return entries

    def save_scene(self, name: str) -> dict:
        name = "".join(ch for ch in str(name or "") if ch.isprintable()).strip()[:40]
        if not name:
            raise ValueError("give the scene a name")
        entries = self._scene_from_live()
        if not entries:
            raise ValueError("no live lights to save")
        with self.lock:
            self.scenes[name] = entries
            if not self.demo:
                self.scenes = save_scenes(self.scenes)
        return self.snapshot()

    def apply_scene(self, name: str, target: str = "all") -> dict:
        with self.lock:
            entries = self.scenes.get(str(name))
            if not entries:
                raise ValueError("unknown scene")
            entries = json.loads(json.dumps(entries))
            target = str(target or "all")
            if target.startswith("group:"):
                group_name = target[len("group:"):]
                members = set(self.config["groups"].get(group_name, []))
                if not members:
                    raise ValueError("unknown group")
                entries = {
                    ip: params
                    for ip, params in entries.items()
                    if ip in members
                }
                if not entries:
                    raise ValueError("no saved colours for that group")
            elif target == "enabled":
                enabled = {ip for ip, _ in enabled_lights(self.config)}
                entries = {
                    ip: params
                    for ip, params in entries.items()
                    if ip in enabled
                }
                if not entries:
                    raise ValueError("no saved colours for the enabled lights")
            elif target != "all":
                ip = self._known_ip(target)
                if ip not in entries:
                    raise ValueError("that scene has no saved colour for this light")
                entries = {ip: entries[ip]}
            known = set(self.config["lights"]) | set(self.live)
            entries = {
                ip: params for ip, params in entries.items() if ip in known
            }
            if not entries:
                raise ValueError("no saved colours for those lights")
            white_leds = bool(self.config.get("white_leds"))
        # The v1.13 panel applies scenes directly, even while the sync runs;
        # mix-bus clip holds stay available through /api/mix.
        sender = self.core.WizSender(dry_run=self.demo, white_leds=white_leds)
        try:
            for ip, params in entries.items():
                if params.get("state") is False:
                    sender.set_power(ip, False)
                    self._apply_live(ip, {}, power=False)
                else:
                    sender.set_pilot(ip, dict(params))
                    self._apply_live(ip, params)
        finally:
            sender.close()
        self._release_holds(list(entries))
        return self.snapshot()

    def _release_holds(self, ips) -> None:
        """A scene played directly replaces the clip held on those lamps.

        Without this a hold left over from an earlier clip would come back the
        next time the sync starts, silently overriding what the user just set.
        """
        mix, _error = self._read_mix()
        with self.lock:
            configured = set(self.config["lights"])
        held = [
            ip
            for ip in ips
            if ip in configured and (mix["tracks"].get(ip) or {}).get("hold")
        ]
        if not held:
            return
        # Clearing the last hold also clears the clip name in update_mix.
        self.update_mix({"tracks": {ip: {"hold": None} for ip in held}})

    def _hold_scene(self, name: str, entries: dict) -> dict:
        """Turn a scene into per-lamp holds the running sync will respect.

        All or nothing: if any targeted lamp cannot be expressed as an RGB
        hold, the clip is refused instead of playing a partial look.
        """
        with self.lock:
            configured = set(self.config["lights"])
        # The sync only drives configured lamps, so a hold on anything else
        # would sit in the bus without a consumer.
        entries = {
            ip: params for ip, params in entries.items() if ip in configured
        }
        if not entries:
            raise ValueError("that scene has no colours the shaper can hold")
        if any("sceneId" in params for params in entries.values()):
            raise ValueError("native WiZ scene: stop the sync to play it")
        for params in entries.values():
            if params.get("state") is False:
                continue
            if all(channel in params for channel in ("r", "g", "b")):
                continue
            if "temp" in params:
                raise ValueError(
                    "white-temperature scene: the shaper holds RGB colours "
                    "only; stop the sync to play it"
                )
            raise ValueError(
                "that scene has no colour the shaper can hold; "
                "stop the sync to play it"
            )
        tracks = {}
        for ip, params in entries.items():
            if params.get("state") is False:
                tracks[ip] = {"hold": {"off": True}, "clip": name}
                continue
            dim = int(params.get("dimming") or 100)
            tracks[ip] = {
                "hold": {
                    "rgb": [int(params["r"]), int(params["g"]), int(params["b"])],
                    "dim": max(10, min(100, dim)),
                },
                "clip": name,
            }
        self.update_mix({"tracks": tracks})
        return self.snapshot()

    def delete_scene(self, name: str) -> dict:
        with self.lock:
            if str(name) not in self.scenes:
                raise ValueError("unknown scene")
            self.scenes.pop(str(name), None)
            if not self.demo:
                self.scenes = save_scenes(self.scenes)
        return self.snapshot()

    def _known_ip(self, ip: str) -> str:
        """Only allow actions on bulbs this panel knows about."""
        ip = str(ip or "").strip()
        with self.lock:
            if ip not in self.config["lights"] and ip not in self.live:
                raise ValueError("unknown light")
        if not _IP_RE.match(ip):
            raise ValueError("invalid light address")
        return ip

    def identify(self, ip: str) -> None:
        ip = self._known_ip(ip)
        if self.demo:
            self.session.write_log(f"demo: identify {ip}")
            return
        info = dict(self.live.get(ip) or {})
        sender = self.core.WizSender(
            white_leds=bool(self.config.get("white_leds")),
        )
        try:
            sender.set_temp(ip, 4000, 100)
            time.sleep(0.45)
            state = bool(info.get("state", True))
            if state:
                if info.get("temp"):
                    sender.set_temp(ip, int(info["temp"]), int(info.get("dimming") or 100))
                elif all(channel in info for channel in ("r", "g", "b")):
                    sender.set_color(
                        ip,
                        (info["r"], info["g"], info["b"]),
                        int(info.get("dimming") or 100),
                    )
            else:
                sender.set_power(ip, False)
        finally:
            sender.close()

    def set_power(self, ip: str, on: bool) -> dict:
        return self.control(ip, {"power": bool(on)})

    def install_script(self) -> str:
        import contextlib
        import io

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
            code = self.core.install_lua_script(True)
        text = buffer.getvalue().strip() or f"exit code {code}"
        self.session.write_log(text)
        return text


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/fonts/Merriweather-Bold.ttf": ("fonts/Merriweather-Bold.ttf", "font/ttf"),
}


class Handler(BaseHTTPRequestHandler):
    panel: Panel = None  # set by make_server
    server_version = f"wiz-ambilight/{getattr(sys.modules.get('mpv_ambilight'), 'VERSION', '?')}"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        port = self.panel.port
        return host in {
            f"127.0.0.1:{port}",
            f"localhost:{port}",
            f"[::1]:{port}",
            "127.0.0.1",
            "localhost",
            "[::1]",
        }

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True  # non-browser clients still need the token
        allowed = {
            f"http://127.0.0.1:{self.panel.port}",
            f"http://localhost:{self.panel.port}",
        }
        return origin in allowed

    def _token_ok(self) -> bool:
        supplied = self.headers.get("X-Wiz-Token") or ""
        return secrets.compare_digest(supplied, self.panel.token)

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; "
            "font-src 'self'; img-src 'self' data:; connect-src 'self'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload, status: int = 200) -> None:
        body = json.dumps(payload).encode()
        self._send(status, body, "application/json")

    def _error(self, message: str, status: int = 400) -> None:
        self._json({"error": message}, status)

    def do_GET(self):
        if not self._host_ok():
            self._error("bad host", 403)
            return
        path = urlparse(self.path).path
        if path == "/api/state":
            self.panel.maybe_scan()
            self.panel.maybe_power()
            self._json(self.panel.snapshot())
            return
        if path == "/api/meter":
            self._json(self.panel.meter())
            return
        if path == "/api/mix":
            self._json(self.panel.get_mix())
            return
        target = STATIC_FILES.get(path)
        if target is None:
            self._error("not found", 404)
            return
        name, ctype = target
        try:
            body = (WEB_DIR / name).read_bytes()
        except OSError:
            self._error("missing web asset", 500)
            return
        if name == "index.html":
            body = body.replace(b"__WIZ_TOKEN__", self.panel.token.encode())
        self._send(200, body, ctype)

    def do_POST(self):
        if not self._host_ok():
            self._error("bad host", 403)
            return
        if not self._origin_ok():
            self._error("bad origin", 403)
            return
        if not self._token_ok():
            self._error("invalid token", 403)
            return
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            self._error("expected application/json", 415)
            return
        path = urlparse(self.path).path
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 65536:
            self._error("payload too large", 413)
            return
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._error("invalid JSON")
            return

        try:
            if path == "/api/config":
                self._json(self.panel.update_config(payload))
            elif path == "/api/mix":
                self._json(self.panel.update_mix(payload))
            elif path == "/api/light":
                self._json(
                    self.panel.set_light(str(payload.get("ip") or ""), payload)
                )
            elif path == "/api/range-order":
                self._json(self.panel.reorder_range(payload.get("order")))
            elif path == "/api/light/delete":
                self._json(self.panel.delete_light(str(payload.get("ip") or "")))
            elif path == "/api/group":
                self._json(self.panel.set_group(payload))
            elif path == "/api/group/assign":
                self._json(self.panel.assign_light_group(payload))
            elif path == "/api/color":
                self._json(self.panel.save_color(payload))
            elif path == "/api/scan":
                count = self.panel.scan()
                snapshot = self.panel.snapshot()
                silent = [
                    row["ip"]
                    for row in snapshot["lights"]
                    if not row["online"] and row["enabled"]
                ]
                if silent:
                    snapshot["warning"] = self.panel._unreachable_note(silent)
                self._json({"found": count, **snapshot})
            elif path == "/api/start":
                self._json(self.panel.start())
            elif path == "/api/stop":
                self._json(self.panel.stop())
            elif path == "/api/control":
                self._json(
                    self.panel.control(str(payload.get("target") or "all"), payload)
                )
            elif path == "/api/scene/save":
                self._json(self.panel.save_scene(str(payload.get("name") or "")))
            elif path == "/api/scene/apply":
                self._json(
                    self.panel.apply_scene(
                        str(payload.get("name") or ""),
                        str(payload.get("target") or "all"),
                    )
                )
            elif path == "/api/scene/delete":
                self._json(self.panel.delete_scene(str(payload.get("name") or "")))
            elif path == "/api/pick-file":
                self._json({"path": pick_file()})
            elif path == "/api/identify":
                self.panel.identify(str(payload.get("ip") or ""))
                self._json({"ok": True})
            elif path == "/api/power":
                ip = str(payload.get("ip") or "")
                self._json(self.panel.set_power(ip, bool(payload.get("on"))))
            elif path == "/api/crazy":
                self._json(self.panel.crazy(payload))
            elif path == "/api/install-script":
                self._json({"message": self.panel.install_script(), **self.panel.snapshot()})
            elif path == "/api/quit":
                self._json({"ok": True})
                self.panel._closing = True
                self.panel._cancel_crazy()
                self.panel.stop()
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            else:
                self._error("not found", 404)
        except ValueError as exc:
            self._error(str(exc))
        except TypeError as exc:
            self._error(f"invalid value: {exc}")
        except OSError as exc:
            self._error(str(exc), 500)


def make_server(panel: Panel, port: int = DEFAULT_PORT):
    handler = type(
        "BoundHandler",
        (Handler,),
        {"panel": panel, "server_version": f"wiz-ambilight/{panel.core.VERSION}"},
    )
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    panel.port = server.server_address[1]
    return server


# --------------------------------------------------------------------------- #
# Native file picker / entry point
# --------------------------------------------------------------------------- #


def _get_open_file_name(open_file_name) -> bool:
    """Call the Win32 common file dialog (split out for tests)."""
    import ctypes

    comdlg32 = ctypes.WinDLL("comdlg32", use_last_error=True)
    comdlg32.GetOpenFileNameW.argtypes = [ctypes.c_void_p]
    comdlg32.GetOpenFileNameW.restype = ctypes.c_bool
    return bool(comdlg32.GetOpenFileNameW(ctypes.byref(open_file_name)))


def _windows_pick_file() -> str:
    """Native Windows file dialog via GetOpenFileNameW, or ``""``.

    Standard library ctypes only: no subprocess and no shell. The dialog
    runs modally in the calling thread; cancelling it returns ``""`` and
    the manual Video file field stays the way to type a path.
    """
    import ctypes
    from ctypes import wintypes

    class OPENFILENAMEW(ctypes.Structure):
        _fields_ = [
            ("lStructSize", wintypes.DWORD),
            ("hwndOwner", wintypes.HWND),
            ("hInstance", ctypes.c_void_p),
            ("lpstrFilter", wintypes.LPCWSTR),
            ("lpstrCustomFilter", wintypes.LPWSTR),
            ("nMaxCustFilter", wintypes.DWORD),
            ("nFilterIndex", wintypes.DWORD),
            ("lpstrFile", ctypes.c_void_p),
            ("nMaxFile", wintypes.DWORD),
            ("lpstrFileTitle", wintypes.LPWSTR),
            ("nMaxFileTitle", wintypes.DWORD),
            ("lpstrInitialDir", wintypes.LPCWSTR),
            ("lpstrTitle", wintypes.LPCWSTR),
            ("Flags", wintypes.DWORD),
            ("nFileOffset", wintypes.WORD),
            ("nFileExtension", wintypes.WORD),
            ("lpstrDefExt", wintypes.LPCWSTR),
            ("lCustData", ctypes.c_void_p),
            ("lpfnHook", ctypes.c_void_p),
            ("lpTemplateName", wintypes.LPCWSTR),
            ("pvReserved", ctypes.c_void_p),
            ("dwReserved", wintypes.DWORD),
            ("FlagsEx", wintypes.DWORD),
        ]

    OFN_HIDEREADONLY = 0x00000004
    OFN_NOCHANGEDIR = 0x00000008
    OFN_PATHMUSTEXIST = 0x00000800
    OFN_FILEMUSTEXIST = 0x00001000
    OFN_EXPLORER = 0x00080000

    extensions = "*.mkv;*.mp4;*.webm;*.avi;*.mov;*.m4v;*.ts;*.m2ts"
    file_filter = (
        f"Video files ({extensions})\x00{extensions}\x00"
        "All files (*.*)\x00*.*\x00\x00"
    )
    buffer = ctypes.create_unicode_buffer(4096)
    dialog = OPENFILENAMEW()
    dialog.lStructSize = ctypes.sizeof(dialog)
    dialog.lpstrFilter = file_filter
    dialog.nFilterIndex = 1
    dialog.lpstrFile = ctypes.cast(buffer, ctypes.c_void_p).value
    dialog.nMaxFile = len(buffer)
    dialog.lpstrInitialDir = str(Path.home())
    dialog.lpstrTitle = "Choose a video for Ambilight"
    dialog.Flags = (
        OFN_HIDEREADONLY
        | OFN_NOCHANGEDIR
        | OFN_PATHMUSTEXIST
        | OFN_FILEMUSTEXIST
        | OFN_EXPLORER
    )
    try:
        if not _get_open_file_name(dialog):
            return ""
    except (OSError, ctypes.ArgumentError):
        return ""
    return buffer.value or ""


def pick_file() -> str:
    if os.name == "nt":
        return _windows_pick_file()
    candidates = []
    if sys.platform == "darwin":
        candidates.append(
            [
                "osascript",
                "-e",
                'POSIX path of (choose file with prompt "Choose a video for Ambilight")',
            ]
        )
    candidates.extend(
        [
            [
                "zenity",
                "--file-selection",
                "--title=Choose a video for Ambilight",
                "--file-filter=Video files | *.mkv *.mp4 *.webm *.avi *.mov *.m4v *.ts *.m2ts",
                "--file-filter=All files | *",
            ],
            [
                "kdialog",
                "--getopenfilename",
                str(Path.home()),
                "video/*|Video files\n*|All files",
            ],
        ]
    )
    for argv in candidates:
        if not shutil.which(argv[0]):
            continue
        try:
            result = subprocess.run(
                argv, capture_output=True, text=True, timeout=120
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip().splitlines()[0]
        return ""
    return ""


def run(core, port: int = DEFAULT_PORT, demo: bool = False, open_browser: bool = True) -> int:
    if not (WEB_DIR / "index.html").exists():
        print(f"error: missing {WEB_DIR / 'index.html'}", file=sys.stderr)
        return 1

    panel = Panel(core, port=port, demo=demo)
    try:
        server = make_server(panel, port)
    except OSError as exc:
        print(f"error: cannot listen on 127.0.0.1:{port}: {exc}", file=sys.stderr)
        print("       try --gui-port with a free port", file=sys.stderr)
        return 1

    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Wiz Ambilight panel: {url}")
    print(f"config: {config_path()}")
    print("press Ctrl+C to quit")
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        panel.stop()
        server.server_close()
    return 0
