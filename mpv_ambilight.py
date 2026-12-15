#!/usr/bin/env python3
"""
mpv_ambilight.py - sync WiZ lights with whatever mpv is playing.

It works like a tiny DIY Ambilight: mpv hands us the current video frame
(through a small Lua script), we compute the dominant colors of the edges and
send them to the bulbs over UDP. No extra Python packages are needed.

Quick start:

    ./mpv_ambilight.py movie.mkv

That launches mpv with the right script, auto-discovers your WiZ lights and
maps the first bulb to the left edge of the picture, the second one to the
right edge, and so on.

Other examples:

    # pick the lights yourself
    ./mpv_ambilight.py --lights 192.168.1.5,192.168.1.7 movie.mkv

    # both bulbs follow the whole picture
    ./mpv_ambilight.py --layout all movie.mkv

    # a calmer, dimmer look for a dark room
    ./mpv_ambilight.py --style cinema movie.mkv

    # pass anything through to mpv after a bare "--"
    ./mpv_ambilight.py --lights 192.168.1.5 movie.mkv -- --fullscreen --sub-file=es.srt

    # sync a running mpv: install the Lua script once, then leave this running
    ./mpv_ambilight.py --install-script
    ./mpv_ambilight.py --attach

    # list the bulbs on the network (model, firmware, state)
    ./mpv_ambilight.py --discover
"""

from __future__ import annotations

import argparse
import colorsys
import ipaddress
import json
import math
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time
from collections import deque
from pathlib import Path

from paths import PathResolutionError
from paths import is_windows as shared_is_windows
from paths import mpv_scripts_dir as shared_mpv_scripts_dir
from paths import runtime_dir as shared_runtime_dir

VERSION = "1.14.0-beta.1"
DEFAULT_PORT = 38899
ZONE_NAMES = {"all", "left", "right", "top", "bottom", "t1", "t2", "t3"}

# Common WiZ scene ids. Firmware varies, so unknown ids are still accepted by
# the CLI and the panel.
WIZ_SCENES = {
    1: "Ocean",
    2: "Romance",
    3: "Sunset",
    4: "Party",
    5: "Fireplace",
    6: "Cozy",
    7: "Forest",
    8: "Pastel colors",
    9: "Wake up",
    10: "Bedtime",
    11: "Warm white",
    12: "Daylight",
    13: "Cool white",
    14: "Night light",
    15: "Focus",
    16: "Relax",
    17: "True colors",
    18: "TV time",
    19: "Plant growth",
    20: "Spring",
    21: "Summer",
    22: "Fall",
    23: "Winter",
    24: "Diwali",
    25: "Ramadan",
    26: "Halloween",
    27: "Christmas",
    28: "New Year",
    29: "Easter",
    30: "Birthday",
    31: "Golden white",
    32: "Pulse",
}


def rgb_to_hex(rgb) -> str:
    channels = [max(0, min(255, int(round(v)))) for v in rgb]
    return "#" + "".join(f"{channel:02x}" for channel in channels)


def hex_to_rgb(value):
    text = str(value).strip().lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) != 6 or any(ch not in "0123456789abcdefABCDEF" for ch in text):
        raise ValueError("expected a hex color like #ff8800")
    return tuple(int(text[index : index + 2], 16) for index in (0, 2, 4))


HERE = Path(__file__).resolve().parent
LUA_SCRIPT = HERE / "lua" / "wiz_ambilight.lua"
SCRIPT_NAME = "wiz_ambilight"


# --------------------------------------------------------------------------- #
# WiZ light I/O
# --------------------------------------------------------------------------- #


class WizSender:
    """Fire-and-forget UDP sender for WiZ bulbs.

    Steady-state color updates should not wait for a reply: the bulbs are
    perfectly happy with one-way datagrams and waiting for each ACK would cap
    us at ~10 updates per second with extra latency.
    """

    def __init__(
        self,
        port: int = DEFAULT_PORT,
        dry_run: bool = False,
        refresh: float = 2.0,
        white_leds: bool = False,
    ):
        self.port = port
        self.dry_run = dry_run
        self.refresh = max(0.0, refresh)
        self.white_leds = bool(white_leds)
        self._seq = 0
        self._last = {}
        self._last_time = {}
        self._warned = set()
        self._sock = None
        # Cumulative counters for the panel's WiZ UDP graph. They only move
        # for real datagrams: dry-run never touches the network.
        self.bytes_sent = 0
        self.packets_sent = 0
        if not dry_run:
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            except OSError:
                pass

    def _send(self, ip: str, method: str, params: dict) -> bool:
        self._seq = (self._seq + 1) & 0xFFFF
        payload = json.dumps(
            {"id": self._seq, "method": method, "params": params},
            separators=(",", ":"),
        ).encode()
        if self.dry_run:
            print(f"{ip} {method} {params}", flush=True)
            return True
        try:
            self._sock.sendto(payload, (ip, self.port))
            self.bytes_sent += len(payload)
            self.packets_sent += 1
            self._warned.discard(ip)
            return True
        except OSError as exc:
            if ip not in self._warned:
                print(f"warning: cannot send to {ip}: {exc}", file=sys.stderr)
                self._warned.add(ip)
            return False

    def set_color(self, ip: str, rgb, dimming: int) -> None:
        r, g, b = rgb
        key = (int(r), int(g), int(b), int(dimming))
        now = time.monotonic()
        # UDP is lossy: refresh an unchanged color every couple of seconds so a
        # dropped packet can never leave a bulb stuck on an old frame.
        if (
            self._last.get(ip) == key
            and now - self._last_time.get(ip, 0.0) < self.refresh
        ):
            return
        self._last_time[ip] = now
        params = {
            "r": int(r),
            "g": int(g),
            "b": int(b),
            "dimming": int(dimming),
            "state": True,
        }
        if self.white_leds:
            params = white_led_params(params)
        sent = self._send(ip, "setPilot", params)
        if sent:
            self._last[ip] = key

    def set_power(self, ip: str, on: bool) -> None:
        self._last.pop(ip, None)
        self._send(ip, "setState", {"state": bool(on)})

    def forget(self, ip: str) -> None:
        """Drop the dedupe cache so the next color goes out even if unchanged."""
        self._last.pop(ip, None)
        self._last_time.pop(ip, None)

    def set_pilot(self, ip: str, params: dict) -> bool:
        """Send direct controls (color, white, scene, brightness) to a bulb."""
        self._last.pop(ip, None)
        payload = dict(params)
        if self.white_leds:
            payload = white_led_params(payload)
        payload.setdefault("state", True)
        return self._send(ip, "setPilot", payload)

    def set_scene(self, ip: str, scene_id: int, speed=None) -> bool:
        params = {"sceneId": int(scene_id)}
        if speed is not None:
            params["speed"] = int(speed)
        return self.set_pilot(ip, params)

    def set_temp(self, ip: str, temp: int, dimming: int = 100) -> None:
        """White temperature, used to flash a bulb when identifying it."""
        self._last.pop(ip, None)
        self._send(
            ip,
            "setPilot",
            {"temp": int(temp), "dimming": int(dimming), "state": True},
        )

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None


def _interface_is_up(name: str) -> bool:
    """Best effort: ignore an interface whose carrier is down."""
    try:
        state = Path(f"/sys/class/net/{name}/operstate").read_text().strip()
    except OSError:
        return True
    return state in {"up", "unknown"}


def local_ipv4_networks():
    """Return (address, prefix) for active IPv4 interfaces, best effort."""
    networks = set()
    if sys.platform.startswith("linux"):
        import fcntl

        for _index, name in socket.if_nameindex():
            if name == "lo" or not _interface_is_up(name):
                continue
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                request = struct.pack("256s", name.encode()[:15])
                address = socket.inet_ntoa(
                    fcntl.ioctl(probe.fileno(), 0x8915, request)[20:24]
                )
                mask = socket.inet_ntoa(
                    fcntl.ioctl(probe.fileno(), 0x891B, request)[20:24]
                )
            except OSError:
                continue
            finally:
                probe.close()
            try:
                prefix = ipaddress.IPv4Network(f"{address}/{mask}", strict=False).prefixlen
            except ValueError:
                continue
            if prefix < 31:
                networks.add((address, prefix))

    if not networks:
        # Portable fallback: the address the default route would use.
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("8.8.8.8", 80))
            address = probe.getsockname()[0]
        except OSError:
            address = ""
        finally:
            probe.close()
        if address and not address.startswith("127."):
            networks.add((address, 24))
    return sorted(networks)


def broadcast_targets(networks) -> list:
    """Global broadcast plus the broadcast address of every local subnet."""
    targets = {"255.255.255.255"}
    for address, prefix in networks:
        try:
            network = ipaddress.IPv4Network(f"{address}/{prefix}", strict=False)
        except ValueError:
            continue
        if network.prefixlen <= 30:
            targets.add(str(network.broadcast_address))
    return sorted(targets)


def sweep_targets(networks) -> list:
    """Hosts of the local /24 (or smaller) around each interface address."""
    hosts = set()
    for address, prefix in networks:
        # Cap the sweep at /24: enough for home LANs, never 65k packets.
        try:
            network = ipaddress.IPv4Network(f"{address}/{max(24, prefix)}", strict=False)
        except ValueError:
            continue
        if network.num_addresses < 4:
            continue
        hosts.update(str(host) for host in network.hosts())
        hosts.discard(address)
    return sorted(hosts)


def discover_lights(timeout: float = 2.2, deep: bool = False) -> dict:
    """Broadcast getPilot and collect the bulbs that answer.

    Wi-Fi power saving and broadcast filtering lose replies often enough that a
    single probe is unreliable, so send a few and wait for a quiet period after
    the last answer. `deep=True` also probes every host in the local /24, which
    finds bulbs that ignore broadcast without needing to know their address.
    """
    networks = local_ipv4_networks()
    targets = broadcast_targets(networks)
    hosts = sweep_targets(networks) if deep else []
    payload = json.dumps(
        {"id": 1, "method": "getPilot", "params": {}}, separators=(",", ":")
    ).encode()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    found = {}
    try:
        # Deep mode probes every host in the local /24. Resolving ARP for 250+
        # addresses can take seconds, so the sweep runs before the listen
        # window starts; otherwise the timeout expires while we are still
        # sending and only the first queued reply is read.
        for host in hosts:
            try:
                sock.sendto(payload, (host, DEFAULT_PORT))
            except OSError:
                pass

        deadline = time.monotonic() + timeout
        next_probe = 0.0
        probes_left = 3
        quiet_deadline = None
        while True:
            now = time.monotonic()
            if now >= deadline:
                break

            if probes_left and now >= next_probe:
                for target in targets:
                    try:
                        sock.sendto(payload, (target, DEFAULT_PORT))
                    except OSError:
                        pass
                probes_left -= 1
                next_probe = now + 0.35

            wait_until = deadline
            if quiet_deadline is not None:
                wait_until = min(wait_until, quiet_deadline)
            if probes_left:
                wait_until = min(wait_until, next_probe)
            sock.settimeout(max(0.02, wait_until - now))
            try:
                data, addr = sock.recvfrom(4096)
            except (socket.timeout, ConnectionResetError, ConnectionAbortedError):
                # Windows reports an ICMP port-unreachable from a probed
                # host as a reset on recvfrom; there is simply no reply
                # to collect from that probe.
                continue
            try:
                message = json.loads(data)
            except ValueError:
                continue
            if message.get("method") == "getPilot" and "result" in message:
                found[addr[0]] = message["result"]
                # Give slow bulbs a chance, but do not always burn the timeout.
                quiet_deadline = time.monotonic() + 0.7
    finally:
        sock.close()
    return found


def query_lights(ips, method: str = "getSystemConfig", timeout: float = 0.7) -> dict:
    """Send one request to each IP and collect the results that come back."""
    if not ips:
        return {}
    results = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    try:
        payload = json.dumps(
            {"id": 1, "method": method, "params": {}}, separators=(",", ":")
        ).encode()
        for ip in ips:
            try:
                sock.sendto(payload, (ip, DEFAULT_PORT))
            except OSError:
                pass
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            sock.settimeout(max(0.02, deadline - time.monotonic()))
            try:
                data, addr = sock.recvfrom(8192)
            except socket.timeout:
                break
            except (ConnectionResetError, ConnectionAbortedError):
                continue
            try:
                message = json.loads(data)
            except ValueError:
                continue
            if message.get("method") == method and "result" in message:
                results[addr[0]] = message["result"]
    finally:
        sock.close()
    return results


def send_commands(commands, timeout: float = 0.7, port: int = DEFAULT_PORT) -> dict:
    """Send (ip, method, params) commands and collect the replies.

    Manual controls in the panel use this instead of fire-and-forget: a reply
    proves the bulb received the datagram, so the UI can tell "the bulb ignored
    it" apart from "the packet never left this computer".
    """
    if not commands:
        return {}
    targets = {ip for ip, _method, _params in commands}
    replies = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for index, (ip, method, params) in enumerate(commands, start=1):
            payload = json.dumps(
                {"id": index, "method": method, "params": params or {}},
                separators=(",", ":"),
            ).encode()
            try:
                sock.sendto(payload, (ip, port))
            except OSError:
                pass
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            sock.settimeout(max(0.02, deadline - time.monotonic()))
            try:
                data, addr = sock.recvfrom(8192)
            except socket.timeout:
                break
            except (ConnectionResetError, ConnectionAbortedError):
                # Windows surfaces ICMP port-unreachable (WinError
                # 10054) as a reset here; the bulb simply did not reply.
                continue
            try:
                message = json.loads(data)
            except ValueError:
                continue
            # Match by address: some firmwares reuse their own request ids.
            if addr[0] in targets and "result" in message:
                replies[addr[0]] = message["result"]
    finally:
        sock.close()
    return replies


def diagnose_lights(ips, count: int = 5, timeout: float = 0.5, port: int = DEFAULT_PORT):
    """Measure the transport to each bulb with read-only getPilot probes.

    Sends `count` sequential requests per bulb and records replies,
    drops and round-trip latency (ms). Nothing is changed on the bulbs:
    getPilot only reads. The numbers decide whether re-sending with
    backoff and reconciling with getPilot are worth their complexity.
    """
    count = max(1, int(count))
    payload = json.dumps(
        {"id": 1, "method": "getPilot", "params": {}}, separators=(",", ":")
    ).encode()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        report = []
        for ip in ips:
            latencies = []
            for _attempt in range(count):
                try:
                    started = time.monotonic()
                    sock.sendto(payload, (ip, port))
                except OSError:
                    continue
                deadline = started + timeout
                while time.monotonic() < deadline:
                    sock.settimeout(max(0.01, deadline - time.monotonic()))
                    try:
                        data, addr = sock.recvfrom(8192)
                    except (socket.timeout, ConnectionResetError, ConnectionAbortedError):
                        break
                    try:
                        message = json.loads(data)
                    except ValueError:
                        continue
                    if addr[0] == ip and message.get("method") == "getPilot" and "result" in message:
                        latencies.append((time.monotonic() - started) * 1000.0)
                        break
            replies = len(latencies)
            report.append(
                {
                    "ip": ip,
                    "sent": count,
                    "replies": replies,
                    "drops": count - replies,
                    "loss_pct": round(100.0 * (count - replies) / count, 1),
                    "min_ms": round(min(latencies), 1) if latencies else None,
                    "avg_ms": round(sum(latencies) / replies, 1) if replies else None,
                    "max_ms": round(max(latencies), 1) if latencies else None,
                }
            )
        return report
    finally:
        sock.close()


# --------------------------------------------------------------------------- #
# Mix bus
# --------------------------------------------------------------------------- #

MIX_NAME = "mix.json"
MIX_VERSION = 2
MIX_REFRESH = 0.25
MIX_GAIN_MAX = 2.0
MIX_SAT_MAX = 3.0


def mix_path() -> Path:
    """The live bus the panel writes and the sync re-reads by mtime."""
    return runtime_dir() / MIX_NAME


def empty_mix() -> dict:
    return {
        "version": MIX_VERSION,
        "clip": None,
        "tracks": {},
        "groups": {},
        "master": {"gain": 1.0, "mute": False},
    }


def _mix_bool(value, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field} must be true or false")
    return value


def _mix_number(value, field: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a number")
    value = float(value)
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{field} must be between {low:g} and {high:g}")
    return value


def _normalize_hold(raw, ip: str):
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"track {ip}: hold must be an object or null")
    if raw.get("off") is True:
        return {"off": True}
    rgb = raw.get("rgb")
    if not isinstance(rgb, (list, tuple)) or len(rgb) != 3:
        raise ValueError(f"track {ip}: hold needs three rgb channels")
    channels = []
    for value in rgb:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"track {ip}: hold rgb channels must be integers")
        if not 0 <= value <= 255:
            raise ValueError(f"track {ip}: hold rgb channels must be 0..255")
        channels.append(value)
    if "dim" not in raw:
        raise ValueError(f"track {ip}: hold needs a dim level")
    dim = raw["dim"]
    if isinstance(dim, bool) or not isinstance(dim, int) or not 10 <= dim <= 100:
        raise ValueError(f"track {ip}: hold dim must be 10..100")
    return {"rgb": channels, "dim": dim}


def _clip_name(raw, field: str):
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f"{field} must be a name or null")
    name = "".join(ch for ch in raw if ch.isprintable()).strip()[:40]
    return name or None


def _normalize_track(raw, ip: str) -> dict:
    if not isinstance(raw, dict):
        raise ValueError(f"track {ip} must be an object")
    track = {
        "gain": 1.0,
        "hue": 0.0,
        "sat": 1.0,
        "hold": None,
        "clip": None,
        "mute": False,
        "solo": False,
        "group": None,
    }
    if "gain" in raw:
        track["gain"] = _mix_number(raw["gain"], f"track {ip}: gain", 0.0, MIX_GAIN_MAX)
    if "hue" in raw:
        track["hue"] = (
            _mix_number(raw["hue"], f"track {ip}: hue", -360.0, 360.0) % 360.0
        )
    if "sat" in raw:
        track["sat"] = _mix_number(raw["sat"], f"track {ip}: sat", 0.0, MIX_SAT_MAX)
    if "mute" in raw:
        track["mute"] = _mix_bool(raw["mute"], f"track {ip}: mute")
    if "solo" in raw:
        track["solo"] = _mix_bool(raw["solo"], f"track {ip}: solo")
    if "group" in raw:
        group = raw["group"]
        if group is not None and not isinstance(group, str):
            raise ValueError(f"track {ip}: group must be a name or null")
        track["group"] = (group or "").strip()[:40] or None
    if "hold" in raw:
        track["hold"] = _normalize_hold(raw["hold"], ip)
    if "clip" in raw:
        track["clip"] = _clip_name(raw["clip"], f"track {ip}: clip")
    return track


def _normalize_dyn(raw, name: str):
    """Optional per-group Dynamics for the mix bus (Stage 6.1).

    The contract is deliberately binary: no `dyn` (or an explicit null)
    inherits the complete global Dynamics; a present `dyn` must be a
    complete independent parameter set. Partial objects are rejected
    rather than merged field-by-field, so a group can never silently mix
    frozen values with live global ones. Ranges and semantics are
    exactly the global react_* ones. Invalid values reject the whole
    mix, like every other field: the bus is all-or-nothing on purpose.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"group {name}: dyn must be an object")
    required = ("threshold", "attack", "release", "punch", "auto", "enabled")
    missing = [field for field in required if field not in raw]
    if missing:
        raise ValueError(
            f"group {name}: dyn is incomplete (missing {', '.join(missing)}); "
            f"omit dyn to inherit the global Dynamics"
        )
    dyn = {
        "threshold": _mix_number(raw["threshold"], f"group {name}: dyn threshold", -36.0, 0.0),
        "attack": _mix_number(raw["attack"], f"group {name}: dyn attack", 0.0, 200.0),
        "release": _mix_number(raw["release"], f"group {name}: dyn release", 20.0, 1000.0),
        "punch": _mix_number(raw["punch"], f"group {name}: dyn punch", 1.0, 4.0),
    }
    if raw["auto"] not in AUTO_MODES:
        raise ValueError(f"group {name}: dyn auto must be one of {sorted(AUTO_MODES)}")
    dyn["auto"] = raw["auto"]
    dyn["enabled"] = _mix_bool(raw["enabled"], f"group {name}: dyn enabled")
    return dyn


def _is_canonical_band_key(key) -> bool:
    """Whether `key` has the exact syntax `band_key` produces.

    Validates form only: `f` prefix, two-decimal frequency and Q within the
    EQ limits, a known type and a permitted slope, plus an exact round-trip
    through `band_key`. Membership in the current plan is deliberately not
    checked, so a valid orphan key survives a geometry edit while a
    malformed key that could never identify a band is rejected.
    """
    if not isinstance(key, str):
        return False
    parts = key.split("|")
    if len(parts) != 4:
        return False
    freq_part, kind, slope_part, q_part = parts
    if not freq_part.startswith("f"):
        return False
    freq_text = freq_part[1:]
    if not re.fullmatch(r"\d+\.\d{2}", freq_text):
        return False
    if not re.fullmatch(r"\d+\.\d{2}", q_part):
        return False
    if kind not in EQ_BAND_TYPES or slope_part not in ("12", "24", "48"):
        return False
    freq = float(freq_text)
    q = float(q_part)
    if not (EQ_FREQ_MIN <= freq <= EQ_FREQ_MAX and EQ_Q_MIN <= q <= EQ_Q_MAX):
        return False
    rebuilt = band_key(
        {"freq": freq, "type": kind, "slope": int(slope_part), "q": q}
    )
    return rebuilt == key


def _normalize_eq_override(raw, name: str):
    """Optional per-group EQ gains for the mix bus (Stage 6.2, Tier P).

    No `eq` (or an explicit null) inherits the live global EQ gain curve. A
    present `eq` must be a complete object `{scale, gains}`: `scale` (0-200)
    replaces the global scale for the group, and `gains` maps canonical band
    keys (`band_key`) to absolute replacement gains (-18..+18 dB). The gains
    map itself may be sparse by design: a band without an entry uses the
    current global gain times the group's scale, so topology changes degrade
    safely instead of rejecting the document. Keys must carry canonical
    `band_key` syntax (validated without reference to the current plan):
    valid orphans left by a geometry edit are preserved verbatim, while
    malformed keys reject the document. Structurally valid overrides are
    never dropped by the backend (panel-side pruning is a 6.2c concern).
    Structural errors reject the whole mix, like every other field; the
    lenient `normalize_eq_bands` is deliberately not reused here.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"group {name}: eq must be an object")
    missing = [field for field in ("scale", "gains") if field not in raw]
    if missing:
        raise ValueError(
            f"group {name}: eq is incomplete (missing {', '.join(missing)}); "
            f"omit eq to inherit the global EQ"
        )
    scale = _mix_number(
        raw["scale"], f"group {name}: eq scale", EQ_SCALE_MIN, EQ_SCALE_MAX
    )
    raw_gains = raw["gains"]
    if not isinstance(raw_gains, dict):
        raise ValueError(f"group {name}: eq gains must be an object")
    gains = {}
    for key, value in raw_gains.items():
        if not _is_canonical_band_key(key):
            raise ValueError(
                f"group {name}: eq gain keys must be canonical band keys"
            )
        gains[key] = _mix_number(
            value, f"group {name}: eq gain {key}", -EQ_GAIN_LIMIT, EQ_GAIN_LIMIT
        )
    return {"scale": scale, "gains": gains}


