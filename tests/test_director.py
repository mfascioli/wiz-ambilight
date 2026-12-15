"""Synthetic-signal tests for the pure Director core (S1, inert).

No capture, no mpv, no bulbs, no network: every input is a dict with the
real Lua emit shape (zones + audio_json) or a hand-built signal record.
The two-layer contract (screen-director.md §5.2) is tested separately:
persistent mood changes obey hysteresis/dwell, transient events pass
immediately inside the incumbent mood.
"""

import math
import time
import unittest

import director
from director import (
    MOODS,
    AudioSignal,
    Decision,
    Director,
    VisualSignal,
    apply_amount,
    audio_from_lua,
    breathing_multiplier,
    candle_flicker_multiplier,
    heartbeat_multiplier,
    hot_db,
    suspense_swell_multiplier,
    visual_from_zones,
)

PERSISTENT = director.PERSISTENT_EFFECTS


def zones(rgb, left=None, right=None, top=None, bottom=None, thirds=None):
    return {
        "all": list(rgb),
        "left": list(left or rgb),
        "right": list(right or rgb),
        "top": list(top or rgb),
        "bottom": list(bottom or rgb),
        "thirds": [list(c) for c in (thirds or [rgb, rgb, rgb])],
    }


def vis(seq, t, rgb, **kw):
    return visual_from_zones(seq, t, zones=zones(rgb, **kw))


def aud(seq, t, rms=None, peak=None, bands=None, crest=None, **kw):
    audio = {"rms": rms, "peak": peak, "bands": bands or []}
    if crest is not None:
        audio["crest"] = crest
    return audio_from_lua(seq, t, audio=audio, **kw)


def run_steps(d, t0, steps, dt, visual_fn, audio_fn, family="video"):
    """Feed `steps` ticks; visual_fn/audio_fn(i, t) -> signal or None."""
    last = None
    t = t0
    for i in range(steps):
        last = d.step(t, visual_fn(i, t), audio_fn(i, t), family=family)
        t += dt
    return last


# Canonical signal builders (one per mood, from §5.2 semantics).-----------
# Audio dicts use rms/peak/bands in dBFS like lua audio_json().

def horror_pair(i, t):
    v = vis(i, t, (12, 14, 20))
    # steady hot peak over low RMS: sustained crest is horror's signature
    return v, aud(i, t, rms=-26, peak=-2, bands=[-26] * 8, crest=24)


def suspense_pair(i, t):
    # dark, contrasty, still picture; loudness rising ~1.8 dB/s throughout
    v = visual_from_zones(i, t, zones=zones(
        (34, 30, 27), left=(6, 6, 6), right=(200, 195, 185),
        top=(60, 55, 50), bottom=(20, 18, 16),
        thirds=[(8, 8, 8), (40, 36, 32), (190, 185, 175)]))
    rms = -42 + i * 0.9
    return v, aud(i, t, rms=rms, peak=rms + 6, bands=[rms] * 8, crest=6)


def action_pair(i, t):
    rgb = (220, 110, 30) if i % 2 else (30, 40, 90)
    v = vis(i, t, rgb)
    bands = [-4, -6, -10, -16, -22, -28, -32, -36] if i % 2 else [-34] * 8
    return v, aud(i, t, rms=-7 if i % 2 else -30, peak=-1 if i % 2 else -18,
                  bands=bands, crest=14 if i % 2 else 5)


def comedy_pair(i, t):
    rgb = (80, 255, 120) if i % 3 else (60, 220, 90)
    v = vis(i, t, rgb)
    # steady mid-heavy audio: saturation/brightness carry the mood, not flux
    return v, aud(i, t, rms=-16, peak=-8,
                  bands=[-26, -12, -10, -12, -26, -34, -38, -42], crest=9)


def romance_pair(i, t):
    v = vis(i, t, (255, 170, 120))
    return v, aud(i, t, rms=-32, peak=-24, bands=[-36, -34, -32, -34, -38, -42, -44, -46], crest=7)


def sad_pair(i, t):
    v = vis(i, t, (45, 42, 52))
    return v, aud(i, t, rms=-36, peak=-28, bands=[-42] * 8, crest=6)


