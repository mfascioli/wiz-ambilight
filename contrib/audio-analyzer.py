#!/usr/bin/env python3
"""System-audio loopback sidecar (S4b): write `audio-signal.json`.

Linux-first capture of the machine's own output (docs/screen-director.md
§4) feeding the Director's AudioSignal contract (§2.1): one shared
analyser turns s16le stereo PCM from any backend into overall RMS/peak/
crest levels, shaped band levels mirroring the Lua analyser's EQ graph,
spectral flux and onsets — so loopback levels are commensurable with
mpv's `audio.bands` by construction. This helper is NOT wired into the
core yet (consumption is S6; panel/config is S5).

Backends (auto order per §4.1):
  * Linux: `parec` on `<default-sink>.monitor` (resolved via `pactl`),
    else `pw-cat` (best-effort builder, unverified against a live
    PipeWire streamer when written).
  * Windows: PyAudioWPatch WASAPI loopback (optional dependency,
    imported lazily only on this route), else ffmpeg `dshow` (only
    sees a Stereo-Mix-style device when one exists — a documented
    workaround, not a guarantee).
  * macOS: no stdlib loopback exists. Auto reports the section-4.3
    unsupported state; `--backend avfoundation --device <name>`
    captures a user-installed virtual driver such as BlackHole
    (external, never bundled).

One analyser for every route (§4.2). The band plan mirrors the engine
defaults (mpv_ambilight.py:1454-1488,1853-1857): 8 log-spaced bells
32 Hz..16 kHz, Q 1.4, slope 24; filters mirror the Lua `band_chain`
(lua/wiz_ambilight.lua:369-409): bell = RBJ bandpass width_type=q,
lowpass/highpass = Butterworth cascades of 1/2/4 biquad stages for
slope 12/24/48 (band Q on the first stage only), notch = RBJ
bandreject, bandpass = highpass+lowpass at Q-derived edges, flat or
disabled = anull (the band reports the full mix). Levels per band are
the louder channel taken separately for RMS and for peak, exactly like
`audio_json`. Overall levels come from an unfiltered copy (crest =
peak - rms) over the publish window; filter state persists across
windows, accumulators reset each publish.

Internal capture rate is 32000 Hz (parec/ffmpeg/PyAudio all ask for
it): much of the loopback content lives below 16 kHz and every default
band centre is covered, but >16 kHz content aliases into the top band
— accepted and declared here. A band (or cut edge) at/above Nyquist
(freq >= rate/2) degenerates to anull (flat), documented at the
builder.

Calibration (§4.3): loopback levels are POST system volume, mpv levels
are pre-loudnorm, so they are not commensurable until trimmed.
`--trim-db` adds a constant to every published dB level (rms, peak,
bands, band peaks; crest is a difference of trimmed values and so is
invariant). Digital silence is `null`, never a fabricated -inf/0:
sustained exact-zero PCM publishes valid=false ("silent capture") —
a suspended sink is no signal, not quiet music.

Stdlib only, like the other contrib bridges. PyAudioWPatch is the one
optional import and it happens lazily inside its own backend only.
Frames never leave the machine; no sockets are opened.
"""

import argparse
import importlib.util
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from paths import runtime_dir as shared_runtime_dir

# Engine defaults mirrored (mpv_ambilight.py:1454-1488, 1853-1857).
MIN_BANDS = 2
MAX_BANDS = 16
DEFAULT_BANDS = 8
EQ_FREQ_LOW = 32.0
EQ_FREQ_HIGH = 16000.0
EQ_DEFAULT_Q = 1.4
EQ_Q_MIN = 0.1
EQ_Q_MAX = 18.0
EQ_DEFAULT_SLOPE = 24
EQ_BAND_TYPES = ("bell", "bandpass", "highpass", "lowpass", "notch", "flat")
BUTTERWORTH_Q = 1.0 / math.sqrt(2.0)  # neutral 2-pole Butterworth section

DEFAULT_RATE = 32000          # internal capture rate (see docstring)
CHUNK_FRAMES = 1024           # ~32 ms at 32000 Hz (onset cadence §4.2)
TTL_S = 1.0
ERROR_MAX_CHARS = 160
ONSET_COOLDOWN_S = 0.120      # refractory between onsets (120 ms)
ONSET_FLUX_DELTA = 0.5        # flux must clear its EMA baseline by this
FLUX_EPSILON = 1e-12
PCM_EOF = object()


class GrabError(Exception):
    """A capture/backend failure; published as an invalid frame."""


class SourceEOF(GrabError):
    """The underlying source ended (child died / stream closed)."""


def runtime_dir() -> Path:
    return shared_runtime_dir()


# --------------------------------------------------------------------------
# Band plan (mirrors normalize_eq_bands / Lua sanitize_eq)
# --------------------------------------------------------------------------

