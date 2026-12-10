"""Tests for the runtime mix bus (Stage 0): contract, fallback and math."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mpv_ambilight as m  # noqa: E402


def make_track(**overrides):
    track = {
        "gain": 1.0,
        "hue": 0.0,
        "sat": 1.0,
        "hold": None,
        "mute": False,
        "solo": False,
        "group": None,
    }
    track.update(overrides)
    return track


def make_group(**overrides):
    group = {"gain": 1.0, "hue": 0.0, "sat": 1.0, "mute": False, "solo": False}
    group.update(overrides)
    return group


class NormalizeMixTests(unittest.TestCase):
    def test_empty_document_is_identity(self):
        mix = m.normalize_mix({})
        self.assertEqual(mix["version"], m.MIX_VERSION)
        self.assertEqual(mix["tracks"], {})
        self.assertEqual(mix["groups"], {})
        self.assertIsNone(mix["clip"])
        self.assertEqual(mix["master"], {"gain": 1.0, "mute": False})

    def test_master_is_normalized_and_previous_v2_documents_keep_identity(self):
        old = m.normalize_mix({"version": 2, "tracks": {}, "groups": {}})
        self.assertEqual(old["master"], {"gain": 1.0, "mute": False})
        mix = m.normalize_mix({"master": {"gain": 0.5, "mute": True}})
        self.assertEqual(mix["master"], {"gain": 0.5, "mute": True})

    def test_group_without_dyn_inherits_global_dynamics(self):
        mix = m.normalize_mix({"groups": {"Living": {"gain": 0.8}}})
        self.assertIsNone(mix["groups"]["Living"]["dyn"])
        explicit = m.normalize_mix({"groups": {"Living": {"dyn": None}}})
        self.assertIsNone(explicit["groups"]["Living"]["dyn"])

    def test_group_dyn_is_normalized_with_global_ranges(self):
        mix = m.normalize_mix(
            {
                "groups": {
                    "Living": {
                        "dyn": {
                            "threshold": -30,
                            "attack": 10,
                            "release": 250,
                            "punch": 2.5,
                            "auto": "ssl",
                            "enabled": False,
                        }
                    }
                }
            }
        )
        self.assertEqual(
            mix["groups"]["Living"]["dyn"],
            {
                "threshold": -30.0,
                "attack": 10.0,
                "release": 250.0,
                "punch": 2.5,
                "auto": "ssl",
                "enabled": False,
            },
        )

    def test_invalid_group_dyn_rejects_the_whole_document(self):
        complete = {
            "threshold": -30.0,
            "attack": 10.0,
            "release": 250.0,
            "punch": 2.5,
            "auto": "ssl",
            "enabled": True,
        }
        for raw in (
            {"groups": {"Living": {"dyn": []}}},
            # Incomplete objects are rejected, never merged field-by-field
            # with the global set: omit dyn entirely to inherit.
            {"groups": {"Living": {"dyn": {}}}},
            {"groups": {"Living": {"dyn": {"threshold": -30.0}}}},
            {"groups": {"Living": {"dyn": {k: v for k, v in complete.items() if k != "enabled"}}}},
            {"groups": {"Living": {"dyn": {**complete, "threshold": 5}}}},
            {"groups": {"Living": {"dyn": {**complete, "attack": -1}}}},
            {"groups": {"Living": {"dyn": {**complete, "release": 5000}}}},
            {"groups": {"Living": {"dyn": {**complete, "punch": 9}}}},
            {"groups": {"Living": {"dyn": {**complete, "auto": "bogus"}}}},
            {"groups": {"Living": {"dyn": {**complete, "enabled": 1}}}},
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                m.normalize_mix(raw)

    def test_group_without_eq_inherits_global_eq(self):
        mix = m.normalize_mix({"groups": {"Living": {"gain": 0.8}}})
        self.assertIsNone(mix["groups"]["Living"]["eq"])
        explicit = m.normalize_mix({"groups": {"Living": {"eq": None}}})
        self.assertIsNone(explicit["groups"]["Living"]["eq"])

    def test_group_eq_is_normalized_and_sparse_gains_are_valid(self):
        # Stage 6.2 (Tier P): a complete {scale, gains} object. The gains
        # map may be sparse (absent band = global gain fallback) and may
        # carry orphan keys no longer in the global plan; the backend
        # preserves both verbatim.
        mix = m.normalize_mix(
            {
                "groups": {
                    "Living": {
                        "eq": {
                            "scale": 150,
                            "gains": {
                                "f247.00|bell|24|1.40": -3.5,
                                "f31.00|bell|24|1.40": 2.0,
                            },
                            "future": "dropped",
                        }
                    }
                }
            }
        )
        self.assertEqual(
            mix["groups"]["Living"]["eq"],
            {
                "scale": 150.0,
                "gains": {"f247.00|bell|24|1.40": -3.5, "f31.00|bell|24|1.40": 2.0},
            },
        )
        scale_only = m.normalize_mix(
            {"groups": {"Living": {"eq": {"scale": 50, "gains": {}}}}}
        )
        self.assertEqual(
            scale_only["groups"]["Living"]["eq"], {"scale": 50.0, "gains": {}}
        )

    def test_invalid_group_eq_rejects_the_whole_document(self):
        complete = {"scale": 100.0, "gains": {"f247.00|bell|24|1.40": -3.5}}
        for raw in (
            {"groups": {"Living": {"eq": []}}},
            # Incomplete objects are rejected: omit eq entirely to inherit.
            {"groups": {"Living": {"eq": {}}}},
            {"groups": {"Living": {"eq": {"scale": 100.0}}}},
            {"groups": {"Living": {"eq": {"gains": {}}}}},
            {"groups": {"Living": {"eq": {**complete, "scale": 201}}}},
            {"groups": {"Living": {"eq": {**complete, "scale": -1}}}},
            {"groups": {"Living": {"eq": {**complete, "scale": True}}}},
            {"groups": {"Living": {"eq": {**complete, "scale": "100"}}}},
            {"groups": {"Living": {"eq": {**complete, "gains": []}}}},
            {"groups": {"Living": {"eq": {**complete, "gains": {"f247.00|bell|24|1.40": 19}}}}},
            {"groups": {"Living": {"eq": {**complete, "gains": {"f247.00|bell|24|1.40": -19}}}}},
            {"groups": {"Living": {"eq": {**complete, "gains": {"f247.00|bell|24|1.40": False}}}}},
            {"groups": {"Living": {"eq": {**complete, "gains": {"k" * 65: 1.0}}}}},
            {"groups": {"Living": {"eq": {**complete, "gains": {7: 1.0}}}}},
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                m.normalize_mix(raw)

    def test_group_eq_malformed_band_keys_are_rejected(self):
        # Keys must carry canonical band_key syntax; membership in the
        # current plan is never required (valid orphans above survive),
        # but a key that could never be produced by band_key() rejects
        # the whole document instead of being silently ignored forever.
        for key in (
            "esto-no-es-una-band-key",
            "f247.0|bell|24|1.40",
            "247.00|bell|24|1.40",
            "f0247.00|bell|24|1.40",
            "f247.00|bogus|24|1.40",
            "f247.00|Bell|24|1.40",
            "f247.00|bell|99|1.40",
            "f247.00|bell|24|1.4",
            "f99999.00|bell|24|1.40",
            "f10.00|bell|24|1.40",
            "f247.00|bell|24|99.00",
            "f247.00|bell|24|0.01",
            "f247.00|bell|24",
        ):
            raw = {"groups": {"Living": {"eq": {"scale": 100.0, "gains": {key: 1.0}}}}}
            with self.subTest(key=key), self.assertRaises(ValueError):
                m.normalize_mix(raw)
        # Boundary-valid canonical keys (orphans included) are accepted.
        mix = m.normalize_mix(
            {
                "groups": {
                    "Living": {
                        "eq": {
                            "scale": 100.0,
                            "gains": {
                                "f20.00|bell|12|0.10": 1.0,
                                "f20000.00|notch|48|18.00": -1.0,
                            },
                        }
                    }
                }
            }
        )
        self.assertEqual(
            set(mix["groups"]["Living"]["eq"]["gains"]),
            {"f20.00|bell|12|0.10", "f20000.00|notch|48|18.00"},
        )

    def test_invalid_master_rejects_the_whole_document(self):
        for raw in (
            {"master": []},
            {"master": {"gain": 3}},
            {"master": {"mute": 1}},
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                m.normalize_mix(raw)

    def test_track_defaults(self):
        mix = m.normalize_mix({"tracks": {"10.0.0.2": {}}})
        entry = mix["tracks"]["10.0.0.2"]
        self.assertEqual(entry["gain"], 1.0)
        self.assertEqual(entry["hue"], 0.0)
        self.assertEqual(entry["sat"], 1.0)
        self.assertIsNone(entry["hold"])
        self.assertFalse(entry["mute"])
        self.assertFalse(entry["solo"])
        self.assertIsNone(entry["group"])

    def test_hue_wraps_instead_of_failing(self):
        mix = m.normalize_mix({"tracks": {"10.0.0.2": {"hue": -30}}})
        self.assertAlmostEqual(mix["tracks"]["10.0.0.2"]["hue"], 330.0)

    def test_hold_off(self):
        mix = m.normalize_mix(
            {"tracks": {"10.0.0.2": {"hold": {"off": True}}}}
        )
        self.assertEqual(mix["tracks"]["10.0.0.2"]["hold"], {"off": True})

    def test_invalid_documents_are_rejected_whole(self):
        cases = [
            [],
            {"tracks": []},
            {"tracks": {"10.0.0.2": {"gain": "loud"}}},
            {"tracks": {"10.0.0.2": {"gain": True}}},
            {"tracks": {"10.0.0.2": {"gain": 9}}},
            {"tracks": {"10.0.0.2": {"sat": -1}}},
            {"tracks": {"10.0.0.2": {"mute": 1}}},
            {"tracks": {"10.0.0.2": {"hold": {"rgb": [1, 2]}}}},
            {"tracks": {"10.0.0.2": {"hold": {"rgb": [1, 2, 3]}}}},
            {"tracks": {"10.0.0.2": {"hold": {"rgb": [1, 2, 3], "dim": 5}}}},
            {"tracks": {"10.0.0.2": {"hold": {"rgb": [1, 2, 256], "dim": 50}}}},
            {"tracks": {"10.0.0.2": {"hold": {"rgb": [1, 2, 3], "dim": 50}, "clip": 5}}},
            {"tracks": {"nope": {}}},
            {"groups": {"Desk": {"gain": -1}}},
            {"groups": {"": {}}},
            {"groups": {"Desk": {"solo": "yes"}}},
            {"version": 99},
            {"clip": {"name": ""}},
            {"clip": {"name": "Cinema", "native": "yes"}},
            {"clip": "Cinema"},
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    m.normalize_mix(raw)

    def test_one_bad_track_rejects_the_good_one(self):
        raw = {
            "tracks": {
                "10.0.0.2": {"gain": 0.5},
                "10.0.0.3": {"gain": "loud"},
            }
        }
        with self.assertRaises(ValueError):
            m.normalize_mix(raw)

    def test_unknown_keys_are_ignored_for_forward_compatibility(self):
        mix = m.normalize_mix(
            {
                "future": {"anything": True},
                "tracks": {"10.0.0.2": {"gain": 0.5, "pan": 0.3}},
            }
        )
        self.assertEqual(mix["tracks"]["10.0.0.2"]["gain"], 0.5)

    def test_a_clip_reference_without_a_hold_is_dropped(self):
        mix = m.normalize_mix(
            {"tracks": {"10.0.0.2": {"clip": "Cinema"}}}
        )
        self.assertIsNone(mix["tracks"]["10.0.0.2"]["clip"])
        self.assertIsNone(mix["clip"])

    def test_the_global_clip_is_derived_from_the_held_tracks(self):
        hold = {"rgb": [1, 2, 3], "dim": 50}
        same = m.normalize_mix(
            {
                "tracks": {
                    "10.0.0.2": {"hold": hold, "clip": "Cinema"},
                    "10.0.0.3": {"hold": hold, "clip": "Cinema"},
                }
            }
        )
        self.assertEqual(same["clip"], {"name": "Cinema", "native": False})
        mixed = m.normalize_mix(
            {
                "tracks": {
                    "10.0.0.2": {"hold": hold, "clip": "Cinema"},
                    "10.0.0.3": {"hold": hold, "clip": "Desk"},
                }
            }
        )
        self.assertIsNone(mixed["clip"])
        self.assertEqual(mixed["tracks"]["10.0.0.3"]["clip"], "Desk")

    def test_a_held_track_without_a_clip_clears_the_global_summary(self):
        hold = {"rgb": [1, 2, 3], "dim": 50}
        mix = m.normalize_mix(
            {
                "tracks": {
                    "10.0.0.2": {"hold": hold, "clip": "Cinema"},
                    "10.0.0.3": {"hold": hold},
                }
            }
        )
        self.assertIsNone(mix["clip"])
        self.assertEqual(mix["tracks"]["10.0.0.2"]["clip"], "Cinema")
        self.assertIsNone(mix["tracks"]["10.0.0.3"]["clip"])

    def test_no_held_tracks_have_no_global_clip(self):
        mix = m.normalize_mix(
            {"tracks": {"10.0.0.2": {"gain": 0.5, "clip": "Cinema"}}}
        )
        self.assertIsNone(mix["clip"])
        self.assertIsNone(mix["tracks"]["10.0.0.2"]["hold"])
        self.assertIsNone(mix["tracks"]["10.0.0.2"]["clip"])

    def test_version_one_migrates_the_global_clip_to_held_tracks(self):
        mix = m.normalize_mix(
            {
                "version": 1,
                "clip": {"name": "Legacy", "native": False},
                "tracks": {
                    "10.0.0.2": {"hold": {"rgb": [1, 2, 3], "dim": 50}},
                    "10.0.0.3": {},
                },
            }
        )
        self.assertEqual(mix["version"], 2)
        self.assertEqual(mix["tracks"]["10.0.0.2"]["clip"], "Legacy")
        self.assertIsNone(mix["tracks"]["10.0.0.3"]["clip"])
        self.assertEqual(mix["clip"], {"name": "Legacy", "native": False})


class ApplyMixTests(unittest.TestCase):
    def test_gain_halves_dimming_and_keeps_the_colour(self):
        rgb, dimming, silent = m.apply_mix(
            (200, 100, 50), 80, make_track(gain=0.5), make_group()
        )
        self.assertEqual(rgb, (200, 100, 50))
        self.assertEqual(dimming, 40)
        self.assertFalse(silent)

    def test_gain_never_drops_below_the_bulb_floor(self):
        _rgb, dimming, _silent = m.apply_mix(
            (10, 10, 10), 20, make_track(gain=0.1), make_group()
        )
        self.assertEqual(dimming, 10)

    def test_group_and_track_gain_multiply(self):
        _rgb, dimming, _silent = m.apply_mix(
            (10, 10, 10), 100, make_track(gain=0.5), make_group(gain=0.5)
        )
        self.assertEqual(dimming, 25)

    def test_master_gain_is_applied_after_track_and_group_gain(self):
        _rgb, dimming, silent = m.apply_mix(
            (10, 20, 30),
            100,
            make_track(gain=0.5),
            make_group(gain=0.5),
            {"gain": 0.5, "mute": False},
        )
        self.assertEqual(dimming, 12)
        self.assertFalse(silent)

    def test_master_mute_is_silent_without_changing_track_state(self):
        track = make_track(gain=0.5, hold={"rgb": [1, 2, 3], "dim": 80})
        before = dict(track)
        _rgb, dimming, silent = m.apply_mix(
            (10, 20, 30), 100, track, make_group(), {"gain": 0.5, "mute": True}
        )
        self.assertEqual(dimming, 20)
        self.assertTrue(silent)
        self.assertEqual(track, before)

    def test_hold_replaces_colour_and_dimming(self):
        rgb, dimming, silent = m.apply_mix(
            (0, 0, 0),
            20,
            make_track(hold={"rgb": [232, 163, 92], "dim": 62}),
            make_group(),
        )
        self.assertEqual(rgb, (232, 163, 92))
        self.assertEqual(dimming, 62)
        self.assertFalse(silent)

    def test_the_clip_label_is_inert_for_light_processing(self):
        track = {"hold": {"rgb": [1, 2, 3], "dim": 50}, "clip": "Cinema"}
        self.assertEqual(
            m.apply_mix((0, 0, 255), 100, track, {}),
            ((1, 2, 3), 50, False),
        )

    def test_hold_still_passes_through_the_bus_gain(self):
        _rgb, dimming, _silent = m.apply_mix(
            (0, 0, 0),
            100,
            make_track(hold={"rgb": [10, 20, 30], "dim": 80}, gain=0.5),
            make_group(),
        )
        self.assertEqual(dimming, 40)

    def test_hold_off_is_silent(self):
        _rgb, _dimming, silent = m.apply_mix(
            (1, 2, 3), 50, make_track(hold={"off": True}), make_group()
        )
        self.assertTrue(silent)

    def test_saturation_and_hue_reach_the_colour(self):
        plain = (200, 50, 50)
        grey, _dimming, _silent = m.apply_mix(
            plain, 100, make_track(), make_group(sat=0.0)
        )
        self.assertEqual(grey[0], grey[1])
        self.assertEqual(grey[1], grey[2])
        shifted, _dimming, _silent = m.apply_mix(
            plain, 100, make_track(hue=120), make_group()
        )
        self.assertNotEqual(shifted, plain)

    def test_track_solo_silences_the_other_tracks(self):
        tracks = {
            "10.0.0.2": make_track(group="Desk", solo=True),
            "10.0.0.3": make_track(group="Living"),
        }
        groups = {"Desk": make_group(), "Living": make_group()}
        self.assertFalse(
            m.mix_silenced(tracks["10.0.0.2"], groups["Desk"], tracks, groups)
        )
        self.assertTrue(
            m.mix_silenced(tracks["10.0.0.3"], groups["Living"], tracks, groups)
        )

    def test_group_solo_silences_the_other_groups(self):
        tracks = {"a": make_track(group="Desk"), "b": make_track(group="Living")}
        groups = {"Desk": make_group(solo=True), "Living": make_group()}
        self.assertFalse(m.mix_silenced(tracks["a"], groups["Desk"], tracks, groups))
        self.assertTrue(m.mix_silenced(tracks["b"], groups["Living"], tracks, groups))

    def test_mute_silences_only_its_own_lamp(self):
        tracks = {"a": make_track(mute=True), "b": make_track()}
        groups = {"Desk": make_group()}
        self.assertTrue(m.mix_silenced(tracks["a"], groups["Desk"], tracks, groups))
        self.assertFalse(m.mix_silenced(tracks["b"], groups["Desk"], tracks, groups))

    def test_missing_entries_are_identity(self):
        rgb, dimming, silent = m.apply_mix((12, 34, 56), 77, None, None)
        self.assertEqual(rgb, (12, 34, 56))
        self.assertEqual(dimming, 77)
        self.assertFalse(silent)


class FakeSender:
    def __init__(self):
        self.calls = []

    def set_power(self, ip, on):
        self.calls.append(("power", ip, on))

    def forget(self, ip):
        self.calls.append(("forget", ip))

    def set_color(self, ip, rgb, dimming):
        self.calls.append(("color", ip, rgb, dimming))


class MixOutputTests(unittest.TestCase):
    def test_mute_sends_one_power_off_and_then_goes_quiet(self):
        sender = FakeSender()
        out = m.MixOutput(sender)
        track = make_track(mute=True)
        tracks = {"10.0.0.2": track}
        self.assertFalse(out.send("10.0.0.2", (1, 2, 3), 50, track, None, tracks, {}))
        self.assertEqual(sender.calls, [("power", "10.0.0.2", False)])
        self.assertFalse(out.send("10.0.0.2", (1, 2, 3), 50, track, None, tracks, {}))
        self.assertEqual(len(sender.calls), 1)

    def test_unmute_forgets_and_resends_the_colour(self):
        sender = FakeSender()
        out = m.MixOutput(sender)
        muted = make_track(mute=True)
        out.send("10.0.0.2", (1, 2, 3), 50, muted, None, {"10.0.0.2": muted}, {})
        live = make_track()
        self.assertTrue(
            out.send("10.0.0.2", (9, 8, 7), 60, live, None, {"10.0.0.2": live}, {})
        )
        self.assertEqual(
            sender.calls[-2:],
            [("forget", "10.0.0.2"), ("color", "10.0.0.2", (9, 8, 7), 60)],
        )

    def test_master_unmute_resends_every_lamp(self):
        sender = FakeSender()
        out = m.MixOutput(sender)
        track = make_track()
        tracks = {"10.0.0.2": track}
        muted_master = {"gain": 1.0, "mute": True}
        self.assertFalse(
            out.send(
                "10.0.0.2", (1, 2, 3), 50, track, None, tracks, {}, muted_master
            )
        )
        self.assertTrue(
            out.send(
                "10.0.0.2",
                (1, 2, 3),
                50,
                track,
                None,
                tracks,
                {},
                {"gain": 1.0, "mute": False},
            )
        )
        self.assertEqual(
            sender.calls[-2:],
            [("forget", "10.0.0.2"), ("color", "10.0.0.2", (1, 2, 3), 50)],
        )

    def test_a_held_off_lamp_comes_back_when_the_hold_is_released(self):
        sender = FakeSender()
        out = m.MixOutput(sender)
        held = make_track(hold={"off": True})
        out.send("10.0.0.2", (1, 2, 3), 50, held, None, {"10.0.0.2": held}, {})
        self.assertEqual(sender.calls, [("power", "10.0.0.2", False)])
        released = make_track()
        out.send("10.0.0.2", (1, 2, 3), 50, released, None, {"10.0.0.2": released}, {})
        self.assertEqual(sender.calls[-1], ("color", "10.0.0.2", (1, 2, 3), 50))

    def test_group_solo_keeps_only_that_group_lit(self):
        sender = FakeSender()
        out = m.MixOutput(sender)
        tracks = {"a": make_track(group="Desk"), "b": make_track(group="Living")}
        groups = {"Desk": make_group(solo=True), "Living": make_group()}
        out.send("a", (1, 2, 3), 50, tracks["a"], groups["Desk"], tracks, groups)
        out.send("b", (4, 5, 6), 50, tracks["b"], groups["Living"], tracks, groups)
        self.assertEqual(
            sender.calls,
            [("color", "a", (1, 2, 3), 50), ("power", "b", False)],
        )

    def test_track_solo_goes_quiet_and_resends_when_released(self):
        sender = FakeSender()
        out = m.MixOutput(sender)
        solo = make_track(solo=True)
        other = make_track()
        tracks = {"a": solo, "b": other}
        out.send("a", (1, 2, 3), 50, solo, None, tracks, {})
        out.send("b", (4, 5, 6), 50, other, None, tracks, {})
        self.assertEqual(
            sender.calls,
            [("color", "a", (1, 2, 3), 50), ("power", "b", False)],
        )
        tracks["a"] = make_track()
        out.send("b", (4, 5, 6), 50, other, None, tracks, {})
        self.assertEqual(
            sender.calls[-2:],
            [("forget", "b"), ("color", "b", (4, 5, 6), 50)],
        )


class MixBusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "mix.json"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, payload):
        self.path.write_text(json.dumps(payload), encoding="utf-8")

    def test_missing_file_is_identity(self):
        bus = m.MixBus(self.path)
        bus.refresh(0.0)
        self.assertEqual(bus.mix, m.empty_mix())

    def test_reads_a_valid_file(self):
        self.write({"tracks": {"10.0.0.2": {"gain": 0.5}}})
        bus = m.MixBus(self.path)
        bus.refresh(0.0)
        self.assertEqual(bus.mix["tracks"]["10.0.0.2"]["gain"], 0.5)

    def test_gain_from_disk_halves_the_next_frame(self):
        self.write({"tracks": {"10.0.0.2": {"gain": 0.5}}})
        bus = m.MixBus(self.path)
        bus.refresh(0.0)
        track = bus.mix["tracks"]["10.0.0.2"]
        group = bus.mix["groups"].get(track["group"])
        _rgb, dimming, _silent = m.apply_mix((10, 20, 30), 80, track, group)
        self.assertEqual(dimming, 40)

    def test_invalid_file_keeps_the_last_valid_mix(self):
        self.write({"tracks": {"10.0.0.2": {"gain": 0.5}}})
        bus = m.MixBus(self.path)
        bus.refresh(0.0)
        self.write({"tracks": {"10.0.0.2": {"gain": "loud"}}})
        with contextlib.redirect_stderr(io.StringIO()) as err:
            bus.refresh(10.0)
        self.assertEqual(bus.mix["tracks"]["10.0.0.2"]["gain"], 0.5)
        self.assertIn("keeping the last valid mix", err.getvalue())

    def test_invalid_file_at_start_is_identity(self):
        self.write({"tracks": {"10.0.0.2": {"gain": "loud"}}})
        bus = m.MixBus(self.path)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            bus.refresh(0.0)
        self.assertEqual(bus.mix, m.empty_mix())
        self.assertIn("using the source colours", err.getvalue())

    def test_half_written_file_is_never_applied(self):
        self.write({"tracks": {"10.0.0.2": {"gain": 0.5}}})
        bus = m.MixBus(self.path)
        bus.refresh(0.0)
        self.path.write_text(
            '{"tracks": {"10.0.0.2": {"gain": 0.2}', encoding="utf-8"
        )
        with contextlib.redirect_stderr(io.StringIO()):
            bus.refresh(10.0)
        self.assertEqual(bus.mix["tracks"]["10.0.0.2"]["gain"], 0.5)

    def test_removed_file_returns_to_identity(self):
        self.write({"tracks": {"10.0.0.2": {"gain": 0.5}}})
        bus = m.MixBus(self.path)
        bus.refresh(0.0)
        self.path.unlink()
        with contextlib.redirect_stderr(io.StringIO()) as err:
            bus.refresh(10.0)
        self.assertEqual(bus.mix, m.empty_mix())
        self.assertIn("back to the source colours", err.getvalue())

    def test_refresh_is_throttled(self):
        self.write({"tracks": {"10.0.0.2": {"gain": 0.5}}})
        bus = m.MixBus(self.path)
        bus.refresh(0.0)
        self.write({"tracks": {"10.0.0.2": {"gain": 0.25}}})
        bus.refresh(m.MIX_REFRESH / 2)
        self.assertEqual(bus.mix["tracks"]["10.0.0.2"]["gain"], 0.5)
        bus.refresh(m.MIX_REFRESH + 0.01)
        self.assertEqual(bus.mix["tracks"]["10.0.0.2"]["gain"], 0.25)


if __name__ == "__main__":
    unittest.main()