def drama_pair(i, t):
    # static high-contrast cool-grey zones: contrast carries the mood
    z = zones((110, 115, 125), left=(15, 18, 22), right=(235, 240, 245),
              top=(80, 90, 105), bottom=(200, 205, 215),
              thirds=[(20, 22, 26), (130, 135, 145), (235, 240, 245)])
    v = visual_from_zones(i, t, zones=z)
    return v, aud(i, t, rms=-15, peak=-7, bands=[-18, -16, -17, -20, -26, -32, -36, -40], crest=10)


def calm_pair(i, t):
    v = vis(i, t, (200, 210, 220))
    return v, aud(i, t, rms=-24, peak=-16, bands=[-32] * 8, crest=8)


def party_pair(i, t):
    v = vis(i, t, (90, 80, 255))
    # sawtooth band ramp: positive flux almost every tick, reset every 4th
    lift = (i % 4) * 5
    bands = [-32 + lift, -28 + lift, -22 + lift, -16 + lift,
             -10 + lift, -6 + lift, -3 + lift, -2 + lift]
    return v, aud(i, t, rms=-8, peak=-1, bands=bands, crest=14)


def idle_pair(i, t):
    v = vis(i, t, (60, 60, 60))
    return v, aud(i, t, rms=-58, peak=-52, bands=[-62] * 8, crest=3)


CANONICAL = {
    "horror": horror_pair, "suspense": suspense_pair, "action": action_pair,
    "comedy": comedy_pair, "romance": romance_pair, "sad": sad_pair,
    "drama": drama_pair, "calm": calm_pair, "party": party_pair,
    "idle": idle_pair,
}


def settle_mood(d, pair, t0=0.0, steps=44, dt=0.5, family="video"):
    return run_steps(d, t0, steps, dt,
                     lambda i, t: pair(i, t)[0], lambda i, t: pair(i, t)[1],
                     family=family)


class ExtractionTests(unittest.TestCase):
    def test_visual_from_lua_zones(self):
        sig = visual_from_zones(3, 10.0, zones=zones((255, 170, 120)))
        expected_luma = (0.2126 * 255 + 0.7152 * 170 + 0.0722 * 120) / 255.0
        self.assertAlmostEqual(sig.mean_luma, expected_luma, places=6)
        self.assertAlmostEqual(sig.sat_mean, (255 - 120) / 255.0, places=6)
        self.assertIsNotNone(sig.hue_dom)
        self.assertEqual(sig.seq, 3)
        self.assertTrue(sig.valid)

    def test_visual_hue_none_when_desaturated(self):
        sig = visual_from_zones(1, 0.0, zones=zones((128, 128, 128)))
        self.assertIsNone(sig.hue_dom)

    def test_audio_from_lua_shape(self):
        sig = audio_from_lua(7, 5.0, audio={
            "rms": -20.5, "peak": -4.0, "crest": 16.5, "zcr": 0.11,
            "l": -21.0, "r": -20.0, "bands": [-18, -22], "band_peaks": [-6, -9]})
        self.assertEqual(sig.rms_db, -20.5)
        self.assertEqual(sig.peak_db, -4.0)
        self.assertEqual(sig.crest_db, 16.5)
        self.assertEqual(tuple(sig.bands_db), (-18, -22))
        self.assertEqual(tuple(sig.band_peaks_db), (-6, -9))

    def test_hot_db_mirror(self):
        # mpv_ambilight.hot_db: max(rms, peak - 8.0), None-safe
        self.assertEqual(hot_db(-20.0, -4.0), -12.0)
        self.assertEqual(hot_db(-20.0, None), -20.0)
        self.assertIsNone(hot_db(None, None))

    def test_grid_stats_pass_through(self):
        sig = visual_from_zones(1, 0.0, zones=zones((10, 10, 10)),
                                grid_stats={"mean": 2.0, "std": 1.0,
                                            "p95": 4.0, "zero_frac": 0.99})
        self.assertEqual(sig.grid_mean, 2.0)
        self.assertEqual(sig.zero_frac, 0.99)