def _normalize_group(raw, name: str) -> dict:
    if not isinstance(raw, dict):
        raise ValueError(f"group {name} must be an object")
    group = {
        "gain": 1.0,
        "hue": 0.0,
        "sat": 1.0,
        "mute": False,
        "solo": False,
        "dyn": None,
        "eq": None,
    }
    if "gain" in raw:
        group["gain"] = _mix_number(
            raw["gain"], f"group {name}: gain", 0.0, MIX_GAIN_MAX
        )
    if "hue" in raw:
        group["hue"] = (
            _mix_number(raw["hue"], f"group {name}: hue", -360.0, 360.0) % 360.0
        )
    if "sat" in raw:
        group["sat"] = _mix_number(raw["sat"], f"group {name}: sat", 0.0, MIX_SAT_MAX)
    if "mute" in raw:
        group["mute"] = _mix_bool(raw["mute"], f"group {name}: mute")
    if "solo" in raw:
        group["solo"] = _mix_bool(raw["solo"], f"group {name}: solo")
    if "dyn" in raw:
        group["dyn"] = _normalize_dyn(raw["dyn"], name)
    if "eq" in raw:
        group["eq"] = _normalize_eq_override(raw["eq"], name)
    return group


def _normalize_master(raw) -> dict:
    if raw is None:
        return {"gain": 1.0, "mute": False}
    if not isinstance(raw, dict):
        raise ValueError("master must be an object")
    master = {"gain": 1.0, "mute": False}
    if "gain" in raw:
        master["gain"] = _mix_number(raw["gain"], "master: gain", 0.0, MIX_GAIN_MAX)
    if "mute" in raw:
        master["mute"] = _mix_bool(raw["mute"], "master: mute")
    return master


def _normalize_clip(raw):
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("clip must be an object or null")
    name = "".join(ch for ch in str(raw.get("name") or "") if ch.isprintable())
    name = name.strip()[:40]
    if not name:
        raise ValueError("clip needs a name")
    return {"name": name, "native": _mix_bool(raw.get("native", False), "clip native")}


def _mix_clip(tracks: dict):
    """The clip that still owns every held lamp, or None when mixed.

    ``clip`` is a summary, never a second source of truth: it exists only
    while the per-track references agree, so a partial stop can never leave a
    stale name behind.
    """
    held = [entry for entry in tracks.values() if entry.get("hold")]
    if not held or any(not entry.get("clip") for entry in held):
        return None
    names = {entry["clip"] for entry in held}
    if len(names) == 1:
        return {"name": next(iter(names)), "native": False}
    return None


def normalize_mix(raw) -> dict:
    """Validate a whole mix document; raise ValueError on anything unexpected.

    Validation is all-or-nothing on purpose: a partially understood file must
    never be applied, because half a mix can leave the bulbs on the wrong
    colour or brightness. Unknown keys are ignored so later stages can extend
    the document without breaking older syncs.

    Version 1 had one global ``clip`` name. It is read as a hint and copied to
    the held tracks, so an existing file keeps its labels after the upgrade.
    """
    if not isinstance(raw, dict):
        raise ValueError("mix must be a JSON object")
    version = raw.get("version", MIX_VERSION)
    if version not in (1, MIX_VERSION):
        raise ValueError(f"unsupported mix version {version!r}")

    raw_tracks = raw.get("tracks", {})
    if not isinstance(raw_tracks, dict):
        raise ValueError("tracks must be an object")
    tracks = {}
    for ip, entry in raw_tracks.items():
        ip = str(ip)
        try:
            ipaddress.IPv4Address(ip)
        except ValueError:
            raise ValueError(f"invalid track address {ip!r}") from None
        tracks[ip] = _normalize_track(entry, ip)

    legacy_clip = _normalize_clip(raw.get("clip"))
    if version != 1:
        legacy_clip = None
    for entry in tracks.values():
        if not entry["hold"]:
            # A reference without a hold would be a second state to keep in
            # sync; the hold owns the lamp, so the reference goes with it.
            entry["clip"] = None
        elif legacy_clip and not entry["clip"]:
            entry["clip"] = legacy_clip["name"]

    raw_groups = raw.get("groups", {})
    if not isinstance(raw_groups, dict):
        raise ValueError("groups must be an object")
    groups = {}
    for name, entry in raw_groups.items():
        name = str(name).strip()
        if not name or len(name) > 40:
            raise ValueError("group names must be 1..40 characters")
        groups[name] = _normalize_group(entry, name)
    master = _normalize_master(raw.get("master"))

    return {
        "version": MIX_VERSION,
        "clip": _mix_clip(tracks),
        "tracks": tracks,
        "groups": groups,
        "master": master,
    }


