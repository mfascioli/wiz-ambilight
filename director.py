"""Heuristic mood Director — pure computation, stdlib only (S1, inert).

Design: docs/screen-director.md (S0). This module is standalone on purpose:
it imports nothing from mpv_ambilight/webui, does no I/O, starts no
threads, opens no sockets and uses no RNG. The caller feeds it signal
records (VisualSignal/AudioSignal, §2) on successive steps and reads back
a Decision: the persistent mood layer (§5.2 — scoring, hysteresis, dwell)
plus the transient event layer (§5.2/§6 — beats, flashes, cuts that fire
immediately inside the incumbent mood without touching its dwell).

Nothing in production imports this module yet (S2 wires it in, default
OFF). Constants mirrored from the shipped engine are marked with their
source line; anything the design leaves to calibration is marked
TODO(calibrate) and must not silently grow authority.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Optional, Sequence

# --- mirrored engine constants (mpv_ambilight.py) ---
AUDIO_PEAK_DB = 8.0        # :1516, used by hot_db below
BEAT_ATTACK = 0.001        # :1452 (AUDIO_ATTACK)
BEAT_RELEASE = 0.055       # :1453 (AUDIO_RELEASE)
BEAT_COOLDOWN = 0.12       # :1437 onset refractory, seconds
CUT_COOLDOWN = 1.5         # :1430 shared flash discipline, seconds
CUT_PER_MINUTE = 6         # :1431 shared flash budget per minute
MAX_BANDS = 16             # :1312

# --- design constants (docs/screen-director.md §2/§5/§6/§7) ---
TTL_MIN_S = 1.0
TTL_MAX_S = 10.0
FEATURE_TAU_S = 0.4        # §5.2 feature EMAs
SCORE_TAU_S = 1.5          # §5.2 score EMAs
LOUD_SLOW_TAU_S = 0.4      # §5.1 loud_slow power-domain EMA
LOUD_FAST_TAU_S = 0.12     # swell reference (fast side)
HYSTERESIS = 0.12          # §5.2 challenger margin
DWELL_S = 10.0             # §5.2 minimum mood dwell
IDLE_EXIT_VALID_S = 3.0    # §5.2 valid-signal time to leave idle
# TODO(calibrate): idle-exit confidence margin (top minus runner-up); a
# tie-break floor for the raw pick, not hysteresis (S1.1 decision 3).
IDLE_EXIT_MARGIN = 0.03
# TODO(calibrate): continuous same-candidate confirmation window for the
# idle exit (S1.1 decision 3, gate ii).
IDLE_EXIT_CONFIRM_S = 0.5
EMA_PRUNE_EPSILON = 1e-4   # S1.1 decision 2: decayed terms below this prune
MOTION_FULLSCALE = 0.25    # §5.1 full-scale mean abs diff (8-bit 0..1)
CUT_MULTIPLE = 4.0         # §5.1 scene-cut baseline multiple
CUT_ABSOLUTE = 0.35        # §5.1 scene-cut absolute floor (normalized motion)
SAT_HUE_MIN = 0.05         # §5.1 hue is None below this mean saturation
FLASH_WINDOW_S = 0.12      # §6 jump-scare/cut flash duration (~120 ms)
FLASH_LOUD_JUMP_DB = 12.0  # TODO(calibrate): loudness spike for jump-scare
FLASH_LUMA_JUMP = 0.35     # TODO(calibrate): brightness spike for jump-scare
FLUX_SCALE_DB = 12.0       # TODO(calibrate): summed positive band dB at full flux
FLUX_ONSET_THRESHOLD = 0.45  # TODO(calibrate): normalized flux onset crossing
# §7 black-frame detector thresholds (8-bit grid stats)
BLACK_MEAN_MAX = 2.5
BLACK_STD_MAX = 1.2
BLACK_P95_MAX = 5.0
BLACK_ZERO_MIN = 0.98
BLACK_CONFIRM_FRAMES = 3
BLACK_CLEAR_MEAN = 10.0
BLACK_CLEAR_STD = 5.0


def clamp(value: float, lo: float, hi: float) -> float:
    return lo if value < lo else hi if value > hi else value


def _finite(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def hot_db(rms, peak, peak_db: float = AUDIO_PEAK_DB):
    """Mirror of mpv_ambilight.hot_db (:2209): hotter of RMS and
    peak-peak_db; None when neither is finite. Kept local so this module
    never imports the engine."""
    rms = _finite(rms)
    peak = _finite(peak)
    values = []
    if rms is not None:
        values.append(rms)
    if peak is not None:
        values.append(peak - peak_db)
    return max(values) if values else None


def beat_envelope(age: float, attack: float = BEAT_ATTACK,
                  release: float = BEAT_RELEASE) -> float:
    """Mirror of mpv_ambilight.beat_pulse (:2226)."""
    if age < 0.0:
        return 0.0
    if attack > 0.0 and age < attack:
        return age / attack
    if age <= attack + release:
        return 1.0 - (age - attack) / release if release > 0.0 else 0.0
    return 0.0


def _ttl(ttl_s: float) -> float:
    value = _finite(ttl_s)
    return clamp(value, TTL_MIN_S, TTL_MAX_S) if value is not None else TTL_MIN_S


@dataclass(frozen=True)
class VisualSignal:
    """§2.1 visual record. `None` field = absent, never a zero reading."""
    seq: int
    ts: float
    ttl_s: float = 2.0
    zones: Optional[dict] = None
    mean_luma: Optional[float] = None   # 0..1 Rec.709, if caller precomputes
    luma_std: Optional[float] = None    # 0..1 grid contrast, if provided
    sat_mean: Optional[float] = None    # 0..1
    hue_dom: Optional[float] = None     # 0..360 degrees
    motion: Optional[float] = None      # 0..1 caller-supplied, else derived
    scene_cut: bool = False
    valid: bool = True
    # §7 detector inputs, 8-bit scale (0..255), only when grid stats exist
    grid_mean: Optional[float] = None
    grid_std: Optional[float] = None
    grid_p95: Optional[float] = None
    zero_frac: Optional[float] = None

    def expired(self, now: float, poll_s: float = 0.5) -> bool:
        return (now - self.ts) > max(_ttl(self.ttl_s), 3.0 * poll_s)


@dataclass(frozen=True)
class AudioSignal:
    """§2.1 audio record. `None` field = absent, never silence-as-zero."""
    seq: int
    ts: float
    ttl_s: float = 2.0
    rms_db: Optional[float] = None
    peak_db: Optional[float] = None
    crest_db: Optional[float] = None
    zcr: Optional[float] = None
    bands_db: Sequence[float] = ()
    band_peaks_db: Optional[Sequence[float]] = None
    flux: Optional[float] = None        # normalized 0..1 when analyser provides
    onset: Optional[bool] = None       # analyser decision when provided
    beat_phase: Optional[float] = None  # seconds since last onset
    valid: bool = True

    def expired(self, now: float, poll_s: float = 0.5) -> bool:
        return (now - self.ts) > max(_ttl(self.ttl_s), 3.0 * poll_s)


def _luma709(rgb) -> Optional[float]:
    if not isinstance(rgb, (list, tuple)) or len(rgb) < 3:
        return None
    r, g, b = (_finite(rgb[0]), _finite(rgb[1]), _finite(rgb[2]))
    if r is None or g is None or b is None:
        return None
    return clamp((0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0, 0.0, 1.0)


def _hsv(rgb):
    """(hue_deg, sat) for an 8-bit RGB triple, stdlib-only."""
    if not isinstance(rgb, (list, tuple)) or len(rgb) < 3:
        return None
    r, g, b = (_finite(rgb[0]), _finite(rgb[1]), _finite(rgb[2]))
    if r is None or g is None or b is None:
        return None
    r, g, b = r / 255.0, g / 255.0, b / 255.0
    mx, mn = max(r, g, b), min(r, g, b)
    sat = 0.0 if mx == 0 else (mx - mn) / mx
    if mx == mn:
        return 0.0, sat
    d = mx - mn
    if mx == r:
        hue = (60.0 * ((g - b) / d)) % 360.0
    elif mx == g:
        hue = 60.0 * ((b - r) / d) + 120.0
    else:
        hue = 60.0 * ((r - g) / d) + 240.0
    return hue, sat


_ZONE_KEYS = ("all", "left", "right", "top", "bottom")


def visual_from_zones(seq: int, ts: float, ttl_s: float = 2.0, zones=None,
                      grid_stats=None) -> VisualSignal:
    """Build a VisualSignal from a Lua-shaped zones dict (S1 §1.2).

    `zones` = {all,left,right,top,bottom,thirds:[r,g,b]x3} (8-bit ints).
    `grid_stats` optional dict with 8-bit keys mean/std/p95/zero_frac for
    the §7 detector; without it those fields stay None (honest absence).
    Motion/scene_cut are *not* computed here — the Director derives them
    from successive steps.
    """
    zones = zones if isinstance(zones, dict) else None
    mean_luma = _luma709(zones.get("all")) if zones else None
    sat_mean = None
    hue_dom = None
    luma_std = None
    if zones:
        samples = []
        for key in _ZONE_KEYS:
            hs = _hsv(zones.get(key))
            if hs is not None:
                samples.append(hs)
        thirds = zones.get("thirds")
        if isinstance(thirds, (list, tuple)):
            for rgb in thirds:
                hs = _hsv(rgb)
                if hs is not None:
                    samples.append(hs)
        if samples:
            sat_mean = sum(s for _, s in samples) / len(samples)
            if sat_mean >= SAT_HUE_MIN:
                sx = sy = 0.0
                for hue, sat in samples:
                    rad = math.radians(hue)
                    sx += sat * math.cos(rad)
                    sy += sat * math.sin(rad)
                if sx or sy:
                    hue_dom = math.degrees(math.atan2(sy, sx)) % 360.0
        lumas = [v for v in (_luma709(zones.get(k)) for k in _ZONE_KEYS + ("thirds",))
                 if v is not None]
        # thirds lumas (zone proxy only; grid stats win when provided)
        if isinstance(thirds, (list, tuple)):
            lumas = [v for v in lumas if v is not None]
            tl = [_luma709(rgb) for rgb in thirds]
            lumas += [v for v in tl if v is not None]
        if len(lumas) >= 2:
            m = sum(lumas) / len(lumas)
            luma_std = math.sqrt(sum((v - m) ** 2 for v in lumas) / len(lumas))
    gs = grid_stats if isinstance(grid_stats, dict) else {}
    return VisualSignal(
        seq=seq, ts=ts, ttl_s=ttl_s, zones=zones,
        mean_luma=mean_luma, luma_std=luma_std, sat_mean=sat_mean,
        hue_dom=hue_dom,
        grid_mean=_finite(gs.get("mean")), grid_std=_finite(gs.get("std")),
        grid_p95=_finite(gs.get("p95")), zero_frac=_finite(gs.get("zero_frac")),
    )


def audio_from_lua(seq: int, ts: float, ttl_s: float = 2.0, audio=None) -> AudioSignal:
    """Build an AudioSignal from a Lua `audio_json()` dict (rush/rms shape):
    {rms, peak, crest, zcr, l, r, bands, band_peaks} in dBFS, None = absent.
    Flux/onset/phase stay None here — the Director derives them from the
    band sequence it is stepped with (single onset source, D2)."""
    audio = audio if isinstance(audio, dict) else {}
    bands = audio.get("bands")
    peaks = audio.get("band_peaks")
    return AudioSignal(
        seq=seq, ts=ts, ttl_s=ttl_s,
        rms_db=_finite(audio.get("rms")), peak_db=_finite(audio.get("peak")),
        crest_db=_finite(audio.get("crest")), zcr=_finite(audio.get("zcr")),
        bands_db=tuple(bands) if isinstance(bands, (list, tuple)) else (),
        band_peaks_db=tuple(peaks) if isinstance(peaks, (list, tuple)) else None,
        valid=bool(audio),
    )


# --- §6 continuous effects: pure, deterministic, hard-bounded -------------

def breathing_multiplier(now: float, intensity: float, period: float = 8.0) -> float:
    k = clamp(intensity, 0.0, 1.0)
    return clamp(1.0 + 0.20 * k * math.sin(2.0 * math.pi * now / max(period, 0.1)), 0.8, 1.2)


def _value_noise(t: float, seed: float) -> float:
    """Deterministic smooth noise in [-1, 1] (lattice interpolation)."""
    x = t * 8.0
    i = math.floor(x)
    f = x - i
    f = f * f * (3.0 - 2.0 * f)

    def h(n: float) -> float:
        v = math.sin(n * 12.9898 + seed * 78.233) * 43758.5453
        return (v - math.floor(v)) * 2.0 - 1.0

    return h(i) + (h(i + 1) - h(i)) * f


def candle_flicker_multiplier(now: float, intensity: float, seed: float = 1.0) -> float:
    k = clamp(intensity, 0.0, 1.0)
    return clamp(1.0 + 0.15 * k * _value_noise(now, seed), 0.85, 1.15)


def heartbeat_multiplier(now: float, intensity: float, bpm: Optional[float] = None) -> float:
    period = 60.0 / bpm if (bpm is not None and 40.0 <= bpm <= 200.0) else 1.1
    phase = (now % period) / period

    def gauss(mu: float, sigma: float) -> float:
        return math.exp(-(((phase - mu) / sigma) ** 2))

    # distance to the second thump wraps inside the cycle
    pulse = max(gauss(0.12, 0.05), 0.6 * gauss(0.30, 0.05))
    k = clamp(intensity, 0.0, 1.0)
    return clamp(1.0 + 0.25 * k * pulse, 1.0, 1.25)


def suspense_swell_multiplier(swell: float, intensity: float) -> float:
    k = clamp(intensity, 0.0, 1.0)
    s = clamp(swell, -1.0, 1.0)
    return clamp(1.0 + 0.20 * k * s, 0.8, 1.2)


# --- §5.2 mood table (doc values verbatim; weights TODO(calibrate)) -------
# weights: term -> weight. Terms are normalized 0..1 (see Director._terms).
MOODS = {
    "horror":   dict(video="cut", audio="beat", effect=None, transient="jump_scare",
                     intensity=0.9, amount_scale=1.15,
                     weights=dict(dark=0.05, lowsat=0.05, driven=0.20, crest=0.65, cut=0.05)),
    "suspense": dict(video="color", audio="beat", effect="suspense_swell", transient=None,
                     intensity=0.6, amount_scale=0.8,
                     weights=dict(dark=0.15, still=0.10, swell=0.55, contrast=0.20)),
    "action":   dict(video="motion", audio="beat", effect=None, transient="beat_pulse",
                     intensity=1.0, amount_scale=1.15,
                     weights=dict(driven=0.40, loud=0.30, motion=0.15, bright=0.15)),
    "comedy":   dict(video="equalize", audio="vu", effect=None, transient=None,
                     intensity=0.7, amount_scale=1.0,
                     weights=dict(sat=0.30, bright=0.25, midr=0.20, motion=0.25)),
    "romance":  dict(video="color", audio="vu", effect="breathing", transient=None,
                     intensity=0.4, amount_scale=0.85,
                     weights=dict(warm=0.45, sat=0.20, bright=0.10, quiet=0.10, still=0.15)),
    "sad":      dict(video="duotone", audio="vu", effect="breathing", transient=None,
                     intensity=0.35, amount_scale=0.8,
                     weights=dict(dark=0.20, lowsat=0.20, quiet=0.30, lowcontrast=0.15, energy=0.15)),
    "drama":    dict(video="motion", audio="equalize", effect="candle_flicker", transient=None,
                     intensity=0.55, amount_scale=1.0,
                     weights=dict(contrast=0.50, motion=0.10, midr=0.20, loud=0.20)),
    "calm":     dict(video="color", audio="vu", effect="breathing", transient=None,
                     intensity=0.3, amount_scale=0.75,
                     weights=dict(still=0.30, quiet=0.25, energy=0.15, bright=0.20, sat=0.10)),
    "party":    dict(video="equalize", audio="beat", effect="heartbeat", transient="beat_pulse",
                     intensity=1.0, amount_scale=1.2,
                     weights=dict(driven=0.35, loud=0.15, flux=0.20, highr=0.30)),
    "idle":     dict(video=None, audio=None, effect=None, transient=None,
                     intensity=0.0, amount_scale=1.0,
                     weights=dict(still=0.30, quiet=0.30, dark=0.20, lowcontrast=0.20)),
}
MOOD_ORDER = tuple(MOODS)  # deterministic tie-break order (§5.2 table order)
_MOOD_INDEX = {name: index for index, name in enumerate(MOOD_ORDER)}
# Precomputed weight mass per mood (S3.2 micro-perf; identical scoring).
_MOOD_WEIGHT_SUM = {name: sum(row["weights"].values()) for name, row in MOODS.items()}
PERSISTENT_EFFECTS = {"breathing", "candle_flicker", "heartbeat", "suspense_swell"}


@dataclass(frozen=True)
class TransientEvent:
    kind: str            # "beat_pulse" | "jump_scare" | "cut"
    intensity: float     # cap applied to this pulse (mood intensity, gated)


@dataclass(frozen=True)
class Decision:
    mood: str
    confidence: float
    reaction_pref: Optional[str]   # preferred reaction in the active family
    amount_scale: float
    continuous_effect: Optional[str]
    intensity: float               # effective (mood table × confidence cap)
    continuous_multiplier: float
    transient_events: tuple        # tuple[TransientEvent, ...] fired this step
    transient_multiplier: float
    video_valid: bool
    audio_valid: bool
    black_confirmed: bool


def apply_amount(base_amount: float, decision: Decision) -> float:
    """§5.4 invariant: a zero base amount stays zero under any mood."""
    base = float(base_amount or 0.0)
    return 0.0 if base == 0.0 else max(0.0, base * decision.amount_scale)


def _warmth(hue_deg: float) -> float:
    dist = min(abs(hue_deg - 30.0), 360.0 - abs(hue_deg - 30.0))
    return clamp(1.0 - max(0.0, dist - 30.0) / 60.0, 0.0, 1.0)


class Director:
    """Stateful heuristic Director (doc §5/§6/§7). One instance per sync.

    `step(now, visual, audio, family, running)` is the only entry point.
    `now` is a monotonic seconds clock owned by the caller; the Director
    never reads a wall clock itself. `poll_s` is the caller's analysis
    cadence used only for the expiry floor `max(ttl, 3*poll)`.
    """

    def __init__(self, sensitivity: float = 1.0, poll_s: float = 0.5):
        self.sensitivity = clamp(float(sensitivity), 0.0, 2.0)
        self.poll_s = max(0.05, float(poll_s))
        self._mood = "idle"
        self._mood_since: Optional[float] = None
        self._last_now: Optional[float] = None
        self._t_active = 0.0
        self._was_running = False
        self._idle_cand: Optional[str] = None
        self._idle_cand_since: Optional[float] = None
        # Per-family feature EMAs (M1): an expired/black family contributes
        # nothing to scoring; on re-entry its EMA restarts from fresh raw
        # terms instead of blending with the stale ones it left behind.
        self._feat_v: dict = {}
        self._feat_a: dict = {}
        self._was_v = False
        self._was_a = False
        self._scores: dict = {}
        self._valid_since: Optional[float] = None
        self._last_seq_v = -1
        self._last_seq_a = -1
        self._prev_zones_luma: Optional[list] = None
        self._motion_base = 0.0
        self._prev_bands: Optional[tuple] = None
        self._prev_flux = 0.0
        self._loud_pow_slow: Optional[float] = None
        self._loud_pow_fast: Optional[float] = None
        self._loud_hist: deque = deque(maxlen=4096)  # (now, loud_slow_db) for swell slope
        self._loud_now: Optional[float] = None  # hot_db computed once in _audio_terms
        self._last_onset_at: Optional[float] = None
        self._onset_interval: Optional[float] = None
        self._prev_loud_db: Optional[float] = None
        self._prev_luma: Optional[float] = None
        self._flash_times: deque = deque()
        self._last_flash_at: Optional[float] = None
        self._last_jump_at: Optional[float] = None
        self._last_cut_at: Optional[float] = None
        self._black_suspect = 0
        self._black_confirmed = False

    # -- signal intake -----------------------------------------------------

    def _accept(self, sig, last_seq: int):
        """Return (usable, new_last_seq): seq-monotone + TTL expiry (§2.1)."""
        if sig is None or not sig.valid:
            return False, last_seq
        if sig.seq < last_seq:
            return False, last_seq
        return True, sig.seq

    def _visual_terms(self, sig: Optional[VisualSignal], now: float) -> dict:
        if sig is None:
            return {}
        mean_luma = sig.mean_luma
        if mean_luma is None and sig.zones:
            mean_luma = _luma709(sig.zones.get("all"))
        motion = sig.motion
        cut = bool(sig.scene_cut)
        lumas = None
        if sig.zones:
            lumas = []
            for key in _ZONE_KEYS:
                v = _luma709(sig.zones.get(key))
                if v is not None:
                    lumas.append(v)
            thirds = sig.zones.get("thirds")
            if isinstance(thirds, (list, tuple)):
                for rgb in thirds:
                    v = _luma709(rgb)
                    if v is not None:
                        lumas.append(v)
        if motion is None and lumas and self._prev_zones_luma \
                and len(lumas) == len(self._prev_zones_luma):
            raw = sum(abs(a - b) for a, b in zip(lumas, self._prev_zones_luma)) / len(lumas)
            motion = clamp(raw / MOTION_FULLSCALE, 0.0, 1.0)
            if raw > CUT_MULTIPLE * self._motion_base and motion > CUT_ABSOLUTE:
                cut = True
            self._motion_base = self._motion_base + (raw - self._motion_base) * 0.05
        if lumas:
            self._prev_zones_luma = lumas
        terms = {}
        if mean_luma is not None:
            terms["bright"] = clamp(mean_luma, 0.0, 1.0)
            terms["dark"] = 1.0 - terms["bright"]
        contrast = sig.luma_std
        if contrast is not None:
            # Zone-proxy std rarely exceeds ~0.35 even on black/white
            # splits; rescale so the term spans 0..1 on real content.
            # TODO(calibrate): /0.35 contrast rescale.
            terms["contrast"] = clamp(contrast / 0.35, 0.0, 1.0)
            terms["lowcontrast"] = 1.0 - terms["contrast"]
        if sig.sat_mean is not None:
            terms["sat"] = clamp(sig.sat_mean, 0.0, 1.0)
            terms["lowsat"] = 1.0 - terms["sat"]
        if sig.hue_dom is not None:
            terms["warm"] = _warmth(sig.hue_dom)
        if motion is not None:
            terms["motion"] = clamp(motion * self.sensitivity, 0.0, 1.0)
        # cut is evidence only when something was actually observed
        # (caller flag or a computed motion); never emit it baseline,
        # or a featureless-but-valid signal would count as evidence.
        if cut or motion is not None or sig.scene_cut:
            terms["cut"] = 1.0 if cut else 0.0
        return terms

    def _audio_terms(self, sig: Optional[AudioSignal], now: float, dt: float) -> dict:
        if sig is None:
            return {}
        terms = {}
        loud = hot_db(sig.rms_db, sig.peak_db)
        self._loud_now = loud  # single compute; step() reuses it (S3.2)
        if loud is not None:
            power = 10.0 ** (loud / 10.0)
            for attr, tau in (("_loud_pow_slow", LOUD_SLOW_TAU_S),
                              ("_loud_pow_fast", LOUD_FAST_TAU_S)):
                cur = getattr(self, attr)
                if cur is None or dt <= 0:
                    setattr(self, attr, power)
                else:
                    alpha = 1.0 - math.exp(-dt / tau)
                    setattr(self, attr, cur + (power - cur) * alpha)
            terms["loud"] = clamp((loud + 48.0) / 48.0, 0.0, 1.0)
            terms["loud"] = clamp(terms["loud"] * self.sensitivity, 0.0, 1.0)
            terms["quiet"] = 1.0 - terms["loud"]
            # NOTE: _prev_loud_db is owned by step() (spike detection
            # compares against the previous step's value there).
        crest = sig.crest_db
        if crest is None and sig.rms_db is not None and sig.peak_db is not None:
            crest = sig.peak_db - sig.rms_db
        if crest is not None:
            # TODO(calibrate): /24 dB crest full-scale.
            terms["crest"] = clamp(crest / 24.0, 0.0, 1.0)
        # flux: caller-provided normalized value wins; else derive from the
        # band sequence this Director was stepped with (single detector, D2).
        flux = None
        if sig.flux is not None:
            flux = clamp(sig.flux, 0.0, 1.0)
        elif sig.bands_db:
            cur = tuple(_finite(b) for b in sig.bands_db)
            if self._prev_bands is not None:
                raw = 0.0
                seen = False
                for a, b in zip(cur, self._prev_bands):
                    if a is not None and b is not None:
                        seen = True
                        raw += max(0.0, a - b)
                if seen:
                    flux = clamp(raw / FLUX_SCALE_DB, 0.0, 1.0)
            self._prev_bands = cur
        if flux is not None:
            terms["flux"] = clamp(flux * self.sensitivity, 0.0, 1.0)
        # band energy ratios by thirds of the presented band layout
        powers = [10.0 ** (b / 10.0) for b in sig.bands_db if _finite(b) is not None]
        if powers:
            total = sum(powers)
            if total > 0:
                n = len(powers)
                lo = sum(powers[: max(1, n // 3)])
                hi = sum(powers[2 * n // 3:]) if n >= 3 else 0.0
                mid = total - lo - hi
                terms["lowr"], terms["midr"], terms["highr"] = lo / total, mid / total, hi / total
        return terms

    # -- black-frame detector (§7) ------------------------------------------

    def _update_black(self, sig: Optional[VisualSignal]) -> None:
        if sig is None or sig.grid_mean is None or sig.grid_std is None \
                or sig.grid_p95 is None or sig.zero_frac is None:
            self._black_suspect = 0
            return
        mean, std, p95, zf = sig.grid_mean, sig.grid_std, sig.grid_p95, sig.zero_frac
        if mean > BLACK_CLEAR_MEAN or std > BLACK_CLEAR_STD:
            self._black_confirmed = False
            self._black_suspect = 0
            return
        if mean <= BLACK_MEAN_MAX and std <= BLACK_STD_MAX \
                and p95 <= BLACK_P95_MAX and zf >= BLACK_ZERO_MIN:
            self._black_suspect += 1
            if self._black_suspect >= BLACK_CONFIRM_FRAMES:
                self._black_confirmed = True
        else:
            self._black_suspect = 0

    # -- main step ------------------------------------------------------------

    def step(self, now: float, visual: Optional[VisualSignal] = None,
             audio: Optional[AudioSignal] = None, family: str = "video",
             running: bool = True) -> Decision:
        if family not in ("video", "audio"):
            raise ValueError(f"unknown family {family!r}")
        # S1.1 decision 4: every Director clock runs in ACTIVE time, which
        # only advances on running steps. Wall `now` is used solely for
        # caller-clock duties (signal expiry); `_mood_since`, dwell,
        # valid-since, cooldowns, flash budgets and envelope ages all read
        # `at` below, so a pause of any wall duration consumes nothing.
        wall_dt = 0.0 if self._last_now is None else max(0.0, now - self._last_now)
        resuming = running and not self._was_running and self._last_now is not None
        dt = 0.0 if resuming else wall_dt
        if not running:
            # §6 freeze: no feature/mood/dwell advance, neutral multipliers.
            self._was_running = False
            self._last_now = now
            row = MOODS[self._mood]
            return Decision(
                mood=self._mood, confidence=0.0,
                reaction_pref=row[family] if self._mood != "idle" else None,
                amount_scale=row["amount_scale"],
                continuous_effect=row["effect"] if row["effect"] in PERSISTENT_EFFECTS else None,
                intensity=0.0, continuous_multiplier=1.0,
                transient_events=(), transient_multiplier=1.0,
                video_valid=False, audio_valid=False,
                black_confirmed=self._black_confirmed,
            )
        self._was_running = True
        self._last_now = now
        self._t_active += dt
        at = self._t_active
        if resuming:
            # Re-baseline comparators: the pre/post-pause jump must not
            # fabricate onset, motion cut, or flash on this first step.
            self._prev_bands = None
            self._prev_zones_luma = None
            self._prev_flux = 0.0
            self._motion_base = 0.0
            self._prev_loud_db = None
            self._prev_luma = None

        v_ok, self._last_seq_v = self._accept(visual, self._last_seq_v) \
            if visual is not None else (False, self._last_seq_v)
        a_ok, self._last_seq_a = self._accept(audio, self._last_seq_a) \
            if audio is not None else (False, self._last_seq_a)
        if v_ok and visual.expired(now, self.poll_s):
            v_ok = False
        if a_ok and audio.expired(now, self.poll_s):
            a_ok = False

        self._update_black(visual if v_ok else None)
        video_valid = v_ok and not self._black_confirmed
        audio_valid = a_ok

        # Per-family raw terms + EMAs; a family that was invalid last step
        # restarts its EMA from what it just received (M1 re-entry rule).
        # A valid-but-featureless family clears its EMA outright (B2):
        # leftover terms from earlier evidence must never keep voting.
        def _ema_into(store: dict, raw: dict) -> None:
            alpha = 1.0 - math.exp(-dt / FEATURE_TAU_S) if dt > 0 else 0.0
            for key, value in raw.items():
                if key in store and dt > 0:
                    store[key] = store[key] + (value - store[key]) * alpha
                else:
                    store[key] = value
            # S1.1 decision 2: a field that stops arriving while its family
            # stays valid decays toward neutral (same tau/alpha idiom) and
            # is pruned below epsilon — absence is not evidence, and a
            # retained last value would keep voting stale (the M1 class).
            if dt > 0:
                for key in list(store):
                    if key not in raw:
                        store[key] += (0.0 - store[key]) * alpha
                        if abs(store[key]) < EMA_PRUNE_EPSILON:
                            del store[key]

        raw_v = self._visual_terms(visual, at) if video_valid else {}
        raw_a = self._audio_terms(audio, at, dt) if audio_valid else {}
        if video_valid:
            if not self._was_v or not raw_v:
                self._feat_v = {}
            _ema_into(self._feat_v, raw_v)
        if audio_valid:
            if not self._was_a or not raw_a:
                self._feat_a = {}
            _ema_into(self._feat_a, raw_a)
        self._was_v = video_valid
        self._was_a = audio_valid

        # Effective scoring terms: ONLY currently-valid families vote
        # (M1) — expired/black families contribute neither numerators
        # nor denominators, and confidence derives from the same set.
        eff: dict = {}
        if video_valid:
            eff.update(self._feat_v)
        if audio_valid:
            eff.update(self._feat_a)
        if eff:
            eff["present"] = 1.0
            driven_src = [eff[k] for k in ("flux", "motion") if k in eff]
            if driven_src:
                eff["driven"] = max(driven_src)
                eff["still"] = 1.0 - eff["driven"]
            energy_src = [eff[k] for k in ("loud", "motion", "sat", "contrast")
                          if k in eff]
            if energy_src:
                eff["energy"] = max(energy_src)
            # swell: loud_slow rise over the trailing ~5 s window (§5.1)
            if audio_valid and self._loud_pow_slow is not None:
                slow_db = 10.0 * math.log10(max(self._loud_pow_slow, 1e-12))
                self._loud_hist.append((at, slow_db))
                # TODO(calibrate): 6 s history window for the swell slope.
                while self._loud_hist and at - self._loud_hist[0][0] > 6.0:
                    self._loud_hist.popleft()
                if len(self._loud_hist) >= 2:
                    t_old, db_old = self._loud_hist[0]
                    if at - t_old >= 1.0:
                        # TODO(calibrate): /12 dB full-scale for swell.
                        eff["swell"] = clamp((slow_db - db_old) / 12.0, 0.0, 1.0)
        # B2 evidence: real scored terms only — the synthetic `present`
        # term alone never counts as evidence for or against any mood.
        has_evidence = any(k != "present" for k in eff)

        # --- persistent mood layer -------------------------------------
        scores = {}
        for name in MOOD_ORDER:
            if name == "idle":
                # Idle is the *absence* of signal energy, not another
                # weighted average: it needs stillness AND quiet AND low
                # contrast together (product of the present factors), so
                # any live scene with one energetic dimension outscores it.
                factors = [eff[t] for t in ("still", "quiet", "lowcontrast")
                           if t in eff]
                score = 1.0
                for f in factors:
                    score *= f
                # TODO(calibrate): 0.85 haircut — a live but quiet scene
                # (sad/calm) must outscore pure absence-of-energy.
                scores[name] = (0.85 * score) if factors else 0.0
                continue
            weights = MOODS[name]["weights"]
            # No renormalization: absent terms contribute 0 against the
            # full weight mass, so a mood cannot inflate its score from
            # the one term a surviving family happens to provide (M1).
            num = 0.0
            for term, w in weights.items():
                if term in eff:
                    num += w * eff[term]
            scores[name] = num / _MOOD_WEIGHT_SUM[name]
        if self._scores and dt > 0:
            alpha = 1.0 - math.exp(-dt / SCORE_TAU_S)
            for name in MOOD_ORDER:
                self._scores[name] += (scores[name] - self._scores[name]) * alpha
        else:
            self._scores = dict(scores)
        ranked = sorted(MOOD_ORDER, key=lambda n: (-self._scores.get(n, 0.0), _MOOD_INDEX[n]))
        top = ranked[0]
        if not has_evidence:
            # B2: no real scored evidence (no signal, expired, black-
            # confirmed, or valid-but-featureless) — never invent a mood
            # from tie-breaks; idle immediately, _valid_since stays unset
            # so featureless ticks cannot accumulate idle-exit credit.
            if self._mood != "idle":
                self._mood = "idle"
                self._mood_since = at
            self._valid_since = None
            self._idle_cand = None
            self._idle_cand_since = None
        else:
            if self._valid_since is None:
                self._valid_since = at
            if top == "idle" and self._mood != "idle":
                # B1: entering idle on valid signal is immediate — no
                # dwell, no hysteresis margin (§5.2 exception).
                self._mood = "idle"
                self._mood_since = at
                self._idle_cand = None
                self._idle_cand_since = None
            elif self._mood == "idle":
                # S1.1 decision 3 — idle exit by triple confirmation, no
                # 0.12 hysteresis (these gates replace it): (i) >=3 s of
                # continuous evidenced signal, (ii) the raw top candidate
                # (margin >= IDLE_EXIT_MARGIN tie-break floor) sustained
                # as the same candidate over >=0.5 s of evidenced steps,
                # (iii) the EMA top agrees. Any disagreement stays idle.
                raw_top = max(MOOD_ORDER, key=lambda n: (scores.get(n, 0.0), -_MOOD_INDEX[n]))
                runner_up = max((scores.get(n, 0.0) for n in MOOD_ORDER if n != raw_top),
                                default=0.0)
                if raw_top != "idle" and scores[raw_top] - runner_up >= IDLE_EXIT_MARGIN:
                    if self._idle_cand != raw_top:
                        self._idle_cand = raw_top
                        self._idle_cand_since = at
                else:
                    self._idle_cand = None
                    self._idle_cand_since = None
                if self._idle_cand is not None \
                        and at - self._valid_since >= IDLE_EXIT_VALID_S \
                        and at - self._idle_cand_since >= IDLE_EXIT_CONFIRM_S \
                        and top == self._idle_cand:
                    self._mood = self._idle_cand
                    self._mood_since = at
                    self._idle_cand = None
                    self._idle_cand_since = None
            elif top != self._mood:
                dwell_ok = self._mood_since is None or (at - self._mood_since) >= DWELL_S
                if dwell_ok and self._scores[top] > self._scores.get(self._mood, 0.0) + HYSTERESIS:
                    self._mood = top
                    self._mood_since = at
            if self._mood != "idle" and self._mood_since is None:
                self._mood_since = at
        row = MOODS[self._mood]
        others = [self._scores.get(n, 0.0) for n in MOOD_ORDER if n != self._mood]
        confidence = clamp(self._scores.get(self._mood, 0.0) - (max(others) if others else 0.0), 0.0, 1.0)

        # intensity cap: family-conflict uses min family confidence (§5.2 note)
        def _fam_conf(prefix_terms):
            fam = [n for n in MOOD_ORDER if n != self._mood]
            sub = {}
            dens = {}
            for name in MOOD_ORDER:
                num = 0.0
                den = 0.0
                for term, w in MOODS[name]["weights"].items():
                    if term in prefix_terms:
                        den += w
                        if term in eff:
                            num += w * eff[term]
                dens[name] = den
                sub[name] = (num / den) if den > 0 else 0.0
            if not dens.get(self._mood):
                return None  # mood has no terms in this family: undefined
            return clamp(sub[self._mood] - max((sub[n] for n in fam), default=0.0), 0.0, 1.0)

        cap_conf = confidence
        if video_valid and audio_valid:
            visual_terms = {"dark", "bright", "contrast", "lowcontrast", "sat",
                            "lowsat", "warm", "motion", "cut", "present"}
            audio_terms = {"loud", "quiet", "flux", "crest", "lowr", "midr",
                           "highr", "swell", "present"}
            cv, ca = _fam_conf(visual_terms), _fam_conf(audio_terms)
            present = [c for c in (cv, ca) if c is not None]
            if present:
                cap_conf = min(present)
        # TODO(calibrate): 2*cap_conf_confidence ramp for the intensity cap.
        intensity = row["intensity"] * clamp(2.0 * cap_conf, 0.0, 1.0) \
            if self._mood != "idle" else 0.0

        # --- transient event layer (immediate; never touches mood/dwell) --
        events = []
        transient_mult = 1.0
        # onset acceptance (single detector): caller onset or flux rising edge
        onset_now = False
        if audio_valid:
            flux_now = eff.get("flux")
            caller_onset = bool(audio.onset) if audio is not None else False
            rising = flux_now is not None and flux_now >= FLUX_ONSET_THRESHOLD \
                and self._prev_flux < FLUX_ONSET_THRESHOLD
            if flux_now is not None:
                self._prev_flux = flux_now
            if caller_onset or rising:
                if self._last_onset_at is None or at - self._last_onset_at >= BEAT_COOLDOWN:
                    if self._last_onset_at is not None:
                        interval = at - self._last_onset_at
                        self._onset_interval = interval if self._onset_interval is None \
                            else self._onset_interval + (interval - self._onset_interval) * 0.5
                    self._last_onset_at = at
                    onset_now = True
        # S1.1 decision 4: beat phase is the caller's authority (D2). The
        # Director never derives phase from its internal onset clock for
        # the phase excess — without an explicit caller phase there is no
        # phase pulse (the onset event itself may still fire above).
        beat_age = None
        if audio_valid and audio is not None and audio.beat_phase is not None:
            beat_age = audio.beat_phase
        mood_name = self._mood
        beat_cap = 0.0
        if mood_name == "action" or mood_name == "party":
            beat_cap = intensity
        elif mood_name == "horror":
            # TODO(calibrate): horror beat-pulse cap factor 0.4.
            beat_cap = intensity * 0.4
        beat_excess = 0.0
        if beat_cap > 0 and onset_now:
            events.append(TransientEvent("beat_pulse", beat_cap))
        if beat_cap > 0 and beat_age is not None:
            beat_excess = 0.25 * beat_cap * beat_envelope(beat_age)
        # shared flash budget (jump-scare + cut), §6 discipline (active time)
        while self._flash_times and at - self._flash_times[0] > 60.0:
            self._flash_times.popleft()
        flash_excess = 0.0
        loud_now = self._loud_now if audio_valid else None
        loud_spike = loud_now is not None and self._prev_loud_db is not None \
            and (loud_now - self._prev_loud_db) >= FLASH_LOUD_JUMP_DB
        luma_now = eff.get("bright")
        luma_spike = luma_now is not None and self._prev_luma is not None \
            and abs(luma_now - self._prev_luma) >= FLASH_LUMA_JUMP
        # (prev loud/luma are the previous *raw* step values; set at loop end)
        flash_ready = len(self._flash_times) < CUT_PER_MINUTE and (
            self._last_flash_at is None or at - self._last_flash_at >= CUT_COOLDOWN)
        if flash_ready and mood_name == "horror" and (loud_spike or luma_spike):
            self._flash_times.append(at)
            self._last_flash_at = at
            self._last_jump_at = at
            events.append(TransientEvent("jump_scare", intensity))
        if self._last_jump_at is not None and at - self._last_jump_at < FLASH_WINDOW_S \
                and mood_name == "horror":
            # TODO(calibrate): jump-scare excess 0.5.
            flash_excess = 0.5 * intensity
        cut_now = bool(eff.get("cut", 0.0) > 0.5) and video_valid
        cut_excess = 0.0
        if cut_now and mood_name != "idle" and flash_ready \
                and not any(e.kind == "jump_scare" for e in events):
            self._flash_times.append(at)
            self._last_flash_at = at
            self._last_cut_at = at
            events.append(TransientEvent("cut", intensity))
        if self._last_cut_at is not None and at - self._last_cut_at < FLASH_WINDOW_S \
                and mood_name != "idle":
            # TODO(calibrate): cut excess 0.35.
            cut_excess = 0.35 * intensity
        transient_mult = clamp(1.0 + max(beat_excess, flash_excess, cut_excess), 1.0, 1.75)
        self._prev_loud_db = loud_now if loud_now is not None else self._prev_loud_db
        self._prev_luma = luma_now if luma_now is not None else self._prev_luma

        # --- continuous (persistent overlay) effect ----------------------
        cont_name = row["effect"] if row["effect"] in PERSISTENT_EFFECTS else None
        cont_mult = 1.0
        if cont_name == "breathing":
            period = 6.0 if mood_name in ("romance", "calm") else 12.0
            if mood_name == "sad":
                period = 12.0
            cont_mult = breathing_multiplier(self._t_active, intensity, period)
        elif cont_name == "candle_flicker":
            cont_mult = candle_flicker_multiplier(self._t_active, intensity)
        elif cont_name == "heartbeat":
            bpm = None
            if self._onset_interval and 0.3 <= self._onset_interval <= 1.5:
                bpm = 60.0 / self._onset_interval
            cont_mult = heartbeat_multiplier(self._t_active, intensity, bpm)
        elif cont_name == "suspense_swell":
            swell = clamp((eff.get("swell", 0.5) - 0.5) * 2.0, -1.0, 1.0)
            cont_mult = suspense_swell_multiplier(swell, intensity)

        return Decision(
            mood=self._mood,
            confidence=confidence,
            reaction_pref=row[family] if self._mood != "idle" else None,
            amount_scale=row["amount_scale"],
            continuous_effect=cont_name,
            intensity=intensity,
            continuous_multiplier=cont_mult,
            transient_events=tuple(events),
            transient_multiplier=transient_mult,
            video_valid=video_valid,
            audio_valid=audio_valid,
            black_confirmed=self._black_confirmed,
        )