class ExpiryTests(unittest.TestCase):
    def test_none_is_not_zero(self):
        d = Director()
        dec = d.step(10.0, visual=None,
                     audio=AudioSignal(seq=1, ts=10.0, rms_db=None, bands_db=()))
        self.assertEqual(dec.mood, "idle")
        self.assertTrue(dec.audio_valid)  # present but silent-featureless

    def test_expired_signal_is_absent(self):
        d = Director(poll_s=0.5)
        sig = AudioSignal(seq=1, ts=0.0, ttl_s=1.0, rms_db=-10.0, bands_db=(-10,))
        dec = d.step(100.0, visual=None, audio=sig)
        self.assertFalse(dec.audio_valid)
        self.assertEqual(dec.mood, "idle")

    def test_ttl_clamped_floor(self):
        sig = AudioSignal(seq=1, ts=0.0, ttl_s=0.01, rms_db=-10.0)
        # ttl clamps to 1s; expiry threshold max(1, 3*0.5)=1.5s
        self.assertFalse(sig.expired(1.4, poll_s=0.5))
        self.assertTrue(sig.expired(1.6, poll_s=0.5))

    def test_stale_seq_ignored(self):
        d = Director()
        d.step(0.0, audio=AudioSignal(seq=10, ts=0.0, rms_db=-10.0, bands_db=(-10,)))
        dec = d.step(0.5, audio=AudioSignal(seq=9, ts=0.5, rms_db=-4.0, bands_db=(-4,)))
        self.assertFalse(dec.audio_valid)


class MoodClassificationTests(unittest.TestCase):
    def test_each_mood_classifies_its_canonical_vector(self):
        for mood, pair in CANONICAL.items():
            with self.subTest(mood=mood):
                d = Director()
                dec = settle_mood(d, pair)
                self.assertEqual(dec.mood, mood)

    def test_family_clamp(self):
        d = Director()
        dec_v = settle_mood(d, horror_pair, family="video")
        self.assertEqual(dec_v.reaction_pref, "cut")
        d2 = Director()
        dec_a = settle_mood(d2, horror_pair, family="audio")
        self.assertEqual(dec_a.reaction_pref, "beat")

    def test_amount_zero_stays_zero(self):
        d = Director()
        dec = settle_mood(d, party_pair)
        self.assertEqual(dec.amount_scale, MOODS["party"]["amount_scale"])
        self.assertEqual(apply_amount(0.0, dec), 0.0)
        self.assertAlmostEqual(apply_amount(0.5, dec), 0.5 * dec.amount_scale)

    def test_intensity_capped_by_table(self):
        d = Director()
        dec = settle_mood(d, party_pair)
        self.assertLessEqual(dec.intensity, MOODS[dec.mood]["intensity"] + 1e-9)