def read_mix(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as handle:
        return normalize_mix(json.load(handle))


def apply_mix(rgb, dimming: float, track, group, master=None):
    """Apply the group bus and the track shaper to one lamp.

    Returns ``(rgb, dimming, silent)``. A hold replaces the source colour and
    dimming before the bus runs, so a clip enters the track chain like any
    other colour. Missing track or group means identity. A held-off lamp is
    reported as silent so the caller sends one power-off and stops.
    """
    track = track or {}
    group = group or {}
    master = master or {}
    hold = track.get("hold")
    if hold:
        if hold.get("off"):
            return rgb, dimming, True
        rgb = tuple(hold["rgb"])
        dimming = hold["dim"]
    saturation = float(track.get("sat", 1.0)) * float(group.get("sat", 1.0))
    hue = float(track.get("hue", 0.0)) + float(group.get("hue", 0.0))
    gain = float(track.get("gain", 1.0)) * float(group.get("gain", 1.0))
    if saturation != 1.0:
        rgb = adjust_color(rgb, saturation, 1.0)
    if hue:
        rgb = hue_shift(rgb, hue)
    master_gain = float(master.get("gain", 1.0))
    dimming = max(10, min(100, int(round(dimming * gain * master_gain))))
    return rgb, dimming, bool(master.get("mute"))


def mix_silenced(track, group, tracks, groups) -> bool:
    """True when mute or solo keeps this lamp silent."""
    track = track or {}
    group = group or {}
    if track.get("mute") or group.get("mute"):
        return True
    if any(entry.get("solo") for entry in tracks.values()) and not track.get("solo"):
        return True
    if any(entry.get("solo") for entry in groups.values()) and not group.get("solo"):
        return True
    return False


def group_dynamics_map(mix, lights) -> dict:
    """Resolve each lamp's group Dynamics override from a mix snapshot.

    Returns ``{ip: dyn-or-None}``; ``None`` (ungrouped lamp or group
    without its own Dynamics) means inherit the global configuration
    exactly. Pure function of the snapshot; `run_sync` rebuilds it from
    the freshly refreshed snapshot immediately before the update that
    consumes it, without touching `Reaction` detection.
    """
    tracks = (mix or {}).get("tracks") or {}
    groups = (mix or {}).get("groups") or {}
    resolved = {}
    for ip in lights:
        track = tracks.get(ip) or {}
        name = track.get("group")
        group = groups.get(name) if name else None
        resolved[ip] = (group or {}).get("dyn")
    return resolved


def group_eq_map(mix, lights) -> dict:
    """Resolve each lamp's per-group EQ override from a mix snapshot.

    Returns ``{ip: eq-or-None}``; ``None`` (ungrouped lamp or group without
    its own EQ gains) inherits the live global gain curve exactly. Pure
    function of the snapshot, installed with the Dynamics generation
    immediately before the update that consumes it (Stage 6.2, Tier P): the
    Lua analyser bank and detection stay global; only the Python gain/scale
    transform resolves per group.
    """
    tracks = (mix or {}).get("tracks") or {}
    groups = (mix or {}).get("groups") or {}
    resolved = {}
    for ip in lights:
        track = tracks.get(ip) or {}
        name = track.get("group")
        group = groups.get(name) if name else None
        resolved[ip] = (group or {}).get("eq")
    return resolved


class MixOutput:
    """Apply the bus to one lamp, remembering which lamps are silenced.

    Mute is not gain zero: the lamp gets one power-off and then no further
    datagrams, and it is re-sent in full when it comes back, so a stale colour
    never lingers after an unmute.
    """

    def __init__(self, sender):
        self.sender = sender
        self.silenced = set()

    def send(self, ip, rgb, dimming, track, group, tracks, groups, master=None) -> bool:
        rgb, dimming, silent = apply_mix(rgb, dimming, track, group, master)
        silent = silent or mix_silenced(track, group, tracks, groups)
        if silent:
            if ip not in self.silenced:
                self.silenced.add(ip)
                self.sender.set_power(ip, False)
            return False
        if ip in self.silenced:
            self.silenced.discard(ip)
            self.sender.forget(ip)
        self.sender.set_color(ip, rgb, dimming)
        return True


class MixBus:
    """Follow ``runtime/mix.json`` by mtime, keeping the last valid mix.

    Missing file means identity: the sync behaves exactly as it did before the
    bus existed. A corrupt, partial or invalid file is rejected as a whole and
    the previous valid mix stays in place, so a bad write can never leave the
    bulbs half-processed. The panel writes atomically, so a reader never sees a
    half-written document.
    """

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else mix_path()
        self.mix = empty_mix()
        self._stamp = None
        self._next = 0.0
        self._error = None
        self._loaded = False

    def refresh(self, now: float) -> None:
        if now < self._next:
            return
        self._next = now + MIX_REFRESH
        try:
            stat = self.path.stat()
        except OSError:
            if self._loaded:
                self.mix = empty_mix()
                self._loaded = False
                self._error = None
                print(
                    "mix: file removed, back to the source colours",
                    file=sys.stderr,
                )
            self._stamp = None
            return
        stamp = (stat.st_mtime_ns, stat.st_size)
        if stamp == self._stamp:
            return
        try:
            mix = read_mix(self.path)
        except (OSError, ValueError) as exc:
            self._stamp = stamp
            message = str(exc) or exc.__class__.__name__
            if message != self._error:
                self._error = message
                kept = (
                    "keeping the last valid mix"
                    if self._loaded
                    else "using the source colours"
                )
                print(f"warning: mix ignored ({message}); {kept}", file=sys.stderr)
            return
        self.mix = mix
        self._stamp = stamp
        self._loaded = True
        self._error = None


# --------------------------------------------------------------------------- #
# Color pipeline
# --------------------------------------------------------------------------- #


def clamp8(value: float) -> int:
    return max(0, min(255, int(round(value))))


def white_led_params(params: dict) -> dict:
    """Move the grey part of an RGB color to the bulb's white LEDs.

    The mapping follows cB-Sigma/wiz (Apache-2.0): the smallest channel is
    what red, green and blue have in common, so it is sent on both white
    LEDs instead of being mixed from the three colored ones. Whites come out
    cleaner and brighter; saturated colors are unchanged. Params without all
    of r, g and b are returned as a copy.
    """
    out = dict(params)
    if not all(channel in out for channel in ("r", "g", "b")):
        return out
    try:
        r, g, b = (int(out[channel]) for channel in ("r", "g", "b"))
    except (TypeError, ValueError):
        return out
    grey = max(0, min(255, min(r, g, b)))
    out.update(
        {
            "r": max(0, min(255, r - grey)),
            "g": max(0, min(255, g - grey)),
            "b": max(0, min(255, b - grey)),
            "c": grey,
            "w": grey,
        }
    )
    return out


def pilot_rgb(info: dict):
    """The RGB a getPilot result describes, with the white LEDs folded back.

    A bulb driven with the white-LED mapping can report r=g=b=0 and carry the
    grey part in `c` and `w`. Adding it back keeps swatches and saved scenes
    the color that was sent; a genuinely black bulb has c=w=0.
    """
    try:
        r, g, b = (int(info[channel]) for channel in ("r", "g", "b"))
    except (KeyError, TypeError, ValueError):
        return None
    try:
        grey = int(round(max(float(info.get("c") or 0), float(info.get("w") or 0))))
    except (TypeError, ValueError):
        grey = 0
    grey = max(0, min(255, grey))
    return tuple(max(0, min(255, channel + grey)) for channel in (r, g, b))


def adjust_color(rgb, saturation: float, gamma: float):
    """Boost saturation a little (averages are dull) and apply optional gamma."""
    r, g, b = (max(0.0, min(1.0, channel / 255.0)) for channel in rgb)
    if saturation != 1.0:
        h, s, v = colorsys.rgb_to_hsv(r, g, b)
        r, g, b = colorsys.hsv_to_rgb(h, min(1.0, s * saturation), v)
    if gamma and gamma != 1.0:
        exponent = 1.0 / gamma
        r, g, b = r**exponent, g**exponent, b**exponent
    return (clamp8(r * 255), clamp8(g * 255), clamp8(b * 255))


class Smoother:
    """Exponential fade with a wall-clock time constant.

    Small changes fade smoothly, but a big jump (a hard cut in the movie) is
    applied on the next frame. That is what keeps cuts instant without making
    gentle camera moves flicker.
    """

    def __init__(self, tau_seconds: float, cut_delta: float = 128.0):
        self.tau = max(0.0, tau_seconds)
        self.cut_delta = max(0.0, cut_delta)
        self._values = {}

    def step(self, key: str, target, dt: float):
        """Move `key` toward `target`; return (channels, settled)."""
        target = [float(v) for v in target]
        if self.tau <= 0.0 or key not in self._values:
            self._values[key] = target
            return target, True
        current = self._values[key]
        if self.cut_delta and max(abs(target[i] - current[i]) for i in range(3)) >= self.cut_delta:
            current[:] = target
            return current, True
        alpha = 1.0 - math.exp(-max(0.001, dt) / self.tau)
        for i in range(3):
            current[i] += (target[i] - current[i]) * alpha
        if max(abs(target[i] - current[i]) for i in range(3)) < 0.5:
            # Close enough: snap to avoid an endless asymptotic crawl.
            current[:] = target
            return current, True
        return current, False

    def apply(self, key: str, rgb, dt: float):
        current, _ = self.step(key, rgb, dt)
        return tuple(int(round(v)) for v in current)

    def reset(self) -> None:
        self._values.clear()


# --------------------------------------------------------------------------- #
# Reactive modes
# --------------------------------------------------------------------------- #

# "color" is the classic ambilight. The other modes layer one reaction on top
# of it; every one of them is scaled by --react-amount so `0` is a safe no-op.
REACTIONS = {
    "color": {
        "group": "video",
        "label": "Color — follow the picture",
        "hint": "The classic ambilight: each bulb copies its own zone.",
        "detail": (
            "Samples the frame and sends each bulb its own zone. Nothing is "
            "reacted to; this is the baseline look."
        ),
    },
    "equalize": {
        "group": "video",
        "label": "Equalize — hold the room brightness",
        "hint": "Bright scenes dim the bulbs and dark scenes lift them, slowly.",
        "detail": (
            "Measures the average brightness of the frame and slowly raises or "
            "lowers every bulb to hold the room near the target. Bright scenes "
            "dim, dark scenes lift; the correction is capped and never goes "
            "black."
        ),
    },
    "cut": {
        "group": "video",
        "label": "Cut flash — pulse on hard cuts",
        "hint": "A short flash when the picture cuts, at most six per minute.",
        "detail": (
            "A cut is one hard edit, not camera motion. When the whole frame "
            "jumps to a new scene, the bulbs flash at full brightness for a "
            "moment; between cuts they sit slightly dimmer so the flash reads "
            "as a pulse. Rate-limited."
        ),
    },
    "motion": {
        "group": "video",
        "label": "Motion — follow the action",
        "hint": "Still shots stay calm; movement adds brightness and punch.",
        "detail": (
            "Compares each zone with the previous frame. Still shots stay calm "
            "and slightly dim; movement adds brightness and saturation to the "
            "bulbs watching the action."
        ),
    },
    "duotone": {
        "group": "video",
        "label": "Duotone — dominant and complement",
        "hint": "Bulbs alternate the zone color and its opposite hue.",
        "detail": (
            "Even bulbs keep the sampled color, odd bulbs get the opposite hue. "
            "With two bulbs you get a complementary pair; with more, a striped "
            "duotone."
        ),
    },
    "beat": {
        "group": "audio",
        "label": "Beat — pulse on the beat",
        "hint": "Band hits slam the bulbs; the audio analyser runs only now.",
        "detail": (
            "Listens to the graphic EQ bands. Each bulb owns one band, or a "
            "group of bands, and slams to full brightness when that band jumps "
            "above its recent average and clears the threshold. With one bulb "
            "it pulses on the overall beat."
        ),
    },
    "vu": {
        "group": "audio",
        "label": "VU — EQ meter",
        "hint": "Each bulb follows its bands as a punchy level meter.",
        "detail": (
            "Turns the bulbs into a graphic-EQ pulse meter. Each bulb follows "
            "its assigned bands from the threshold to full, in the strongest "
            "band's color; the compressor curve and punch make the level pump. "
            "With one bulb it follows the overall volume and takes the color of "
            "the loudest band."
        ),
    },
}
REACTION_GROUPS = ("video", "audio")
AUDIO_REACTIONS = frozenset({"beat", "vu"})

# --- Director wiring (S2, default OFF: see run_sync) ----------------------
# TODO(calibrate): aligned with the stats freshness window in run_sync.
DIRECTOR_STALE_S = 3.0


def director_family(mode: str) -> str:
    """Signal family of a reaction mode: audio modes vs video modes."""
    return "audio" if mode in AUDIO_REACTIONS else "video"


def clamp_director_sensitivity(value) -> float:
    """Sensitivity clamp (S2.1): non-numeric/non-finite -> neutral 1.0."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(number):
        return 1.0
    return max(0.0, min(2.0, number))


def load_director_module():
    """Lazy Director import (S2.1): a missing/corrupt director.py must
    degrade to OFF with one warning, never crash the sync."""
    try:
        import importlib

        return importlib.import_module("director")
    except Exception as exc:
        print(
            f"warning: --director requested but the director module is unavailable ({exc}); "
            "continuing without Director",
            file=sys.stderr,
        )
        return None


def director_persistent_due(last_at, now: float, rate_hz: int) -> bool:
    """Persistent-plane tick edge: first call due, then every 1/rate s."""
    if last_at is None:
        return True
    return (now - last_at) >= 1.0 / max(1, int(rate_hz))


def director_frame_inputs(state, now: float, last_signal_at, stale_s: float = DIRECTOR_STALE_S):
    """Map one raw Lua state dict to (zones, audio, running, fresh).

    fresh=True only for a usable new frame (zones and/or audio present,
    no error, not paused/eof). Paused/EOF pass zones/audio through with
    running=False so the Director can freeze on them. Error and stale
    (no content beyond the staleness window) yield no signals at all.
    `last_signal_at` is the Director's own last-valid-signal clock (S2.1),
    not general state-file activity.
    """
    if not isinstance(state, dict) or not state.get("active"):
        return None, None, False, False
    if state.get("error"):
        return None, None, False, False
    zones = state.get("zones") if isinstance(state.get("zones"), dict) else None
    audio = state.get("audio") if isinstance(state.get("audio"), dict) else None
    if state.get("paused") or state.get("eof"):
        return zones, audio, False, False
    fresh = zones is not None or audio is not None
    if not fresh:
        stale = last_signal_at is None or (now - last_signal_at) > stale_s
        return None, None, not stale, False
    return zones, audio, True, True


def director_sample_clock_updates(state, reaction_audio: bool) -> bool:
    """True when this state carries a usable AV sample for the active
    family (S2.1): zones always count; audio counts only for an audio
    reaction. Errors never count. Paused/EOF *with* zones/audio count
    (freeze semantics: the Lua is still emitting frames); heartbeats
    without zones/audio — e.g. an audio-only file under a video reaction,
    where the Lua emits neither — never count."""
    if not isinstance(state, dict) or not state.get("active"):
        return False
    if state.get("error"):
        return False
    if isinstance(state.get("zones"), dict):
        return True
    if reaction_audio and isinstance(state.get("audio"), dict):
        return True
    return False


def director_is_stale(now: float, last_director_signal_at, stale_s: float = DIRECTOR_STALE_S) -> bool:
    """Director staleness against its own last-valid-signal clock.

    None (never any valid sample) is stale; the exact boundary
    (`now - last == stale_s`) is not stale, matching the `>` rule.
    """
    if last_director_signal_at is None:
        return True
    return (now - last_director_signal_at) > stale_s


def director_neutral_decision(decision_cls):
    """The single neutral Decision constructor (S2.1): run_sync's neutral
    install and tests build theirs through here, so neutralization has
    exactly one definition — amount/multipliers 1.0, no preference."""
    return decision_cls(
        mood="idle", confidence=0.0, reaction_pref=None, amount_scale=1.0,
        continuous_effect=None, intensity=0.0, continuous_multiplier=1.0,
        transient_events=(), transient_multiplier=1.0,
        video_valid=False, audio_valid=False, black_confirmed=False,
    )


def director_grid_stats(state):
    """Grid-stats dict from a Lua state (S3), or None when absent/old Lua.

    Absence stays absence: visual_from_zones then leaves grid_* fields
    None (the §7 black detector stays inert and luma_std falls back to
    the zone proxy) — never invented zeros.
    """
    if not isinstance(state, dict):
        return None
    stats = state.get("grid_stats")
    return stats if isinstance(stats, dict) else None


# ---------------------------------------------------------------------------
# Sidecar signal consumption (S6): visual-signal.json / audio-signal.json.
# Only polled when the matching source is selected (defaults mpv/mpv read
# no new files at all). Freshness is by file mtime against the wall clock
# (the payload `ts` is monotonic in ANOTHER process and only orders seq).
# ---------------------------------------------------------------------------

def read_signal_payload(path):
    """Parse a sidecar signal file -> dict, or None on any failure."""
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def signal_payload_fresh(payload, age_s) -> bool:
    """Fresh iff age < ttl (an age exactly == ttl is NOT fresh).

    ttl_s comes from the payload, clamped to [1, 10]; a missing or
    non-finite ttl defaults to 2.0 s.
    """
    ttl = finite_float(payload.get("ttl_s")) if isinstance(payload, dict) else None
    ttl = 2.0 if ttl is None else max(1.0, min(10.0, ttl))
    try:
        age = float(age_s)
    except (TypeError, ValueError):
        return False
    return age < ttl


def apply_screen_zones(state, payload):
    """Effective state with screen zones substituted (§2.3 seam).

    A fresh valid payload (caller already filtered freshness/valid)
    replaces zones and grid_stats (grid_stats only when dict, else the
    key is dropped — the S3 path handles absence) and clears the mpv
    error/paused/eof flags: with screen selected, mpv's flags are not
    the video authority. A missing/invalid payload leaves zones
    ABSENT (explicit selection never silently falls back to mpv
    zones). The input state is never mutated.
    """
    effective = dict(state) if isinstance(state, dict) else {}
    zones = payload.get("zones") if isinstance(payload, dict) else None
    if not (isinstance(payload, dict) and payload.get("valid")
            and isinstance(zones, dict)):
        effective.pop("zones", None)
        effective.pop("grid_stats", None)
        return effective
    effective["zones"] = zones
    if isinstance(payload.get("grid_stats"), dict):
        effective["grid_stats"] = payload["grid_stats"]
    else:
        effective.pop("grid_stats", None)
    for flag in ("error", "paused", "eof"):
        effective.pop(flag, None)
    return effective


def synthesize_system_audio(payload):
    """Audio dict for Reaction._read_audio from an audio-signal payload.

    Keys mirror exactly what _read_audio and director.audio_from_lua
    consume (rms/l for fallback, peak, crest, zcr, bands, band_peaks).
    band_peaks passes through as-is: _read_audio tolerates missing/None
    peaks (hot_db falls back to the RMS band value), so copying bands
    AS peaks would fabricate attack levels — deliberately not done.
    """
    if not isinstance(payload, dict):
        return None
    return {
        "rms": payload.get("rms_db"),
        "peak": payload.get("peak_db"),
        "crest": payload.get("crest_db"),
        "zcr": payload.get("zcr"),
        "l": payload.get("l"),
        "r": payload.get("r"),
        "bands": payload.get("bands_db"),
        "band_peaks": payload.get("band_peaks_db"),
    }


def apply_system_audio(state, payload):
    """Effective state with synthesized system audio (or audio absent)."""
    effective = dict(state) if isinstance(state, dict) else {}
    audio = synthesize_system_audio(payload)
    if audio is None or not payload.get("valid"):
        effective.pop("audio", None)
        return effective
    effective["audio"] = audio
    return effective


def director_effect_gates_from_args(args) -> dict:
    """Resolve effect gates from CLI args (all default permissive).

    Keys are the REAL director.py names: continuous effects
    breathing/candle_flicker/heartbeat/suspense_swell, transient
    beat_pulse (gate --director-effect-beat) and the flash family
    (jump_scare + cut, gate --director-effect-flash), plus `master`.
    """
    def _gate(attr):
        return bool(getattr(args, attr, True))

    return {
        "master": _gate("director_effects"),
        "breathing": _gate("director_effect_breathing"),
        "candle_flicker": _gate("director_effect_candle"),
        "heartbeat": _gate("director_effect_heartbeat"),
        "suspense_swell": _gate("director_effect_suspense"),
        "beat_pulse": _gate("director_effect_beat"),
        "flash": _gate("director_effect_flash"),
    }


def director_stats_block(info, enabled: bool):
    """Stats payload block for the Director (diagnostics only, S2 §9).

    Off (or no decision seen yet) -> None and run_sync adds no key.
    """
    if not enabled or not info:
        return None
    return {
        "mood": info.get("mood"),
        "confidence": info.get("confidence"),
        "intensity": info.get("intensity"),
        "amount_scale": info.get("amount_scale"),
        "reaction_pref": info.get("reaction_pref"),
        "continuous_effect": info.get("continuous_effect"),
        "transient": list(info.get("transient_kinds") or ()),
        "video_valid": info.get("video_valid"),
        "audio_valid": info.get("audio_valid"),
    }

# Legacy five-band layout, lowest first. A `Reaction` built without an explicit
# EQ (old tests, direct API users) keeps these five slices; the panel and CLI
# always pass a `react_eq` list of 2–16 bands with their own frequencies.
BANDS = ("sub", "low", "low-mid", "mid", "high")
BAND_LABELS = {
    "sub": "Sub",
    "low": "Low",
    "low-mid": "Low-mid",
    "mid": "Mid",
    "high": "High",
}
DEFAULT_BAND_COLORS = (
    "#ff5a3c",
    "#fcbe11",
    "#7ad66b",
    "#38bdf8",
    "#a78bfa",
)
# A graphic EQ can use up to 16 analysis bands. The palette cycles after the
# five classic colours so every band still gets a distinct swatch.
BAND_COLOR_PALETTE = DEFAULT_BAND_COLORS + (
    "#f472b6",
    "#2dd4bf",
    "#fb923c",
    "#a3e635",
    "#67e8f9",
    "#c084fc",
    "#f87171",
    "#facc15",
    "#4ade80",
    "#60a5fa",
    "#e879f9",
)
# Group colours are independent of the band palette: groups are a mixer
# concept, not an EQ band. The panel cycles this list for new groups.
GROUP_COLOR_PALETTE = (
    "#fcbe11",
    "#2dd4bf",
    "#38bdf8",
    "#c084fc",
    "#f87171",
    "#facc15",
    "#4ade80",
    "#fb923c",
)
MAX_BANDS = 16
MIN_BANDS = 2
DEFAULT_EQ_BANDS = 8
EQ_DEFAULT_Q = 1.4
EQ_Q_MIN = 0.1
EQ_Q_MAX = 18.0
# Every shape carries a detection gain. On a bell or band pass it moves the
# curve; on a cut, notch or flat band it trims how much of the shaped level
# still reaches the lights. It never touches mpv's output.
EQ_GAIN_TYPES = ("bell", "bandpass", "highpass", "lowpass", "notch", "flat")
# Detection shapes. `bell` is the gentle two-pole band the original analyser
# emulated; the cuts and the band pass reuse the same centre and Q but let the
# band isolate everything below or above it, or a steeper slice around it.
EQ_BAND_TYPES = ("bell", "bandpass", "highpass", "lowpass", "notch", "flat")
EQ_TYPE_LABELS = {
    "bell": "Bell",
    "bandpass": "Band pass",
    "highpass": "Low cut",
    "lowpass": "High cut",
    "notch": "Notch",
    "flat": "Flat",
}
EQ_SLOPES = (12, 24, 48)
EQ_DEFAULT_SLOPE = 24
EQ_GAIN_LIMIT = 18.0
EQ_SCALE_MIN = 0.0
EQ_SCALE_MAX = 200.0
EQ_SCALE_DEFAULT = 100.0
# Adaptive Q narrows a band as its gain rises, the way the panel's EQ Eight
# emulation does. It only changes the analyser filters, never mpv's audio.
EQ_ADAPTIVE_GAIN = 14.0
EQ_FREQ_MIN = 20.0
EQ_FREQ_MAX = 20000.0
EQ_FREQ_LOW = 32.0
EQ_FREQ_HIGH = 16000.0
# Active-band detection ignores a band until it rises this far above its own
# slow noise floor, then holds it briefly so a drum hit does not flicker.
ACTIVE_MARGIN_DB = 4.0
ACTIVE_HOLD = 0.18
# Compressor auto modes, inspired by the SSL G bus and API 2500. They shape the
# envelope only; the audio leaves mpv untouched.
AUTO_MODES = {
    "off": "Off",
    "ssl": "SSL",
    "api": "API 2500",
    "hybrid": "Hybrid",
}
AUTO_HINTS = {
    "off": "Fixed attack and release from the knobs.",
    "ssl": "Program-dependent dual release: quick on hits, slow on sustained level.",
    "api": "Softer knee and a gentle low-end thrust, with a steadier release.",
    "hybrid": "SSL-style dual release with the API soft knee and low-end thrust.",
}
# Audio colours do not have to follow the per-band swatches. The mode picks
# where the colour comes from; `bands` keeps the old per-band behaviour.
AUDIO_COLOR_MODES = {
    "bands": "Bands",
    "spectrum": "Spectrum",
    "rainbow": "Rainbow",
    "range": "Color range",
    "level": "Level blend",
    "single": "Single color",
}
AUDIO_COLOR_HINTS = {
    "bands": "One bulb follows the mix; more bulbs split the EQ bands.",
    "spectrum": "A fixed spectral spread across the EQ bands.",
    "rainbow": "Hue drifts over time with an offset for every bulb.",
    "range": "Eight independent colours spread from bass to treble across the bulbs.",
    "level": "Blend from the soft color to the loud color as the level rises.",
    "single": "Every bulb uses one fixed color.",
}
DEFAULT_AUDIO_COLOR_A = "#fcbe11"
DEFAULT_AUDIO_COLOR_B = "#38bdf8"
# `range` is an eight-stop gradient, not a two-colour blend. The stops run
# from bass to treble and are independent of the EQ's own band count.
DEFAULT_AUDIO_COLOR_RANGE = (
    "#E53935",  # 1 sub-bass
    "#FB8C00",  # 2 bass
    "#FDD835",  # 3 low-mid
    "#7CB342",  # 4 mid
    "#00ACC1",  # 5 high-mid
    "#1E88E5",  # 6 presence
    "#5E35B1",  # 7 brilliance
    "#8E24AA",  # 8 air
)
AUDIO_COLOR_RANGE_STOPS = len(DEFAULT_AUDIO_COLOR_RANGE)
RANGE_COLOR_LABELS = (
    ("20–60", "Sub-bass", "20–60 Hz"),
    ("60–250", "Bass", "60–250 Hz"),
    ("250–500", "Low-mid", "250–500 Hz"),
    ("500–2k", "Mid", "500 Hz–2 kHz"),
    ("2–4k", "High-mid", "2–4 kHz"),
    ("4–6k", "Presence", "4–6 kHz"),
    ("6–12k", "Brilliance", "6–12 kHz"),
    ("12–20k", "Air", "12–20 kHz"),
)
PROFILE_LABELS = {
    "soft": "Soft",
    "balanced": "Balanced",
    "strong": "Strong",
}

# Room and TV defaults. The living room is 3.6 x 3.3 m with a 2.40 m ceiling
# (28.5 m3, 11.9 m2): two bulbs can dominate it, so every effect stays modest.
REACTION_TARGET = 0.45
REACTION_SPAN = 0.35
REACTION_FLOOR = 0.35
EQUALIZE_TAU = 4.0
# Optional measured-light input. A sensor bridge writes `lux.json` in the
# runtime directory; Auto Lux applies it as a brightness layer over any
# reaction while it is fresh and drops it when it goes stale. 65535 lx is the
# ceiling the bridge and the parser accept; the sketch clamps brighter sensors.
LUX_MAX = 65535.0
LUX_STALE_SECONDS = 5.0
LUX_TARGET = 50.0
LUX_TARGET_MAX = 5000.0
CUT_THRESHOLD = 0.22
CUT_SECONDS = 0.12
CUT_COOLDOWN = 1.5
CUT_PER_MINUTE = 6
CUT_SPAN = 0.22
MOTION_SPAN = 0.28
MOTION_TAU = 0.35
MOTION_DISTANCE = 0.12
BEAT_THRESHOLD_DB = 3.0
BEAT_COOLDOWN = 0.12
# `span` is the headroom kept between hits: 0.75 means the bulbs idle at 25 %
# of the configured brightness and the flash covers the rest. That gap is what
# makes the pulse read as a strobe instead of a tremble.
BEAT_SPAN = 0.75
VU_LOW_DB = -45.0
VU_HIGH_DB = -12.0
VU_SPAN = 1.0

# Audio dynamics, in the spirit of a bus compressor. `threshold` is the dBFS
# gate where the bulbs start to open, `attack` and `release` are the envelope
# in seconds, and `punch` is how hard the levels above the gate drive the
# brightness. A punch above 1 lifts the middle of the window, so a hit lands
# near full instead of halfway: that is what reads as a pulse.
AUDIO_THRESHOLD_DB = -18.0
AUDIO_ATTACK = 0.001
AUDIO_RELEASE = 0.055
AUDIO_PUNCH = 3.0
AUDIO_CEILING_DB = -6.0
# The gate must leave room to move. Without this floor, raising the threshold
# toward the ceiling collapses the window to a couple of dB and the bulbs turn
# into an on/off switch. The window only widens: a profile ceiling that is
# already farther away still wins.
AUDIO_WINDOW_DB = 12.0
# Bypassing the dynamics device removes the gate and the punch curve, so the
# bulbs follow a plain dBFS window instead. The range sits where most music
# lives: quiet passages still glow and a loud master does not pin the meter.
AUDIO_BYPASS_LOW_DB = -48.0
AUDIO_BYPASS_HIGH_DB = -6.0
# The balanced beat profile shares the audio envelope defaults.
BEAT_ATTACK = AUDIO_ATTACK
BEAT_RELEASE = AUDIO_RELEASE

# Named starting points for the threshold/attack/release/punch controls. The
# panel writes the four values when one is chosen; the CLI reaches the same
# place with --react-profile and the individual flags.
AUDIO_PRESETS = {
    "mellow": {
        "label": "Smooth",
        "threshold": -28.0,
        "attack": 12.0,
        "release": 200.0,
        "punch": 1.4,
        "hint": "Slow swells; the bulbs breathe with the track, no flashing.",
    },
    "glue": {
        "label": "Steady",
        "threshold": -24.0,
        "attack": 6.0,
        "release": 120.0,
        "punch": 2.0,
        "hint": "Even pulses that follow the mix without strobing.",
    },
    "punch": {
        "label": "Punchy",
        "threshold": -18.0,
        "attack": 1.0,
        "release": 55.0,
        "punch": 3.0,
        "hint": "Sharp hits on every beat; the default.",
    },
    "strobe": {
        "label": "Strobe",
        "threshold": -14.0,
        "attack": 0.0,
        "release": 30.0,
        "punch": 4.0,
        "hint": "Only the loudest hits flash; the most extreme.",
    },
}

# Audio follows a faster clock than the video capture. The analyser metadata
# changes on every audio frame, so a 30 Hz state file keeps kicks and meter
# movements from being rounded down to the frame rate. Video analysis still
# obeys the sampling profile; only the heartbeat is faster.
AUDIO_FPS = 30.0
# A sample peak this many dB above the RMS is treated as the current level.
# Pure RMS sounds smooth but hides the attack of a kick; pure peak saturates
# on every mastered track. Taking the hotter of the two keeps the punch.
AUDIO_PEAK_DB = 8.0

# Motion still uses the shared low-pass below. VU uses the asymmetric envelope
# in `Reaction.dimming`, so a hit reaches the bulb on the next send tick while
# the fall-back stays visible.
REACTION_SMOOTH = 0.08
# Audio-only files have no zone colour, so the bulbs hold this warm base while
# the beat or the VU meter drives their brightness.
REACTION_FALLBACK_RGB = (255, 190, 120)

# One profile id per intensity level, shared by every reaction that has
# profiles. The values replace the module defaults above; `react_amount`
# still scales the spans, so a profile and the strength knob compose.
REACTION_PROFILES = {
    "equalize": {
        "soft": {
            "span": 0.20,
            "tau": 6.0,
            "floor": 0.55,
            "hint": "Small, slow corrections; keeps the room's mood.",
        },
        "balanced": {
            "span": REACTION_SPAN,
            "tau": EQUALIZE_TAU,
            "floor": REACTION_FLOOR,
            "hint": "The default: visible correction without pumping.",
        },
        "strong": {
            "span": 0.55,
            "tau": 2.0,
            "floor": 0.20,
            "hint": "Large, fast corrections; the room tracks the scene.",
        },
    },
    "cut": {
        "soft": {
            "threshold": 0.30,
            "cooldown": 2.5,
            "per_minute": 3,
            "span": 0.15,
            "seconds": 0.10,
            "hint": "Only obvious cuts, with gentle headroom.",
        },
        "balanced": {
            "threshold": CUT_THRESHOLD,
            "cooldown": CUT_COOLDOWN,
            "per_minute": CUT_PER_MINUTE,
            "span": CUT_SPAN,
            "seconds": CUT_SECONDS,
            "hint": "Responsive without flashing on camera moves.",
        },
        "strong": {
            "threshold": 0.14,
            "cooldown": 0.8,
            "per_minute": 12,
            "span": 0.35,
            "seconds": 0.16,
            "hint": "Picks up small cuts and flashes harder.",
        },
    },
    "motion": {
        "soft": {
            "span": 0.18,
            "tau": 0.55,
            "distance": 0.18,
            "hint": "Subtle lift for movement.",
        },
        "balanced": {
            "span": MOTION_SPAN,
            "tau": MOTION_TAU,
            "distance": MOTION_DISTANCE,
            "hint": "The default balance of calm and punch.",
        },
        "strong": {
            "span": 0.40,
            "tau": 0.20,
            "distance": 0.07,
            "hint": "Action scenes drive the bulbs hard.",
        },
    },
    "beat": {
        "soft": {
            "threshold": 4.5,
            "cooldown": 0.28,
            "span": 0.55,
            "gate": -30.0,
            "high": -12.0,
            "attack": 0.012,
            "release": 0.20,
            "punch": 1.4,
            "hint": "Only clear hits; slow, rounded flashes with headroom.",
        },
        "balanced": {
            "threshold": BEAT_THRESHOLD_DB,
            "cooldown": BEAT_COOLDOWN,
            "span": BEAT_SPAN,
            "gate": AUDIO_THRESHOLD_DB,
            "high": AUDIO_CEILING_DB,
            "attack": AUDIO_ATTACK,
            "release": AUDIO_RELEASE,
            "punch": AUDIO_PUNCH,
            "hint": "The default: hard, short flashes on the beat.",
        },
        "strong": {
            "threshold": 1.5,
            "cooldown": 0.09,
            "span": 0.95,
            "gate": -14.0,
            "high": -2.0,
            "attack": 0.0,
            "release": 0.030,
            "punch": 4.0,
            "hint": "Sensitive, full-scale strobes on almost every hit.",
        },
    },
    "vu": {
        "soft": {
            "high": -12.0,
            "span": 0.70,
            "gate": -30.0,
            "attack": 0.012,
            "release": 0.20,
            "punch": 1.4,
            "hint": "Slow, rounded fades; the meter breathes with the track.",
        },
        "balanced": {
            "high": AUDIO_CEILING_DB,
            "span": VU_SPAN,
            "gate": AUDIO_THRESHOLD_DB,
            "attack": AUDIO_ATTACK,
            "release": AUDIO_RELEASE,
            "punch": AUDIO_PUNCH,
            "hint": "The default: a punchy −18…−6 dBFS pulse meter.",
        },
        "strong": {
            "high": -2.0,
            "span": 1.0,
            "gate": -14.0,
            "attack": 0.0,
            "release": 0.030,
            "punch": 4.0,
            "hint": "Full-scale, fast; quiet parts go dark and hits strobe.",
        },
    },
}


def finite_float(value):
    """A finite float, or None for missing, NaN and infinite values."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def read_lux(path: Path, max_age=LUX_STALE_SECONDS):
    """Read `{"lux": 42.5}` from `path`, or None when it is missing or stale.

    The bridge owns the file; the sync only reads it. A malformed body, a
    boolean, a negative value or a value above `LUX_MAX` is treated exactly
    like a missing file, so a broken sensor never changes the look.
    """
    try:
        stat = path.stat()
        if max_age is not None and time.time() - stat.st_mtime > max_age:
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    value = payload.get("lux")
    if isinstance(value, bool):
        return None
    value = finite_float(value)
    if value is None or value < 0.0 or value > LUX_MAX:
        return None
    return value


def band_for(index: int, count: int, bands: int = len(BANDS)):
    """Which analysis band bulb `index` follows; None means overall.

    With more bulbs than bands the assignment repeats, so every bulb still has
    a band. With fewer bulbs the bands are spread from low to high.
    """
    bands = max(MIN_BANDS, min(MAX_BANDS, int(bands)))
    if count <= 1:
        return None
    if count > bands:
        return index % bands
    return int(round(index * (bands - 1) / (count - 1)))


def default_eq_freqs(count: int):
    """Log-spaced band centres between 32 Hz and 16 kHz."""
    count = max(MIN_BANDS, min(MAX_BANDS, int(count)))
    ratio = (EQ_FREQ_HIGH / EQ_FREQ_LOW) ** (1.0 / (count - 1))
    return [EQ_FREQ_LOW * ratio**index for index in range(count)]


def normalize_eq_bands(value, count=None):
    """Per-band frequency, shape, Q, slope, gain, lamp, solo and enabled flag.

    Bands are kept in frequency order so the panel's low-to-high palette and
    the legacy crossover fallback stay stable. A missing or malformed entry
    falls back to a log-spaced default at that position, so the rest of the
    curve never shifts. Unknown shapes become `bell`, and a slope snaps to the
    nearest of 12, 24 or 48 dB/oct.
    """
    raw = list(value) if isinstance(value, (list, tuple)) else []
    if count is None:
        count = len(raw) if raw else DEFAULT_EQ_BANDS
    try:
        count = int(count)
    except (TypeError, ValueError):
        count = DEFAULT_EQ_BANDS
    count = max(MIN_BANDS, min(MAX_BANDS, count))
    defaults = default_eq_freqs(count)
    bands = []
    for index in range(count):
        item = raw[index] if index < len(raw) else None
        if not isinstance(item, dict):
            item = {}
        freq = finite_float(item.get("freq"))
        gain = finite_float(item.get("gain"))
        q = finite_float(item.get("q"))
        kind = (
            str(item.get("type") or "bell")
            .strip()
            .lower()
            .replace("-", "")
            .replace(" ", "")
        )
        if kind not in EQ_BAND_TYPES:
            kind = "bell"
        slope = finite_float(item.get("slope"))
        if slope is None:
            slope = EQ_DEFAULT_SLOPE
        elif slope >= 36:
            slope = 48
        elif slope >= 18:
            slope = 24
        else:
            slope = 12
        solo = item.get("solo") is True or item.get("solo") == 1
        enabled = item.get("enabled", True)
        enabled = not (enabled is False or enabled == 0)
        try:
            lamp = int(item.get("lamp"))
        except (TypeError, ValueError):
            lamp = -1
        bands.append(
            {
                "freq": round(
                    max(
                        EQ_FREQ_MIN,
                        min(
                            EQ_FREQ_MAX,
                            freq if freq is not None else defaults[index],
                        ),
                    ),
                    2,
                ),
                "type": kind,
                "gain": round(
                    max(
                        -EQ_GAIN_LIMIT,
                        min(
                            EQ_GAIN_LIMIT,
                            gain if gain is not None else 0.0,
                        ),
                    ),
                    2,
                ),
                "q": round(max(EQ_Q_MIN, min(EQ_Q_MAX, q if q is not None else EQ_DEFAULT_Q)), 2),
                "slope": slope,
                "lamp": max(-1, lamp),
                "solo": solo,
                "enabled": enabled,
            }
        )
    bands.sort(key=lambda band: band["freq"])
    return bands


def eq_band_allows_gain(band) -> bool:
    """Whether a shape uses a detection gain at all."""
    return str(band.get("type") or "bell") in EQ_GAIN_TYPES


def band_key(band) -> str:
    """Stable identity of one EQ band for per-group gains (Stage 6.2).

    Canonical geometry key built only from normalized band values, so every
    producer (panel, CLI, Reaction) derives the identical key for the same
    band whatever the plan order. Frequency and Q use fixed two-decimal
    formatting (locale-independent); slope and type are already canonical
    after `normalize_eq_bands`. Bands with identical geometry share a key
    and therefore a per-group gain.
    """
    return (
        f"f{float(band.get('freq', 0.0)):.2f}|{band.get('type') or 'bell'}"
        f"|{int(band.get('slope', EQ_DEFAULT_SLOPE))}"
        f"|{float(band.get('q', EQ_DEFAULT_Q)):.2f}"
    )


def eq_effective_q(band, adaptive: bool = True) -> float:
    """Base Q, optionally narrowed as the band's gain rises.

    This only affects the analyser filters. The config keeps the base Q so the
    panel can show it and turning adaptive Q off restores it exactly.
    """
    q = max(EQ_Q_MIN, min(EQ_Q_MAX, float(band.get("q", EQ_DEFAULT_Q))))
    if not adaptive or not eq_band_allows_gain(band):
        return round(q, 2)
    gain = abs(float(band.get("gain", 0.0)))
    return round(max(EQ_Q_MIN, min(EQ_Q_MAX, q * (1.0 + gain / EQ_ADAPTIVE_GAIN))), 2)


def lua_eq_bands(bands, adaptive: bool = True):
    """The band plan the Lua analyser needs, with the effective Q baked in."""
    out = []
    for band in bands:
        item = dict(band)
        item["q"] = eq_effective_q(band, adaptive)
        out.append(item)
    return out


def eq_splits(bands):
    """Crossover frequencies between adjacent EQ bands, lowest first.

    The boundary sits between the two bands' Q-derived edges. Equal Qs put it
    on the geometric mean of the centres; a narrower band keeps more of its
    own space. Values are nudged to stay strictly increasing for acrossover.
    """
    centers = [float(band["freq"]) for band in bands]
    splits = []
    for index in range(len(centers) - 1):
        first = max(EQ_Q_MIN, float(bands[index].get("q", EQ_DEFAULT_Q)))
        second = max(EQ_Q_MIN, float(bands[index + 1].get("q", EQ_DEFAULT_Q)))
        high = centers[index] * 2.0 ** (0.5 / first)
        low = centers[index + 1] * 2.0 ** (-0.5 / second)
        split = math.sqrt(max(1.0, high) * max(1.0, low))
        split = max(centers[index] * 1.001, min(centers[index + 1] * 0.999, split))
        split = max(EQ_FREQ_MIN, min(EQ_FREQ_MAX, split))
        if splits and split <= splits[-1]:
            split = splits[-1] * 1.001
        splits.append(round(split, 2))
    return splits


def eq_thrust_db(freq: float) -> float:
    """Gentle low-end de-emphasis used by the API-inspired auto modes."""
    if freq < 120.0:
        return -3.0
    if freq < 250.0:
        return -1.5
    return 0.0


def format_freq(value: float) -> str:
    """Compact frequency label for the EQ's band columns."""
    value = float(value)
    if value >= 1000.0:
        text = f"{value / 1000.0:.1f}".rstrip("0").rstrip(".")
        return f"{text}k"
    return f"{round(value)}"


def normalize_band_colors(value, count: int = len(BANDS)):
    """RGB triplets, in band order, from hex strings or RGB tuples.

    A missing or malformed entry falls back to that band's palette colour, so
    the remaining bands never shift position.
    """
    raw = list(value) if isinstance(value, (list, tuple)) else []
    count = max(MIN_BANDS, min(MAX_BANDS, int(count)))
    colors = []
    for index in range(count):
        item = raw[index] if index < len(raw) else None
        try:
            if isinstance(item, str):
                colors.append(hex_to_rgb(item))
            else:
                channels = tuple(int(channel) for channel in item)
                if len(channels) != 3:
                    raise ValueError
                colors.append(
                    tuple(max(0, min(255, channel)) for channel in channels)
                )
        except (TypeError, ValueError):
            colors.append(hex_to_rgb(BAND_COLOR_PALETTE[index % len(BAND_COLOR_PALETTE)]))
    return tuple(colors)


def normalize_audio_color(value, fallback=DEFAULT_AUDIO_COLOR_A):
    """One RGB triplet from a hex string or RGB tuple, with a safe fallback."""
    try:
        if isinstance(value, str):
            return hex_to_rgb(value)
        channels = tuple(int(channel) for channel in value)
        if len(channels) != 3:
            raise ValueError
        return tuple(max(0, min(255, channel)) for channel in channels)
    except (TypeError, ValueError):
        return hex_to_rgb(fallback)


def blend_rgb(first, second, ratio: float):
    """Linear blend between two RGB triplets; `ratio` 0 is first, 1 is second."""
    t = max(0.0, min(1.0, float(ratio)))
    return tuple(
        clamp8(a + (b - a) * t) for a, b in zip(first, second)
    )


def normalize_audio_color_range(value):
    """Eight RGB stops for the `range` gradient, with per-stop fallbacks.

    A missing, short or malformed list keeps whatever valid stops it has and
    fills the rest from ``DEFAULT_AUDIO_COLOR_RANGE``. This is the lenient path
    used by configs and by direct ``Reaction`` users; the CLI has a strict
    parser below so a typo in a flag is reported instead of hidden.
    """
    raw = list(value) if isinstance(value, (list, tuple)) else []
    stops = []
    for index in range(AUDIO_COLOR_RANGE_STOPS):
        fallback = DEFAULT_AUDIO_COLOR_RANGE[index]
        item = raw[index] if index < len(raw) else fallback
        stops.append(normalize_audio_color(item, fallback))
    return tuple(stops)


def parse_audio_color_range(value):
    """Strict eight-stop parser for the CLI flag."""
    raw = value
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as error:
            raise ValueError("expected a JSON list of eight hex colors") from error
    if not isinstance(raw, (list, tuple)) or len(raw) != AUDIO_COLOR_RANGE_STOPS:
        raise ValueError(
            f"expected {AUDIO_COLOR_RANGE_STOPS} comma-separated hex colors"
        )
    return tuple(hex_to_rgb(item) for item in raw)


def _srgb_to_linear(channel: float) -> float:
    value = max(0.0, min(1.0, float(channel) / 255.0))
    if value <= 0.04045:
        return value / 12.92
    return ((value + 0.055) / 1.055) ** 2.4


def _linear_to_srgb(value: float) -> float:
    value = max(0.0, min(1.0, float(value)))
    if value <= 0.0031308:
        return value * 12.92 * 255.0
    return (1.055 * value ** (1.0 / 2.4) - 0.055) * 255.0


if hasattr(math, "cbrt"):
    _cube_root = math.cbrt
else:

    def _cube_root(value):
        # math.cbrt arrived in 3.11; the supported floor is 3.9.
        return math.copysign(abs(value) ** (1.0 / 3.0), value) if value else 0.0


def rgb_to_oklab(rgb):
    """Convert an sRGB triplet to OKLab for perceptually even blends.

    The engine stores and sends 8-bit sRGB, but interpolating those channels
    directly darkens and muddies the midpoints between saturated hues. OKLab
    keeps the gradient's lightness and chroma continuous, so the eight stops
    read as one smooth ramp on the bulbs.
    """
    r, g, b = (_srgb_to_linear(channel) for channel in rgb)
    l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    l_, m_, s_ = (_cube_root(value) for value in (l, m, s))
    return (
        0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
        1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
        0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_,
    )


def oklab_to_rgb(lab):
    """Convert OKLab back to a clamped 8-bit sRGB triplet."""
    lightness, a, b = (float(value) for value in lab)
    l_ = lightness + 0.3963377774 * a + 0.2158037573 * b
    m_ = lightness - 0.1055613458 * a - 0.0638541728 * b
    s_ = lightness - 0.0894841775 * a - 1.2914855480 * b
    l, m, s = (value**3 for value in (l_, m_, s_))
    r = 4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    blue = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
    return tuple(clamp8(_linear_to_srgb(value)) for value in (r, g, blue))


def blend_oklab(first, second, ratio: float):
    """Perceptual blend between two sRGB triplets in OKLab."""
    t = max(0.0, min(1.0, float(ratio)))
    if t <= 0.0:
        return tuple(first)
    if t >= 1.0:
        return tuple(second)
    start = rgb_to_oklab(first)
    end = rgb_to_oklab(second)
    return oklab_to_rgb(
        tuple(a + (b - a) * t for a, b in zip(start, end))
    )


def gradient_rgb(stops, position: float):
    """Sample an evenly spaced OKLab gradient.

    ``position`` runs 0..1 from the first stop to the last. With eight stops
    and eight bulbs the callers pass 0, 1/7 … 1, which returns the eight
    configured colours exactly; with any other bulb count the same function
    interpolates the full ramp instead of truncating it.
    """
    colors = tuple(stops)
    if not colors:
        return (0, 0, 0)
    if len(colors) == 1:
        return tuple(colors[0])
    t = max(0.0, min(1.0, float(position)))
    scaled = t * (len(colors) - 1)
    index = int(math.floor(scaled))
    if index >= len(colors) - 1:
        return tuple(colors[-1])
    fraction = scaled - index
    if fraction <= 1e-9:
        return tuple(colors[index])
    if fraction >= 1.0 - 1e-9:
        return tuple(colors[index + 1])
    return blend_oklab(colors[index], colors[index + 1], fraction)


def parse_band_colors(value, count: int = len(BANDS)):
    """Parse comma-separated hex colors for the configured band count."""
    parts = [part.strip() for part in str(value).split(",") if part.strip()]
    count = max(MIN_BANDS, min(MAX_BANDS, int(count)))
    if len(parts) != count:
        raise ValueError(f"expected {count} comma-separated colors")
    return tuple(hex_to_rgb(part) for part in parts)


def scene_luma(rgb) -> float:
    """Rec. 709 luma of an RGB triplet, normalised to 0..1.

    The Lua script samples pixel colours; this mirrors the weights it uses for
    letterbox detection so Equalize and the edge crop agree on "bright".
    """
    r, g, b = (float(channel) for channel in rgb)
    return max(0.0, min(1.0, (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0))


def rgb_distance(first, second) -> float:
    """Mean absolute channel difference, 0..1. Used for cuts and motion."""
    a = [float(channel) for channel in first]
    b = [float(channel) for channel in second]
    if len(a) != 3 or len(b) != 3:
        return 0.0
    return sum(abs(a[index] - b[index]) for index in range(3)) / 765.0


def hue_shift(rgb, degrees: float):
    """Rotate the hue of an RGB triplet, keeping saturation and value."""
    r, g, b = (max(0.0, min(1.0, channel / 255.0)) for channel in rgb)
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    h = (h + float(degrees) / 360.0) % 1.0
    r, g, b = colorsys.hsv_to_rgb(h, s, v)
    return (clamp8(r * 255), clamp8(g * 255), clamp8(b * 255))


def hsv_rgb(hue: float, saturation: float = 0.9, value: float = 1.0):
    """An RGB triplet from a hue in turns, clamped to 0..255 channels."""
    r, g, b = colorsys.hsv_to_rgb(
        float(hue) % 1.0,
        max(0.0, min(1.0, float(saturation))),
        max(0.0, min(1.0, float(value))),
    )
    return (clamp8(r * 255), clamp8(g * 255), clamp8(b * 255))


def equalize_gain(
    luma: float,
    target: float = REACTION_TARGET,
    span: float = REACTION_SPAN,
    floor: float = REACTION_FLOOR,
) -> float:
    """Brightness multiplier that pulls a scene luma toward `target`.

    A bright scene (luma above target) returns a multiplier below 1 and a dark
    scene returns one above 1. The correction is capped at `±span` and never
    falls below `floor`, so the room cannot be driven to black.
    """
    target = max(0.05, min(0.95, float(target)))
    span = max(0.0, min(1.0, float(span)))
    floor = max(0.0, min(1.0, float(floor)))
    gain = target / max(0.04, float(luma))
    gain = max(1.0 - span, min(1.0 + span, gain))
    return max(floor, gain)


def lux_gain(
    lux: float,
    target: float = LUX_TARGET,
    span: float = REACTION_SPAN,
    floor: float = REACTION_FLOOR,
) -> float:
    """Brightness multiplier that pulls measured lux toward `target`.

    Same shape and limits as `equalize_gain`, but the ratio is illuminance:
    a room at half the target wants a 2x boost before the profile's span caps
    it. That cap (and the reaction strength) is what keeps the loop stable
    when the bulbs themselves contribute to the reading.
    """
    lux = max(0.1, min(LUX_MAX, float(lux)))
    target = max(1.0, min(LUX_TARGET_MAX, float(target)))
    span = max(0.0, min(1.0, float(span)))
    floor = max(0.0, min(1.0, float(floor)))
    gain = target / lux
    gain = max(1.0 - span, min(1.0 + span, gain))
    return max(floor, gain)


def vu_level(db, low: float = VU_LOW_DB, high: float = VU_HIGH_DB) -> float:
    """Map a negative dBFS value onto 0..1; silence and `None` are zero."""
    if db is None:
        return 0.0
    try:
        value = float(db)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(value):
        return 0.0
    return max(0.0, min(1.0, (value - low) / (high - low)))


def pulse_level(
    db,
    threshold: float = AUDIO_THRESHOLD_DB,
    ceiling: float = AUDIO_CEILING_DB,
    punch: float = AUDIO_PUNCH,
) -> float:
    """Map a dBFS level onto 0..1 with a gate and a punch curve.

    Below `threshold` the bulbs idle. The window up to `ceiling` reaches full
    scale, but it never shrinks below `AUDIO_WINDOW_DB`: a high gate keeps a
    usable range instead of turning the meter into an on/off switch. `punch`
    raises the middle of that window, so a hit lands near full instead of
    halfway; that is the difference between a smooth meter and a visible pulse.
    """
    value = finite_float(db)
    if value is None:
        return 0.0
    low = float(threshold)
    high = max(low + AUDIO_WINDOW_DB, float(ceiling))
    level = (value - low) / (high - low)
    level = max(0.0, min(1.0, level))
    return level ** (1.0 / max(1.0, float(punch)))


def direct_level(
    db,
    low: float = AUDIO_BYPASS_LOW_DB,
    high: float = AUDIO_BYPASS_HIGH_DB,
) -> float:
    """Map dBFS onto 0..1 without a gate or a punch curve.

    This is the bypass path of the dynamics device: a plain window, no
    threshold and no exponent, so the bulbs follow the music instead of being
    shaped by the compressor-style curve.
    """
    value = finite_float(db)
    if value is None:
        return 0.0
    low = float(low)
    high = max(low + 1.0, float(high))
    return max(0.0, min(1.0, (value - low) / (high - low)))


def hot_db(rms, peak, peak_db: float = AUDIO_PEAK_DB):
    """The hotter of RMS and sample peak, with a fixed peak headroom.

    RMS is the level people hear over a moment; the sample peak carries the
    attack of a kick or a snare. Subtracting `peak_db` before the comparison
    keeps a mastered track from sitting at full scale all the time.
    """
    rms = finite_float(rms)
    peak = finite_float(peak)
    values = []
    if rms is not None:
        values.append(rms)
    if peak is not None:
        values.append(peak - peak_db)
    return max(values) if values else None


def beat_pulse(
    age: float, attack: float = BEAT_ATTACK, release: float = BEAT_RELEASE
) -> float:
    """Envelope of one beat: a short attack ramp and a linear decay."""
    if age < 0.0:
        return 0.0
    if attack > 0.0 and age < attack:
        return age / attack
    if age <= attack + release:
        return 1.0 - (age - attack) / release if release > 0.0 else 0.0
    return 0.0


def cut_pulse(age: float, seconds: float = CUT_SECONDS) -> float:
    """A cut is a square flash: full brightness for `seconds`, then nothing."""
    return 1.0 if 0.0 <= age < seconds else 0.0


class Reaction:
    """State for one reactive mode, updated per frame and sampled per send.

    Video modes read `zones`; audio modes read the `audio` object the Lua
    script adds only while `beat` or `vu` is selected. Colour changes are made
    on the raw zone colours before saturation/gamma, brightness changes are
    applied per bulb at send time so short pulses are not lost between frames.
    """

    def __init__(
        self,
        mode: str = "color",
        amount: float = 0.8,
        target: float = REACTION_TARGET,
        profile: str = "balanced",
        bands=None,
        threshold=None,
        attack=None,
        release=None,
        punch=None,
        color_mode: str = "bands",
        color_a=None,
        color_b=None,
        color_range=None,
        range_order=None,
        eq=None,
        auto: str = "off",
        active_bands: bool = False,
        lux_target: float = LUX_TARGET,
        auto_lux: bool = False,
        eq_on: bool = True,
        comp_on: bool = True,
        eq_scale: float = EQ_SCALE_DEFAULT,
        eq_adaptive: bool = True,
    ):
        self.mode = mode if mode in REACTIONS else "color"
        self.amount = max(0.0, min(1.0, float(amount)))
        self.target = max(0.05, min(0.95, float(target)))
        self.lux_target = max(1.0, min(LUX_TARGET_MAX, float(lux_target)))
        self.auto_lux = bool(auto_lux)
        self.profile = profile if profile in PROFILE_LABELS else "balanced"
        # Explicit Dynamics overrides win over profile derivation, at
        # construction and after any later set_mode (S2).
        self._dyn_explicit = {
            "threshold": threshold,
            "attack": attack,
            "release": release,
            "punch": punch,
        }
        # Auto Lux is a layer over every reaction, so it always uses the
        # Equalize profile values: `cut` or `motion` spans would otherwise
        # change the ambient controller just by switching reactions.
        ambient = REACTION_PROFILES.get("equalize", {}).get(self.profile, {})
        self.lux_span = float(ambient.get("span", REACTION_SPAN))
        self.lux_tau = float(ambient.get("tau", EQUALIZE_TAU))
        self.lux_floor = float(ambient.get("floor", REACTION_FLOOR))
        self.audio = self.mode in AUDIO_REACTIONS
        if isinstance(eq, (list, tuple)) and eq:
            self.eq = normalize_eq_bands(eq, len(eq))
        else:
            # Direct Reaction users (and old tests) keep the classic five-band
            # layout; the panel and CLI always pass an explicit EQ.
            self.eq = normalize_eq_bands(None, len(BANDS))
        self.band_count = len(self.eq)
        self.band_colors = normalize_band_colors(bands, self.band_count)
        self.color_mode = color_mode if color_mode in AUDIO_COLOR_MODES else "bands"
        self.color_a = normalize_audio_color(color_a, DEFAULT_AUDIO_COLOR_A)
        self.color_b = normalize_audio_color(color_b, DEFAULT_AUDIO_COLOR_B)
        self.color_range = normalize_audio_color_range(color_range)
        self.range_order = tuple(range_order) if isinstance(range_order, (list, tuple)) else None
        self.auto = auto if auto in AUTO_MODES else "off"
        self.active_bands = bool(active_bands)
        self.eq_on = bool(eq_on)
        self.comp_on = bool(comp_on)
        self.eq_scale = max(EQ_SCALE_MIN, min(EQ_SCALE_MAX, float(eq_scale)))
        self.eq_adaptive = bool(eq_adaptive)
        self._derive_profile_params(self.mode)
        self.last_frame_at = None
        self.luma = None
        self.lux = None
        self.lux_smoothed = None
        self.ambient_gain = 1.0
        self.gain = 1.0
        self.prev_all = None
        self.prev_zones = {}
        self.motion = {}
        self.cut_times = deque()
        self.flash_at = None
        self.last_cut_at = float("-inf")
        self.beat_base = None
        self.beat_at = None
        self.band_db = [None] * self.band_count
        self.band_peak_db = [None] * self.band_count
        self.band_levels = [0.0] * self.band_count
        self.band_bases = [None] * self.band_count
        self.band_at = [None] * self.band_count
        self.band_floor = [None] * self.band_count
        self.band_active_until = [0.0] * self.band_count
        self.pulse_at = {}
        self.assignments = {}
        self.levels = {}
        self.smoothed = {}
        self.vu_env = {}
        self.sustain = {}
        # Stage 6.1: per-IP Dynamics overrides resolved from the mix bus
        # ({ip: dyn-or-None}); detection stays global in this instance.
        self._group_dyn = {}
        # Stage 6.2 (Tier P): per-IP EQ gain overrides ({ip: eq-or-None})
        # resolved from the same bus snapshot. The analyser bank, detection
        # and assignments stay global; only gains/scale resolve per group.
        self._group_eq = {}
        # Director (S2): neutral until set_director installs a Decision;
        # with the flag off these stay 1.0 and behaviour is unchanged.
        self._dir_amount_scale = 1.0
        self._dir_continuous = 1.0
        self._dir_transient = 1.0
        self._dir_transient_kinds = ()

    def _derive_profile_params(self, mode: str) -> None:
        """(Re)derive per-mode profile params for `mode` at the user's
        selected profile. Shared by construction and set_mode (S2);
        explicit Dynamics overrides from construction always win."""
        values = REACTION_PROFILES.get(mode, {}).get(self.profile, {})
        self.eq_span = float(values.get("span", REACTION_SPAN))
        self.eq_tau = float(values.get("tau", EQUALIZE_TAU))
        self.eq_floor = float(values.get("floor", REACTION_FLOOR))
        self.cut_threshold = float(values.get("threshold", CUT_THRESHOLD))
        self.cut_seconds = float(values.get("seconds", CUT_SECONDS))
        self.cut_cooldown = float(values.get("cooldown", CUT_COOLDOWN))
        self.cut_per_minute = int(values.get("per_minute", CUT_PER_MINUTE))
        self.cut_span = float(values.get("span", CUT_SPAN))
        self.motion_span = float(values.get("span", MOTION_SPAN))
        self.motion_tau = float(values.get("tau", MOTION_TAU))
        self.motion_distance = float(values.get("distance", MOTION_DISTANCE))
        self.beat_threshold = float(values.get("threshold", BEAT_THRESHOLD_DB))
        self.beat_cooldown = float(values.get("cooldown", BEAT_COOLDOWN))
        self.beat_span = float(values.get("span", BEAT_SPAN))
        self.beat_attack = float(values.get("attack", BEAT_ATTACK))
        self.beat_release = float(values.get("release", BEAT_RELEASE))
        self.vu_span = float(values.get("span", VU_SPAN))
        # The dynamics controls are explicit overrides: the CLI leaves them
        # unset so a profile still works, while the panel always sends values.
        explicit = self._dyn_explicit
        self.audio_threshold = float(
            values.get("gate", AUDIO_THRESHOLD_DB) if explicit["threshold"] is None else explicit["threshold"]
        )
        self.audio_ceiling = float(values.get("high", AUDIO_CEILING_DB))
        self.audio_attack = float(
            values.get("attack", AUDIO_ATTACK) if explicit["attack"] is None else explicit["attack"]
        )
        self.audio_release = float(
            values.get("release", AUDIO_RELEASE) if explicit["release"] is None else explicit["release"]
        )
        self.audio_punch = float(
            values.get("punch", AUDIO_PUNCH) if explicit["punch"] is None else explicit["punch"]
        )

    def _eff_amount(self) -> float:
        """Base amount scaled by the installed Director amount factor."""
        return self.amount * self._dir_amount_scale

    def set_mode(self, new_mode) -> bool:
        """Switch reaction mode within the current family only (S2).

        Unknown modes return False; cross-family targets are ignored
        silently (False) — the Director's preference then only shows in
        stats. Same-family send cadence cannot change: audio_send_hz in
        run_sync depends only on `reaction.audio` (the family), which a
        same-family switch preserves, so no cadence gate is needed.
        Profile params re-derive at the user's selected profile; EQ
        bands/colours and explicit Dynamics overrides are untouched.
        Only the new mode's comparators recalibrate (beat/band baselines,
        prev-zone/motion references) so the first frame cannot fabricate
        a beat/cut from pre-switch history; cooldown timestamps
        (`beat_at`, `last_cut_at`, `flash_at`, cut budget) are preserved.
        """
        if new_mode not in REACTIONS:
            return False
        if new_mode == self.mode:
            return True
        if (new_mode in AUDIO_REACTIONS) != (self.mode in AUDIO_REACTIONS):
            return False
        self.mode = new_mode
        self.audio = new_mode in AUDIO_REACTIONS
        self._derive_profile_params(new_mode)
        self.beat_base = None
        self.band_bases = [None] * self.band_count
        self.band_at = [None] * self.band_count
        self.prev_all = None
        self.prev_zones = {}
        self.motion = {}
        self.vu_env = {}
        self.smoothed = {}
        return True

    def set_director(self, decision, sensitivity: float = 1.0, persistent_due: bool = False, effect_gates=None) -> None:
        """Install a Director Decision (S2). Two planes, two rates:

        - transient plane: updated on every call (multiplier + kinds);
        - persistent plane (amount_scale, continuous multiplier,
          set_mode): only when `persistent_due` (the rate tick).

        Sensitivity scales deviations from neutral with hard clamps
        (amount [0.5, 1.3], continuous [0.55, 1.25], transient
        [1.0, 1.75]); 0 is fully neutral and never switches mode. A base
        amount of 0 vetoes everything (requirement: zero annuls all).
        Anti-double-pulse: in beat mode a beat event (or cut mode a cut
        event) is already flashed by the reaction's own envelope, so the
        aggregated Director transient multiplier is ignored that step;
        the continuous multiplier and flash events still apply.

        Effect gates (S6, `effect_gates` from run_sync; None/all-missing
        is permissive = pre-S6 behaviour): master off forces continuous
        and transient multipliers to 1.0; a gated continuous effect
        (breathing/candle_flicker/heartbeat/suspense_swell) forces only
        the continuous multiplier to 1.0; beat off ignores an aggregate
        carrying beat_pulse, flash off ignores one carrying jump_scare
        or cut (same conservative pattern as anti-double-pulse).
        Amount scale, mood and reaction preference are NOT gated —
        only the effect multipliers. The amount-0 veto above still
        precedes every gate.
        """
        if self.amount == 0 or decision is None:
            self._dir_amount_scale = 1.0
            self._dir_continuous = 1.0
            self._dir_transient = 1.0
            self._dir_transient_kinds = ()
            return
        sens = clamp_director_sensitivity(sensitivity)
        if sens == 0.0:
            self._dir_amount_scale = 1.0
            self._dir_continuous = 1.0
            self._dir_transient = 1.0
            self._dir_transient_kinds = ()
            return
        gates = effect_gates or {}
        master_ok = bool(gates.get("master", True))
        if persistent_due:
            pref = getattr(decision, "reaction_pref", None)
            if pref and pref != self.mode:
                self.set_mode(pref)
            self._dir_amount_scale = max(
                0.5, min(1.3, 1.0 + (float(getattr(decision, "amount_scale", 1.0)) - 1.0) * sens))
            self._dir_continuous = max(
                0.55, min(1.25, 1.0 + (float(getattr(decision, "continuous_multiplier", 1.0)) - 1.0) * sens))
            cont_name = getattr(decision, "continuous_effect", None)
            if not master_ok or (cont_name and not gates.get(cont_name, True)):
                self._dir_continuous = 1.0
        kinds = tuple(e.kind for e in (getattr(decision, "transient_events", ()) or ()))
        trans = float(getattr(decision, "transient_multiplier", 1.0))
        beat_ok = bool(gates.get("beat_pulse", gates.get("beat", True)))
        flash_ok = bool(gates.get("flash", True))
        if not master_ok:
            trans = 1.0
        elif not beat_ok and "beat_pulse" in kinds:
            trans = 1.0
        elif not flash_ok and ("jump_scare" in kinds or "cut" in kinds):
            trans = 1.0
        if (self.mode == "beat" and "beat_pulse" in kinds) or (self.mode == "cut" and "cut" in kinds):
            trans = 1.0
        self._dir_transient = max(1.0, min(1.75, 1.0 + (trans - 1.0) * sens))
        self._dir_transient_kinds = kinds

    def set_group_dynamics(self, mapping) -> None:
        """Install the latest bus-resolved per-IP Dynamics overrides."""
        self._group_dyn = dict(mapping or {})

    def set_group_eq(self, mapping) -> None:
        """Install the latest bus-resolved per-IP EQ overrides (Stage 6.2)."""
        self._group_eq = dict(mapping or {})

    def _eq_for(self, ip: str):
        """Effective per-group EQ override for one lamp, or None to inherit.

        None means the lamp uses the live global gains and scale exactly. A
        present override replaces both (its scale was frozen at
        materialisation; bands missing from its gains map fall back to the
        current global gain — see `_shape_bands`).
        """
        return self._group_eq.get(ip)

    def _dynamics_for(self, ip: str) -> dict:
        """Effective Dynamics parameters for one lamp.

        The group's override fields win; everything absent inherits the
        global configuration, so a lamp without an override resolves to
        exactly the pre-Stage-6 values.
        """
        params = {
            "threshold": self.audio_threshold,
            "ceiling": self.audio_ceiling,
            "punch": self.audio_punch,
            "attack": self.audio_attack,
            "release": self.audio_release,
            "auto": self.auto,
            "comp_on": self.comp_on,
        }
        dyn = self._group_dyn.get(ip)
        if dyn:
            # dyn values use panel/config units (ms), like react_*: the
            # Reaction engine works in seconds, as at CLI construction.
            if "threshold" in dyn:
                params["threshold"] = float(dyn["threshold"])
            if "punch" in dyn:
                params["punch"] = float(dyn["punch"])
            if "attack" in dyn:
                params["attack"] = float(dyn["attack"]) / 1000.0
            if "release" in dyn:
                params["release"] = float(dyn["release"]) / 1000.0
            if "auto" in dyn:
                params["auto"] = dyn["auto"]
            if "enabled" in dyn:
                params["comp_on"] = bool(dyn["enabled"])
        return params

    def _drive_level(self, value, params) -> float:
        """One band/overall dB value through a Dynamics curve."""
        if value is None:
            return 0.0
        if not params["comp_on"]:
            return direct_level(value)
        return pulse_level(
            value, params["threshold"], params["ceiling"], params["punch"]
        )

    def _elapsed(self, now: float) -> float:
        if self.last_frame_at is None:
            self.last_frame_at = now
            return 0.0
        dt = max(0.0, min(1.0, now - self.last_frame_at))
        self.last_frame_at = now
        return dt

    def update(self, now: float, state: dict, raw_colors: dict, lights, zone_names):
        """Fold one mpv state snapshot into the reaction.

        `raw_colors` maps each bulb IP to the unadjusted zone colour and is
        updated in place by Duotone and by the audio band colours.
        """
        dt = self._elapsed(now)
        zones = state.get("zones") if isinstance(state.get("zones"), dict) else {}
        all_rgb = zones.get("all")
        if not isinstance(all_rgb, (list, tuple)):
            all_rgb = None
        audio = state.get("audio") if isinstance(state.get("audio"), dict) else {}

        # Auto Lux is a brightness layer over every reaction. A fresh reading
        # is smoothed with the Equalize profile's tau and applied in
        # `dimming()`; without one the layer is neutral and the mode runs as
        # usual (Equalize falls back to scene luma).
        self.ambient_gain = 1.0
        if self.auto_lux and self.lux is not None:
            if self.lux_smoothed is None:
                self.lux_smoothed = self.lux
            else:
                alpha = 1.0 - math.exp(-max(0.0, dt) / max(0.5, self.lux_tau))
                self.lux_smoothed += (self.lux - self.lux_smoothed) * alpha
            self.ambient_gain = lux_gain(
                self.lux_smoothed,
                self.lux_target,
                self.lux_span * self._eff_amount(),
                self.lux_floor,
            )
        else:
            self.lux_smoothed = None

        if self.mode == "equalize":
            if self.auto_lux and self.lux is not None:
                # Auto Lux owns brightness; the luma estimate would fight it.
                self.luma = None
                self.gain = 1.0
            elif all_rgb is not None:
                luma = scene_luma(all_rgb)
                if self.luma is None:
                    self.luma = luma
                else:
                    alpha = 1.0 - math.exp(-max(0.0, dt) / max(0.1, self.eq_tau))
                    self.luma += (luma - self.luma) * alpha
                self.gain = equalize_gain(
                    self.luma,
                    self.target,
                    self.eq_span * self._eff_amount(),
                    self.eq_floor,
                )

        elif self.mode == "cut" and all_rgb is not None:
            rgb = tuple(float(channel) for channel in all_rgb)
            if self.prev_all is not None:
                distance = rgb_distance(rgb, self.prev_all)
                while self.cut_times and now - self.cut_times[0] > 60.0:
                    self.cut_times.popleft()
                if (
                    distance >= self.cut_threshold
                    and now - self.last_cut_at >= self.cut_cooldown
                    and len(self.cut_times) < self.cut_per_minute
                ):
                    self.cut_times.append(now)
                    self.last_cut_at = now
                    self.flash_at = now
            self.prev_all = rgb

        elif self.mode == "motion":
            alpha = 1.0 - math.exp(-max(0.0, dt) / max(0.05, self.motion_tau))
            for ip, zone in zip(lights, zone_names):
                current = zone_color(zones, zone)
                previous = self.prev_zones.get(ip)
                distance = rgb_distance(current, previous) if previous else 0.0
                energy = max(
                    0.0, min(1.0, distance / max(0.01, self.motion_distance))
                )
                level = self.motion.get(ip, 0.0)
                self.motion[ip] = level + (energy - level) * alpha
                self.prev_zones[ip] = tuple(float(channel) for channel in current)

        elif self.mode == "duotone":
            for index, ip in enumerate(lights):
                rgb = raw_colors.get(ip)
                if rgb is not None and index % 2 == 1:
                    raw_colors[ip] = hue_shift(rgb, 180.0 * self._eff_amount())

        elif self.mode == "beat":
            if self.amount > 0:
                self._read_audio(now, audio, raw_colors, lights, beat=True)

        elif self.mode == "vu":
            if self.amount > 0:
                self._read_audio(now, audio, raw_colors, lights, beat=False)

    def audio_color(self, band: int, level: float, now: float, position=None):
        """One bulb's colour for the selected audio colour mode.

        ``position`` is the bulb's place in the gradient (0..1). `range` uses
        it so the eight stops stay spread across the lamps even when the EQ
        band count differs; every other mode ignores it.
        """
        band = max(0, min(self.band_count - 1, int(band)))
        mode = self.color_mode
        if mode == "bands":
            return self.band_colors[band]
        if mode == "spectrum":
            return hsv_rgb(band / self.band_count, 0.9, 1.0)
        if mode == "rainbow":
            # A full turn every ~12 seconds, offset so nearby bulbs differ.
            return hsv_rgb(now * 0.0833 + band / self.band_count, 0.9, 1.0)
        if mode == "range":
            if position is None:
                position = band / max(1, self.band_count - 1)
            return gradient_rgb(self.color_range, position)
        if mode == "level":
            return blend_rgb(self.color_a, self.color_b, level)
        return self.color_a

    def _shape_bands(self, values, peaks, override=None):
        """Apply the graphic EQ's gain and API-style thrust.

        The shape itself is applied by the Lua analyser's filter bank: a bell,
        a band pass, a cut, a notch or a flat pass on a copy of the mix. This
        stage only offsets the detected level, so gain still never touches
        mpv's output. A disabled band reports nothing, and a bypassed EQ uses
        no gain at all, matching the flat `anull` filter graph.

        Stage 6.2 (Tier P): `override` is one group's `{scale, gains}` set.
        The effective gain per band is the resolution formula

            base = override gain for the band key, else the global gain
            effective = base * (override scale or global scale) / 100

        Thrust stays a global offset (keyed on the global auto mode, exactly
        as before); a group's Dynamics `auto` never enters this stage. With
        no override the result is bit-identical to the pre-6.2 path.
        """
        if not self.eq_on:
            scale = 0.0
        elif override:
            scale = float(override.get("scale", self.eq_scale)) / 100.0
        else:
            scale = self.eq_scale / 100.0
        override_gains = override.get("gains") if override else None
        gains = []
        for band in self.eq:
            if band.get("enabled", True) is False:
                gains.append(None)
            elif not eq_band_allows_gain(band):
                gains.append(0.0)
            else:
                base = float(band.get("gain", 0.0))
                if override_gains:
                    key = band_key(band)
                    if key in override_gains:
                        base = float(override_gains[key])
                gains.append(base * scale)
        thrust = [
            eq_thrust_db(float(band.get("freq", 0.0)))
            if self.auto in ("api", "hybrid")
            else 0.0
            for band in self.eq
        ]

        def adjust(value, index):
            if gains[index] is None:
                return None
            number = finite_float(value)
            if number is None:
                return None
            return number + gains[index] + thrust[index]

        shaped = [adjust(value, index) for index, value in enumerate(values)]
        adjusted_peaks = [
            adjust(value, index) for index, value in enumerate(peaks)
        ]
        return shaped, adjusted_peaks

    def _active_bands(self, now: float, values) -> list:
        """Bands that are currently above their own slow noise floor."""
        active = []
        for index, value in enumerate(values):
            number = finite_float(value)
            if number is None:
                active.append(False)
                continue
            floor = self.band_floor[index]
            if floor is None:
                floor = number
            elif number < floor:
                floor += (number - floor) * 0.35
            else:
                floor += (number - floor) * 0.02
            self.band_floor[index] = floor
            hot = (
                number >= self.audio_threshold
                and number - floor >= ACTIVE_MARGIN_DB
            )
            if hot:
                self.band_active_until[index] = now + ACTIVE_HOLD
            active.append(hot or now < self.band_active_until[index])
        return active

    def _read_audio(self, now, audio, raw_colors, lights, beat):
        """Read the EQ band levels, assign bands to bulbs and set colours.

        Both RMS and sample peak drive the meter and the detector. Peak is
        what makes a kick visible on the first state update instead of after
        the RMS window has filled; RMS keeps the level stable in between.
        """
        rms = finite_float(audio.get("rms"))
        if rms is None:
            rms = finite_float(audio.get("l"))
        peak = finite_float(audio.get("peak"))
        raw_bands = audio.get("bands")
        raw_peaks = audio.get("band_peaks")
        values = []
        peaks = []
        for source, target in ((raw_bands, values), (raw_peaks, peaks)):
            if isinstance(source, (list, tuple)):
                target.extend(
                    finite_float(value)
                    for value in list(source)[: self.band_count]
                )
            while len(target) < self.band_count:
                target.append(None)

        combined = [
            hot_db(value, band_peak) for value, band_peak in zip(values, peaks)
        ]
        if (
            rms is None
            and peak is None
            and all(value is None for value in combined)
        ):
            return
        # Detection (activity floors, beat transients, the shared band_db
        # readout) always runs on the globally-shaped levels. Stage 6.2
        # per-group EQ re-shapes these same raw measurements per group in
        # the bulb loop below, without touching detection.
        raw_combined = combined
        raw_peaks = peaks
        combined, peaks = self._shape_bands(combined, peaks)
        self.band_db = combined
        self.band_peak_db = peaks

        active = (
            self._active_bands(now, combined)
            if self.active_bands
            else [True] * self.band_count
        )
        # Global band levels stay the shared detection readout (meter,
        # colour choice, dominant band). A lamp with a group Dynamics
        # override re-drives its own levels below with its parameters.
        global_params = self._dynamics_for(None)
        self.band_levels = [
            self._drive_level(value, global_params) if active[index] else 0.0
            for index, value in enumerate(combined)
        ]

        enabled_indices = tuple(
            index
            for index, band in enumerate(self.eq)
            if band.get("enabled", True) is not False
        )
        soloed = tuple(
            index for index in enabled_indices if self.eq[index].get("solo")
        )
        explicit = any(
            int(self.eq[index].get("lamp", -1)) >= 0 for index in enabled_indices
        )
        assignments = {}
        for index, ip in enumerate(lights):
            if soloed:
                # Solo is a global override: every bulb follows the soloed
                # bands, regardless of their lamp assignments.
                assigned = soloed
            elif explicit:
                assigned = tuple(
                    band_index
                    for band_index in enabled_indices
                    if int(self.eq[band_index].get("lamp", -1)) == index
                )
            else:
                band = band_for(index, len(lights), self.band_count)
                assigned = () if band is None else (band,)
            assignments[ip] = assigned
        self.assignments = assignments

        if soloed:
            band_hot = max(
                (
                    combined[index]
                    for index in soloed
                    if combined[index] is not None
                ),
                default=None,
            )
        else:
            band_hot = max(
                (value for value in combined if value is not None), default=None
            )
        overall_db = hot_db(rms, peak)
        if overall_db is None or soloed:
            overall_db = band_hot
        elif peak is None and band_hot is not None:
            # Older state files carry only per-band peaks. Let the loudest band
            # stand in for the missing overall peak instead of holding still.
            overall_db = max(overall_db, band_hot)
        overall = (
            self._drive_level(overall_db, global_params)
            if overall_db is not None
            else max(self.band_levels)
        )
        if self.active_bands:
            # A dark band must also darken the one-bulb overall view.
            overall = (
                max((self.band_levels[index] for index in soloed), default=0.0)
                if soloed
                else max(self.band_levels)
            )
        dominant = max(
            soloed if soloed else (enabled_indices or range(self.band_count)),
            key=lambda index: self.band_levels[index],
        )
        if beat:
            for index, value in enumerate(combined):
                self.band_bases[index], self.band_at[index] = self._transient(
                    now, value, self.band_bases[index], self.band_at[index]
                )
            self.beat_base, self.beat_at = self._transient(
                now, overall_db, self.beat_base, self.beat_at
            )
        range_lights = list(lights)
        if self.range_order:
            present = set(lights)
            range_lights = []
            seen = set()
            for ip in self.range_order:
                if ip in present and ip not in seen:
                    range_lights.append(ip)
                    seen.add(ip)
            range_lights.extend(ip for ip in lights if ip not in seen)
        range_positions = {
            ip: index for index, ip in enumerate(range_lights)
        }
        plan_cache = {}
        for index, ip in enumerate(lights):
            assigned = assignments[ip]
            # A group Dynamics override re-drives only this lamp's levels;
            # detection and assignments stay global. Stage 6.2 (Tier P): a
            # group EQ override additionally re-shapes this lamp's measured
            # levels with its own gains/scale, and its dominant band is then
            # chosen over those re-shaped levels.
            override = self._group_dyn.get(ip)
            eq_override = self._eq_for(ip)
            driven = None
            ip_overall = None
            if eq_override:
                plan_key = id(eq_override)
                plan_combined = plan_cache.get(plan_key)
                if plan_combined is None:
                    plan_combined, _plan_peaks = self._shape_bands(
                        raw_combined, raw_peaks, override=eq_override
                    )
                    plan_cache[plan_key] = plan_combined
            else:
                plan_combined = combined
            if override or eq_override:
                params = self._dynamics_for(ip)
                driven = [
                    self._drive_level(value, params) if active[band_index] else 0.0
                    for band_index, value in enumerate(plan_combined)
                ]
                if self.active_bands:
                    ip_overall = (
                        max((driven[band_index] for band_index in soloed), default=0.0)
                        if soloed
                        else max(driven)
                    )
                elif eq_override and soloed:
                    ip_overall = max(
                        (driven[band_index] for band_index in soloed), default=0.0
                    )
                elif overall_db is not None:
                    ip_overall = self._drive_level(overall_db, params)
                else:
                    ip_overall = max(driven)
            if assigned:
                active_assigned = [
                    band_index
                    for band_index in assigned
                    if active[band_index]
                ]
                if active_assigned:
                    level_source = driven if driven is not None else self.band_levels
                    level = sum(
                        level_source[band_index] for band_index in active_assigned
                    ) / len(active_assigned)
                    # With a group EQ override the colour band is the
                    # strongest band after that group's gains; with only a
                    # Dynamics override the choice stays global (Stage 6.1).
                    color_source = driven if (eq_override and driven is not None) else self.band_levels
                    color_band = max(
                        active_assigned,
                        key=lambda band_index: color_source[band_index],
                    )
                    pulses = [
                        self.band_at[band_index]
                        for band_index in active_assigned
                        if self.band_at[band_index] is not None
                    ]
                    pulse = max(pulses) if pulses else self.beat_at
                else:
                    level = 0.0
                    color_band = assigned[0]
                    pulse = self.beat_at
            else:
                level = ip_overall if driven is not None else overall
                if eq_override and driven is not None:
                    # Dominant band per group: argmax over this group's
                    # gain-shaped driven levels (Stage 6.2 decision).
                    color_band = max(
                        soloed if soloed else (enabled_indices or range(self.band_count)),
                        key=lambda band_index: driven[band_index],
                    )
                else:
                    color_band = dominant
                pulse = self.beat_at
            self.levels[ip] = level
            self.pulse_at[ip] = pulse
            # `range` follows the bulb's place in the strip, not its analysis
            # band, so the eight control points stay evenly spread. One bulb
            # gets the middle of the ramp; two or more span both ends.
            range_index = range_positions.get(ip, index)
            range_count = len(range_lights)
            position = (
                0.5
                if range_count <= 1
                else range_index / (range_count - 1)
            )
            raw_colors[ip] = self.audio_color(color_band, level, now, position)

    def _transient(self, now, value, base, at):
        """One band's beat detector: a jump over the running average."""
        if value is None:
            return base, at
        if base is None:
            return value, at
        if value < self.audio_threshold:
            # Track the quiet level so the next hit still reads as a jump.
            return base + (value - base) * 0.35, at
        if (
            value - base >= self.beat_threshold
            and (at is None or now - at >= self.beat_cooldown)
        ):
            # Re-seed the baseline so one loud hit does not retrigger itself.
            return value, now
        return base + (value - base) * 0.35, at

    def saturation(self, ip: str) -> float:
        """Per-bulb saturation multiplier applied before the style's boost."""
        if self.mode != "motion":
            return 1.0
        motion = self.motion.get(ip, 0.0)
        return max(0.2, 1.0 + 0.35 * self._eff_amount() * (motion - 0.5))

    def _auto_release(self, ip: str, dt: float, level: float, params=None) -> float:
        """Release time for the selected auto mode, updated per send tick.

        `params` is the lamp's resolved Dynamics (its group's override
        merged over the global set); without it the global values apply.
        The per-IP sustain history itself never resets on a group move.
        """
        sustain = self.sustain.get(ip, 0.0)
        if level > 0.05:
            sustain = min(2.0, sustain + max(0.0, dt))
        else:
            sustain = max(0.0, sustain - max(0.0, dt) * 2.0)
        self.sustain[ip] = sustain
        auto = params["auto"] if params else self.auto
        base_release = params["release"] if params else self.audio_release
        if auto == "api":
            return min(1.2, max(0.06, base_release * 1.35))
        if auto in ("ssl", "hybrid"):
            # SSL-style dual release: a short time constant for hits, a long
            # one once the program has been compressed for a while.
            program = min(1.0, sustain / 0.9)
            fast = max(0.02, base_release)
            slow = min(2.0, max(0.45, fast * 8.0))
            return fast + (slow - fast) * program
        return base_release

    def _auto_level(self, target: float, auto=None) -> float:
        """API-inspired soft knee: lift quiet detail instead of gating it."""
        if (self.auto if auto is None else auto) in ("api", "hybrid"):
            return max(0.0, min(1.0, target)) ** 0.85
        return target

    def dimming(self, ip: str, base: int, now: float, dt: float) -> int:
        """Per-bulb dimming for this send tick, including short pulses."""
        dyn_params = self._dynamics_for(ip)
        if self.mode == "equalize":
            mult = self.gain
        elif self.mode == "cut":
            steady = 1.0 - self.cut_span * self._eff_amount()
            age = now - self.flash_at if self.flash_at is not None else float("inf")
            mult = 1.0 if cut_pulse(age, self.cut_seconds) else steady
        elif self.mode == "motion":
            span = self.motion_span * self._eff_amount()
            mult = 1.0 - span + span * self.motion.get(ip, 0.0)
        elif self.mode == "beat":
            steady = 1.0 - self.beat_span * self._eff_amount()
            pulse_at = self.pulse_at.get(ip, self.beat_at)
            age = now - pulse_at if pulse_at is not None else float("inf")
            power = self.levels.get(ip, 0.0)
            release = (
                self._auto_release(ip, dt, power, dyn_params)
                if dyn_params["comp_on"]
                else dyn_params["release"]
            )
            flash = beat_pulse(age, dyn_params["attack"], release)
            # Any solid hit reaches full brightness; the gate already rejects
            # quiet ticks, so the remaining level only tapers the softest.
            gain = min(1.0, 0.5 + power) if dyn_params["comp_on"] else power
            mult = steady + (1.0 - steady) * flash * gain
        elif self.mode == "vu":
            span = self.vu_span * self._eff_amount()
            target = 1.0 - span + span * self.levels.get(ip, 0.0)
            if dyn_params["comp_on"]:
                target = self._auto_level(target, dyn_params["auto"])
            previous = self.vu_env.get(ip, target)
            release = (
                self._auto_release(ip, dt, target, dyn_params)
                if dyn_params["comp_on"]
                else dyn_params["release"]
            )
            tau = dyn_params["attack"] if target >= previous else release
            alpha = 1.0 - math.exp(-max(0.0, dt) / max(0.001, tau))
            mult = previous + (target - previous) * alpha
            self.vu_env[ip] = mult
        else:
            mult = 1.0

        if self.mode == "motion":
            alpha = 1.0 - math.exp(-max(0.0, dt) / REACTION_SMOOTH)
            previous = self.smoothed.get(ip, mult)
            mult = previous + (mult - previous) * alpha
            self.smoothed[ip] = mult
        # Auto Lux is the base brightness for every mode; reactions keep their
        # own pulses and headroom on top of it.
        mult *= self.ambient_gain
        # Director (S2, default OFF): source-side multiplier composed after
        # Auto Lux, before the final clamp; neutral 1.0 when never installed.
        mult *= self._dir_continuous * self._dir_transient
        return max(10, min(100, int(round(base * mult))))


LAYOUTS = {
    "all": ["all"],
    "left-right": ["left", "right"],
    "top-bottom": ["top", "bottom"],
    "thirds": ["t1", "t2", "t3"],
    "cycle": ["left", "right", "top", "bottom"],
}

# A style is just a coherent starting point. Any individual flag still wins,
# so `--style cinema --brightness 100` does what you expect.
STYLES = {
    "hue": {
        "fps": 15.0,
        "edge": 0.16,
        "smooth": 90.0,
        "saturation": 1.35,
        "gamma": 1.0,
        "brightness": 100,
        "send_hz": 18.0,
    },
    "cinema": {
        "fps": 12.0,
        "edge": 0.20,
        "smooth": 220.0,
        "saturation": 1.15,
        "gamma": 1.0,
        "brightness": 80,
        "send_hz": 15.0,
    },
    "fast": {
        "fps": 20.0,
        "edge": 0.12,
        "smooth": 45.0,
        "saturation": 1.45,
        "gamma": 1.0,
        "brightness": 100,
        "send_hz": 24.0,
    },
    "reactive": {
        "fps": 20.0,
        "edge": 0.13,
        "smooth": 55.0,
        "saturation": 1.4,
        "gamma": 1.0,
        "brightness": 100,
        "send_hz": 26.0,
    },
    "raw": {
        "fps": 24.0,
        "edge": 0.12,
        "smooth": 0.0,
        "saturation": 1.3,
        "gamma": 1.0,
        "brightness": 100,
        "send_hz": 30.0,
    },
}

DEFAULT_STYLE = {
    "fps": 15.0,
    "edge": 0.16,
    "smooth": 90.0,
    "saturation": 1.35,
    "gamma": 1.0,
    "brightness": 100,
    "send_hz": 18.0,
}

# Sampling is deliberately separate from the style: the style chooses the
# look (fade, saturation, edge band, send rate), while these profiles choose
# how much of the frame is copied and averaged. Every profile is still
# resolution-aware: `auto` asks the Lua script to pick its grid, block size
# and fps cap from the size of the frame it actually captured.
SAMPLING_PROFILES = {
    "lean": {"grid": 48, "block": 1, "capture": "scaled", "fps_cap": 10.0},
    "balanced": {"grid": 80, "block": 2, "capture": "scaled", "fps_cap": 15.0},
    "quality": {"grid": 120, "block": 3, "capture": "video", "fps_cap": 30.0},
}
SAMPLING_CHOICES = ("auto", "lean", "balanced", "quality", "manual")


def resolve_sampling(args, explicit=None):
    """Fill the capture knobs from --sampling without touching the style.

    `explicit` marks flags the user typed by hand. An explicit --fps or
    --capture always wins over the profile, because it is the only way to
    escape the preset from the command line.
    """
    explicit = explicit or {}
    if args.sampling not in SAMPLING_CHOICES:
        args.sampling = "auto"
    profile = SAMPLING_PROFILES.get(args.sampling)
    if args.sampling == "manual":
        grid = args.sample_grid if args.sample_grid is not None else 80
        block = args.sample_block if args.sample_block is not None else 1
        capture = args.capture or "scaled"
    elif profile:
        grid = profile["grid"]
        block = profile["block"]
        capture = args.capture if explicit.get("capture") and args.capture else profile["capture"]
    else:
        # `auto` leaves zero sentinels: the Lua script resolves them from the
        # real capture size on every mpv instance.
        grid = 0
        block = 0
        capture = args.capture or "scaled"

    args.sample_grid = 0 if int(grid) <= 0 else max(24, min(240, int(grid)))
    args.sample_block = 0 if int(block) <= 0 else max(1, min(4, int(block)))
    args.capture = "video" if capture == "source" else capture
    if args.capture not in ("scaled", "video"):
        args.capture = "scaled"
    if profile and not explicit.get("fps"):
        args.fps = min(args.fps, profile["fps_cap"])
    return args


def zones_for_layout(layout: str, count: int):
    if layout == "auto":
        if count <= 1:
            layout = "all"
        elif count == 2:
            layout = "left-right"
        elif count == 3:
            layout = "thirds"
        else:
            layout = "cycle"
    if layout == "thirds" and count == 2:
        return ["t1", "t3"]
    base = LAYOUTS[layout]
    return [base[i % len(base)] for i in range(count)]


def zone_color(zones: dict, name: str):
    if name.startswith("t") and name[1:].isdigit():
        index = int(name[1:]) - 1
        thirds = zones.get("thirds") or []
        if 0 <= index < len(thirds):
            return thirds[index]
        return zones.get("all") or (0, 0, 0)
    return zones.get(name) or zones.get("all") or (0, 0, 0)


# --------------------------------------------------------------------------- #
# Runtime paths / state files
# --------------------------------------------------------------------------- #


def runtime_dir() -> Path:
    return shared_runtime_dir()


def write_json_atomic(path: Path, payload: dict) -> None:
    text = json.dumps(payload, separators=(",", ":"))
    tmp = path.with_name(path.name + ".tmp")
    if os.name == "nt":
        import platform_acl

        if platform_acl.is_verified_directory(path.parent):
            # The runtime directory was secured and verified when this
            # process resolved it (see paths.runtime_dir), so its
            # protected inheritable DACL already covers the temporary
            # file. Re-securing one file per stats tick would be pure
            # overhead; anything outside a verified directory takes the
            # explicit path below.
            tmp.write_text(text)
        else:
            with platform_acl.open_private_temp_file(tmp) as handle:
                handle.write(text.encode("utf-8"))
        tmp.replace(path)
        return
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        if hasattr(os, "fchmod"):
            os.fchmod(handle.fileno(), 0o600)
        handle.write(text)
    tmp.replace(path)


def secure_known_files_on_windows(state_path: Path) -> None:
    """Tighten existing runtime/state files at sync startup (Windows).

    Lua cannot set a DACL, so a state file left by an earlier run is
    secured here when it is application-owned; files Lua creates during
    this run inherit the verified runtime directory instead. Problems
    are reported, never silently claimed private. No-op on POSIX.
    """
    if os.name != "nt":
        return
    import platform_acl

    try:
        platform_acl.secure_existing_files(
            runtime_dir(), platform_acl.RUNTIME_FILE_PATTERNS
        )
        if state_path.is_file():
            platform_acl.secure_existing_file(state_path)
    except OSError as error:
        print(f"warning: could not verify private files: {error}", file=sys.stderr)


def require_state_directory_on_windows(state_path: Path) -> None:
    """Refuse (Windows) a state path Lua could not keep private."""
    if os.name != "nt":
        return
    import platform_acl

    platform_acl.require_private_directory_for_state(state_path.parent)


def read_state(path: Path):
    try:
        with open(path, "rb") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def clear_state(path: Path) -> None:
    """Drop a state file left behind by a previous (possibly killed) session."""
    try:
        path.unlink()
    except OSError:
        pass


def installed_script_path() -> Path:
    return shared_mpv_scripts_dir() / f"{SCRIPT_NAME}.lua"


def lua_script_status() -> tuple[bool, bool]:
    """Return (installed, stale) for the per-user mpv script."""
    destination = installed_script_path()
    if not destination.exists():
        return False, False
    try:
        stale = destination.read_bytes() != LUA_SCRIPT.read_bytes()
    except OSError:
        stale = False
    return True, stale


# --------------------------------------------------------------------------- #
# The sync loop
# --------------------------------------------------------------------------- #


def run_sync(args, lights, zone_names, state_path: Path, stop_check=None):
    """Follow `state_path` and drive the bulbs with a continuous fade.

    Capture and display run at different rates on purpose: mpv produces a new
    frame a handful of times per second, but the bulbs are updated ~18-30 times
    per second and interpolated every few milliseconds in between. That is what
    turns stepping colors into the smooth glow people expect from Ambilight.
    """
    sender = WizSender(
        dry_run=args.dry_run,
        white_leds=getattr(args, "white_leds", False),
    )
    smoother = Smoother(args.smooth / 1000.0)
    base_dimming = max(10, min(100, args.brightness))
    attack = getattr(args, "react_attack", None)
    release = getattr(args, "react_release", None)
    reaction = Reaction(
        getattr(args, "react", "color"),
        getattr(args, "react_amount", 0.8),
        getattr(args, "react_target", REACTION_TARGET),
        getattr(args, "react_profile", "balanced"),
        getattr(args, "react_bands", None),
        threshold=getattr(args, "react_threshold", None),
        attack=None if attack is None else attack / 1000.0,
        release=None if release is None else release / 1000.0,
        punch=getattr(args, "react_punch", None),
        color_mode=getattr(args, "react_color_mode", "bands"),
        color_a=getattr(args, "react_color_a", None),
        color_b=getattr(args, "react_color_b", None),
        color_range=getattr(args, "react_color_range", None),
        range_order=getattr(args, "react_range_order", None),
        eq=getattr(args, "react_eq", None),
        auto=getattr(args, "react_auto", "off"),
        active_bands=getattr(args, "react_active_bands", False),
        lux_target=getattr(args, "lux_target", LUX_TARGET),
        auto_lux=getattr(args, "auto_lux", False),
        eq_on=getattr(args, "react_eq_enabled", True),
        comp_on=getattr(args, "react_comp_enabled", True),
        eq_scale=getattr(args, "react_eq_scale", EQ_SCALE_DEFAULT),
        eq_adaptive=getattr(args, "react_eq_adaptive", True),
    )
    # Director (S2): lazy import guarded by the flag — with --director off
    # the module is neither imported nor instantiated and the loop below
    # behaves byte-identically to before (no steps, no stats keys). The
    # Lua still accumulates grid_stats unconditionally (state-file
    # telemetry, O(1) per sampled cell — S3.2 doc §0 precision note).
    director_sens = clamp_director_sensitivity(getattr(args, "director_sensitivity", 1.0))
    director_effect_gates = director_effect_gates_from_args(args)
    _dr = getattr(args, "director_rate_hz", 2)
    director_rate = max(1, min(5, int(2 if _dr is None else _dr)))
    # S6 source selection. With the defaults (mpv/mpv) no sidecar file is
    # ever statted or read: the poll below is fully inert.
    video_source = getattr(args, "video_source", "mpv") or "mpv"
    audio_source = getattr(args, "audio_source", "mpv") or "mpv"
    _sf = getattr(args, "screen_fps", 2)
    # screen_fps is informational here: capture pacing is the screen sidecar's own --fps, and this sync polls signals only when the state file changes (with mpv closed there are no heartbeats to trigger a poll).
    screen_fps = max(1, min(5, int(2 if _sf is None else _sf)))
    _signal_cache = {"visual": (None, None), "audio": (None, None)}

    def _fresh_signal_payload(kind, filename):
        """Cached sidecar payload when fresh+valid, else None (S6 poll)."""
        try:
            stat = (runtime_dir() / filename).stat()
        except OSError:
            return None
        cache_key = (stat.st_mtime_ns, stat.st_size)
        cached_key, cached_payload = _signal_cache[kind]
        if cached_key != cache_key:
            cached_payload = read_signal_payload(runtime_dir() / filename)
            _signal_cache[kind] = (cache_key, cached_payload)
        if not isinstance(cached_payload, dict) or not cached_payload.get("valid"):
            return None
        age = time.time() - stat.st_mtime
        return cached_payload if signal_payload_fresh(cached_payload, age) else None
    director_obj = None
    director_mod = None
    director_seq_v = 0
    director_seq_a = 0
    director_last_persistent_at = None
    director_last_signal_at = None
    director_neutral = False
    director_info = None
    if getattr(args, "director", False):
        director_mod = load_director_module()
        if director_mod is not None:
            director_obj = director_mod.Director()
            print(
                f"director: on (sensitivity {director_sens:g}, persistent {director_rate} Hz)",
                file=sys.stderr,
            )

    def _director_note(dec) -> None:
        nonlocal director_info
        director_info = {
            "mood": dec.mood,
            "confidence": dec.confidence,
            "intensity": dec.intensity,
            "amount_scale": reaction._dir_amount_scale,
            "reaction_pref": dec.reaction_pref,
            "continuous_effect": dec.continuous_effect,
            "transient_kinds": [e.kind for e in dec.transient_events],
            "video_valid": dec.video_valid,
            "audio_valid": dec.audio_valid,
        }

    def _director_install_neutral() -> None:
        # Neutral install: multipliers/amount back to 1.0, no mode switch.
        # Precision: in stale/error the accompanying step(running=False)
        # FREEZES the Director's internal mood and its returned decision
        # is discarded here; the effective neutralization is this synthetic
        # neutral Decision installed in Reaction. The Director's mood only
        # falls to idle later, on a fresh evidenced step (S1 semantics).
        nonlocal director_neutral, director_info
        neutral = director_neutral_decision(director_mod.Decision)
        reaction.set_director(neutral, director_sens, persistent_due=True, effect_gates=director_effect_gates)
        director_info = {
            "mood": "idle", "confidence": 0.0, "intensity": 0.0,
            "amount_scale": reaction._dir_amount_scale, "reaction_pref": None,
            "continuous_effect": None, "transient_kinds": [],
            "video_valid": False, "audio_valid": False,
        }
        director_neutral = True

    lux_path = (
        Path(args.lux_file)
        if getattr(args, "lux_file", None)
        else runtime_dir() / "lux.json"
    )
    # Audio envelopes are short: a 55 ms release at an 18 Hz send rate can be
    # missed between datagrams. Audio modes always push at 30 Hz, like the
    # `raw` style, while the style still controls the video-only rate.
    audio_send_hz = max(args.send_hz, AUDIO_FPS) if reaction.audio else args.send_hz
    send_interval = 1.0 / max(1.0, audio_send_hz)
    pid = os.getpid()
    stats_path = runtime_dir() / f"stats-{pid}.json"
    secure_known_files_on_windows(state_path)

    print(
        "lights: "
        + ", ".join(f"{ip} ({zone})" for ip, zone in zip(lights, zone_names)),
        file=sys.stderr,
    )
    print(
        f"style: {args.style} | capture: {args.fps:g} fps | edge {args.edge:.0%} | "
        f"smooth {args.smooth:g} ms | saturation {args.saturation:g}x | "
        f"dimming {base_dimming} | send {args.send_hz:g} Hz",
        file=sys.stderr,
    )
    if reaction.mode != "color":
        print(
            f"reaction: {reaction.mode} ({reaction.amount:.0%} amount"
            + (
                f", {reaction.profile} profile"
                if REACTION_PROFILES.get(reaction.mode)
                else ""
            )
            + (
                f", target luma {reaction.target:.2f}"
                if reaction.mode == "equalize"
                else ""
            )
            + ")",
            file=sys.stderr,
        )
    if reaction.auto_lux:
        print(
            f"auto lux: {lux_path} (target {reaction.lux_target:g} lx, "
            f"{LUX_STALE_SECONDS:g} s freshness; stale readings are ignored)",
            file=sys.stderr,
        )
    if getattr(args, "sampling", "auto") == "auto":
        sampling = "auto (scaled, resolution-aware grid and fps)"
    elif getattr(args, "sampling", "auto") == "manual":
        sampling = (
            f"manual ({args.capture} capture, {args.sample_grid} columns, "
            f"{args.sample_block}x{args.sample_block} blocks, {args.fps:g} fps)"
        )
    else:
        sampling = (
            f"{args.sampling} ({args.capture} capture, {args.sample_grid} columns, "
            f"{args.sample_block}x{args.sample_block} blocks, {args.fps:g} fps)"
        )
    print(f"sampling: {sampling}", file=sys.stderr)
    print(f"state: {state_path}", file=sys.stderr)
    print(f"mix: {mix_path()}", file=sys.stderr)

    bus = MixBus()
    mix_out = MixOutput(sender)
    targets = {}
    current = {}
    last_key = None
    last_tick = time.monotonic()
    last_send = 0.0
    last_error = None
    last_stats = time.monotonic()
    stats_bytes = sender.bytes_sent
    stats_packets = sender.packets_sent
    stats_frames = 0
    capture_size = (None, None)
    capture_video = (None, None)
    capture_source = None
    capture_grid = None
    last_state_at = None
    last_lux_check = 0.0

    def write_stats(now: float) -> None:
        nonlocal last_stats, stats_bytes, stats_packets, stats_frames
        elapsed = max(1e-6, now - last_stats)
        # mpv writes a frame or a 0.5 s heartbeat while it is alive. Once it
        # closes, the state file goes quiet; drop the size instead of showing
        # the resolution of a movie that is no longer loaded.
        fresh = last_state_at is not None and (now - last_state_at) < 3.0
        payload = {
            "pid": pid,
            "at": time.time(),
            "tx_bytes": sender.bytes_sent,
            "tx_packets": sender.packets_sent,
            "tx_bps": max(0.0, sender.bytes_sent - stats_bytes) / elapsed,
            "capture_fps": stats_frames / elapsed,
            "w": capture_size[0] if fresh else None,
            "h": capture_size[1] if fresh else None,
            "vw": capture_video[0] if fresh else None,
            "vh": capture_video[1] if fresh else None,
            "capture": capture_source if fresh else None,
            "grid": capture_grid,
            "sampling": getattr(args, "sampling", "auto"),
        }
        if director_obj is not None:
            _director_blk = director_stats_block(director_info, True)
            if _director_blk is not None:
                payload["director"] = _director_blk
        try:
            write_json_atomic(stats_path, payload)
        except OSError:
            pass
        last_stats = now
        stats_bytes = sender.bytes_sent
        stats_packets = sender.packets_sent
        stats_frames = 0

    try:
        while True:
            if stop_check is not None and stop_check():
                break

            now = time.monotonic()
            dt = min(0.25, max(0.0, now - last_tick))
            last_tick = now

            # Refresh the bus snapshot here (gated to 250 ms inside
            # MixBus); the Dynamics generation is only installed when a
            # new valid frame is processed, below.
            bus.refresh(now)

            # The bridge writes at about 1 Hz; polling twice a second is
            # enough to notice a fresh or a stale reading without touching
            # the disk on every 3-6 ms fade pass.
            if reaction.auto_lux and now - last_lux_check >= 0.5:
                last_lux_check = now
                reaction.lux = read_lux(lux_path)

            # Pick up new frames. The state file is tiny and only rewritten
            # when mpv has something new, so checking its mtime is cheap.
            try:
                stat = state_path.stat()
                key = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                key = None

            if key is not None and key != last_key:
                last_key = key
                state = read_state(state_path)
                if isinstance(state, dict) and state.get("active"):
                    # S6 substitution (only when a non-mpv source is
                    # selected): build the effective state BEFORE the
                    # Director sample clock and the frame gate below, so
                    # screen zones / system audio count as the signals
                    # they are. mpv/mpv defaults skip this entirely.
                    if video_source == "screen" or audio_source == "system":
                        if video_source == "screen":
                            state = apply_screen_zones(
                                state,
                                _fresh_signal_payload("visual", "visual-signal.json"))
                        if audio_source == "system":
                            state = apply_system_audio(
                                state,
                                _fresh_signal_payload("audio", "audio-signal.json"))
                    if isinstance(state.get("w"), int) and isinstance(state.get("h"), int):
                        if state["w"] > 0 and state["h"] > 0:
                            capture_size = (state["w"], state["h"])
                    if isinstance(state.get("vw"), int) and isinstance(state.get("vh"), int):
                        if state["vw"] > 0 and state["vh"] > 0:
                            capture_video = (state["vw"], state["vh"])
                    # Two clocks (S2.1): last_state_at is general state-file
                    # ACTIVITY for stats (any active state refreshes it,
                    # semantics unchanged). director_last_signal_at is the
                    # Director's OWN clock and only advances on a usable AV
                    # sample for the active family (director_sample_clock_updates):
                    # heartbeats without zones/audio — e.g. an audio-only
                    # file under a video reaction — must not keep stale
                    # Director overrides alive forever.
                    last_state_at = now
                    if director_obj is not None and director_sample_clock_updates(state, reaction.audio):
                        director_last_signal_at = now
                    if isinstance(state.get("capture"), str):
                        capture_source = state["capture"]
                    if isinstance(state.get("grid"), int):
                        capture_grid = state["grid"]
                    error = state.get("error")
                    if error:
                        if error != last_error:
                            print(
                                f"warning: mpv could not grab frames: {error}",
                                file=sys.stderr,
                            )
                            print(
                                "         try a GPU video output (remove --vo=null / "
                                "--no-video), or add '-- --screenshot-sw=yes'",
                                file=sys.stderr,
                            )
                            last_error = error
                            if director_obj is not None and not director_neutral:
                                _director_install_neutral()
                    elif state.get("paused") or state.get("eof"):
                        # Hold the last color: a paused movie should not blink.
                        last_error = None
                        if director_obj is not None:
                            _frozen = director_obj.step(
                                now, None, None,
                                family=director_family(reaction.mode), running=False)
                            reaction.set_director(_frozen, director_sens, persistent_due=False, effect_gates=director_effect_gates)
                            _director_note(_frozen)
                    else:
                        zones = state.get("zones")
                        audio = state.get("audio")
                        has_zones = isinstance(zones, dict)
                        # Audio-only files have no frame to sample, but their
                        # heartbeat still carries the analyser levels.
                        has_audio = reaction.audio and isinstance(audio, dict)
                        if has_zones or has_audio:
                            last_error = None
                            if has_zones:
                                stats_frames += 1
                            # Stage 6.1 coherence: install the Dynamics
                            # generation from the current bus snapshot
                            # immediately before the update that computes
                            # levels from it. dimming() then keeps using
                            # this generation until the next processed
                            # frame installs another — levels and envelope
                            # never mix generations, and a config change
                            # takes effect on the next processed frame.
                            # The Stage 6.2 EQ generation installs at the
                            # same point, from the same snapshot.
                            reaction.set_group_dynamics(
                                group_dynamics_map(bus.mix, lights)
                            )
                            # Stage 6.2 (Tier P): per-group EQ gains ride the
                            # same generation. The Lua analyser bank and all
                            # detection stay global; only Python gain/scale
                            # resolution is per group, live next frame.
                            reaction.set_group_eq(group_eq_map(bus.mix, lights))
                            raw = {}
                            if has_zones:
                                for ip, zone in zip(lights, zone_names):
                                    raw[ip] = zone_color(zones, zone)
                            if director_obj is not None:
                                # S2 observation: transients evaluate on every
                                # fresh sample; only the persistent plane is
                                # rate-limited (director_rate_hz tick).
                                _zones_d, _audio_d, _run_d, _fresh_d = director_frame_inputs(
                                    state, now, director_last_signal_at)
                                if _fresh_d:
                                    if director_neutral:
                                        # Recovery after a neutral period: one frozen
                                        # step first so the Director's S1.1 resume
                                        # path re-baselines its prev comparators
                                        # (director.py decision 4) — the fresh step
                                        # below cannot fabricate beat/cut/flash
                                        # from the pre-gap comparison.
                                        director_obj.step(
                                            now, None, None,
                                            family=director_family(reaction.mode), running=False)
                                    _visual_sig = None
                                    _audio_sig = None
                                    if _zones_d is not None:
                                        director_seq_v += 1
                                        _visual_sig = director_mod.visual_from_zones(
                                            director_seq_v, now, zones=_zones_d,
                                            grid_stats=director_grid_stats(state))
                                    if _audio_d is not None:
                                        director_seq_a += 1
                                        _audio_sig = director_mod.audio_from_lua(
                                            director_seq_a, now, audio=_audio_d)
                                    _dec = director_obj.step(
                                        now, _visual_sig, _audio_sig,
                                        family=director_family(reaction.mode))
                                    _due = director_persistent_due(
                                        director_last_persistent_at, now, director_rate)
                                    if _due:
                                        director_last_persistent_at = now
                                    reaction.set_director(_dec, director_sens, persistent_due=_due, effect_gates=director_effect_gates)
                                    _director_note(_dec)
                                    director_neutral = False
                            reaction.update(now, state, raw, lights, zone_names)
                            for ip in lights:
                                rgb = raw.get(ip)
                                if rgb is None:
                                    # No frame to sample: hold the base color
                                    # and let the audio reaction drive it.
                                    if ip in targets:
                                        continue
                                    rgb = REACTION_FALLBACK_RGB
                                targets[ip] = adjust_color(
                                    rgb,
                                    args.saturation * reaction.saturation(ip),
                                    args.gamma,
                                )

            # Director staleness: no fresh frame for DIRECTOR_STALE_S =>
            # neutral installed once, then re-stepped + re-neutralized on
            # each persistent tick while it lasts (nothing persistent
            # indefinite). The step(running=False) below freezes the
            # Director's internal mood and its decision is discarded; the
            # neutralization that reaches the bulbs is the synthetic
            # neutral Decision installed in Reaction. Signals themselves
            # expire by ttl inside the Director.
            # Guard: neutrals already installed stay installed (no re-install per tick).
            if director_obj is not None and not director_neutral and director_is_stale(now, director_last_signal_at):
                if director_persistent_due(director_last_persistent_at, now, director_rate):
                    director_last_persistent_at = now
                    director_obj.step(now, None, None,
                                      family=director_family(reaction.mode), running=False)
                    _director_install_neutral()

            # Advance every bulb toward its target using wall-clock time, not
            # the media clock (the latter jumps when you seek).
            moving = False
            for ip in lights:
                target = targets.get(ip)
                if target is None:
                    continue
                current[ip], settled = smoother.step(ip, target, dt)
                if not settled:
                    moving = True

            if now - last_send >= send_interval:
                # The reaction envelope must advance with the send tick, not
                # with the 3-6 ms polling loop: dimming() only runs when a
                # datagram is built, so the loop's dt would stretch a 140 ms
                # release into almost a second.
                send_dt = min(0.25, max(0.0, now - last_send))
                last_send = now
                tracks = bus.mix["tracks"]
                groups = bus.mix["groups"]
                master = bus.mix["master"]
                for ip in lights:
                    cur = current.get(ip)
                    if cur is None:
                        continue
                    track = tracks.get(ip)
                    group = groups.get(track.get("group") or "") if track else None
                    mix_out.send(
                        ip,
                        (clamp8(cur[0]), clamp8(cur[1]), clamp8(cur[2])),
                        reaction.dimming(ip, base_dimming, now, send_dt),
                        track,
                        group,
                        tracks,
                        groups,
                        master,
                    )

            if now - last_stats >= 1.0:
                write_stats(now)

            # Fast polling while a fade is in progress; idle polling otherwise.
            time.sleep(0.003 if moving else 0.006)
    finally:
        if args.on_exit == "off":
            for ip in lights:
                sender.set_power(ip, False)
        sender.close()
        try:
            stats_path.unlink()
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# Launcher mode
# --------------------------------------------------------------------------- #


def build_mpv_command(args, media, lua_link: Path, mpv_extra):
    command = [args.mpv or "mpv"]
    command.append(f"--script={lua_link}")
    command.extend(media)
    command.extend(mpv_extra)
    return command


def materialize_launcher_script(link: Path) -> None:
    """Create the unique per-run script mpv loads for Launch mode.

    POSIX uses a symlink so the checkout stays the single source of truth.
    Windows commonly requires Developer Mode or elevation for symlinks, so it
    gets a copy with the same unique name instead. The copy keeps
    ``mp.get_script_name()`` equal to the launcher stem, which is what lets the
    Lua script ignore the globally installed copy.
    """
    if link.is_symlink() or link.exists():
        link.unlink()
    if shared_is_windows():
        shutil.copyfile(LUA_SCRIPT, link)
    else:
        link.symlink_to(LUA_SCRIPT)


def run_launcher(args, lights, zone_names, mpv_extra):
    pid = os.getpid()
    runtime = runtime_dir()
    state_path = Path(args.state) if args.state else runtime / f"state-{pid}.json"
    link = runtime / f"{SCRIPT_NAME}_run_{pid}.lua"

    try:
        if shared_is_windows():
            # Lua cannot set its own DACL, so its output directory must
            # already be private before mpv starts. The default runtime
            # directory was secured by runtime_dir() above; a custom
            # --state parent is verified, never re-ACLed.
            try:
                require_state_directory_on_windows(state_path)
            except OSError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
        else:
            state_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            materialize_launcher_script(link)
        except OSError as exc:
            print(
                f"error: cannot prepare the Lua script at {link}: {exc}",
                file=sys.stderr,
            )
            return 1

        config = {
            "path": str(state_path),
            "fps": args.fps,
            "edge": args.edge,
            "bar_luma": 0 if args.no_bars else 16,
            "sampling": args.sampling,
            "grid_x": args.sample_grid,
            "sample": args.sample_block,
            "capture": args.capture,
            "react": args.react,
            "bands": eq_splits(args.react_eq),
            "eq": lua_eq_bands(
                args.react_eq, getattr(args, "react_eq_adaptive", True)
            ),
            "eq_on": getattr(args, "react_eq_enabled", True),
            # Only the instance we launch should autostart. If the Lua script
            # is also installed globally, that copy stays asleep.
            "script": link.stem,
        }
        env = os.environ.copy()
        env["WIZ_AMBILIGHT_CONFIG"] = json.dumps(config, separators=(",", ":"))

        clear_state(state_path)
        command = build_mpv_command(args, args.media, link, mpv_extra)
        if args.verbose:
            print("running:", " ".join(command), file=sys.stderr)

        try:
            proc = subprocess.Popen(command, env=env)
        except FileNotFoundError:
            print(
                f"error: could not find '{command[0]}'. Install mpv or pass --mpv PATH.",
                file=sys.stderr,
            )
            return 1

        stop_state = {"requested": False}

        def stop_check():
            return stop_state["requested"] or proc.poll() is not None

        # A background shell may start us with SIGINT ignored, and we still
        # want Ctrl+C / SIGTERM / closing the terminal to take mpv down too.
        # SIGTERM works even when SIGINT is ignored by inherited disposition.
        previous_handlers = {}

        def handle_signal(_signum, _frame):
            stop_state["requested"] = True
            if proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass

        for signum in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", None)):
            if signum is None:
                continue
            try:
                previous_handlers[signum] = signal.signal(signum, handle_signal)
            except (ValueError, OSError):
                pass

        try:
            run_sync(args, lights, zone_names, state_path, stop_check)
        except KeyboardInterrupt:
            pass
        finally:
            for signum, handler in previous_handlers.items():
                try:
                    signal.signal(signum, handler)
                except (ValueError, OSError):
                    pass
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        pass
                except KeyboardInterrupt:
                    proc.kill()
        code = proc.returncode
        return 0 if code is None or code < 0 else code
    finally:
        paths = [link]
        if not args.state:
            paths.append(state_path)
        for path in paths:
            try:
                path.unlink()
            except OSError:
                pass


# --------------------------------------------------------------------------- #
# Attach mode
# --------------------------------------------------------------------------- #


def run_attach(args, lights, zone_names):
    runtime = runtime_dir()
    state_path = Path(args.state) if args.state else runtime / "state.json"
    control_path = runtime / "control.json"
    if shared_is_windows():
        try:
            require_state_directory_on_windows(state_path)
        except OSError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    else:
        state_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    if not installed_script_path().exists():
        print(
            "warning: the Lua script is not installed in your mpv scripts folder.",
            file=sys.stderr,
        )
        print(
            f"         run '{Path(sys.argv[0]).name} --install-script' first, "
            "then restart mpv.",
            file=sys.stderr,
        )
    else:
        _, stale = lua_script_status()
        if stale:
            print(
                "warning: the installed Lua script differs from this checkout.",
                file=sys.stderr,
            )
            print(
                f"         run '{Path(sys.argv[0]).name} --install-script --force' "
                "and restart mpv.",
                file=sys.stderr,
            )

    config = {
        "enabled": True,
        "path": str(state_path),
        "fps": args.fps,
        "edge": args.edge,
        "bar_luma": 0 if args.no_bars else 16,
        "sampling": args.sampling,
        "grid_x": args.sample_grid,
        "sample": args.sample_block,
        "capture": args.capture,
        "react": args.react,
        "bands": eq_splits(args.react_eq),
        "eq": lua_eq_bands(
            args.react_eq, getattr(args, "react_eq_adaptive", True)
        ),
        "eq_on": getattr(args, "react_eq_enabled", True),
        "script": SCRIPT_NAME,
    }

    print("waiting for mpv... (Ctrl+C to stop)", file=sys.stderr)

    clear_state(state_path)

    def touch_control():
        write_json_atomic(control_path, config)

    touch_control()
    last_touch = time.monotonic()
    stop_state = {"requested": False}

    def handle_signal(_signum, _frame):
        stop_state["requested"] = True

    previous_handlers = {}
    for signum in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if signum is None:
            continue
        try:
            previous_handlers[signum] = signal.signal(signum, handle_signal)
        except (ValueError, OSError):
            pass

    try:
        # Keep the control file fresh and process state updates as they appear.
        def stop_check():
            nonlocal last_touch
            if stop_state["requested"]:
                return True
            now = time.monotonic()
            if now - last_touch >= 1.5:
                touch_control()
                last_touch = now
            return False

        run_sync(args, lights, zone_names, state_path, stop_check)
    except KeyboardInterrupt:
        pass
    finally:
        for signum, handler in previous_handlers.items():
            try:
                signal.signal(signum, handler)
            except (ValueError, OSError):
                pass
        try:
            write_json_atomic(control_path, {"enabled": False})
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# Direct control (no mpv)
# --------------------------------------------------------------------------- #


def is_ipv4(value: str) -> bool:
    if value.count(".") != 3:
        return False
    try:
        socket.inet_aton(value)
    except OSError:
        return False
    return True


def run_set(args) -> int:
    """Apply one set of controls to one or more bulbs, then exit."""
    ips = parse_lights(args.lights) if args.lights else parse_lights(
        os.environ.get("WIZ_LIGHTS", "") or os.environ.get("WIZ_LIGHT_IPS", "")
    )
    invalid = [ip for ip in ips if not is_ipv4(ip)]
    if invalid:
        print(f"error: invalid light address(es): {', '.join(invalid)}", file=sys.stderr)
        return 2

    params = {}
    try:
        if args.hex is not None:
            r, g, b = hex_to_rgb(args.hex)
            params.update({"r": r, "g": g, "b": b})
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.temp is not None:
        if not 2200 <= args.temp <= 6500:
            print("error: --temp must be between 2200 and 6500 K", file=sys.stderr)
            return 2
        params["temp"] = int(args.temp)
    if args.hex is not None and args.temp is not None:
        print("error: choose --hex or --temp, not both", file=sys.stderr)
        return 2
    if args.brightness is not None:
        params["dimming"] = max(10, min(100, int(args.brightness)))
    if args.scene is not None:
        if not 1 <= args.scene <= 999:
            print("error: --scene must be between 1 and 999", file=sys.stderr)
            return 2
        params["sceneId"] = int(args.scene)
    if args.speed is not None:
        if args.scene is None:
            print("error: --speed needs --scene", file=sys.stderr)
            return 2
        params["speed"] = max(20, min(200, int(args.speed)))
    if args.power == "off" and params:
        print("error: --power off cannot be combined with color or brightness", file=sys.stderr)
        return 2
    if not params and not args.power:
        print(
            "error: nothing to set (use --hex, --temp, --brightness, --scene or --power)",
            file=sys.stderr,
        )
        return 2

    if not ips:
        print("discovering WiZ lights...", file=sys.stderr)
        ips = sorted(discover_lights(deep=True))
    if not ips:
        print("error: no WiZ lights found. Use --lights or set WIZ_LIGHTS.", file=sys.stderr)
        return 1

    sender = WizSender(
        dry_run=args.dry_run,
        white_leds=getattr(args, "white_leds", False),
    )
    try:
        if args.power == "off":
            for ip in ips:
                sender.set_power(ip, False)
                if not args.dry_run:
                    print(f"{ip}: off", file=sys.stderr)
            return 0

        states = query_lights(ips) if args.power == "toggle" and not args.dry_run else {}
        for ip in ips:
            current = states.get(ip) or {}
            if args.power == "toggle" and current.get("state"):
                sender.set_power(ip, False)
                if not args.dry_run:
                    print(f"{ip}: off", file=sys.stderr)
                continue
            if params:
                sender.set_pilot(ip, params)
            else:
                sender.set_power(ip, True)
            if not args.dry_run:
                print(f"{ip}: on {params}", file=sys.stderr)
    finally:
        sender.close()
    return 0


# --------------------------------------------------------------------------- #
# Misc commands
# --------------------------------------------------------------------------- #


def install_lua_script(force: bool) -> int:
    if not LUA_SCRIPT.exists():
        print(f"error: missing {LUA_SCRIPT}", file=sys.stderr)
        return 1
    destination = installed_script_path()
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(
            f"error: cannot create {destination.parent}: {exc}",
            file=sys.stderr,
        )
        return 1
    if destination.is_symlink() or destination.exists():
        try:
            same = destination.read_bytes() == LUA_SCRIPT.read_bytes()
        except OSError:
            same = False
        if same:
            print(f"already installed: {destination}")
            return 0
        if not force:
            print(
                f"error: {destination} already exists (use --force to replace it)",
                file=sys.stderr,
            )
            return 1
    # Copy instead of symlinking: the mpv scripts folder should keep working
    # even if this checkout is moved or deleted later. Write beside the
    # destination and replace it in one step so a failed copy cannot leave a
    # truncated script behind.
    tmp = destination.with_name(f".{destination.name}.{os.getpid()}.tmp")
    try:
        shutil.copyfile(LUA_SCRIPT, tmp)
        os.replace(tmp, destination)
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        print(f"error: cannot write {destination}: {exc}", file=sys.stderr)
        return 1
    print(f"installed: {destination} (copy of {LUA_SCRIPT})")
    print("restart mpv for it to load the script.")
    return 0


def split_list(value: str):
    """Split a comma or space separated list, keeping duplicates and order."""
    return [item for item in value.replace(" ", ",").split(",") if item]


def parse_lights(value: str):
    seen = set()
    result = []
    for item in split_list(value):
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def parse_range_order(value: str, lights):
    """Validate a JSON physical order against the active bulb list."""
    if value is None:
        return list(lights)
    try:
        order = json.loads(value)
    except (TypeError, ValueError) as error:
        raise ValueError("expected a JSON list of bulb IPs") from error
    if not isinstance(order, list) or any(not isinstance(ip, str) for ip in order):
        raise ValueError("expected a JSON list of bulb IPs")
    if len(order) != len(lights) or len(set(order)) != len(order):
        raise ValueError("range order must list every active bulb exactly once")
    if set(order) != set(lights):
        raise ValueError("range order must match the active bulb list")
    return order


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    # Everything after a bare "--" goes straight to mpv, so mpv options that
    # collide with ours (--fps is one) can still be used.
    if "--" in argv:
        split = argv.index("--")
        our_argv, mpv_extra = argv[:split], argv[split + 1 :]
    else:
        our_argv, mpv_extra = argv, []

    parser = argparse.ArgumentParser(
        prog=Path(sys.argv[0]).name or "mpv_ambilight.py",
        description="Sync WiZ lights with mpv (DIY Ambilight).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  ./mpv_ambilight.py movie.mkv\n"
            "  ./mpv_ambilight.py --lights 192.168.1.5,192.168.1.7 --layout left-right movie.mkv\n"
            "  ./mpv_ambilight.py --style cinema movie.mkv\n"
            "  ./mpv_ambilight.py --react equalize movie.mkv\n"
            "  ./mpv_ambilight.py --layout all movie.mkv\n"
            "  ./mpv_ambilight.py --discover\n"
            "  ./mpv_ambilight.py --gui\n"
            "  ./mpv_ambilight.py --install-script && ./mpv_ambilight.py --attach\n"
        ),
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {VERSION}"
    )
    parser.add_argument("media", nargs="*", help="files/URLs to play (mpv arguments are ok too)")
    parser.add_argument(
        "--lights",
        help="comma separated bulb IPs (default: $WIZ_LIGHTS or auto-discovery)",
    )
    parser.add_argument(
        "--layout",
        default="auto",
        choices=["auto", *LAYOUTS],
        help="how to spread the zones over the bulbs (default: auto)",
    )
    parser.add_argument(
        "--zones",
        help="explicit zone list per bulb: all,left,right,top,bottom,t1,t2,t3",
    )
    parser.add_argument(
        "--style",
        default="hue",
        choices=[*STYLES, "custom"],
        help="starting point for the tuning knobs (default: hue)",
    )
    parser.add_argument(
        "--react",
        default="color",
        choices=[*REACTIONS],
        help=(
            "how the lights react: color, equalize, cut, motion, duotone, "
            "beat or vu (default: color)"
        ),
    )
    parser.add_argument(
        "--react-amount",
        type=float,
        default=None,
        help="strength of the reaction, 0-1 (default: 0.8; 0 keeps the source only)",
    )
    parser.add_argument(
        "--react-target",
        type=float,
        default=None,
        help=(
            "equalize only: target scene luma, 0.05-0.95 (default: 0.45); "
            "ignored while Auto Lux has a fresh reading"
        ),
    )
    parser.add_argument(
        "--auto-lux",
        action="store_true",
        help=(
            "use the light sensor with any reaction: hold the room at "
            "--lux-target while a fresh reading exists"
        ),
    )
    parser.add_argument(
        "--lux-file",
        default=None,
        help=(
            "with --auto-lux: read measured lux from this JSON file "
            "(default: the shared wiz-ambilight runtime directory/lux.json)"
        ),
    )
    parser.add_argument(
        "--lux-target",
        type=float,
        default=None,
        help="with --auto-lux: target illuminance in lux, 1-5000 (default: 50)",
    )
    parser.add_argument(
        "--react-profile",
        default="balanced",
        choices=[*PROFILE_LABELS],
        help=(
            "reaction intensity profile: soft, balanced or strong "
            "(default: balanced)"
        ),
    )
    parser.add_argument(
        "--react-bands",
        default=None,
        help=(
            "band colors as #rrggbb,#rrggbb,... in low-to-high order; the count "
            "must match --react-eq-bands"
        ),
    )
    parser.add_argument(
        "--react-eq-bands",
        type=int,
        default=None,
        help=(
            f"audio EQ bands, {MIN_BANDS}-{MAX_BANDS} "
            f"(default: {DEFAULT_EQ_BANDS})"
        ),
    )
    parser.add_argument(
        "--react-eq",
        default=None,
        help=(
            "audio EQ as JSON: [{freq,gain,q,lamp},...], low to high; lamp is "
            "a 0-based index into the enabled bulbs, or -1 for auto"
        ),
    )
    parser.add_argument(
        "--react-eq-scale",
        type=float,
        default=EQ_SCALE_DEFAULT,
        help=(
            "audio EQ gain scale in percent, "
            f"{EQ_SCALE_MIN:g}-{EQ_SCALE_MAX:g} (default: {EQ_SCALE_DEFAULT:g})"
        ),
    )
    parser.add_argument(
        "--no-react-eq-adaptive",
        dest="react_eq_adaptive",
        action="store_false",
        help="keep the base Q instead of narrowing bands as gain rises",
    )
    parser.add_argument(
        "--react-auto",
        default="off",
        choices=[*AUTO_MODES],
        help=(
            "compressor auto behavior: off, ssl, api or hybrid "
            "(default: off)"
        ),
    )
    parser.add_argument(
        "--react-active-bands",
        action="store_true",
        help="audio modes: only bands above their own noise floor light a bulb",
    )
    parser.add_argument(
        "--no-react-eq",
        dest="react_eq_enabled",
        action="store_false",
        help="bypass the graphic EQ analysis (audio colors still follow the bands)",
    )
    parser.add_argument(
        "--no-react-comp",
        dest="react_comp_enabled",
        action="store_false",
        help="bypass the dynamics stage and follow a plain dBFS window",
    )
    parser.add_argument(
        "--react-color-mode",
        default="bands",
        choices=[*AUDIO_COLOR_MODES],
        help=(
            "audio color source: bands, spectrum, rainbow, range, level or "
            "single (default: bands)"
        ),
    )
    parser.add_argument(
        "--react-color-a",
        default=None,
        help=(
            "audio color A as #rrggbb: soft end of level or the only color "
            f"(default: {DEFAULT_AUDIO_COLOR_A})"
        ),
    )
    parser.add_argument(
        "--react-color-b",
        default=None,
        help=(
            "audio color B as #rrggbb: loud end of level "
            f"(default: {DEFAULT_AUDIO_COLOR_B})"
        ),
    )
    parser.add_argument(
        "--react-color-range",
        default=None,
        help=(
            "range only: JSON list of eight hex colors from bass to treble "
            f"(default: {','.join(DEFAULT_AUDIO_COLOR_RANGE)})"
        ),
    )
    parser.add_argument(
        "--react-range-order",
        default=None,
        help=(
            "range only: JSON list of bulb IPs in physical order; omitted "
            "uses the --lights order"
        ),
    )
    parser.add_argument(
        "--react-threshold",
        type=float,
        default=None,
        help="audio modes: dBFS gate where the bulbs start to open (-36 to 0)",
    )
    parser.add_argument(
        "--react-attack",
        type=float,
        default=None,
        help="audio modes: envelope attack in ms (0-200)",
    )
    parser.add_argument(
        "--react-release",
        type=float,
        default=None,
        help="audio modes: envelope release in ms (20-1000)",
    )
    parser.add_argument(
        "--react-punch",
        type=float,
        default=None,
        help="audio modes: how hard levels above the gate hit, 1-4",
    )
    parser.add_argument(
        "--sampling",
        default="auto",
        choices=SAMPLING_CHOICES,
        help=(
            "capture budget: auto adapts to the frame size; lean, balanced "
            "and quality trade detail for CPU; manual uses the flags below "
            "(default: auto)"
        ),
    )
    parser.add_argument(
        "--sample-grid",
        type=int,
        default=None,
        help="with --sampling manual: sample columns across the frame (24-240)",
    )
    parser.add_argument(
        "--sample-block",
        type=int,
        default=None,
        help="with --sampling manual: average an NxN block per cell (1-4)",
    )
    parser.add_argument(
        "--capture",
        choices=["auto", "scaled", "source"],
        default=None,
        help=(
            "with --sampling manual: scaled copies the window, source copies "
            "the decoded frame (default: scaled)"
        ),
    )
    parser.add_argument(
        "--fps", type=float, default=None, help="captures per second (1-30)"
    )
    parser.add_argument(
        "--edge", type=float, default=None, help="edge band size, 0.02-0.45"
    )
    parser.add_argument(
        "--smooth", type=float, default=None, help="color fade in ms (0 = off)"
    )
    parser.add_argument(
        "--saturation", type=float, default=None, help="saturation boost"
    )
    parser.add_argument(
        "--vibrance",
        type=float,
        default=None,
        help="multiply the style's saturation, 0-2 (1 = unchanged)",
    )
    parser.add_argument(
        "--gamma", type=float, default=None, help="output gamma (>1 brightens midtones)"
    )
    parser.add_argument(
        "--brightness", type=int, default=None, help="bulb dimming, 10-100"
    )
    parser.add_argument(
        "--white-leds",
        action="store_true",
        help="drive the bulb's white LEDs with the grey part of each color",
    )
    parser.add_argument(
        "--send-hz", type=float, default=None, help="max color updates per second"
    )
    parser.add_argument(
        "--director",
        action="store_true",
        help="enable the heuristic mood Director (default: off; observes "
        "the current signals and modulates amount/effects within the "
        "active reaction family)",
    )
    parser.add_argument(
        "--director-sensitivity",
        type=float,
        default=1.0,
        help="Director modulation depth, 0-2 (default: 1; 0 = neutral)",
    )
    parser.add_argument(
        "--director-rate-hz",
        type=int,
        default=2,
        help="persistent-plane install rate in Hz, 1-5 (default: 2)",
    )
    parser.add_argument(
        "--video-source",
        choices=["mpv", "screen"],
        default="mpv",
        help="video zones source: mpv Lua state or the screen sidecar "
        "visual-signal.json (default: mpv)",
    )
    parser.add_argument(
        "--screen-monitor",
        default="",
        help="screen monitor name for the sidecar (default: sidecar primary)",
    )
    parser.add_argument(
        "--screen-fps",
        type=int,
        default=2,
        help="screen sidecar capture rate in Hz, 1-5 (default: 2)",
    )
    parser.add_argument(
        "--audio-source",
        choices=["mpv", "system"],
        default="mpv",
        help="audio levels source: mpv Lua state or the loopback sidecar "
        "audio-signal.json (default: mpv)",
    )
    parser.add_argument(
        "--director-effects",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="master gate for Director effect multipliers (default: on)",
    )
    for _effect_name in ("breathing", "candle", "heartbeat", "suspense", "beat", "flash"):
        # BooleanOptionalAction auto-generates the --no- form from the
        # single long option (passing both forms explicitly is invalid).
        parser.add_argument(
            f"--director-effect-{_effect_name}",
            action=argparse.BooleanOptionalAction,
            default=True,
            dest=f"director_effect_{_effect_name}",
            help=f"gate the {_effect_name} Director effect (default: on)",
        )
    del _effect_name
    parser.add_argument(
        "--on-exit", choices=["leave", "off"], default="leave", help="what to do when mpv quits"
    )
    parser.add_argument("--state", help="state file to read/write (debugging)")
    parser.add_argument("--no-bars", action="store_true", help="disable letterbox auto-crop")
    parser.add_argument(
        "--attach", action="store_true", help="follow a running mpv (Lua script must be installed)"
    )
    parser.add_argument(
        "--gui", action="store_true", help="open the local web control panel"
    )
    parser.add_argument(
        "--gui-port", type=int, default=8765, help="panel port (default: 8765)"
    )
    parser.add_argument(
        "--no-browser", action="store_true", help="do not open a browser for --gui"
    )
    parser.add_argument(
        "--demo", action="store_true", help="with --gui: fake lights, never send UDP"
    )
    parser.add_argument("--discover", action="store_true", help="list WiZ lights and exit")
    parser.add_argument(
        "--diagnose",
        action="store_true",
        help="measure replies, drops and latency per bulb (read-only) and exit",
    )
    parser.add_argument(
        "--diagnose-count",
        type=int,
        default=5,
        help="probes per bulb for --diagnose (default: 5)",
    )
    parser.add_argument(
        "--json", action="store_true", help="machine-readable output for --discover"
    )
    parser.add_argument(
        "--install-script", action="store_true", help="install the Lua script for --attach"
    )
    parser.add_argument("--force", action="store_true", help="overwrite an existing script")
    parser.add_argument(
        "--set",
        action="store_true",
        help="apply direct light controls and exit (no mpv needed)",
    )
    parser.add_argument("--hex", help="with --set: color as #rrggbb")
    parser.add_argument(
        "--temp", type=int, help="with --set: white temperature in kelvin (2200-6500)"
    )
    parser.add_argument("--scene", type=int, help="with --set: WiZ scene id")
    parser.add_argument(
        "--speed", type=int, help="with --set: scene speed (20-200, needs --scene)"
    )
    parser.add_argument(
        "--power", choices=["on", "off", "toggle"], help="with --set: power state"
    )
    parser.add_argument(
        "--mpv", default="mpv", help="mpv binary to launch (default: mpv)"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="print colors instead of sending them"
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true", help="show the mpv command line"
    )

    args, unknown = parser.parse_known_args(our_argv)
    mpv_extra = unknown + mpv_extra

    if args.install_script:
        return install_lua_script(args.force)

    if args.discover:
        found = discover_lights(deep=True)
        if not found:
            print("no lights found")
            return 1
        models = query_lights(sorted(found))
        if args.json:
            payload = {}
            for ip in sorted(found):
                info = dict(found[ip])
                system = models.get(ip) or {}
                info["model"] = system.get("moduleName")
                info["firmware"] = system.get("fwVersion")
                info["homeId"] = system.get("homeId")
                info["roomId"] = system.get("roomId")
                payload[ip] = info
            print(json.dumps(payload, indent=2, sort_keys=True))
            return 0
        for ip in sorted(found):
            info = found[ip]
            system = models.get(ip) or {}
            state = "on" if info.get("state") else "off"
            print(
                f"{ip:16} {system.get('moduleName') or '?':18} "
                f"fw={system.get('fwVersion') or '?':8} "
                f"mac={info.get('mac', '?'):12} state={state:3} "
                f"dimming={info.get('dimming', '?')} rssi={info.get('rssi', '?')}"
            )
        return 0

    if args.diagnose:
        if not 1 <= args.diagnose_count <= 100:
            parser.error("--diagnose-count must be between 1 and 100")
        bulbs = parse_lights(args.lights) if args.lights else parse_lights(
            os.environ.get("WIZ_LIGHTS", "") or os.environ.get("WIZ_LIGHT_IPS", "")
        )
        if not bulbs:
            print("discovering WiZ lights...", file=sys.stderr)
            bulbs = sorted(discover_lights(deep=True))
        if not bulbs:
            print("no lights found")
            return 1
        report = diagnose_lights(bulbs, count=args.diagnose_count)
        if args.json:
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            for row in report:
                if row["replies"]:
                    timing = (
                        f"avg={row['avg_ms']}ms min={row['min_ms']}ms "
                        f"max={row['max_ms']}ms"
                    )
                else:
                    timing = "no replies"
                print(
                    f"{row['ip']:16} sent={row['sent']} replies={row['replies']} "
                    f"drops={row['drops']} loss={row['loss_pct']}% {timing}"
                )
        return 0 if all(row["replies"] for row in report) else 1

    if args.gui:
        try:
            from webui import run as run_gui
        except ImportError as exc:
            print(f"error: cannot load the GUI: {exc}", file=sys.stderr)
            return 1
        return run_gui(
            sys.modules[__name__],
            port=args.gui_port,
            demo=args.demo,
            open_browser=not args.no_browser,
        )

    if args.set:
        return run_set(args)

    if args.attach and args.media:
        parser.error("--attach does not take files; it follows the mpv that is already running")

    if not LUA_SCRIPT.exists():
        print(f"error: missing {LUA_SCRIPT}", file=sys.stderr)
        return 1

    if not args.attach and not args.media:
        parser.error("no video file given (or use --attach / --discover)")

    lights = parse_lights(args.lights) if args.lights else parse_lights(
        os.environ.get("WIZ_LIGHTS", "") or os.environ.get("WIZ_LIGHT_IPS", "")
    )
    if not lights:
        print("discovering WiZ lights...", file=sys.stderr)
        found = discover_lights(deep=True)
        lights = sorted(found)
        if not lights:
            print(
                "error: no WiZ lights found. Use --lights or set WIZ_LIGHTS.",
                file=sys.stderr,
            )
            return 1
        for ip in lights:
            print(f"  found {ip}", file=sys.stderr)

    if args.react_color_mode == "range":
        try:
            args.react_range_order = parse_range_order(args.react_range_order, lights)
        except ValueError as error:
            parser.error(f"--react-range-order: {error}")
    else:
        args.react_range_order = None

    if args.zones:
        requested = split_list(args.zones)
        invalid = [zone for zone in requested if zone not in ZONE_NAMES]
        if invalid:
            parser.error(f"unknown zone(s): {', '.join(invalid)}")
        zone_names = [requested[i % len(requested)] for i in range(len(lights))]
    else:
        zone_names = zones_for_layout(args.layout, len(lights))

    # Fill every knob the user did not set explicitly from the chosen style.
    explicit = {
        "fps": args.fps is not None,
        "capture": args.capture is not None,
    }
    preset = DEFAULT_STYLE if args.style == "custom" else STYLES[args.style]
    for name, value in preset.items():
        if getattr(args, name) is None:
            setattr(args, name, value)

    args.fps = max(1.0, min(30.0, args.fps))
    args.edge = max(0.02, min(0.45, args.edge))
    args.send_hz = max(1.0, min(30.0, args.send_hz))
    args.vibrance = 1.0 if args.vibrance is None else max(0.0, min(2.0, args.vibrance))
    args.saturation = max(0.0, min(4.0, args.saturation * args.vibrance))
    args.gamma = max(0.2, min(3.0, args.gamma))
    args.smooth = max(0.0, min(2000.0, args.smooth))
    args.brightness = max(10, min(100, args.brightness))
    if args.react not in REACTIONS:
        args.react = "color"
    args.react_amount = 0.8 if args.react_amount is None else args.react_amount
    args.react_amount = max(0.0, min(1.0, float(args.react_amount)))
    args.react_target = (
        REACTION_TARGET if args.react_target is None else args.react_target
    )
    args.react_target = max(0.05, min(0.95, float(args.react_target)))
    raw_eq = None
    if args.react_eq:
        try:
            raw_eq = json.loads(args.react_eq)
        except ValueError as error:
            parser.error(f"--react-eq: {error}")
        if not isinstance(raw_eq, list):
            parser.error("--react-eq: expected a JSON array")
    if args.react_eq_bands is None:
        count = len(raw_eq) if raw_eq else DEFAULT_EQ_BANDS
    else:
        count = args.react_eq_bands
    try:
        count = max(MIN_BANDS, min(MAX_BANDS, int(count)))
    except (TypeError, ValueError):
        parser.error("--react-eq-bands: expected a number")
    args.react_eq = normalize_eq_bands(raw_eq, count)
    args.react_eq_bands = count
    args.lux_target = LUX_TARGET if args.lux_target is None else args.lux_target
    args.lux_target = max(1.0, min(LUX_TARGET_MAX, float(args.lux_target)))
    if args.react_bands is None:
        args.react_bands = normalize_band_colors(None, count)
    else:
        try:
            args.react_bands = parse_band_colors(args.react_bands, count)
        except ValueError as error:
            parser.error(f"--react-bands: {error}")
    if args.react_threshold is not None:
        args.react_threshold = max(-36.0, min(0.0, float(args.react_threshold)))
    if args.react_attack is not None:
        args.react_attack = max(0.0, min(200.0, float(args.react_attack)))
    if args.react_release is not None:
        args.react_release = max(20.0, min(1000.0, float(args.react_release)))
    if args.react_punch is not None:
        args.react_punch = max(1.0, min(4.0, float(args.react_punch)))
    if args.react_color_mode not in AUDIO_COLOR_MODES:
        args.react_color_mode = "bands"
    for flag, default in (
        ("react_color_a", DEFAULT_AUDIO_COLOR_A),
        ("react_color_b", DEFAULT_AUDIO_COLOR_B),
    ):
        value = getattr(args, flag, None)
        if value is None:
            setattr(args, flag, hex_to_rgb(default))
        else:
            try:
                setattr(args, flag, hex_to_rgb(value))
            except ValueError as error:
                parser.error(f"--{flag.replace('_', '-')}: {error}")
    if args.react_color_range is None:
        args.react_color_range = normalize_audio_color_range(None)
    else:
        try:
            args.react_color_range = parse_audio_color_range(args.react_color_range)
        except ValueError as error:
            parser.error(f"--react-color-range: {error}")
    resolve_sampling(args, explicit)

    if args.attach:
        return run_attach(args, lights, zone_names) or 0

    return run_launcher(args, lights, zone_names, mpv_extra)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(0)
    except PathResolutionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