def default_eq_freqs(count):
    """Log-spaced centres 32 Hz..16 kHz (mpv_ambilight.py:1853)."""
    count = max(MIN_BANDS, min(MAX_BANDS, int(count)))
    ratio = (EQ_FREQ_HIGH / EQ_FREQ_LOW) ** (1.0 / (count - 1))
    return [EQ_FREQ_LOW * ratio ** index for index in range(count)]


def default_band_plan():
    """The engine's 8-band default: bells, Q 1.4, slope 24, enabled."""
    return [
        {"freq": round(freq, 2), "type": "bell", "slope": EQ_DEFAULT_SLOPE,
         "q": EQ_DEFAULT_Q, "enabled": True}
        for freq in default_eq_freqs(DEFAULT_BANDS)
    ]


def _snap_slope(value):
    slope = float(value)
    if slope >= 36:
        return 48
    if slope >= 18:
        return 24
    return 12


def sanitize_band_plan(value):
    """Sanitize an --eq-plan JSON value (Lua sanitize_eq semantics).

    Keys freq/type/slope/q/enabled (gain/lamp/solo ignored, as in the
    Lua). Unknown types become bell, slope snaps to 12/24/48, q clamps
    to [0.1, 18], bands sort by frequency and clamp to 2..16 entries.
    Raises ValueError with a clear message when malformed.
    """
    if not isinstance(value, list):
        raise ValueError("eq plan must be a JSON list of band objects")
    bands = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("eq plan entries must be objects")
        try:
            freq = float(item.get("freq"))
        except (TypeError, ValueError):
            raise ValueError("eq plan entry missing numeric 'freq'") from None
        if not math.isfinite(freq) or not (10.0 < freq < 22050.0):
            raise ValueError(f"eq plan freq out of range: {freq!r}")
        kind = str(item.get("type") or "bell").strip().lower()
        kind = kind.replace("-", "").replace(" ", "")
        if kind not in EQ_BAND_TYPES:
            kind = "bell"
        try:
            q = float(item.get("q"))
        except (TypeError, ValueError):
            q = EQ_DEFAULT_Q
        if not math.isfinite(q):
            q = EQ_DEFAULT_Q
        q = max(EQ_Q_MIN, min(EQ_Q_MAX, q))
        try:
            slope = _snap_slope(item.get("slope", EQ_DEFAULT_SLOPE))
        except (TypeError, ValueError):
            slope = EQ_DEFAULT_SLOPE
        enabled_raw = item.get("enabled", True)
        enabled = not (enabled_raw is False or enabled_raw == 0
                       or enabled_raw == "false")
        bands.append({"freq": freq, "type": kind, "slope": slope,
                      "q": q, "enabled": enabled})
    bands.sort(key=lambda band: band["freq"])
    if len(bands) < MIN_BANDS:
        raise ValueError(
            f"eq plan needs at least {MIN_BANDS} valid bands, got {len(bands)}")
    return bands[:MAX_BANDS]