class TwoLayerTests(unittest.TestCase):
    def test_alternating_inputs_at_most_one_mood_change_per_dwell(self):
        d = Director()
        switches = []
        prev = None
        t = 0.0
        for i in range(240):  # 60 s at 4 Hz, alternating every step
            pair = horror_pair if i % 2 == 0 else action_pair
            v, a = pair(i, t)
            dec = d.step(t, v, a)
            if prev is not None and dec.mood != prev:
                switches.append(t)
            prev = dec.mood
            t += 0.25
        gaps = [b - a for a, b in zip(switches, switches[1:])]
        # idle exit (immediate-ish path) aside, switches respect the dwell
        self.assertTrue(all(g >= 10.0 for g in gaps), switches)

    def test_beat_events_pass_inside_dwell_without_changing_mood(self):
        d = Director()
        dec = settle_mood(d, action_pair)
        self.assertEqual(dec.mood, "action")
        mood_since_mark = dec.mood
        beat_events = 0
        t = 22.0
        for i in range(12):
            v, a = action_pair(i, t)
            a = AudioSignal(seq=1000 + i, ts=t, rms_db=a.rms_db, peak_db=a.peak_db,
                            crest_db=a.crest_db, bands_db=a.bands_db,
                            flux=0.9, onset=True, beat_phase=0.0)
            dec = d.step(t, v, a)
            beat_events += sum(1 for e in dec.transient_events if e.kind == "beat_pulse")
            t += 0.3
        self.assertGreaterEqual(beat_events, 3)
        self.assertEqual(dec.mood, mood_since_mark)

    def test_flash_budget_and_cooldown_over_synthetic_hour(self):
        d = Director()
        dec = settle_mood(d, horror_pair)
        self.assertEqual(dec.mood, "horror")
        flashes = []
        t = 22.0
        seq = 500
        # quiet baseline, then a peak spike every 2 s for 70 s (RMS steady:
        # horror stays incumbent on crest while hot_db jumps on spikes)
        for i in range(35):
            v = vis(seq, t, (20, 17, 15)); seq += 1
            quiet = i % 2 == 0
            a = aud(seq, t, rms=-30, peak=-30 if quiet else -2,
                    bands=[-34] * 8, crest=0 if quiet else 28); seq += 1
            dec = d.step(t, v, a)
            flashes += [t for e in dec.transient_events if e.kind == "jump_scare"]
            t += 2.0
        gaps = [b - a for a, b in zip(flashes, flashes[1:])]
        self.assertTrue(flashes)
        self.assertTrue(all(g >= 1.5 for g in gaps))
        # at most 6 flashes inside any rolling 60 s window
        for start in flashes:
            self.assertLessEqual(sum(1 for f in flashes if start <= f < start + 60.0), 6)

    def test_flash_rejected_without_enabling_mood(self):
        d = Director()
        dec = settle_mood(d, calm_pair)
        self.assertEqual(dec.mood, "calm")
        t = 22.0
        seen = []
        for i in range(6):
            v = vis(900 + i, t, (150, 160, 170))
            a = aud(950 + i, t, rms=-6 if i % 2 else -38, peak=-1 if i % 2 else -30,
                    bands=[-8] * 8 if i % 2 else [-40] * 8)
            dec = d.step(t, v, a)
            seen += [e.kind for e in dec.transient_events]
            t += 2.0
        self.assertNotIn("jump_scare", seen)

    def test_dwell_enforced_and_idle_special_cases(self):
        d = Director()
        t = 0.0
        dec = None
        for i in range(20):  # 10 s of horror evidence; entry at ~3-4 s
            dec = d.step(t, *horror_pair(i, t))
            t += 0.5
        self.assertEqual(dec.mood, "horror")
        # switch vector to action: dwell (10 s from entry) must hold horror
        horror_since_approx = 3.0
        for i in range(24):  # t = 10.0 .. 21.5 of action evidence
            v, a = action_pair(i + 100, t)
            dec = d.step(t, v, a)
            if t < horror_since_approx + 10.0:
                self.assertEqual(dec.mood, "horror")
            t += 0.5
        self.assertEqual(dec.mood, "action")
        # idle entry is immediate on signal loss
        dec = d.step(t, None, None)
        self.assertEqual(dec.mood, "idle")
        # idle exit needs 3 s of valid signal (no dwell wait beyond that)
        t += 0.5
        early = run_steps(d, t, 4, 0.5,
                          lambda i, tt: calm_pair(i + 200, tt)[0],
                          lambda i, tt: calm_pair(i + 200, tt)[1])
        self.assertEqual(early.mood, "idle")
        later = run_steps(d, t + 2.0, 30, 0.5,
                          lambda i, tt: calm_pair(i + 300, tt)[0],
                          lambda i, tt: calm_pair(i + 300, tt)[1])
        self.assertEqual(later.mood, "calm")

    def test_no_fabricated_beat_phase(self):
        d = Director()
        dec = settle_mood(d, party_pair)
        self.assertEqual(dec.mood, "party")
        t = 22.0
        for i in range(10):
            v = vis(2000 + i, t, (255, 90, 200))
            a = aud(2100 + i, t, rms=-14, peak=-6, bands=[-14] * 8, crest=12)
            dec = d.step(t, v, a)
            self.assertEqual(dec.transient_multiplier, 1.0)
            self.assertFalse([e for e in dec.transient_events if e.kind == "beat_pulse"])
            t += 0.5

    def test_running_false_freezes_and_neutralizes(self):
        d = Director()
        dec = settle_mood(d, action_pair)
        self.assertEqual(dec.mood, "action")
        frozen = d.step(23.0, *action_pair(999, 23.0), running=False)
        self.assertEqual(frozen.mood, "action")
        self.assertEqual(frozen.continuous_multiplier, 1.0)
        self.assertEqual(frozen.transient_multiplier, 1.0)
        self.assertEqual(frozen.transient_events, ())


class BlackFrameTests(unittest.TestCase):
    def _black_vis(self, seq, t):
        return visual_from_zones(seq, t, zones=zones((4, 4, 4)),
                                 grid_stats={"mean": 1.0, "std": 0.5,
                                             "p95": 2.0, "zero_frac": 0.99})

    def test_drm_confirmed_after_three_and_clears(self):
        d = Director()
        dec = None
        for i in range(3):
            dec = d.step(float(i), visual=self._black_vis(i, float(i)))
        self.assertTrue(dec.black_confirmed)
        self.assertFalse(dec.video_valid)
        self.assertEqual(dec.mood, "idle")
        dec = d.step(3.0, visual=visual_from_zones(
            3, 3.0, zones=zones((200, 180, 160)),
            grid_stats={"mean": 120.0, "std": 30.0, "p95": 200.0, "zero_frac": 0.0}))
        self.assertFalse(dec.black_confirmed)
        self.assertTrue(dec.video_valid)

    def test_legit_dark_structured_scene_never_confirms(self):
        d = Director()
        dec = None
        for i in range(10):
            dec = d.step(float(i), visual=visual_from_zones(
                i, float(i), zones=zones((12, 14, 20)),
                grid_stats={"mean": 8.0, "std": 18.0, "p95": 40.0, "zero_frac": 0.4}))
        self.assertFalse(dec.black_confirmed)

    def test_identical_frames_do_not_trigger(self):
        d = Director()
        dec = None
        for i in range(10):
            dec = d.step(float(i) * 0.5,
                         visual=visual_from_zones(100 + i, float(i) * 0.5,
                                                  zones=zones((120, 110, 90))))
        self.assertFalse(dec.black_confirmed)


class EffectBoundsTests(unittest.TestCase):
    def test_continuous_effect_bounds_sweep(self):
        t = 0.0
        while t < 3600.0:
            self.assertTrue(0.8 <= breathing_multiplier(t, 1.0) <= 1.2)
            self.assertTrue(0.85 <= candle_flicker_multiplier(t, 1.0) <= 1.15)
            self.assertTrue(1.0 <= heartbeat_multiplier(t, 1.0) <= 1.25)
            self.assertTrue(1.0 <= heartbeat_multiplier(t, 1.0, bpm=128.0) <= 1.25)
            t += 0.37
        for sway in (-1.0, -0.5, 0.0, 0.5, 1.0):
            self.assertTrue(0.8 <= suspense_swell_multiplier(sway, 1.0) <= 1.2)

    def test_effects_neutral_at_zero_intensity(self):
        for t in (0.0, 1.3, 7.77, 123.4):
            self.assertEqual(breathing_multiplier(t, 0.0), 1.0)
            self.assertEqual(candle_flicker_multiplier(t, 0.0), 1.0)
            self.assertEqual(heartbeat_multiplier(t, 0.0), 1.0)
            self.assertEqual(suspense_swell_multiplier(1.0, 0.0), 1.0)