def load_band_plan(path):
    """Load + sanitize an --eq-plan JSON file (ValueError when malformed)."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(f"cannot read eq plan {path}: {error}") from None
    try:
        value = json.loads(text)
    except ValueError:
        raise ValueError(f"eq plan {path} is not valid JSON") from None
    return sanitize_band_plan(value)


# --------------------------------------------------------------------------
# Biquad bank (RBJ cookbook; mirrors Lua band_chain shapes)
# --------------------------------------------------------------------------

def _rbj(freq, rate, q, kind):
    """One RBJ biquad as (b0,b1,b2,a1,a2) with a0 normalized to 1."""
    w0 = 2.0 * math.pi * freq / rate
    cos_w0 = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * q)
    if kind == "bandpass":            # constant 0 dB peak gain (ffmpeg bell)
        b0, b1, b2 = alpha, 0.0, -alpha
    elif kind == "notch":             # RBJ bandreject
        b0, b1, b2 = 1.0, -2.0 * cos_w0, 1.0
    elif kind == "lowpass":
        b0 = (1.0 - cos_w0) / 2.0
        b1 = 1.0 - cos_w0
        b2 = (1.0 - cos_w0) / 2.0
    elif kind == "highpass":
        b0 = (1.0 + cos_w0) / 2.0
        b1 = -(1.0 + cos_w0)
        b2 = (1.0 + cos_w0) / 2.0
    else:                             # pragma: no cover - guarded upstream
        raise ValueError(f"unknown biquad kind {kind!r}")
    a0 = 1.0 + alpha
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha
    return (b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)


def _stages_for_slope(slope):
    return 4 if slope >= 48 else (2 if slope >= 24 else 1)


def build_band_stages(band, rate):
    """Stage coefficients for one plan band at `rate` ([] means anull).

    Flat/disabled bands and any cutoff at/above Nyquist degenerate to
    anull (the band then reports the full mix, like the Lua) — declared
    behaviour for corners the graph cannot express (e.g. the 16 kHz
    default centre exactly at 32000 Hz sampling).
    """
    if not band.get("enabled", True) or band.get("type") == "flat":
        return []
    freq = float(band["freq"])
    q = float(band.get("q", EQ_DEFAULT_Q))
    kind = band.get("type", "bell")
    nyquist = rate / 2.0
    if kind == "bell":
        if freq >= nyquist:
            return []
        return [_rbj(freq, rate, q, "bandpass")]
    if kind == "notch":
        if freq >= nyquist:
            return []
        return [_rbj(freq, rate, q, "notch")]
    if kind in ("lowpass", "highpass"):
        if freq >= nyquist:
            return []
        stages = _stages_for_slope(band.get("slope", EQ_DEFAULT_SLOPE))
        coeffs = [_rbj(freq, rate, q, kind)]
        coeffs.extend(_rbj(freq, rate, BUTTERWORTH_Q, kind)
                      for _ in range(stages - 1))
        return coeffs
    if kind == "bandpass":
        edge = 2.0 ** (0.5 / max(0.1, q))
        low, high = freq / edge, freq * edge
        if low >= nyquist or high >= nyquist:
            return []
        stages = _stages_for_slope(band.get("slope", EQ_DEFAULT_SLOPE))
        return ([_rbj(low, rate, BUTTERWORTH_Q, "highpass")] * stages
                + [_rbj(high, rate, BUTTERWORTH_Q, "lowpass")] * stages)
    return []  # unknown kinds were sanitized to bell upstream


class _BiquadState:
    __slots__ = ("coeffs", "x1", "x2", "y1", "y2")

    def __init__(self, coeffs):
        self.coeffs = coeffs
        self.x1 = self.x2 = self.y1 = self.y2 = 0.0

    def process(self, x):
        b0, b1, b2, a1, a2 = self.coeffs
        y = b0 * x + b1 * self.x1 + b2 * self.x2 - a1 * self.y1 - a2 * self.y2
        self.x2, self.x1 = self.x1, x
        self.y2, self.y1 = self.y1, y
        return y


def _db_from_power(power, count):
    if count <= 0 or power <= 0:
        return None
    return 20.0 * math.log10(math.sqrt(power / count))


def _db_from_peak(peak):
    if peak <= 0:
        return None
    return 20.0 * math.log10(peak)


class AudioAnalyzer:
    """The single loopback analyser (§4.2): bands + flux/onset per chunk.

    Feed s16le stereo via process_pcm16(); it returns a window dict
    each time `publish_interval_s` of audio accumulated (filter state
    persists across windows, level accumulators reset). flush_window()
    forces the current partial window (used by tests and --once).
    """

    def __init__(self, plan, rate=DEFAULT_RATE, trim_db=0.0,
                 publish_interval_s=0.2):
        self.plan = list(plan)
        self.rate = int(rate)
        self.trim_db = float(trim_db)
        self.publish_interval_s = float(publish_interval_s)
        self._bands = []  # per band: [ [stage states ch0], [stages ch1] ]
        for band in self.plan:
            stages = build_band_stages(band, self.rate)
            self._bands.append([
                [_BiquadState(coeffs) for coeffs in stages],
                [_BiquadState(coeffs) for coeffs in stages],
            ])
        self._prev_band_power = None
        self._flux_baseline = None
        self._last_onset_at = None
        self._now = 0.0
        self.last_flux = 0.0
        self.last_onset = False
        self._reset_window()

    def _reset_window(self):
        count = len(self.plan)
        self._band_sumsq = [[0.0, 0.0] for _ in range(count)]
        self._band_peak = [[0.0, 0.0] for _ in range(count)]
        self._overall_sumsq = [0.0, 0.0]
        self._overall_peak = [0.0, 0.0]
        self._samples = 0
        self._any_nonzero = False
        self._window_onset = False
        self._window_flux = 0.0

    @property
    def beat_phase_s(self):
        if self._last_onset_at is None:
            return None
        return max(0.0, self._now - self._last_onset_at)

    def process_pcm16(self, data: bytes):
        """Process one s16le stereo chunk; window dict at publish cadence."""
        frames = len(data) // 4
        if frames <= 0:
            return None
        values = struct.unpack(f"<{frames * 2}h", data[:frames * 4])
        chunk_band_power = [[0.0, 0.0] for _ in range(len(self.plan))]
        for index in range(frames):
            left = values[index * 2] / 32768.0
            right = values[index * 2 + 1] / 32768.0
            if left or right:
                self._any_nonzero = True
            self._overall_sumsq[0] += left * left
            self._overall_sumsq[1] += right * right
            if abs(left) > self._overall_peak[0]:
                self._overall_peak[0] = abs(left)
            if abs(right) > self._overall_peak[1]:
                self._overall_peak[1] = abs(right)
            for band_index, channels in enumerate(self._bands):
                for channel, sample in enumerate((left, right)):
                    y = sample
                    for stage in channels[channel]:
                        y = stage.process(y)
                    self._band_sumsq[band_index][channel] += y * y
                    chunk_band_power[band_index][channel] += y * y
                    if abs(y) > self._band_peak[band_index][channel]:
                        self._band_peak[band_index][channel] = abs(y)
        self._samples += frames
        self._now += frames / self.rate
        self._update_flux_onset(chunk_band_power)
        if self._samples / self.rate >= self.publish_interval_s:
            return self.flush_window()
        return None

    def _update_flux_onset(self, chunk_band_power):
        powers = [max(pair) for pair in chunk_band_power]
        total = sum(powers)
        if self._prev_band_power is None:
            flux = 0.0
        else:
            rising = sum(max(0.0, p - prev)
                         for p, prev in zip(powers, self._prev_band_power))
            flux = rising / (sum(self._prev_band_power) + FLUX_EPSILON)
        self._prev_band_power = powers
        self.last_flux = flux
        self._window_flux = flux
        self.last_onset = False
        if self._flux_baseline is None:
            self._flux_baseline = flux
            return
        # Engine _transient adaptation (mpv_ambilight.py:3139): track the
        # running level with 0.35 smoothing, fire when the value clears
        # the baseline by the delta, re-seed on fire so one hit cannot
        # retrigger itself; 120 ms refractory between onsets.
        if (flux - self._flux_baseline >= ONSET_FLUX_DELTA
                and (self._last_onset_at is None
                     or self._now - self._last_onset_at >= ONSET_COOLDOWN_S)):
            self._flux_baseline = flux
            self._last_onset_at = self._now
            self.last_onset = True
            self._window_onset = True
        else:
            self._flux_baseline += (flux - self._flux_baseline) * 0.35

    def _trimmed(self, db):
        if db is None:
            return None
        return round(db + self.trim_db, 2)

    def flush_window(self):
        """Publish the accumulated window (levels reset afterwards)."""
        silent = not self._any_nonzero
        n = self._samples
        if silent:
            window = {
                "rms_db": None, "peak_db": None, "crest_db": None,
                "bands_db": [None] * len(self.plan),
                "band_peaks_db": [None] * len(self.plan),
                "flux": round(min(1.0, max(0.0, self._window_flux)), 6),
                "onset": bool(self._window_onset),
                "beat_phase_s": (round(self.beat_phase_s, 6)
                                 if self.beat_phase_s is not None else None),
                "valid": False, "error": "silent capture",
            }
            self._reset_window()
            return window
        rms_ch = [_db_from_power(self._overall_sumsq[c], n) for c in (0, 1)]
        peak_ch = [_db_from_peak(self._overall_peak[c]) for c in (0, 1)]
        rms_db = self._trimmed(max(v for v in rms_ch if v is not None))
        peak_db = self._trimmed(max(v for v in peak_ch if v is not None))
        crest = (round(peak_db - rms_db, 2)
                 if rms_db is not None and peak_db is not None else None)
        bands = []
        band_peaks = []
        for band_index in range(len(self.plan)):
            band_rms = [_db_from_power(self._band_sumsq[band_index][c], n)
                        for c in (0, 1)]
            band_peak = [_db_from_peak(self._band_peak[band_index][c])
                         for c in (0, 1)]
            bands.append(self._trimmed(
                max((v for v in band_rms if v is not None), default=None)))
            band_peaks.append(self._trimmed(
                max((v for v in band_peak if v is not None), default=None)))
        window = {
            "rms_db": rms_db, "peak_db": peak_db, "crest_db": crest,
            "bands_db": bands, "band_peaks_db": band_peaks,
            # Published flux is clamped to [0,1]: the raw ratio
            # (epsilon-normalized) spikes astronomically on a
            # silence->sound edge; the Director clamps again on consume.
            "flux": round(min(1.0, max(0.0, self._window_flux)), 6),
            "onset": bool(self._window_onset),
            "beat_phase_s": (round(self.beat_phase_s, 6)
                             if self.beat_phase_s is not None else None),
            "valid": True, "error": None,
        }
        self._reset_window()
        return window


# --------------------------------------------------------------------------
# Output contract (§2.1): atomic audio-signal.json
# --------------------------------------------------------------------------

def make_payload(seq, backend, device, rate, window=None, valid=True,
                 error=None):
    """One audio-signal.json payload (version 1, source 'system-audio')."""
    if window is None:
        window = {"rms_db": None, "peak_db": None, "crest_db": None,
                  "bands_db": [], "band_peaks_db": [], "flux": 0.0,
                  "onset": False, "beat_phase_s": None}
    return {
        "version": 1,
        "source": "system-audio",
        "seq": int(seq),
        "ts": time.monotonic(),
        "ttl_s": TTL_S,
        "valid": bool(valid),
        "backend": backend,
        "device": device or "",
        "sample_rate": int(rate),
        "rms_db": window.get("rms_db"),
        "peak_db": window.get("peak_db"),
        "crest_db": window.get("crest_db"),
        "bands_db": window.get("bands_db") or [],
        "band_peaks_db": window.get("band_peaks_db") or [],
        "flux": float(window.get("flux") or 0.0),
        "onset": bool(window.get("onset")),
        "beat_phase_s": window.get("beat_phase_s"),
        "error": error,
    }


def write_payload(path: Path, payload: dict) -> None:
    """Atomically replace `path` (tmp+replace, the write_lux pattern)."""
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
# Pure parsers / command builders (one per backend)
# --------------------------------------------------------------------------

def parse_default_sink(text) -> str:
    """`pactl get-default-sink` stdout -> sink name ('' when unusable).

    pactl prints the literal '@DEFAULT_SINK@' when no default sink is
    configured; that is treated as empty so _resolve_device fails
    cleanly instead of building '@DEFAULT_SINK@.monitor'.
    """
    line = (text or "").strip().splitlines()
    sink = line[0].strip() if line else ""
    return "" if sink == "@DEFAULT_SINK@" else sink


def parec_command(device, rate):
    """parec argv for raw s16le stereo from a monitor sink (pure)."""
    return ["parec", "--raw", "--format=s16le", f"--rate={int(rate)}",
            "--channels=2", f"--device={device}"]


def pwcat_command(device, rate):
    """pw-cat argv (best-effort, UNVERIFIED against a live PipeWire).

    pw-cat has no --device flag in the shape parec does; when a device
    is given it is passed as its target option. Only used when parec
    is absent (declared limitation, §4.1 fallback).
    """
    command = ["pw-cat", "-r", "--format=s16", f"--rate={int(rate)}",
               "--channels=2"]
    if device:
        command += ["--target", device]
    command += ["-"]
    return command


def parse_dshow_devices(stderr_text):
    """ffmpeg dshow device list -> audio device names, in listed order.

    Lines look like: `[dshow @ ...] "Stereo Mix (Realtek)" (audio)`.
    """
    import re

    names = []
    for line in (stderr_text or "").splitlines():
        found = re.search(r'"([^"]+)"\s*\(audio\)', line)
        if found:
            names.append(found.group(1))
    return names


def find_stereo_mix(devices):
    """First device whose name contains 'Stereo Mix', else None."""
    for name in devices or []:
        if "stereo mix" in name.lower():
            return name
    return None


def dshow_command(device, rate):
    """ffmpeg dshow argv (pure). -audio_buffer_size 50 keeps latency low."""
    return ["ffmpeg", "-hide_banner", "-f", "dshow",
            "-audio_buffer_size", "50",
            "-i", f"audio={device}", "-ar", str(int(rate)), "-ac", "2",
            "-f", "s16le", "-"]


def parse_avfoundation_audio_devices(stderr_text):
    """AVFoundation device list -> [(index, name)] (duplicated minimal
    parser from screen-analyzer: contrib scripts stay standalone)."""
    import re

    devices = []
    for line in (stderr_text or "").splitlines():
        found = re.search(r"\[(\d+)\]\s+(.+?)\s*$", line)
        if found:
            name = found.group(2).strip().strip('"')
            if name:
                devices.append((int(found.group(1)), name))
    return devices


def avfoundation_audio_command(device, rate):
    """ffmpeg AVFoundation argv for one audio device (pure)."""
    return ["ffmpeg", "-hide_banner", "-f", "avfoundation",
            "-i", f"{device}:none", "-ar", str(int(rate)), "-ac", "2",
            "-f", "s16le", "-"]


def _subprocess_runner(argv, timeout):
    result = subprocess.run(argv, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=timeout,
                            check=False)
    return result.returncode, result.stdout or b"", result.stderr or b""


def _default_sink(runner=None, timeout=3.0):
    if runner is None:
        runner = _subprocess_runner
    try:
        returncode, stdout, _stderr = runner(
            ["pactl", "get-default-sink"], timeout=timeout)
    except Exception:
        return ""
    if returncode != 0:
        return ""
    return parse_default_sink(stdout.decode("utf-8", "replace"))


def _ffmpeg_devices(kind, runner=None, timeout=5.0):
    """ffmpeg device list stderr text for dshow/avfoundation ([] on fail)."""
    if runner is None:
        runner = _subprocess_runner
    try:
        _rc, _out, err = runner(
            ["ffmpeg", "-hide_banner", "-list_devices", "true",
             "-f", kind, "-i", "dummy"], timeout=timeout)
    except Exception:
        return ""
    return err.decode("utf-8", "replace") if isinstance(err, bytes) else str(err or "")


# --------------------------------------------------------------------------
# Sources: blocking s16le stereo chunk readers
# --------------------------------------------------------------------------

def _read_exact(stream, count):
    chunks = []
    remaining = count
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _terminate(process):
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


class SubprocessPcmSource:
    """PCM chunks from a child process on stdout (parec/pw-cat/ffmpeg)."""

    def __init__(self, argv, label="capture", popen=None, chunk_frames=CHUNK_FRAMES):
        self._argv = list(argv)
        self._chunk_bytes = chunk_frames * 4
        self._label = label
        self._popen = popen or subprocess.Popen
        self._proc = None
        self.spawn()

    def spawn(self):
        try:
            self._proc = self._popen(self._argv, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL,
                                     stdin=subprocess.DEVNULL)
        except OSError as error:
            raise GrabError(f"{self._label} spawn failed: {error}") from None

    @property
    def argv(self):
        return list(self._argv)

    def read_chunk(self):
        if self._proc is None:
            # After a failed reconnect (or close), _proc is None: raise
            # the SourceEOF the loop already handles (reconnect pacing
            # lives there) instead of dereferencing None into an
            # AttributeError that would kill the sidecar mid-reconnect.
            raise SourceEOF(f"{self._label} not running")
        data = _read_exact(self._proc.stdout, self._chunk_bytes)
        if len(data) < self._chunk_bytes:
            code = self._proc.poll()
            raise SourceEOF(f"{self._label} EOF (exit {code})")
        return data

    def close(self):
        _terminate(self._proc)
        self._proc = None


class ParecSource(SubprocessPcmSource):
    """parec on the default sink's monitor, with reconnect on EOF.

    Sink changes/suspends mid-stream surface as EOF: close, sleep is
    the caller's pacing, re-resolve the default sink and respawn.
    """

    def __init__(self, rate=DEFAULT_RATE, device_override="", runner=None,
                 popen=None):
        self._rate = int(rate)
        self._override = device_override
        self._runner = runner
        self.device = self._resolve_device()
        super().__init__(parec_command(self.device, self._rate),
                         label="parec", popen=popen)

    def _resolve_device(self):
        if self._override:
            return self._override
        sink = _default_sink(runner=self._runner)
        if not sink:
            raise GrabError(
                "pactl did not report a default sink "
                "(no PulseAudio/PipeWire server?)")
        return f"{sink}.monitor"

    def reconnect(self):
        self.close()
        self.device = self._resolve_device()
        self._argv = parec_command(self.device, self._rate)
        self.spawn()


class PyAudioWPatchSource:
    """PyAudioWPatch WASAPI loopback (Windows primary, lazy import).

    The module is obtained through an injectable factory (default:
    lazy `importlib.import_module("pyaudiowpatch")` inside this route
    only) so tests can substitute a fake module/stream.
    """

    def __init__(self, rate=DEFAULT_RATE, module_factory=None,
                 frames_per_buffer=1024):
        if module_factory is None:
            def module_factory():
                return importlib.import_module("pyaudiowpatch")

        self._frames = int(frames_per_buffer)
        try:
            module = module_factory()
            audio = module.PyAudio()
            loopback = audio.get_default_wasapi_loopback()
            self._stream = loopback.open(
                format=getattr(module, "paInt16", 8), channels=2,
                rate=int(rate), frames_per_buffer=self._frames)
        except GrabError:
            raise
        except Exception as error:
            raise GrabError(
                f"PyAudioWPatch unavailable: {_short_error(error)}") from None
        self.device = "wasapi-loopback"

    def read_chunk(self):
        try:
            data = self._stream.read(self._frames, exception_on_overflow=False)
        except Exception as error:
            raise GrabError(f"PyAudioWPatch read failed: {error}") from None
        if not data:
            raise SourceEOF("PyAudioWPatch EOF")
        return bytes(data)

    def close(self):
        stream = getattr(self, "_stream", None)
        if stream is not None:
            for method in ("stop_stream", "close"):
                try:
                    getattr(stream, method)()
                except Exception:
                    pass
        self._stream = None


def probe_pyaudiowpatch(find_spec=None):
    """True when pyaudiowpatch is importable (find_spec only, no import)."""
    if find_spec is None:
        find_spec = importlib.util.find_spec
    try:
        return find_spec("pyaudiowpatch") is not None
    except Exception:
        return False


# --------------------------------------------------------------------------
# Backend selection (§4.1 order; explicit never cascades silently)
# --------------------------------------------------------------------------

def resolve_audio_backend(requested, platform=None, available=None):
    """Map --backend + platform + probe results to a backend name.

    `available` maps backend -> bool (parec/pw-cat/pyaudiowpatch/dshow/
    avfoundation); missing keys read as unavailable. Returns the
    backend name or raises GrabError with a clear, actionable message.
    """
    plat = platform if platform is not None else sys.platform
    available = available or {}

    def has(name):
        return bool(available.get(name))

    if plat == "win32":
        if requested == "pyaudiowpatch":
            if has("pyaudiowpatch"):
                return "pyaudiowpatch"
            raise GrabError(
                "pyaudiowpatch requested but the module is not importable "
                "(install PyAudioWPatch)")
        if requested == "dshow":
            if has("dshow"):
                return "dshow"
            raise GrabError(
                "dshow requested but no usable ffmpeg 'Stereo Mix' "
                "device was found")
        if requested == "auto":
            if has("pyaudiowpatch"):
                return "pyaudiowpatch"
            if has("dshow"):
                return "dshow"
            raise GrabError(
                "no usable Windows audio backend: PyAudioWPatch not "
                "importable and no ffmpeg dshow 'Stereo Mix' device "
                "(install PyAudioWPatch or enable Stereo Mix)")
        raise GrabError(
            f"{requested} backend requested but not applicable on Windows")
    if plat == "darwin":
        if requested == "avfoundation":
            if has("avfoundation"):
                return "avfoundation"
            raise GrabError(
                "avfoundation requested but ffmpeg/device listing is "
                "unavailable (install ffmpeg and a virtual driver "
                "such as BlackHole)")
        if requested == "auto":
            raise GrabError(
                "system audio loopback unsupported on macOS: install "
                "BlackHole and pass --backend avfoundation "
                "--device '<name>'")
        raise GrabError(
            f"{requested} backend requested but not applicable on macOS")
    # Linux and everything else follow the Linux order.
    if requested == "parec":
        if has("parec"):
            return "parec"
        raise GrabError("parec requested but parec is not on PATH")
    if requested == "pw-cat":
        if has("pw-cat"):
            return "pw-cat"
        raise GrabError("pw-cat requested but pw-cat is not on PATH")
    if requested == "auto":
        if has("parec"):
            return "parec"
        if has("pw-cat"):
            return "pw-cat"
        raise GrabError(
            "no usable Linux audio backend: parec and pw-cat not found "
            "on PATH (install pulseaudio-utils or pipewire-pulse)")
    raise GrabError(
        f"{requested} backend requested but not applicable on Linux")


def _probe_availability(requested, platform, which=None, runner=None):
    """Probe only what the requested/platform combination can select."""
    if which is None:
        which = shutil.which
    available = {}
    if platform == "win32":
        available["pyaudiowpatch"] = probe_pyaudiowpatch()
        if requested in ("auto", "dshow") and not available["pyaudiowpatch"]:
            if which("ffmpeg"):
                devices = parse_dshow_devices(
                    _ffmpeg_devices("dshow", runner=runner))
                available["dshow"] = find_stereo_mix(devices) is not None
    elif platform == "darwin":
        if requested in ("auto", "avfoundation") and which("ffmpeg"):
            devices = parse_avfoundation_audio_devices(
                _ffmpeg_devices("avfoundation", runner=runner))
            available["avfoundation"] = bool(devices)
    else:
        available["parec"] = which("parec") is not None
        available["pw-cat"] = which("pw-cat") is not None
    return available


def _create_source(backend, args, runner=None):
    """Instantiate the selected backend source -> (source, device_label)."""
    if backend == "parec":
        source = ParecSource(rate=args.rate, device_override=args.device,
                             runner=runner)
        return source, source.device
    if backend == "pw-cat":
        device = args.device
        if not device:
            sink = _default_sink(runner=runner)
            device = f"{sink}.monitor" if sink else ""
        source = SubprocessPcmSource(pwcat_command(device, args.rate),
                                     label="pw-cat")
        return source, device
    if backend == "pyaudiowpatch":
        source = PyAudioWPatchSource(rate=args.rate)
        return source, source.device
    if backend == "dshow":
        name = args.device or None
        if name is None:
            devices = parse_dshow_devices(_ffmpeg_devices("dshow", runner=runner))
            name = find_stereo_mix(devices)
        if not name:
            raise GrabError(
                "dshow requested but no 'Stereo Mix' device was found "
                "(enable it in Windows sound settings or pass --device)")
        source = SubprocessPcmSource(dshow_command(name, args.rate),
                                     label="dshow")
        return source, name
    if backend == "avfoundation":
        name = args.device
        if not name:
            raise GrabError(
                "avfoundation requires --device '<name>' (a virtual "
                "audio driver such as BlackHole)")
        devices = parse_avfoundation_audio_devices(
            _ffmpeg_devices("avfoundation", runner=runner))
        if devices and all(name != dev_name and name != str(index)
                           for index, dev_name in devices):
            available = ", ".join(dev_name for _i, dev_name in devices)
            raise GrabError(
                f"AVFoundation device {name!r} not found (available: {available})")
        source = SubprocessPcmSource(
            avfoundation_audio_command(name, args.rate), label="avfoundation")
        return source, name
    raise GrabError(f"unknown backend {backend!r}")  # pragma: no cover


# --------------------------------------------------------------------------
# Main loop
# --------------------------------------------------------------------------

def _short_error(error) -> str:
    text = " ".join(str(error).split())
    return text[:ERROR_MAX_CHARS] or error.__class__.__name__


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Capture system audio loopback and write "
                    "audio-signal.json for the Director. Local only.")
    parser.add_argument("--backend",
                        choices=("auto", "parec", "pw-cat", "pyaudiowpatch",
                                 "dshow", "avfoundation"),
                        default="auto",
                        help="capture backend (default: auto per platform)")
    parser.add_argument("--device", default="",
                        help="sink/device override per backend")
    parser.add_argument("--out", default=None,
                        help="audio-signal.json path (default: the shared "
                             "wiz-ambilight runtime directory)")
    parser.add_argument("--trim-db", type=float, default=0.0,
                        help="calibration trim added to published dB levels")
    parser.add_argument("--rate", type=int, default=DEFAULT_RATE,
                        help="capture rate 8000..48000 (default: 32000)")
    parser.add_argument("--publish-hz", type=int, default=5,
                        help="publishes per second, clamped 1..10 (default: 5)")
    parser.add_argument("--eq-plan", default=None,
                        help="optional JSON band plan "
                             "{freq,type,slope,q,enabled} list")
    parser.add_argument("--once", action="store_true",
                        help="publish once and exit (0 valid / 2 invalid)")
    args = parser.parse_args(argv)
    args.rate = max(8000, min(48000, args.rate))
    args.publish_hz = max(1, min(10, args.publish_hz))
    args.out_path = Path(args.out) if args.out else runtime_dir() / "audio-signal.json"
    return args


def _invalid_payload(seq, backend, device, rate, error, plan_len=0):
    window = {"bands_db": [None] * plan_len,
              "band_peaks_db": [None] * plan_len}
    return make_payload(seq, backend, device, rate, window=window,
                        valid=False, error=_short_error(error))


def run(args) -> int:
    platform = sys.platform
    # Band plan first: a malformed --eq-plan must fail clearly without
    # ever publishing a valid-looking payload.
    plan = default_band_plan()
    if args.eq_plan:
        try:
            plan = load_band_plan(args.eq_plan)
        except ValueError as error:
            label = args.backend if args.backend != "auto" else (
                "pyaudiowpatch" if platform == "win32"
                else "avfoundation" if platform == "darwin" else "parec")
            payload = _invalid_payload(0, label, args.device, args.rate, error)
            try:
                write_payload(args.out_path, payload)
            except OSError:
                pass
            print(f"audio-analyzer: {_short_error(error)}", file=sys.stderr)
            return 2

    available = _probe_availability(args.backend, platform)
    try:
        backend = resolve_audio_backend(args.backend, platform=platform,
                                        available=available)
    except GrabError as error:
        label = args.backend if args.backend != "auto" else (
            "pyaudiowpatch" if platform == "win32"
            else "avfoundation" if platform == "darwin" else "parec")
        payload = _invalid_payload(0, label, args.device, args.rate, error,
                                   plan_len=len(plan))
        try:
            write_payload(args.out_path, payload)
        except OSError as write_error:
            print(f"audio-analyzer: cannot write {args.out_path}: {write_error}",
                  file=sys.stderr)
        print(f"audio-analyzer: {_short_error(error)}", file=sys.stderr)
        return 2

    try:
        source, device = _create_source(backend, args)
    except GrabError as error:
        payload = _invalid_payload(0, backend, args.device, args.rate, error,
                                   plan_len=len(plan))
        try:
            write_payload(args.out_path, payload)
        except OSError:
            pass
        print(f"audio-analyzer: {_short_error(error)}", file=sys.stderr)
        return 2

    analyzer = AudioAnalyzer(plan, rate=args.rate, trim_db=args.trim_db,
                             publish_interval_s=1.0 / args.publish_hz)
    seq = 0
    dead = False
    try:
        while True:
            if dead:
                # Sustained EOF on non-parec backends: publish invalid
                # frames at publish-hz without relaunching (declared).
                payload = _invalid_payload(
                    seq, backend, device, args.rate,
                    "capture source ended", plan_len=len(plan))
                write_payload(args.out_path, payload)
                seq += 1
                if args.once:
                    return 2
                time.sleep(1.0 / args.publish_hz)
                continue
            try:
                data = source.read_chunk()
            except SourceEOF as error:
                if backend == "parec":
                    # Sink change/suspend: re-resolve + reconnect after 0.5 s.
                    time.sleep(0.5)
                    try:
                        source.reconnect()
                        device = source.device
                    except GrabError as reconnect_error:
                        payload = _invalid_payload(
                            seq, backend, device, args.rate, reconnect_error,
                            plan_len=len(plan))
                        write_payload(args.out_path, payload)
                        seq += 1
                        if args.once:
                            return 2
                    continue
                dead = True
                continue
            except GrabError as error:
                payload = _invalid_payload(
                    seq, backend, device, args.rate, error,
                    plan_len=len(plan))
                write_payload(args.out_path, payload)
                seq += 1
                if args.once:
                    return 2
                time.sleep(1.0 / args.publish_hz)
                continue
            window = analyzer.process_pcm16(data)
            if window is None:
                continue
            valid = bool(window.get("valid"))
            payload = make_payload(seq, backend, device, args.rate,
                                   window=window, valid=valid,
                                   error=window.get("error"))
            try:
                write_payload(args.out_path, payload)
            except OSError as error:
                print(f"audio-analyzer: cannot write {args.out_path}: {error}",
                      file=sys.stderr)
                if args.once:
                    return 2
            seq += 1
            if args.once:
                return 0 if valid else 2
    except KeyboardInterrupt:
        return 0
    finally:
        try:
            source.close()
        except Exception:
            pass


def main(argv=None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