class BlockerRegressionTests(unittest.TestCase):
    """Reviewer blockers B1/B2/M1 (pre-commit micro-correction)."""

    def test_b1_idle_entry_immediate_on_valid_signal(self):
        # Discriminating form (S1.1 item 1): the incumbent's dwell still
        # has >=5 s to run when the idle-top valid signal arrives; the
        # switch must land strictly before entry+10 s (the old code, which
        # gated idle entry on dwell+margin, could not switch before then).
        d = Director()
        t = 0.0
        dec = None
        entered_at = None
        for i in range(12):  # 6 s of action evidence; entry at ~3-4 s
            dec = d.step(t, *action_pair(i, t))
            if dec.mood == "action" and entered_at is None:
                entered_at = t
            t += 0.5
        self.assertEqual(dec.mood, "action")
        self.assertIsNotNone(entered_at)
        switched_at = None
        for i in range(30):
            dec = d.step(t, *idle_pair(100 + i, t))
            if dec.mood == "idle":
                switched_at = t
                break
            t += 0.5
        self.assertIsNotNone(switched_at)
        self.assertLess(switched_at, entered_at + 10.0)  # dwell not yet expired
        self.assertLess(switched_at, entered_at + 8.0)   # >=2 s of dwell remained

    def test_b2_featureless_valid_never_invents_mood(self):
        d = Director()
        moods = set()
        t = 0.0
        for i in range(60):  # 30 s of valid-but-featureless audio
            dec = d.step(t, visual=None,
                         audio=AudioSignal(seq=i, ts=t, valid=True))
            moods.add(dec.mood)
            t += 0.5
        self.assertEqual(moods, {"idle"})

    def test_b2_featureless_ticks_never_sustain_invented_mood(self):
        d = Director()
        dec = settle_mood(d, calm_pair)
        self.assertEqual(dec.mood, "calm")
        seen = set()
        t = 22.0
        for i in range(30):
            dec = d.step(t, visual=None,
                         audio=AudioSignal(seq=500 + i, ts=t, valid=True))
            seen.add(dec.mood)
            t += 0.5
        self.assertNotIn("horror", seen)
        self.assertEqual(dec.mood, "idle")

    def test_m1_expired_audio_stops_voting(self):
        d = Director()
        dec = settle_mood(d, party_pair)
        self.assertEqual(dec.mood, "party")
        stale = AudioSignal(seq=9000, ts=0.0, ttl_s=2.0, rms_db=-5.0,
                            peak_db=0.0, bands_db=(-3,) * 8)
        t = 22.0
        for i in range(40):  # party visual continues; audio frozen/expired
            v = party_pair(100 + i, t)[0]
            dec = d.step(t, v, stale)
            self.assertFalse(dec.audio_valid)
            t += 0.5
        self.assertNotEqual(dec.mood, "party")

    def test_m1_black_confirmed_video_does_not_vote(self):
        d = Director()
        dec = settle_mood(d, romance_pair)
        self.assertEqual(dec.mood, "romance")
        t = 22.0
        validity = []
        for i in range(40):
            v = visual_from_zones(
                300 + i, t, zones=zones((255, 170, 120)),
                grid_stats={"mean": 1.0, "std": 0.5, "p95": 2.0, "zero_frac": 0.99})
            a = aud(400 + i, t, rms=-28, peak=-20, bands=[-32] * 8, crest=8)
            dec = d.step(t, v, a)
            validity.append(dec.video_valid)
            t += 0.5
        self.assertTrue(dec.black_confirmed)
        self.assertFalse(dec.video_valid)
        # audio-led now: warm stale visual features must not sustain romance
        self.assertIn(dec.mood, ("calm", "idle"))


class EmaDecayTests(unittest.TestCase):
    """S1.1 item 2: absent fields decay to neutral and prune."""

    def test_absent_field_decays_and_prunes(self):
        d = Director()
        dec = settle_mood(d, party_pair)
        self.assertEqual(dec.mood, "party")
        self.assertIn("loud", d._feat_a)
        t = 22.0
        for i in range(14):  # 7 s: audio valid (bands) but rms/peak gone
            v = party_pair(500 + i, t)[0]
            a = AudioSignal(seq=600 + i, ts=t, bands_db=(-30.0,) * 8)
            dec = d.step(t, v, a)
            t += 0.5
        self.assertNotIn("loud", d._feat_a)
        self.assertNotEqual(dec.mood, "party")

    def test_brief_dropout_keeps_short_memory_no_flicker(self):
        d = Director()
        dec = settle_mood(d, party_pair)
        self.assertEqual(dec.mood, "party")
        before = d._feat_a.get("loud", 0.0)
        v, a = party_pair(900, 21.7)
        a = AudioSignal(seq=901, ts=21.7, bands_db=a.bands_db)
        dec = d.step(21.7, v, a)  # dt=0.2 < tau: short memory survives
        self.assertEqual(dec.mood, "party")
        self.assertIn("loud", d._feat_a)
        self.assertGreater(d._feat_a["loud"], 0.5 * before)


class IdleExitGateTests(unittest.TestCase):
    """S1.1 item 3: triple-confirmation idle exit (3 s + 0.5 s + EMA agree)."""

    def test_single_step_spike_does_not_exit_idle(self):
        d = Director()
        dec = None
        t = 0.0
        for i in range(8):  # 4 s of evidenced idle signal
            dec = d.step(t, *idle_pair(i, t))
            t += 0.5
        self.assertEqual(dec.mood, "idle")
        # One loud step: confirmation window (0.5 s) cannot be met in the
        # spike's own step — the gate that matters is asserted right here.
        dec = d.step(t, *party_pair(50, t))
        self.assertEqual(dec.mood, "idle")
        t += 0.5
        for i in range(20):
            dec = d.step(t, *idle_pair(60 + i, t))
            t += 0.5
        self.assertEqual(dec.mood, "idle")

    def test_near_tie_sustained_never_exits_idle(self):
        # Steady near-tie vector (calm vs sad margin ~0.014 < 0.03 floor):
        # the raw candidate never clears IDLE_EXIT_MARGIN, so idle holds.
        def tie_pair(i, t):
            return (vis(i, t, (160, 168, 178)),
                    aud(i, t, rms=-27, peak=-19, bands=[-31] * 8, crest=8))

        d = Director()
        dec = None
        t = 0.0
        for i in range(40):
            dec = d.step(t, *tie_pair(i, t))
            self.assertEqual(dec.mood, "idle")
            t += 0.5

    def test_sustained_candidate_exits_after_gates(self):
        d = Director()
        dec = None
        t = 0.0
        for i in range(8):  # 4 s evidenced idle baseline
            dec = d.step(t, *idle_pair(i, t))
            t += 0.5
        self.assertEqual(dec.mood, "idle")
        exited_at = None
        for i in range(20):
            dec = d.step(t, *party_pair(200 + i, t))
            if dec.mood == "party" and exited_at is None:
                exited_at = t
                break
            t += 0.5
        self.assertIsNotNone(exited_at)
        self.assertGreaterEqual(exited_at, 4.0)  # gates (i)+(ii) respected


class ActiveTimeTests(unittest.TestCase):
    """S1.1 item 4: all Director clocks run in active (running) time."""

    def test_long_pause_does_not_consume_dwell(self):
        d = Director()
        t = 0.0
        active = 0.0
        entered_active = None
        dec = None
        for i in range(24):  # action evidence; record active-time entry
            active += 0.5
            dec = d.step(t, *action_pair(i, t))
            if dec.mood == "action" and entered_active is None:
                entered_active = active
            t += 0.5
        self.assertEqual(dec.mood, "action")
        self.assertIsNotNone(entered_active)
        # +3600 s wall pause, then horror evidence resumes
        d.step(t + 3600.0, running=False)
        t = t + 3600.5
        switched_active = None
        for i in range(60):
            active += 0.5
            dec = d.step(t, *horror_pair(300 + i, t))
            if dec.mood != "action" and switched_active is None:
                switched_active = active
            t += 0.5
        self.assertIsNotNone(switched_active)
        # the pause did not spend dwell: expiry is 10 active seconds after entry
        self.assertGreaterEqual(switched_active - entered_active, 10.0)

    def test_long_pause_grants_no_idle_credit(self):
        d = Director()
        t = 0.0
        for i in range(4):  # 2 s of evidenced idle signal (< 3 s gate)
            d.step(t, *idle_pair(i, t))
            t += 0.5
        d.step(t + 3600.0, running=False)
        t += 3600.5
        # First resumed step: only 2.0 active evidenced seconds exist, so
        # the 3 s gate cannot pass yet — the +3600 s pause added nothing.
        dec = d.step(t, *party_pair(400, t))
        self.assertEqual(dec.mood, "idle")

    def test_flash_cooldown_survives_pause(self):
        d = Director()
        dec = settle_mood(d, horror_pair)
        self.assertEqual(dec.mood, "horror")
        t = 22.0
        v = vis(700, t, (20, 17, 15))
        aq = aud(701, t, rms=-38, peak=-30, bands=[-34] * 8, crest=0)
        d.step(t, v, aq)  # quiet tick: establishes the pre-spike loudness
        a = aud(702, t + 0.5, rms=-6, peak=-1, bands=[-34] * 8, crest=28)
        dec = d.step(t + 0.5, v, a)
        self.assertTrue(any(e.kind == "jump_scare" for e in dec.transient_events))
        d.step(t + 3600.0, running=False)
        t2 = t + 3600.5
        v2 = vis(702, t2, (20, 17, 15))
        a2 = aud(703, t2, rms=-4, peak=-1, bands=[-10] * 8, crest=28)
        dec = d.step(t2, v2, a2)
        # active time barely advanced: cooldown still in force, no re-flash
        self.assertFalse(any(e.kind == "jump_scare" for e in dec.transient_events))

    def test_resume_rebaselines_comparators(self):
        d = Director()
        dec = settle_mood(d, party_pair)
        self.assertEqual(dec.mood, "party")
        d.step(100.0, running=False)
        # wildly different bands/zones on resume: no fabricated events
        v = visual_from_zones(900, 100.5, zones=zones((255, 255, 255)))
        a = aud(901, 100.5, rms=-2, peak=0, bands=[0] * 8, crest=30)
        dec = d.step(100.5, v, a)
        self.assertEqual(dec.transient_events, ())
        self.assertEqual(dec.transient_multiplier, 1.0)

    def test_beat_phase_is_caller_authority(self):
        d = Director()
        dec = settle_mood(d, party_pair)
        self.assertEqual(dec.mood, "party")
        self.assertIsNotNone(d._last_onset_at)  # internal onset history exists
        t = 22.0
        v, a_full = party_pair(950, t)
        # explicit None phase: onset may fire, but no phase excess
        a_none = AudioSignal(seq=951, ts=t, rms_db=a_full.rms_db,
                             peak_db=a_full.peak_db, crest_db=a_full.crest_db,
                             bands_db=a_full.bands_db, onset=True, beat_phase=None)
        dec = d.step(t, v, a_none)
        self.assertEqual(dec.transient_multiplier, 1.0)
        # control: explicit valid phase produces excess in the same mood
        # (bands keep rising vs the previous step so party stays incumbent)
        a_phase = AudioSignal(seq=952, ts=t + 0.5, rms_db=a_none.rms_db,
                              peak_db=a_none.peak_db, crest_db=a_none.crest_db,
                              bands_db=tuple(b + 5.0 for b in a_none.bands_db),
                              onset=False, beat_phase=0.05)
        dec = d.step(t + 0.5, v, a_phase)
        self.assertGreater(dec.transient_multiplier, 1.0)


class PerformanceTests(unittest.TestCase):
    def test_builders_plus_step_mean_under_1ms(self):
        """Scope (S3.2): visual_from_zones + audio_from_lua + Director.step
        per tick, family="audio", both signal types valid (party_pair
        builders), process_time over >=3 blocks of 1000 steps; assert the
        mean per-step cost stays under the doc target of 1.0 ms (measured
        locally ~0.15 ms, so the margin is generous for slow CI)."""
        d = Director()
        block_means = []
        t = 0.0
        seq = 0
        for _block in range(3):
            start = time.process_time()
            for _i in range(1000):
                v, a = party_pair(seq, t)
                d.step(t, v, a, family="audio")
                seq += 1
                t += 0.05
            block_means.append((time.process_time() - start) / 1000.0 * 1000.0)
        self.assertGreaterEqual(len(block_means), 3)
        self.assertLess(sum(block_means) / len(block_means), 1.0)

    def test_step_p95_under_generous_budget(self):
        d = Director()
        visual, audio = party_pair(0, 0.0)
        durations = []
        t = 0.0
        for i in range(10000):
            v, a = party_pair(i, t)
            start = time.process_time()
            d.step(t, v, a)
            durations.append(time.process_time() - start)
            t += 0.05
        durations.sort()
        p95 = durations[int(0.95 * len(durations))]
        # Generous CI budget (design target is <1 ms p95; see report).
        self.assertLess(p95, 0.010)


if __name__ == "__main__":
    unittest.main()
