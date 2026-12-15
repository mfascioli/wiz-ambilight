"""Unit tests for the parts that do not need bulbs or a running mpv."""

import contextlib
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mpv_ambilight as m  # noqa: E402


class ColorTests(unittest.TestCase):
    def test_clamp8(self):
        self.assertEqual(m.clamp8(-10), 0)
        self.assertEqual(m.clamp8(12.6), 13)
        self.assertEqual(m.clamp8(999), 255)

    def test_adjust_color_identity(self):
        self.assertEqual(m.adjust_color((10, 20, 30), 1.0, 1.0), (10, 20, 30))

    def test_adjust_color_saturation(self):
        rgb = m.adjust_color((200, 100, 100), 1.5, 1.0)
        self.assertGreater(rgb[0], rgb[1])
        self.assertGreaterEqual(rgb[0], 200)

    def test_adjust_color_gamma_brightens(self):
        normal = m.adjust_color((100, 100, 100), 1.0, 1.0)
        bright = m.adjust_color((100, 100, 100), 1.0, 2.2)
        self.assertGreater(bright[0], normal[0])

    def test_adjust_color_keeps_channels_in_range(self):
        for rgb in [(0, 0, 0), (255, 255, 255), (255, 0, 128)]:
            result = m.adjust_color(rgb, 4.0, 3.0)
            self.assertTrue(all(0 <= channel <= 255 for channel in result))

    def test_rgb_to_hex(self):
        self.assertEqual(m.rgb_to_hex((255, 136, 0)), "#ff8800")
        self.assertEqual(m.rgb_to_hex((-5, 12.6, 999)), "#000dff")

    def test_hex_to_rgb(self):
        self.assertEqual(m.hex_to_rgb("#ff8800"), (255, 136, 0))
        self.assertEqual(m.hex_to_rgb("00FF7f"), (0, 255, 127))
        self.assertEqual(m.hex_to_rgb("#f80"), (255, 136, 0))

    def test_hex_to_rgb_rejects_bad_values(self):
        for value in ("", "#12345", "#gggggg", "#1234567", None):
            with self.assertRaises(ValueError):
                m.hex_to_rgb(value)


class LayoutTests(unittest.TestCase):
    def test_auto_layouts(self):
        self.assertEqual(m.zones_for_layout("auto", 1), ["all"])
        self.assertEqual(m.zones_for_layout("auto", 2), ["left", "right"])
        self.assertEqual(m.zones_for_layout("auto", 3), ["t1", "t2", "t3"])
        self.assertEqual(
            m.zones_for_layout("auto", 4), ["left", "right", "top", "bottom"]
        )

    def test_two_bulbs_use_outer_thirds(self):
        self.assertEqual(m.zones_for_layout("thirds", 2), ["t1", "t3"])

    def test_more_bulbs_than_zones_cycles(self):
        self.assertEqual(
            m.zones_for_layout("left-right", 3), ["left", "right", "left"]
        )

    def test_explicit_layouts(self):
        self.assertEqual(m.zones_for_layout("all", 2), ["all", "all"])
        self.assertEqual(m.zones_for_layout("top-bottom", 2), ["top", "bottom"])

    def test_zone_color_falls_back_to_all(self):
        zones = {"all": (11, 22, 33)}
        self.assertEqual(m.zone_color(zones, "left"), (11, 22, 33))

    def test_zone_color_thirds(self):
        zones = {"all": (0, 0, 0), "thirds": [(1, 2, 3), (4, 5, 6), (7, 8, 9)]}
        self.assertEqual(m.zone_color(zones, "t2"), (4, 5, 6))
        self.assertEqual(m.zone_color(zones, "t9"), (0, 0, 0))


class ParsingTests(unittest.TestCase):
    def test_parse_lights_deduplicates_and_trims(self):
        self.assertEqual(
            m.parse_lights(" 192.168.1.5, 192.168.1.7,192.168.1.5 "),
            ["192.168.1.5", "192.168.1.7"],
        )

    def test_parse_lights_accepts_spaces(self):
        self.assertEqual(
            m.parse_lights("192.168.1.5 192.168.1.7"),
            ["192.168.1.5", "192.168.1.7"],
        )


class SamplingTests(unittest.TestCase):
    def args(self, **overrides):
        base = {
            "sampling": "auto",
            "sample_grid": None,
            "sample_block": None,
            "capture": None,
            "fps": 20.0,
        }
        base.update(overrides)
        return SimpleNamespace(**base)

    def test_auto_leaves_resolution_only_sentinels(self):
        args = m.resolve_sampling(self.args())
        self.assertEqual(args.sample_grid, 0)
        self.assertEqual(args.sample_block, 0)
        self.assertEqual(args.capture, "scaled")
        self.assertEqual(args.fps, 20.0)

    def test_profiles_trade_detail_for_fps(self):
        lean = m.resolve_sampling(self.args(sampling="lean"))
        self.assertEqual((lean.sample_grid, lean.sample_block), (48, 1))
        self.assertEqual(lean.capture, "scaled")
        self.assertEqual(lean.fps, 10.0)

        balanced = m.resolve_sampling(self.args(sampling="balanced"))
        self.assertEqual((balanced.sample_grid, balanced.sample_block), (80, 2))
        self.assertEqual(balanced.capture, "scaled")
        self.assertEqual(balanced.fps, 15.0)

        quality = m.resolve_sampling(self.args(sampling="quality"))
        self.assertEqual((quality.sample_grid, quality.sample_block), (120, 3))
        self.assertEqual(quality.capture, "video")
        self.assertEqual(quality.fps, 20.0)

    def test_explicit_flags_beat_the_profile(self):
        args = m.resolve_sampling(
            self.args(sampling="balanced", fps=24.0, capture="source"),
            {"fps": True, "capture": True},
        )
        self.assertEqual(args.fps, 24.0)
        self.assertEqual(args.capture, "video")
        self.assertEqual(args.sample_grid, 80)

    def test_manual_uses_the_knobs(self):
        args = m.resolve_sampling(
            self.args(
                sampling="manual",
                sample_grid=96,
                sample_block=2,
                capture="source",
                fps=12.0,
            )
        )
        self.assertEqual(args.sample_grid, 96)
        self.assertEqual(args.sample_block, 2)
        self.assertEqual(args.capture, "video")
        self.assertEqual(args.fps, 12.0)

    def test_manual_defaults_and_clamps(self):
        args = m.resolve_sampling(self.args(sampling="manual"))
        self.assertEqual((args.sample_grid, args.sample_block), (80, 1))
        self.assertEqual(args.capture, "scaled")
        clamped = m.resolve_sampling(
            self.args(
                sampling="manual",
                sample_grid=999,
                sample_block=99,
                capture="auto",
            )
        )
        self.assertEqual(clamped.sample_grid, 240)
        self.assertEqual(clamped.sample_block, 4)
        self.assertEqual(clamped.capture, "scaled")


class SenderCounterTests(unittest.TestCase):
    def test_real_datagrams_are_counted(self):
        sent = []

        class FakeSocket:
            def setsockopt(self, *_args):
                pass

            def sendto(self, payload, address):
                sent.append((payload, address))

            def close(self):
                pass

        with mock.patch.object(m.socket, "socket", return_value=FakeSocket()):
            sender = m.WizSender()
            sender.set_color("10.0.0.1", (1, 2, 3), 50)
            self.assertEqual(sender.packets_sent, 1)
            self.assertEqual(sender.bytes_sent, len(sent[0][0]))

            # The refresh de-duplication must not inflate the network graph.
            sender.set_color("10.0.0.1", (1, 2, 3), 50)
            self.assertEqual(sender.packets_sent, 1)

            sender.set_color("10.0.0.1", (4, 5, 6), 50)
            self.assertEqual(sender.packets_sent, 2)
            self.assertGreater(sender.bytes_sent, len(sent[0][0]))
            sender.close()

    def test_dry_run_counts_nothing(self):
        sender = m.WizSender(dry_run=True)
        with contextlib.redirect_stdout(io.StringIO()):
            sender.set_color("10.0.0.1", (1, 2, 3), 50)
        self.assertEqual(sender.packets_sent, 0)
        self.assertEqual(sender.bytes_sent, 0)


class WhiteLedTests(unittest.TestCase):
    def test_mapping_moves_the_grey_part_to_both_white_leds(self):
        params = m.white_led_params({"r": 255, "g": 128, "b": 128, "dimming": 60})
        self.assertEqual(
            (params["r"], params["g"], params["b"], params["c"], params["w"]),
            (127, 0, 0, 128, 128),
        )
        self.assertEqual(params["dimming"], 60)

    def test_white_and_grey_become_only_white_leds(self):
        params = m.white_led_params({"r": 200, "g": 200, "b": 200})
        self.assertEqual(
            (params["r"], params["g"], params["b"], params["c"], params["w"]),
            (0, 0, 0, 200, 200),
        )

    def test_params_without_rgb_are_untouched(self):
        params = m.white_led_params({"temp": 3000, "dimming": 40})
        self.assertEqual(params, {"temp": 3000, "dimming": 40})

    def test_pilot_rgb_folds_the_white_leds_back(self):
        self.assertEqual(
            m.pilot_rgb({"r": 127, "g": 0, "b": 0, "c": 128, "w": 128}),
            (255, 128, 128),
        )
        self.assertEqual(m.pilot_rgb({"r": 0, "g": 0, "b": 0}), (0, 0, 0))
        self.assertIsNone(m.pilot_rgb({"temp": 3000}))

    def test_sender_sends_c_and_w_when_enabled(self):
        sent = []

        class FakeSocket:
            def setsockopt(self, *_args):
                pass

            def sendto(self, payload, address):
                sent.append(json.loads(payload))

            def close(self):
                pass

        with mock.patch.object(m.socket, "socket", return_value=FakeSocket()):
            sender = m.WizSender(white_leds=True)
            sender.set_color("10.0.0.1", (255, 128, 128), 60)
            sender.set_pilot("10.0.0.1", {"r": 10, "g": 20, "b": 30, "dimming": 40})
            sender.close()

        first, second = sent
        self.assertEqual(
            (first["params"]["r"], first["params"]["c"], first["params"]["w"]),
            (127, 128, 128),
        )
        self.assertEqual(
            (second["params"]["r"], second["params"]["c"], second["params"]["w"]),
            (0, 10, 10),
        )


class SendCommandTests(unittest.TestCase):
    def test_collects_the_reply_from_a_bulb(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

        def responder():
            data, addr = sock.recvfrom(4096)
            message = json.loads(data)
            sock.sendto(
                json.dumps(
                    {
                        "id": message["id"],
                        "method": message["method"],
                        "result": {"success": True},
                    }
                ).encode(),
                addr,
            )

        thread = threading.Thread(target=responder, daemon=True)
        thread.start()
        try:
            replies = m.send_commands(
                [("127.0.0.1", "setPilot", {"r": 1, "g": 2, "b": 3})],
                timeout=1.0,
                port=port,
            )
        finally:
            sock.close()
        self.assertIn("127.0.0.1", replies)
        self.assertTrue(replies["127.0.0.1"]["success"])

    def test_reports_nothing_when_the_bulb_is_silent(self):
        replies = m.send_commands(
            [("127.0.0.1", "setPilot", {"r": 1})], timeout=0.15, port=9
        )
        self.assertEqual(replies, {})

    def test_windows_udp_reset_counts_as_no_reply_not_an_error(self):
        # Windows raises ConnectionResetError (WinError 10054) from
        # recvfrom when an ICMP port-unreachable comes back. It must be
        # treated like a missing reply and collection must continue.
        reply = json.dumps({"id": 1, "result": {"success": True}}).encode()

        class FakeSocket:
            def __init__(self):
                self.calls = 0

            def settimeout(self, _value):
                pass

            def sendto(self, _data, _addr):
                pass

            def recvfrom(self, _size):
                self.calls += 1
                if self.calls == 1:
                    raise ConnectionResetError(10054, "connection reset")
                if self.calls == 2:
                    return reply, ("127.0.0.1", 38899)
                raise socket.timeout()

            def close(self):
                pass

        with mock.patch.object(m.socket, "socket", return_value=FakeSocket()):
            replies = m.send_commands(
                [("127.0.0.1", "setPilot", {"r": 1})], timeout=0.5
            )
        self.assertEqual(replies, {"127.0.0.1": {"success": True}})


class DiagnoseTests(unittest.TestCase):
    def _responder(self, sock):
        while True:
            try:
                data, addr = sock.recvfrom(4096)
            except OSError:
                return
            try:
                message = json.loads(data)
            except ValueError:
                continue
            sock.sendto(
                json.dumps(
                    {
                        "id": message.get("id", 1),
                        "method": "getPilot",
                        "result": {"state": True},
                    }
                ).encode(),
                addr,
            )

    def test_measures_replies_and_latency_from_a_real_responder(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        thread = threading.Thread(
            target=self._responder, args=(sock,), daemon=True
        )
        thread.start()
        try:
            report = m.diagnose_lights(
                ["127.0.0.1"], count=3, timeout=1.0, port=port
            )
        finally:
            sock.close()
        (row,) = report
        self.assertEqual(row["sent"], 3)
        self.assertEqual(row["replies"], 3)
        self.assertEqual(row["drops"], 0)
        self.assertEqual(row["loss_pct"], 0.0)
        self.assertIsNotNone(row["avg_ms"])
        self.assertGreaterEqual(row["avg_ms"], 0)
        self.assertLessEqual(row["min_ms"], row["avg_ms"])
        self.assertLessEqual(row["avg_ms"], row["max_ms"])

    def test_silent_bulb_reports_every_probe_as_a_drop(self):
        report = m.diagnose_lights(
            ["127.0.0.1"], count=3, timeout=0.15, port=9
        )
        (row,) = report
        self.assertEqual(row["replies"], 0)
        self.assertEqual(row["drops"], 3)
        self.assertEqual(row["loss_pct"], 100.0)
        self.assertIsNone(row["avg_ms"])

    def test_reset_counts_as_a_drop_and_diagnosis_continues(self):
        reply = json.dumps(
            {"id": 1, "method": "getPilot", "result": {"state": True}}
        ).encode()

        class FakeSocket:
            def __init__(self):
                self.receives = 0

            def settimeout(self, _value):
                pass

            def sendto(self, _data, _addr):
                pass

            def recvfrom(self, _size):
                self.receives += 1
                if self.receives == 1:
                    raise ConnectionResetError(10054, "reset")
                return reply, ("127.0.0.1", 38899)

            def close(self):
                pass

        with mock.patch.object(m.socket, "socket", return_value=FakeSocket()):
            report = m.diagnose_lights(["127.0.0.1"], count=2, timeout=0.5)
        (row,) = report
        self.assertEqual(row["replies"], 1)
        self.assertEqual(row["drops"], 1)


class GroupDynamicsTests(unittest.TestCase):
    """Stage 6.1: per-group Dynamics resolved inside one global Reaction."""

    def dyn(self, **overrides):
        # The persistence contract is complete-object-or-absent: tests
        # always hand the engine complete sets, like the normalizer does.
        value = {
            "threshold": -18.0,
            "attack": 1.0,
            "release": 55.0,
            "punch": 3.0,
            "auto": "off",
            "enabled": True,
        }
        value.update(overrides)
        return value

    def update(self, reaction, now, audio=None, lights=("a", "b")):
        raw = {}
        state = {}
        if audio is not None:
            state["audio"] = audio
        reaction.update(now, state, raw, list(lights), ["all"] * len(lights))
        return raw

    def test_two_groups_get_different_levels_for_identical_input(self):
        reaction = m.Reaction("vu", 1.0, 0.45)
        reaction.set_group_dynamics(
            {
                "a": self.dyn(threshold=-36.0, punch=1.0),
                "b": self.dyn(threshold=-6.0, punch=4.0),
            }
        )
        self.update(
            reaction,
            100.0,
            audio={"rms": -12.0, "bands": [-12.0] * 5},
        )
        # Same detected bands: group A's wide-open gate drives hard,
        # group B's gate sits above the signal and stays dark.
        self.assertGreater(reaction.levels["a"], 0.7)
        self.assertEqual(reaction.levels["b"], 0.0)

    def test_group_without_dyn_matches_global_only_reaction(self):
        plain = m.Reaction("vu", 1.0, 0.45)
        mapped = m.Reaction("vu", 1.0, 0.45)
        mapped.set_group_dynamics({"a": None, "b": None})
        audio = {"rms": -14.0, "bands": [-8.0, -20.0, -30.0, -12.0, -40.0]}
        self.update(plain, 100.0, audio=audio)
        self.update(mapped, 100.0, audio=audio)
        self.assertEqual(mapped.levels, plain.levels)
        self.assertEqual(
            mapped.dimming("a", 100, 100.05, 0.05),
            plain.dimming("a", 100, 100.05, 0.05),
        )

    def test_changing_one_group_does_not_affect_the_other(self):
        reaction = m.Reaction("vu", 1.0, 0.45)
        audio = {"rms": -12.0, "bands": [-12.0] * 5}
        reaction.set_group_dynamics(
            {"a": self.dyn(threshold=-36.0, punch=1.0), "b": None}
        )
        self.update(reaction, 100.0, audio=audio)
        level_b_before = reaction.levels["b"]
        reaction.set_group_dynamics(
            {"a": self.dyn(threshold=-30.0, punch=4.0), "b": None}
        )
        self.update(reaction, 100.05, audio=audio)
        self.assertEqual(reaction.levels["b"], level_b_before)

    def test_ungrouped_light_keeps_global_behaviour(self):
        reaction = m.Reaction("vu", 1.0, 0.45)
        plain = m.Reaction("vu", 1.0, 0.45)
        audio = {"rms": -12.0, "bands": [-12.0] * 5}
        reaction.set_group_dynamics({"a": self.dyn(enabled=False)})
        self.update(reaction, 100.0, audio=audio)
        self.update(plain, 100.0, audio=audio)
        # b has no override: identical level to the global-only engine,
        # while a follows the direct (uncompressed) curve instead.
        self.assertEqual(reaction.levels["b"], plain.levels["b"])
        self.assertNotEqual(reaction.levels["a"], plain.levels["a"])

    def test_membership_change_keeps_per_ip_envelope_state(self):
        reaction = m.Reaction("vu", 1.0, 0.45)
        reaction.set_group_dynamics({"a": self.dyn(threshold=-36.0, punch=1.0)})
        self.update(
            reaction,
            100.0,
            audio={"rms": -8.0, "bands": [-8.0] * 5},
            lights=("a",),
        )
        reaction.dimming("a", 100, 100.0, 0.05)
        envelope_before = reaction.vu_env["a"]
        # The lamp moves to a group with no override (or another group):
        # resolution changes next update, envelope history does not reset.
        reaction.set_group_dynamics({"a": None})
        self.assertIn("a", reaction.vu_env)
        self.assertEqual(reaction.vu_env["a"], envelope_before)
        resolved = reaction._dynamics_for("a")
        self.assertEqual(resolved["threshold"], reaction.audio_threshold)

    def test_runtime_update_reuses_the_same_reaction_instance(self):
        reaction = m.Reaction("vu", 1.0, 0.45)
        self.update(
            reaction,
            100.0,
            audio={"rms": -10.0, "bands": [-10.0] * 5},
            lights=("a",),
        )
        band_db_before = list(reaction.band_db)
        reaction.set_group_dynamics({"a": self.dyn(release=1000.0, attack=10.0)})
        resolved = reaction._dynamics_for("a")
        self.assertEqual(resolved["release"], 1.0)  # stored ms, used seconds
        self.assertEqual(resolved["attack"], 0.01)
        self.assertEqual(reaction.band_db, band_db_before)

    def test_group_dynamics_map_resolves_from_a_mix_snapshot(self):
        mix = m.normalize_mix(
            {
                "tracks": {
                    "10.0.0.1": {"group": "Living"},
                    "10.0.0.2": {"group": "Bedroom"},
                    "10.0.0.3": {},
                },
                "groups": {
                    "Living": {"gain": 0.8, "dyn": self.dyn(threshold=-30.0)},
                    "Bedroom": {"gain": 1.2},
                },
            }
        )
        resolved = m.group_dynamics_map(mix, ["10.0.0.1", "10.0.0.2", "10.0.0.3"])
        self.assertEqual(resolved["10.0.0.1"], self.dyn(threshold=-30.0))
        self.assertIsNone(resolved["10.0.0.2"])
        self.assertIsNone(resolved["10.0.0.3"])

    def test_one_generation_drives_levels_and_envelope_together(self):
        # The coherent-generation contract: one set_group_dynamics call
        # (installed immediately before each valid reaction.update())
        # governs both the level shaping in update() and the envelope
        # in dimming() during that same processing cycle.
        reaction = m.Reaction("vu", 1.0, 0.45)
        audio = {"rms": -12.0, "bands": [-12.0] * 5}
        reaction.set_group_dynamics(
            {"a": self.dyn(threshold=-36.0, punch=1.0)}
        )
        self.update(reaction, 100.0, audio=audio, lights=("a",))
        self.assertGreater(reaction.levels["a"], 0.7)
        reaction.dimming("a", 100, 100.0, 0.05)
        self.assertIn("a", reaction.vu_env)
        # Live move to a group whose gate sits above the signal: the
        # very next cycle must shape levels with the new generation
        # (level collapses to zero) while the envelope state survives.
        reaction.set_group_dynamics(
            {"a": self.dyn(threshold=-6.0, punch=4.0, release=1000.0)}
        )
        self.update(reaction, 100.05, audio=audio, lights=("a",))
        self.assertEqual(reaction.levels["a"], 0.0)
        self.assertIn("a", reaction.vu_env)
        resolved = reaction._dynamics_for("a")
        self.assertEqual(resolved["threshold"], -6.0)
        self.assertEqual(resolved["release"], 1.0)

    def test_generation_only_changes_with_a_processed_frame(self):
        # The run_sync contract, step by step: a bus change alone does
        # not reconfigure dimming; the new generation installs with the
        # next valid frame, together with the levels it shapes.
        reaction = m.Reaction("vu", 1.0, 0.45)
        audio = {"rms": -12.0, "bands": [-12.0] * 5}
        gen_a = self.dyn(threshold=-36.0, punch=1.0)
        gen_b = self.dyn(threshold=-6.0, punch=4.0, release=1000.0)
        # 1-2. Frame processed under generation A.
        reaction.set_group_dynamics({"a": gen_a})
        self.update(reaction, 100.0, audio=audio, lights=("a",))
        self.assertGreater(reaction.levels["a"], 0.7)
        reaction.dimming("a", 100, 100.0, 0.05)
        self.assertIn("a", reaction.vu_env)
        # 3-4. No new frame: even if the bus snapshot already carries B,
        # nothing installs it, so dimming still resolves generation A —
        # the same generation that produced the stored levels.
        self.assertEqual(reaction._dynamics_for("a")["threshold"], -36.0)
        # 5-6. Next valid frame installs B: levels and envelope agree.
        reaction.set_group_dynamics({"a": gen_b})
        self.update(reaction, 100.1, audio=audio, lights=("a",))
        self.assertEqual(reaction.levels["a"], 0.0)
        resolved = reaction._dynamics_for("a")
        self.assertEqual(resolved["threshold"], -6.0)
        self.assertEqual(resolved["release"], 1.0)
        # 7. Envelope history survives the transition.
        self.assertIn("a", reaction.vu_env)

    def test_run_sync_installs_the_generation_with_the_frame(self):
        source = Path(m.__file__).read_text(encoding="utf-8")
        segment = source[source.index("def run_sync"):source.index("def build_mpv_command")]
        self.assertEqual(segment.count("bus.refresh(now)"), 1)
        self.assertEqual(segment.count("reaction.set_group_dynamics("), 1)
        refresh_at = segment.index("bus.refresh(now)")
        gate_at = segment.index("if has_zones or has_audio:")
        install_at = segment.index("reaction.set_group_dynamics")
        update_at = segment.index("reaction.update(")
        self.assertLess(refresh_at, gate_at)
        self.assertLess(gate_at, install_at)
        self.assertLess(install_at, update_at)


class BandKeyTests(unittest.TestCase):
    """Stage 6.2: canonical band identity for per-group gains (Tier P)."""

    def test_key_format_is_canonical_two_decimal(self):
        band = {"freq": 247.0, "type": "bell", "slope": 24, "q": 1.4}
        self.assertEqual(m.band_key(band), "f247.00|bell|24|1.40")

    def test_key_is_stable_across_normalization_and_reorder(self):
        raw = [
            {"freq": 1000, "type": "bell", "gain": 1, "q": 1.4, "slope": 24},
            {"freq": 247, "type": "bell", "gain": -2, "q": 0.9, "slope": 12},
            {"freq": 60, "type": "lowpass", "gain": 0, "q": 1.1, "slope": 48},
        ]
        plan = m.normalize_eq_bands(raw, 3)
        again = m.normalize_eq_bands(plan, 3)
        self.assertEqual(
            [m.band_key(band) for band in plan],
            [m.band_key(band) for band in again],
        )
        reversed_plan = m.normalize_eq_bands(list(reversed(raw)), 3)
        self.assertEqual(
            {m.band_key(band) for band in plan},
            {m.band_key(band) for band in reversed_plan},
        )

    def test_identical_geometry_shares_a_key(self):
        first = {"freq": 500.0, "type": "bell", "slope": 24, "q": 1.4, "gain": 3.0}
        second = {"freq": 500.0, "type": "bell", "slope": 24, "q": 1.4, "gain": -9.0}
        self.assertEqual(m.band_key(first), m.band_key(second))


class GroupEqTests(unittest.TestCase):
    """Stage 6.2 (Tier P): per-group gains over one shared global bank."""

    def eqov(self, scale=100.0, gains=None):
        return {"scale": float(scale), "gains": dict(gains or {})}

    def update(self, reaction, now, audio=None, lights=("a", "b")):
        raw = {}
        state = {}
        if audio is not None:
            state["audio"] = audio
        reaction.update(now, state, raw, list(lights), ["all"] * len(lights))
        return raw

    def test_two_groups_get_different_levels_for_identical_input(self):
        reaction = m.Reaction("vu", 1.0, 0.45)
        keys = [m.band_key(band) for band in reaction.eq]
        reaction.set_group_eq(
            {
                "a": self.eqov(gains={keys[0]: 18.0}),
                "b": self.eqov(gains={keys[4]: -18.0}),
            }
        )
        self.update(
            reaction,
            100.0,
            audio={"rms": -12.0, "bands": [-12.0] * 5},
        )
        # Same measured bands: group A's boosted band drives hard, group B's
        # cut band falls under the gate and stays dark.
        self.assertGreater(reaction.levels["a"], 0.5)
        self.assertEqual(reaction.levels["b"], 0.0)

    def test_group_without_eq_matches_global_only_reaction(self):
        plain = m.Reaction("vu", 1.0, 0.45)
        mapped = m.Reaction("vu", 1.0, 0.45)
        mapped.set_group_eq({"a": None, "b": None})
        audio = {"rms": -14.0, "bands": [-8.0, -20.0, -30.0, -12.0, -40.0]}
        self.update(plain, 100.0, audio=audio)
        self.update(mapped, 100.0, audio=audio)
        self.assertEqual(mapped.levels, plain.levels)

    def test_changing_one_group_does_not_affect_the_other(self):
        reaction = m.Reaction("vu", 1.0, 0.45)
        keys = [m.band_key(band) for band in reaction.eq]
        audio = {"rms": -12.0, "bands": [-12.0] * 5}
        reaction.set_group_eq(
            {"a": self.eqov(gains={keys[0]: 18.0}), "b": None}
        )
        self.update(reaction, 100.0, audio=audio)
        level_b_before = reaction.levels["b"]
        reaction.set_group_eq(
            {"a": self.eqov(gains={keys[0]: -18.0}), "b": None}
        )
        self.update(reaction, 100.05, audio=audio)
        self.assertEqual(reaction.levels["b"], level_b_before)

    def test_ungrouped_light_keeps_global_behaviour(self):
        reaction = m.Reaction("vu", 1.0, 0.45)
        plain = m.Reaction("vu", 1.0, 0.45)
        keys = [m.band_key(band) for band in reaction.eq]
        audio = {"rms": -12.0, "bands": [-12.0] * 5}
        reaction.set_group_eq({"a": self.eqov(gains={keys[0]: 18.0})})
        self.update(reaction, 100.0, audio=audio)
        self.update(plain, 100.0, audio=audio)
        self.assertEqual(reaction.levels["b"], plain.levels["b"])
        self.assertNotEqual(reaction.levels["a"], plain.levels["a"])

    def test_dominant_band_uses_group_gains(self):
        # Lamp b has no assigned band (explicit plan: only band 0 is lamp 0),
        # so its colour follows the dominant band. Globally band 1 is
        # loudest; group B's gain on band 3 must move its dominant to band 3
        # without touching lamp a (assigned to band 0) or global detection.
        plan = []
        for index, freq in enumerate((100.0, 250.0, 600.0, 1500.0, 4000.0)):
            plan.append(
                {
                    "freq": freq,
                    "type": "bell",
                    "gain": 0.0,
                    "q": 1.4,
                    "slope": 24,
                    "lamp": 0 if index == 0 else -1,
                    "solo": False,
                    "enabled": True,
                }
            )
        # Values stay below the -6 dB ceiling so the drive curve does not
        # saturate both bands to 1.0 and tie the argmax.
        audio = {"rms": -12.0, "bands": [-30.0, -14.0, -30.0, -20.0, -30.0]}
        control = m.Reaction("vu", 1.0, 0.45, eq=plan)
        raw_control = self.update(control, 100.0, audio=audio)
        self.assertEqual(raw_control["b"], control.band_colors[1])

        reaction = m.Reaction("vu", 1.0, 0.45, eq=plan)
        key3 = m.band_key(reaction.eq[3])
        reaction.set_group_eq({"b": self.eqov(gains={key3: 18.0})})
        raw = self.update(reaction, 100.0, audio=audio)
        self.assertEqual(raw["b"], reaction.band_colors[3])
        self.assertEqual(raw["a"], raw_control["a"])

    def test_assigned_dominant_band_uses_group_gains(self):
        # Lamp a is assigned bands 0 and 3 (explicit plan). Globally band 0
        # is stronger; group A's gain on band 3 must flip which assigned
        # band colours lamp a, leaving lamp b and detection untouched.
        plan = []
        for index, freq in enumerate((100.0, 250.0, 600.0, 1500.0, 4000.0)):
            plan.append(
                {
                    "freq": freq,
                    "type": "bell",
                    "gain": 0.0,
                    "q": 1.4,
                    "slope": 24,
                    "lamp": 0 if index in (0, 3) else -1,
                    "solo": False,
                    "enabled": True,
                }
            )
        audio = {"rms": -12.0, "bands": [-14.0, -30.0, -30.0, -20.0, -30.0]}
        control = m.Reaction("vu", 1.0, 0.45, eq=plan)
        raw_control = self.update(control, 100.0, audio=audio)
        self.assertEqual(raw_control["a"], control.band_colors[0])

        reaction = m.Reaction("vu", 1.0, 0.45, eq=plan)
        key3 = m.band_key(reaction.eq[3])
        reaction.set_group_eq({"a": self.eqov(gains={key3: 18.0})})
        raw = self.update(reaction, 100.0, audio=audio)
        self.assertEqual(raw["a"], reaction.band_colors[3])
        self.assertEqual(raw["b"], raw_control["b"])
        self.assertEqual(reaction.band_db, control.band_db)

    def test_beat_transients_stay_global_under_group_eq(self):
        # Beat detection consumes the globally-shaped levels only: group EQ
        # gains must not create per-group baselines or transient histories.
        plain = m.Reaction("beat", 1.0, 0.45)
        grouped = m.Reaction("beat", 1.0, 0.45)
        keys = [m.band_key(band) for band in grouped.eq]
        grouped.set_group_eq(
            {
                "a": self.eqov(scale=200.0, gains={keys[0]: 18.0, keys[1]: -18.0}),
                "b": self.eqov(gains={keys[0]: -18.0, keys[1]: 18.0}),
            }
        )
        frames = [
            (100.0, {"rms": -24.0, "bands": [-30.0] * 5}),
            (100.1, {"rms": -10.0, "bands": [-8.0, -25.0, -25.0, -25.0, -25.0]}),
            (100.2, {"rms": -12.0, "bands": [-25.0, -9.0, -25.0, -25.0, -25.0]}),
            (100.3, {"rms": -22.0, "bands": [-28.0] * 5}),
        ]
        for now, audio in frames:
            self.update(plain, now, audio=audio)
            self.update(grouped, now, audio=audio)
            self.assertEqual(grouped.band_bases, plain.band_bases)
            self.assertEqual(grouped.band_at, plain.band_at)
            self.assertEqual(grouped.beat_base, plain.beat_base)
            self.assertEqual(grouped.beat_at, plain.beat_at)

    def test_api_thrust_stays_global_and_ignores_group_auto(self):
        # Thrust keys on the Reaction's global auto mode only. A group's
        # Dynamics auto (either direction) never alters EQ shaping, and the
        # no-override path keeps the pre-6.2 behaviour exactly.
        plan = [
            {
                "freq": 100.0,
                "type": "bell",
                "gain": 0.0,
                "q": 1.4,
                "slope": 24,
                "lamp": -1,
                "solo": False,
                "enabled": True,
            }
        ] + [
            {
                "freq": freq,
                "type": "bell",
                "gain": 0.0,
                "q": 1.4,
                "slope": 24,
                "lamp": -1,
                "solo": False,
                "enabled": True,
            }
            for freq in (250.0, 600.0, 1500.0, 4000.0)
        ]
        values = [-12.0] * 5
        peaks = [None] * 5

        api = m.Reaction("vu", 1.0, 0.45, auto="api", eq=plan)
        shaped, _ = api._shape_bands(values, peaks)
        self.assertEqual(shaped[0], -15.0)  # -3 dB thrust under 120 Hz
        # Group Dynamics auto=off must not remove the global thrust, with
        # or without a group EQ override resolved for the lamp.
        api.set_group_dynamics({"a": {"auto": "off"}})
        shaped, _ = api._shape_bands(
            values, peaks, override=self.eqov(gains={"f100.00|bell|24|1.40": 6.0})
        )
        self.assertEqual(shaped[0], -9.0)  # -12 + 6 gain - 3 thrust

        off = m.Reaction("vu", 1.0, 0.45, auto="off", eq=plan)
        off.set_group_dynamics({"a": {"auto": "api"}})
        shaped, _ = off._shape_bands(
            values, peaks, override=self.eqov(gains={"f100.00|bell|24|1.40": 6.0})
        )
        self.assertEqual(shaped[0], -6.0)  # gain only: no thrust

    def test_unassigned_overall_level_stays_global_under_group_eq(self):
        # Inherited Stage 6.2 limitation, pinned deliberately: a lamp with
        # no assigned band (single-bulb spread returns None; explicit plan
        # without a match behaves the same) and neither solo nor
        # active-band mode substituting a band level follows the global
        # overall level. Its dominant colour band still moves with the
        # group gains, but its brightness does not take the group curve.
        # Inventing an aggregation formula for the overall level is out of
        # Stage 6.2 scope; this test keeps the behaviour from reading as an
        # accidental omission later.
        plan = [
            {
                "freq": freq,
                "type": "bell",
                "gain": 0.0,
                "q": 1.4,
                "slope": 24,
                "lamp": -1,
                "solo": False,
                "enabled": True,
            }
            for freq in (100.0, 250.0, 600.0, 1500.0, 4000.0)
        ]
        audio = {"rms": -12.0, "bands": [-20.0, -16.0, -20.0, -20.0, -20.0]}
        plain = m.Reaction("vu", 1.0, 0.45, eq=plan)
        raw_plain = self.update(plain, 100.0, audio=audio, lights=("a",))
        self.assertEqual(raw_plain["a"], plain.band_colors[1])

        reaction = m.Reaction("vu", 1.0, 0.45, eq=plan)
        key3 = m.band_key(reaction.eq[3])
        reaction.set_group_eq({"a": self.eqov(gains={key3: 18.0})})
        raw = self.update(reaction, 100.0, audio=audio, lights=("a",))
        # Dominant colour follows the group curve...
        self.assertEqual(raw["a"], reaction.band_colors[3])
        # ...but the overall level is the same global drive.
        self.assertEqual(reaction.levels["a"], plain.levels["a"])

    def test_global_detection_is_unchanged_by_group_eq(self):
        audio = {"rms": -14.0, "bands": [-8.0, -20.0, -30.0, -12.0, -40.0]}
        plain = m.Reaction("vu", 1.0, 0.45, active_bands=True)
        grouped = m.Reaction("vu", 1.0, 0.45, active_bands=True)
        keys = [m.band_key(band) for band in grouped.eq]
        grouped.set_group_eq(
            {
                "a": self.eqov(scale=200.0, gains={keys[0]: 18.0, keys[3]: -18.0}),
                "b": self.eqov(gains={keys[1]: 12.0}),
            }
        )
        for now in (100.0, 100.05, 100.1):
            self.update(plain, now, audio=audio)
            self.update(grouped, now, audio=audio)
        self.assertEqual(grouped.band_db, plain.band_db)
        self.assertEqual(grouped.band_floor, plain.band_floor)
        self.assertEqual(grouped.band_active_until, plain.band_active_until)
        self.assertEqual(grouped.band_levels, plain.band_levels)

    def test_shape_bands_resolution_formula(self):
        # g_effective = g_base(group override else global) * scale_group/100;
        # thrust stays global (auto off here, so thrust is zero).
        reaction = m.Reaction("vu", 1.0, 0.45)
        reaction.eq[0]["gain"] = 6.0
        key0 = m.band_key(reaction.eq[0])
        values = [-12.0] * reaction.band_count
        peaks = [None] * reaction.band_count

        shaped, _ = reaction._shape_bands(values, peaks)
        self.assertEqual(shaped[0], -6.0)

        # Scale-only override: global gain at the group's scale.
        shaped, _ = reaction._shape_bands(
            values, peaks, override=self.eqov(scale=50.0)
        )
        self.assertEqual(shaped[0], -9.0)

        # Band override wins over the global gain, at the group's scale.
        shaped, _ = reaction._shape_bands(
            values,
            peaks,
            override=self.eqov(scale=50.0, gains={key0: -2.0}),
        )
        self.assertEqual(shaped[0], -13.0)

        # Orphan keys are ignored, never applied to a different band.
        shaped, _ = reaction._shape_bands(
            values,
            peaks,
            override=self.eqov(scale=50.0, gains={"f999.00|bell|24|1.40": 18.0}),
        )
        self.assertEqual(shaped[0], -9.0)

    def test_geometry_change_does_not_apply_old_gain(self):
        def plan(first_freq):
            bands = []
            for index, freq in enumerate((first_freq, 250.0, 600.0, 1500.0, 4000.0)):
                bands.append(
                    {
                        "freq": freq,
                        "type": "bell",
                        "gain": 0.0,
                        "q": 1.4,
                        "slope": 24,
                        "lamp": -1,
                        "solo": False,
                        "enabled": True,
                    }
                )
            return bands

        old_key = m.band_key(m.normalize_eq_bands(plan(100.0), 5)[0])
        override = self.eqov(gains={old_key: 18.0})
        retuned = m.Reaction("vu", 1.0, 0.45, eq=plan(120.0))
        values = [-12.0] * retuned.band_count
        peaks = [None] * retuned.band_count
        shaped, _ = retuned._shape_bands(values, peaks, override=override)
        # The retuned band is a new key: no entry, so the global gain (0)
        # applies. The stale +18 must not leak onto it.
        self.assertEqual(shaped[0], -12.0)

    def test_materialised_scale_is_independent_of_global(self):
        reaction = m.Reaction("vu", 1.0, 0.45)
        reaction.eq[0]["gain"] = 8.0
        values = [-12.0] * reaction.band_count
        peaks = [None] * reaction.band_count
        override = self.eqov(scale=25.0)

        grouped, _ = reaction._shape_bands(values, peaks, override=override)
        self.assertEqual(grouped[0], -10.0)
        # A later global scale change moves only inheriting lamps.
        reaction.eq_scale = 200.0
        plain, _ = reaction._shape_bands(values, peaks)
        grouped_after, _ = reaction._shape_bands(values, peaks, override=override)
        self.assertEqual(plain[0], 4.0)
        self.assertEqual(grouped_after[0], -10.0)

    def test_returning_to_inherit_restores_global_levels(self):
        reaction = m.Reaction("vu", 1.0, 0.45)
        plain = m.Reaction("vu", 1.0, 0.45)
        keys = [m.band_key(band) for band in reaction.eq]
        audio = {"rms": -12.0, "bands": [-12.0] * 5}
        reaction.set_group_eq({"a": self.eqov(gains={keys[0]: 18.0})})
        self.update(reaction, 100.0, audio=audio)
        self.assertNotEqual(reaction.levels["a"], plain.levels.get("a"))
        reaction.set_group_eq({"a": None})
        self.update(reaction, 100.05, audio=audio)
        self.update(plain, 100.05, audio=audio)
        self.assertEqual(reaction.levels["a"], plain.levels["a"])

    def test_runtime_update_reuses_the_same_reaction_instance(self):
        reaction = m.Reaction("vu", 1.0, 0.45)
        self.update(
            reaction,
            100.0,
            audio={"rms": -10.0, "bands": [-10.0] * 5},
            lights=("a",),
        )
        band_db_before = list(reaction.band_db)
        floors_before = list(reaction.band_floor)
        reaction.set_group_eq({"a": self.eqov(scale=200.0)})
        # Installing a generation alone never touches detection state.
        self.assertEqual(reaction.band_db, band_db_before)
        self.assertEqual(reaction.band_floor, floors_before)
        self.assertIsNone(reaction._eq_for("other"))

    def test_group_eq_map_resolves_from_a_mix_snapshot(self):
        override = {"scale": 150.0, "gains": {"f247.00|bell|24|1.40": -3.5}}
        mix = m.normalize_mix(
            {
                "tracks": {
                    "10.0.0.1": {"group": "Living"},
                    "10.0.0.2": {"group": "Bedroom"},
                    "10.0.0.3": {},
                },
                "groups": {
                    "Living": {"gain": 0.8, "eq": override},
                    "Bedroom": {"gain": 1.2},
                },
            }
        )
        resolved = m.group_eq_map(mix, ["10.0.0.1", "10.0.0.2", "10.0.0.3"])
        self.assertEqual(resolved["10.0.0.1"], override)
        self.assertIsNone(resolved["10.0.0.2"])
        self.assertIsNone(resolved["10.0.0.3"])

    def test_run_sync_installs_the_eq_generation_with_the_frame(self):
        source = Path(m.__file__).read_text(encoding="utf-8")
        segment = source[source.index("def run_sync"):source.index("def build_mpv_command")]
        self.assertEqual(segment.count("reaction.set_group_eq("), 1)
        gate_at = segment.index("if has_zones or has_audio:")
        install_at = segment.index("reaction.set_group_eq")
        update_at = segment.index("reaction.update(")
        self.assertLess(gate_at, install_at)
        self.assertLess(install_at, update_at)


class DiscoveryTargetTests(unittest.TestCase):
    def test_broadcast_targets_include_global_and_subnet(self):
        targets = m.broadcast_targets([("192.168.1.42", 24), ("10.0.0.5", 28)])
        self.assertIn("255.255.255.255", targets)
        self.assertIn("192.168.1.255", targets)
        self.assertIn("10.0.0.15", targets)

    def test_sweep_targets_cover_the_local_24(self):
        hosts = m.sweep_targets([("192.168.1.42", 24)])
        self.assertEqual(len(hosts), 253)
        self.assertIn("192.168.1.5", hosts)
        self.assertIn("192.168.1.7", hosts)
        self.assertNotIn("192.168.1.42", hosts)
        self.assertNotIn("192.168.1.255", hosts)

    def test_sweep_respects_smaller_subnets(self):
        hosts = m.sweep_targets([("10.0.0.5", 28)])
        self.assertEqual(len(hosts), 13)
        self.assertIn("10.0.0.14", hosts)
        self.assertNotIn("10.0.0.5", hosts)

    def test_sweep_is_capped_at_a_24(self):
        hosts = m.sweep_targets([("10.1.2.3", 16)])
        self.assertEqual(len(hosts), 253)
        self.assertIn("10.1.2.99", hosts)
        self.assertNotIn("10.1.3.1", hosts)


class _Clock:
    def __init__(self):
        self.now = 100.0

    def monotonic(self):
        return self.now


class _ScanSocket:
    """Socket that charges 12 ms per swept host and queues both bulb replies.

    A real /24 sweep takes ~3 s to resolve ARP, which used to consume the
    whole listen timeout and leave only the first queued reply in `found`.
    """

    def __init__(self, clock):
        self.clock = clock
        self.replies = []
        self.timeout = 0.02
        self.bulbs = ("10.0.0.5", "10.0.0.7")
        self.broadcasts = {"255.255.255.255", "10.0.0.255"}

    def setsockopt(self, *args):
        pass

    def sendto(self, payload, addr):
        reply = json.dumps(
            {"id": 1, "method": "getPilot", "result": {"state": True}}
        ).encode()
        if addr[0] in self.broadcasts:
            for ip in self.bulbs:
                self.replies.append((reply, (ip, 38899)))
        else:
            self.clock.now += 0.012

    def settimeout(self, value):
        self.timeout = max(0.02, value)

    def recvfrom(self, size):
        if self.replies:
            return self.replies.pop(0)
        self.clock.now += self.timeout
        raise socket.timeout

    def close(self):
        pass


class DiscoveryTests(unittest.TestCase):
    def test_deep_scan_survives_the_sweep_and_keeps_both_replies(self):
        clock = _Clock()
        fake = _ScanSocket(clock)
        with mock.patch.object(
            m, "local_ipv4_networks", return_value=[("10.0.0.2", 24)]
        ), mock.patch.object(
            m.socket, "socket", return_value=fake
        ), mock.patch.object(
            m, "time", SimpleNamespace(monotonic=clock.monotonic)
        ):
            found = m.discover_lights(timeout=2.5, deep=True)
        self.assertEqual(sorted(found), ["10.0.0.5", "10.0.0.7"])


class SmootherTests(unittest.TestCase):
    def test_zero_tau_snaps(self):
        smoother = m.Smoother(0)
        self.assertEqual(smoother.apply("a", (10, 20, 30), 0.016), (10, 20, 30))

    def test_interpolates_towards_target(self):
        smoother = m.Smoother(0.1)
        smoother.apply("a", (0, 0, 0), 0.016)
        value = smoother.apply("a", (100, 100, 100), 0.016)
        self.assertTrue(0 < value[0] < 100)

    def test_converges(self):
        smoother = m.Smoother(0.05)
        smoother.apply("a", (0, 0, 0), 0.016)
        for _ in range(300):
            value = smoother.apply("a", (200, 100, 50), 0.016)
        self.assertEqual(value, (200, 100, 50))

    def test_hard_cut_snaps(self):
        smoother = m.Smoother(10.0)
        smoother.apply("a", (0, 0, 0), 0.016)
        self.assertEqual(smoother.apply("a", (220, 40, 10), 0.016), (220, 40, 10))

    def test_small_change_still_fades(self):
        smoother = m.Smoother(1.0)
        smoother.apply("a", (100, 100, 100), 0.016)
        value = smoother.apply("a", (120, 100, 100), 0.5)
        self.assertGreater(value[0], 100)
        self.assertLess(value[0], 120)

    def test_cut_snap_can_be_disabled(self):
        smoother = m.Smoother(10.0, cut_delta=0)
        smoother.apply("a", (0, 0, 0), 0.016)
        value = smoother.apply("a", (220, 220, 220), 0.016)
        self.assertLess(value[0], 50)


class ReactionMathTests(unittest.TestCase):
    def test_scene_luma_uses_rec709_weights(self):
        self.assertAlmostEqual(m.scene_luma((255, 255, 255)), 1.0)
        self.assertAlmostEqual(m.scene_luma((0, 0, 0)), 0.0)
        # Green carries most of the perceived brightness.
        self.assertGreater(m.scene_luma((0, 255, 0)), m.scene_luma((255, 0, 0)))

    def test_rgb_distance_is_normalised(self):
        self.assertEqual(m.rgb_distance((0, 0, 0), (0, 0, 0)), 0.0)
        self.assertAlmostEqual(m.rgb_distance((0, 0, 0), (255, 255, 255)), 1.0)
        self.assertAlmostEqual(m.rgb_distance((0, 0, 0), (255, 0, 0)), 1 / 3)

    def test_hue_shift_turns_red_into_cyan(self):
        self.assertEqual(m.hue_shift((255, 0, 0), 180), (0, 255, 255))
        self.assertEqual(m.hue_shift((255, 0, 0), 0), (255, 0, 0))
        # A grey has no hue to rotate.
        self.assertEqual(m.hue_shift((128, 128, 128), 180), (128, 128, 128))

    def test_equalize_gain_dims_bright_and_lifts_dark(self):
        self.assertAlmostEqual(m.equalize_gain(0.9, 0.45, 0.35, 0.35), 0.65)
        self.assertAlmostEqual(m.equalize_gain(0.1, 0.45, 0.35, 0.35), 1.35)
        self.assertAlmostEqual(m.equalize_gain(0.45, 0.45, 0.35, 0.35), 1.0)

    def test_equalize_never_goes_below_the_floor(self):
        self.assertGreaterEqual(m.equalize_gain(1.0, 0.95, 1.0, 0.35), 0.35)
        self.assertLessEqual(m.equalize_gain(0.0, 0.05, 1.0, 0.35), 2.0)

    def test_lux_gain_uses_the_same_caps(self):
        self.assertAlmostEqual(m.lux_gain(50.0, 50.0, 0.35, 0.35), 1.0)
        self.assertAlmostEqual(m.lux_gain(10.0, 50.0, 0.35, 0.35), 1.35)
        self.assertAlmostEqual(m.lux_gain(200.0, 50.0, 0.35, 0.35), 0.65)
        self.assertGreaterEqual(m.lux_gain(0.0, 5000.0, 1.0, 0.35), 0.35)

    def test_read_lux_accepts_a_fresh_reading(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lux.json"
            path.write_text('{"lux": 42.5}', encoding="utf-8")
            self.assertEqual(m.read_lux(path), 42.5)
            self.assertEqual(m.read_lux(path, max_age=None), 42.5)

    def test_read_lux_rejects_stale_or_invalid_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lux.json"
            path.write_text('{"lux": 42.5}', encoding="utf-8")
            old = time.time() - m.LUX_STALE_SECONDS - 1
            os.utime(path, (old, old))
            self.assertIsNone(m.read_lux(path))
            self.assertEqual(m.read_lux(path, max_age=None), 42.5)

            for body in (
                "",
                "not json",
                "[]",
                '{"lux": true}',
                '{"lux": -1}',
                '{"lux": 999999}',
                '{"lux": "bright"}',
            ):
                with self.subTest(body=body):
                    path.write_text(body, encoding="utf-8")
                    self.assertIsNone(m.read_lux(path, max_age=None))

    def test_vu_level_maps_dbfs(self):
        self.assertEqual(m.vu_level(-60), 0.0)
        self.assertEqual(m.vu_level(-45), 0.0)
        self.assertEqual(m.vu_level(-12), 1.0)
        self.assertEqual(m.vu_level(0), 1.0)
        self.assertAlmostEqual(m.vu_level(-28.5), 0.5)
        self.assertEqual(m.vu_level(None), 0.0)

    def test_beat_pulse_attacks_then_releases(self):
        self.assertEqual(m.beat_pulse(-0.1), 0.0)
        # The 1 ms attack is already complete on the next send tick.
        self.assertEqual(m.beat_pulse(0.0), 0.0)
        self.assertEqual(m.beat_pulse(m.BEAT_ATTACK), 1.0)
        self.assertAlmostEqual(
            m.beat_pulse(m.BEAT_ATTACK + m.BEAT_RELEASE / 2), 0.5
        )
        self.assertEqual(m.beat_pulse(m.BEAT_ATTACK + m.BEAT_RELEASE), 0.0)
        # A profile can still opt into a longer ramp.
        self.assertAlmostEqual(m.beat_pulse(0.025, 0.05, 0.1), 0.5)

    def test_pulse_level_gates_and_punches(self):
        self.assertEqual(m.pulse_level(-60.0), 0.0)
        self.assertEqual(m.pulse_level(m.AUDIO_THRESHOLD_DB), 0.0)
        self.assertEqual(m.pulse_level(m.AUDIO_CEILING_DB), 1.0)
        # Halfway up the dB window is already far above half brightness.
        mid = m.pulse_level(
            m.AUDIO_THRESHOLD_DB + (m.AUDIO_CEILING_DB - m.AUDIO_THRESHOLD_DB) / 2
        )
        self.assertGreater(mid, 0.5)
        self.assertLess(mid, 1.0)
        # More punch lifts the same level closer to full.
        half = m.AUDIO_THRESHOLD_DB + m.AUDIO_WINDOW_DB / 2
        self.assertGreater(
            m.pulse_level(half, punch=4.0),
            m.pulse_level(half, punch=1.0),
        )
        self.assertEqual(m.pulse_level(None), 0.0)

    def test_pulse_level_keeps_a_window_above_a_high_gate(self):
        # Raising the gate toward the ceiling must not collapse the window;
        # at 1 dB of headroom the old curve was effectively a switch.
        low = m.pulse_level(-14.0, -14.0, -13.0)
        high = m.pulse_level(-8.0, -14.0, -13.0)
        self.assertEqual(low, 0.0)
        self.assertGreater(high, 0.5)
        self.assertLess(high, 1.0)
        self.assertEqual(m.pulse_level(-2.0, -14.0, -13.0), 1.0)
        # A ceiling farther away than the minimum window still wins.
        self.assertLess(
            m.pulse_level(-15.0, -20.0, -5.0),
            m.pulse_level(-15.0, -20.0, -17.0),
        )

    def test_direct_level_is_the_bypassed_dynamics_curve(self):
        self.assertEqual(m.direct_level(-99.0), 0.0)
        self.assertEqual(m.direct_level(m.AUDIO_BYPASS_LOW_DB), 0.0)
        self.assertEqual(m.direct_level(m.AUDIO_BYPASS_HIGH_DB), 1.0)
        self.assertEqual(m.direct_level(None), 0.0)
        midpoint = (m.AUDIO_BYPASS_LOW_DB + m.AUDIO_BYPASS_HIGH_DB) / 2.0
        self.assertAlmostEqual(m.direct_level(midpoint), 0.5)

    def test_hot_db_prefers_the_sample_peak_only_when_it_is_hotter(self):
        self.assertAlmostEqual(m.hot_db(-30.0, -12.0), -20.0)
        self.assertEqual(m.hot_db(-30.0, -45.0), -30.0)
        self.assertEqual(m.hot_db(None, -5.0), -13.0)
        self.assertEqual(m.hot_db(-30.0, None), -30.0)
        self.assertIsNone(m.hot_db(None, None))

    def test_cut_pulse_is_a_short_square(self):
        self.assertEqual(m.cut_pulse(0.0), 1.0)
        self.assertEqual(m.cut_pulse(m.CUT_SECONDS - 0.001), 1.0)
        self.assertEqual(m.cut_pulse(m.CUT_SECONDS), 0.0)

    def test_band_for_spreads_five_bands_across_the_bulbs(self):
        self.assertIsNone(m.band_for(0, 1))
        self.assertEqual([m.band_for(index, 2) for index in range(2)], [0, 4])
        self.assertEqual([m.band_for(index, 3) for index in range(3)], [0, 2, 4])
        self.assertEqual(
            [m.band_for(index, 4) for index in range(4)], [0, 1, 3, 4]
        )
        self.assertEqual(
            [m.band_for(index, 5) for index in range(5)], [0, 1, 2, 3, 4]
        )
        # More than five bulbs repeat the cycle.
        self.assertEqual(
            [m.band_for(index, 7) for index in range(7)], [0, 1, 2, 3, 4, 0, 1]
        )

    def test_normalize_band_colors_repairs_missing_and_bad_values(self):
        colors = m.normalize_band_colors(["#010203", "bogus", (4, 5, 6)])
        self.assertEqual(colors[0], (1, 2, 3))
        self.assertEqual(colors[1], m.hex_to_rgb(m.DEFAULT_BAND_COLORS[1]))
        self.assertEqual(colors[2], (4, 5, 6))
        self.assertEqual(colors[3], m.hex_to_rgb(m.DEFAULT_BAND_COLORS[3]))
        self.assertEqual(len(colors), len(m.BANDS))
        self.assertEqual(
            m.normalize_band_colors(None),
            tuple(m.hex_to_rgb(color) for color in m.DEFAULT_BAND_COLORS),
        )

    def test_parse_band_colors_accepts_five_hex_values(self):
        colors = m.parse_band_colors(
            "#010203, #040506,#070809,#0a0b0c,#0d0e0f"
        )
        self.assertEqual(colors[0], (1, 2, 3))
        self.assertEqual(colors[-1], (13, 14, 15))
        with self.assertRaises(ValueError):
            m.parse_band_colors("#010203")
        with self.assertRaises(ValueError):
            m.parse_band_colors("#010203,#040506,#070809,#0a0b0c,#zzzzzz")

    def test_audio_color_modes_cover_six_sources(self):
        self.assertEqual(
            list(m.AUDIO_COLOR_MODES),
            ["bands", "spectrum", "rainbow", "range", "level", "single"],
        )
        self.assertEqual(set(m.AUDIO_COLOR_HINTS), set(m.AUDIO_COLOR_MODES))
        self.assertEqual(m.normalize_audio_color("bogus"), m.hex_to_rgb("fcbe11"))
        self.assertEqual(m.normalize_audio_color("#010203"), (1, 2, 3))
        self.assertEqual(m.blend_rgb((0, 10, 20), (100, 110, 120), 0.5), (50, 60, 70))

    def test_audio_color_modes_pick_colors_as_described(self):
        bands = ["#010203", "#040506", "#070809", "#0a0b0c", "#0d0e0f"]
        reaction = m.Reaction(
            "vu",
            1.0,
            0.45,
            "balanced",
            bands,
            color_mode="range",
        )
        self.assertEqual(reaction.color_mode, "range")
        stops = m.normalize_audio_color_range(None)
        # `range` samples eight independent stops by bulb position, not by the
        # two legacy A/B colours.
        self.assertEqual(reaction.audio_color(0, 0.0, 100.0, 0.0), stops[0])
        self.assertEqual(reaction.audio_color(4, 1.0, 100.0, 1.0), stops[-1])
        self.assertEqual(reaction.audio_color(7, 1.0, 100.0, 3 / 7), stops[3])

        reaction.color_mode = "level"
        reaction.color_a = m.hex_to_rgb("#112233")
        reaction.color_b = m.hex_to_rgb("#445566")
        self.assertEqual(reaction.audio_color(2, 0.0, 100.0), (0x11, 0x22, 0x33))
        self.assertEqual(reaction.audio_color(2, 1.0, 100.0), (0x44, 0x55, 0x66))

        reaction.color_mode = "spectrum"
        self.assertEqual(reaction.audio_color(0, 0.5, 100.0), m.hsv_rgb(0.0))
        self.assertEqual(reaction.audio_color(2, 0.5, 100.0), m.hsv_rgb(0.4))

        reaction.color_mode = "rainbow"
        self.assertNotEqual(
            reaction.audio_color(0, 0.5, 100.0),
            reaction.audio_color(0, 0.5, 106.0),
        )
        self.assertNotEqual(
            reaction.audio_color(0, 0.5, 100.0),
            reaction.audio_color(2, 0.5, 100.0),
        )

        reaction.color_mode = "single"
        self.assertEqual(reaction.audio_color(3, 0.0, 100.0), (0x11, 0x22, 0x33))

        reaction.color_mode = "bands"
        self.assertEqual(reaction.audio_color(3, 0.5, 100.0), (10, 11, 12))

        bad = m.Reaction("vu", color_mode="neon", color_a="bogus", color_b=None)
        self.assertEqual(bad.color_mode, "bands")
        self.assertEqual(bad.color_a, m.hex_to_rgb(m.DEFAULT_AUDIO_COLOR_A))
        self.assertEqual(bad.color_b, m.hex_to_rgb(m.DEFAULT_AUDIO_COLOR_B))
        self.assertEqual(bad.color_range, m.normalize_audio_color_range(None))

    def test_range_gradient_keeps_eight_independent_stops(self):
        self.assertEqual(len(m.DEFAULT_AUDIO_COLOR_RANGE), 8)
        self.assertEqual(
            [m.hex_to_rgb(color) for color in m.DEFAULT_AUDIO_COLOR_RANGE],
            list(m.normalize_audio_color_range(None)),
        )
        stops = m.normalize_audio_color_range(None)
        # Eight lamps land on the eight exact stops, in bass-to-treble order.
        for index, stop in enumerate(stops):
            with self.subTest(index=index):
                self.assertEqual(m.gradient_rgb(stops, index / 7), stop)

        # One edited stop changes only that position.
        edited = list(stops)
        edited[3] = m.hex_to_rgb("#123456")
        normalized = m.normalize_audio_color_range(
            [m.rgb_to_hex(color) for color in edited]
        )
        self.assertEqual(normalized[3], (0x12, 0x34, 0x56))
        self.assertEqual(
            [color for i, color in enumerate(normalized) if i != 3],
            [color for i, color in enumerate(stops) if i != 3],
        )

        # Strict parsing accepts the full list and rejects partial or malformed
        # input instead of silently replacing it.
        self.assertEqual(
            m.parse_audio_color_range(
                json.dumps(list(m.DEFAULT_AUDIO_COLOR_RANGE))
            ),
            stops,
        )
        for bad in ("#010203", json.dumps(["#000000"] * 7), "nope"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    m.parse_audio_color_range(bad)

    def test_range_gradient_spreads_across_any_lamp_count(self):
        stops = m.normalize_audio_color_range(None)
        for count in (1, 2, 4, 8, 12, 16):
            with self.subTest(count=count):
                positions = (
                    [0.5]
                    if count == 1
                    else [index / (count - 1) for index in range(count)]
                )
                samples = [m.gradient_rgb(stops, position) for position in positions]
                if count > 1:
                    self.assertEqual(samples[0], stops[0])
                    self.assertEqual(samples[-1], stops[-1])
                else:
                    self.assertNotEqual(samples[0], stops[0])

        # Refining the lamp count shrinks the largest step instead of jumping:
        # the ramp is continuous, only the sampling density changes.
        previous = None
        for count in (8, 16, 32, 64):
            samples = [
                m.gradient_rgb(stops, index / (count - 1))
                for index in range(count)
            ]
            step = max(
                max(abs(a - b) for a, b in zip(first, second))
                for first, second in zip(samples, samples[1:])
            )
            if previous is not None:
                self.assertLess(step, previous)
            previous = step

        # Fewer than eight lamps still reach the treble end of the palette.
        two = [m.gradient_rgb(stops, 0.0), m.gradient_rgb(stops, 1.0)]
        self.assertEqual(two[0], stops[0])
        self.assertEqual(two[-1], stops[-1])

    def test_range_gradient_survives_the_band_assignment(self):
        # Eight bulbs with sixteen EQ bands still hit the eight stops: `range`
        # reads the bulb's position, not its analysis band.
        reaction = m.Reaction(
            "vu",
            color_mode="range",
            eq=m.normalize_eq_bands(None, 16),
        )
        lights = [f"10.0.0.{index}" for index in range(1, 9)]
        audio = {
            "rms": -12.0,
            "peak": -6.0,
            "bands": [-10.0] * 16,
            "band_peaks": [-6.0] * 16,
        }
        raw = {ip: (0, 0, 0) for ip in lights}
        reaction._read_audio(100.0, audio, raw, lights, beat=False)
        self.assertEqual(
            [raw[ip] for ip in lights], list(reaction.color_range)
        )

        # Four bulbs spread over the full ramp instead of stopping at the first
        # four stops.
        short = lights[:4]
        raw_short = {ip: (0, 0, 0) for ip in short}
        reaction._read_audio(100.0, audio, raw_short, short, beat=False)
        expected = [
            m.gradient_rgb(reaction.color_range, position)
            for position in (0.0, 1 / 3, 2 / 3, 1.0)
        ]
        self.assertEqual([raw_short[ip] for ip in short], expected)

        # One bulb samples the middle of the ramp.
        single = lights[:1]
        raw_single = {ip: (0, 0, 0) for ip in single}
        reaction._read_audio(100.0, audio, raw_single, single, beat=False)
        self.assertEqual(
            raw_single[single[0]],
            m.gradient_rgb(reaction.color_range, 0.5),
        )

    def test_range_gradient_uses_explicit_order_without_reordering_other_modes(self):
        lights = ["a", "b", "c"]
        audio = {
            "rms": -12.0,
            "peak": -6.0,
            "bands": [-10.0] * 8,
            "band_peaks": [-6.0] * 8,
        }
        reaction = m.Reaction(
            "vu",
            color_mode="range",
            range_order=["c", "a", "b"],
        )
        raw = {ip: (0, 0, 0) for ip in lights}
        reaction._read_audio(100.0, audio, raw, lights, beat=False)
        self.assertEqual(raw["c"], reaction.color_range[0])
        self.assertEqual(raw["b"], reaction.color_range[-1])

        reaction.color_mode = "bands"
        raw = {ip: (0, 0, 0) for ip in lights}
        reaction._read_audio(100.0, audio, raw, lights, beat=False)
        self.assertEqual(list(reaction.assignments), lights)

    def test_range_gradient_interpolates_in_oklab(self):
        # Raw sRGB lerp muddies saturated midpoints; the gradient must not use
        # it for the stops.
        first, second = (229, 57, 53), (251, 140, 0)
        self.assertNotEqual(
            m.blend_oklab(first, second, 0.5),
            m.blend_rgb(first, second, 0.5),
        )
        self.assertEqual(
            m.rgb_to_hex(m.oklab_to_rgb(m.rgb_to_oklab(first))), "#e53935"
        )
        stops = m.normalize_audio_color_range(None)
        midpoint = m.gradient_rgb(stops, 0.5)
        self.assertGreater(midpoint[0], 0)
        self.assertGreater(midpoint[1], 0)
        self.assertGreater(midpoint[2], 0)

    def test_profiles_cover_every_reactive_mode(self):
        self.assertEqual(
            set(m.REACTION_PROFILES),
            {"equalize", "cut", "motion", "beat", "vu"},
        )
        self.assertEqual(set(m.PROFILE_LABELS), {"soft", "balanced", "strong"})
        for mode, profiles in m.REACTION_PROFILES.items():
            with self.subTest(mode=mode):
                self.assertEqual(set(profiles), set(m.PROFILE_LABELS))
                for name, values in profiles.items():
                    self.assertTrue(values.get("hint"), f"{mode}/{name} has no hint")
                    self.assertIn("span", values)

    def test_profiles_move_the_parameters_in_the_expected_direction(self):
        soft = m.Reaction("equalize", 1.0, 0.45, "soft")
        strong = m.Reaction("equalize", 1.0, 0.45, "strong")
        self.assertLess(soft.eq_span, strong.eq_span)
        self.assertGreater(soft.eq_tau, strong.eq_tau)
        self.assertGreater(soft.eq_floor, strong.eq_floor)

        soft = m.Reaction("cut", 1.0, 0.45, "soft")
        strong = m.Reaction("cut", 1.0, 0.45, "strong")
        self.assertGreater(soft.cut_threshold, strong.cut_threshold)
        self.assertGreater(soft.cut_cooldown, strong.cut_cooldown)
        self.assertLess(soft.cut_per_minute, strong.cut_per_minute)

        soft = m.Reaction("beat", 1.0, 0.45, "soft")
        strong = m.Reaction("beat", 1.0, 0.45, "strong")
        self.assertGreater(soft.beat_threshold, strong.beat_threshold)
        self.assertLess(soft.beat_span, strong.beat_span)

    def test_unknown_profile_falls_back_to_balanced(self):
        reaction = m.Reaction("equalize", 1.0, 0.45, "extreme")
        balanced = m.Reaction("equalize", 1.0, 0.45, "balanced")
        self.assertEqual(reaction.profile, "balanced")
        self.assertEqual(reaction.eq_span, balanced.eq_span)

    def test_every_reaction_explains_itself(self):
        for mode, details in m.REACTIONS.items():
            with self.subTest(mode=mode):
                self.assertTrue(details["hint"])
                self.assertTrue(details.get("detail"))
                self.assertGreaterEqual(len(details["detail"]), len(details["hint"]))
        # Cut and the audio modes are the ones that needed plain-language copy.
        self.assertIn("hard edit", m.REACTIONS["cut"]["detail"])
        self.assertIn("graphic EQ bands", m.REACTIONS["beat"]["detail"])
        self.assertIn("graphic-EQ pulse meter", m.REACTIONS["vu"]["detail"])


class ReactionModeTests(unittest.TestCase):
    def update(
        self,
        reaction,
        now,
        zones=None,
        audio=None,
        raw=None,
        lights=("a",),
        names=("all",),
    ):
        raw = {} if raw is None else raw
        state = {}
        if zones is not None:
            state["zones"] = zones
        if audio is not None:
            state["audio"] = audio
        reaction.update(now, state, raw, list(lights), list(names))
        return raw

    def test_dynamics_bypass_follows_the_level_without_the_gate(self):
        audio = {
            "rms": -12.0,
            "bands": [-12.0, -12.0],
            "band_peaks": [-12.0, -12.0],
        }
        eq = [{"freq": 100}, {"freq": 1000}]
        gated = m.Reaction("vu", 1.0, 0.45, threshold=-6.0, punch=4.0, eq=eq)
        self.update(gated, 100.0, audio=audio)
        self.assertEqual(gated.levels["a"], 0.0)
        direct = m.Reaction(
            "vu", 1.0, 0.45, threshold=-6.0, punch=4.0, eq=eq, comp_on=False
        )
        self.update(direct, 100.0, audio=audio)
        self.assertAlmostEqual(direct.levels["a"], m.direct_level(-12.0))
        self.assertGreater(direct.levels["a"], 0.8)

    def test_device_bypass_flags_default_to_on(self):
        reaction = m.Reaction("vu")
        self.assertTrue(reaction.eq_on)
        self.assertTrue(reaction.comp_on)
        self.assertFalse(m.Reaction("vu", comp_on=False).comp_on)
        self.assertFalse(m.Reaction("vu", eq_on=False).eq_on)

    def test_audio_modes_are_explicit(self):
        self.assertEqual(set(m.AUDIO_REACTIONS), {"beat", "vu"})
        self.assertEqual(m.REACTIONS["beat"]["group"], "audio")
        self.assertEqual(m.REACTIONS["vu"]["group"], "audio")
        for mode in ("color", "equalize", "cut", "motion", "duotone"):
            self.assertEqual(m.REACTIONS[mode]["group"], "video")

    def test_equalize_lowers_bright_scenes_and_lifts_dark_ones(self):
        reaction = m.Reaction("equalize", 1.0, 0.45)
        self.update(
            reaction,
            100.0,
            zones={"all": [230, 230, 230]},
            raw={"a": (230, 230, 230)},
        )
        self.assertLess(reaction.dimming("a", 80, 100.1, 0.05), 80)

        for index in range(80):
            self.update(
                reaction,
                100.1 + index * 0.1,
                zones={"all": [10, 10, 10]},
                raw={"a": (10, 10, 10)},
            )
        self.assertGreater(reaction.dimming("a", 80, 108.0, 0.05), 80)

    def test_equalize_amount_zero_is_a_no_op(self):
        reaction = m.Reaction("equalize", 0.0, 0.45)
        self.update(
            reaction,
            100.0,
            zones={"all": [255, 255, 255]},
            raw={"a": (255, 255, 255)},
        )
        self.assertEqual(reaction.dimming("a", 73, 100.1, 0.05), 73)

    def test_auto_lux_is_a_layer_over_every_reaction(self):
        for mode in ("color", "equalize", "cut", "motion", "duotone"):
            with self.subTest(mode=mode):
                base = m.Reaction(mode, 1.0, 0.45)
                self.update(
                    base,
                    100.0,
                    zones={"all": [128, 128, 128]},
                    raw={"a": (128, 128, 128)},
                )
                reference = base.dimming("a", 60, 100.1, 0.05)

                dark = m.Reaction(mode, 1.0, 0.45, auto_lux=True, lux_target=50.0)
                dark.lux = 10.0
                self.update(
                    dark,
                    100.0,
                    zones={"all": [128, 128, 128]},
                    raw={"a": (128, 128, 128)},
                )
                self.assertGreater(
                    dark.dimming("a", 60, 100.1, 0.05), reference, mode
                )

                bright = m.Reaction(mode, 1.0, 0.45, auto_lux=True, lux_target=50.0)
                bright.lux = 200.0
                self.update(
                    bright,
                    100.0,
                    zones={"all": [128, 128, 128]},
                    raw={"a": (128, 128, 128)},
                )
                self.assertLess(
                    bright.dimming("a", 60, 100.1, 0.05), reference, mode
                )

    def test_auto_lux_off_ignores_the_sensor(self):
        reaction = m.Reaction("color", 1.0, 0.45)
        reaction.lux = 10.0
        self.update(
            reaction,
            100.0,
            zones={"all": [128, 128, 128]},
            raw={"a": (128, 128, 128)},
        )
        self.assertEqual(reaction.dimming("a", 60, 100.1, 0.05), 60)

    def test_auto_lux_without_a_reading_is_neutral(self):
        reaction = m.Reaction("color", 1.0, 0.45, auto_lux=True)
        self.update(
            reaction,
            100.0,
            zones={"all": [128, 128, 128]},
            raw={"a": (128, 128, 128)},
        )
        self.assertEqual(reaction.dimming("a", 60, 100.1, 0.05), 60)

    def test_equalize_falls_back_to_luma_when_auto_lux_has_no_reading(self):
        reaction = m.Reaction("equalize", 1.0, 0.45, auto_lux=True)
        self.update(
            reaction,
            100.0,
            zones={"all": [230, 230, 230]},
            raw={"a": (230, 230, 230)},
        )
        self.assertLess(reaction.dimming("a", 80, 100.1, 0.05), 80)

    def test_auto_lux_uses_the_equalize_profile_in_every_mode(self):
        soft = m.Reaction("color", 1.0, 0.45, "soft", auto_lux=True)
        strong = m.Reaction("color", 1.0, 0.45, "strong", auto_lux=True)
        self.assertLess(soft.lux_span, strong.lux_span)
        self.assertGreater(soft.lux_tau, strong.lux_tau)
        cut = m.Reaction("cut", 1.0, 0.45, "strong", auto_lux=True)
        self.assertEqual(cut.lux_span, strong.lux_span)
        self.assertEqual(cut.lux_floor, strong.lux_floor)

    def test_cut_flashes_then_reserves_headroom(self):
        reaction = m.Reaction("cut", 1.0, 0.45)
        self.update(
            reaction, 100.0, zones={"all": [10, 10, 10]}, raw={"a": (10, 10, 10)}
        )
        self.update(
            reaction, 100.1, zones={"all": [230, 20, 20]}, raw={"a": (230, 20, 20)}
        )
        self.assertEqual(reaction.dimming("a", 100, 100.12, 0.05), 100)
        self.assertEqual(reaction.dimming("a", 100, 100.4, 0.05), 78)

    def test_cut_rate_limit_is_six_per_minute(self):
        reaction = m.Reaction("cut", 1.0, 0.45)
        now = 100.0
        colors = ((10, 10, 10), (220, 30, 30))
        for index in range(12):
            self.update(reaction, now, zones={"all": colors[index % 2]})
            now += 2.0
        self.assertEqual(len(reaction.cut_times), m.CUT_PER_MINUTE)

    def test_duotone_shifts_every_second_bulb(self):
        reaction = m.Reaction("duotone", 1.0, 0.45)
        raw = {"a": (255, 0, 0), "b": (255, 0, 0)}
        self.update(
            reaction,
            100.0,
            zones={"all": [255, 0, 0], "left": (255, 0, 0), "right": (255, 0, 0)},
            raw=raw,
            lights=("a", "b"),
            names=("left", "right"),
        )
        self.assertEqual(raw["a"], (255, 0, 0))
        self.assertEqual(raw["b"], (0, 255, 255))

    def test_motion_raises_saturation_while_the_scene_moves(self):
        reaction = m.Reaction("motion", 1.0, 0.45)
        now = 100.0
        for index in range(12):
            color = (255, 0, 0) if index % 2 == 0 else (0, 0, 255)
            self.update(reaction, now, zones={"all": color}, raw={"a": color})
            now += 0.2
        self.assertGreater(reaction.motion["a"], 0.8)
        self.assertGreater(reaction.saturation("a"), 1.0)
        self.assertGreater(reaction.dimming("a", 80, now, 0.2), 60)

    def test_beat_pulses_only_on_a_loud_transient(self):
        reaction = m.Reaction("beat", 1.0, 0.45)
        self.update(reaction, 100.0, audio={"rms": -40.0})
        self.update(reaction, 100.2, audio={"rms": -38.0})
        self.assertIsNone(reaction.beat_at)
        self.update(reaction, 100.4, audio={"rms": -12.0})
        self.assertEqual(reaction.beat_at, 100.4)
        self.assertEqual(
            reaction.dimming("a", 100, 100.4 + m.BEAT_ATTACK, 0.05), 100
        )
        # The steady level keeps most of the range as headroom, so the flash
        # is a visible jump instead of a small tremble.
        self.assertEqual(reaction.dimming("a", 100, 101.2, 0.05), 25)

    def test_vu_with_one_bulb_uses_overall_volume_and_dominant_color(self):
        reaction = m.Reaction("vu", 1.0, 0.45)
        raw = self.update(
            reaction,
            100.0,
            audio={
                "rms": -8.0,
                "bands": [-60.0, -60.0, -8.0, -60.0, -60.0],
            },
        )
        self.assertGreater(reaction.levels["a"], 0.9)
        self.assertEqual(reaction.assignments, {"a": ()})
        self.assertEqual(raw["a"], m.hex_to_rgb(m.DEFAULT_BAND_COLORS[2]))

    def test_vu_with_three_bulbs_tracks_three_bands(self):
        reaction = m.Reaction("vu", 1.0, 0.45)
        raw = self.update(
            reaction,
            100.0,
            audio={
                "rms": -20.0,
                "bands": [-6.0, -60.0, -24.0, -60.0, -12.0],
            },
            lights=("a", "b", "c"),
            names=("all", "all", "all"),
        )
        self.assertEqual(reaction.assignments, {"a": (0,), "b": (2,), "c": (4,)})
        self.assertGreater(reaction.levels["a"], reaction.levels["b"])
        self.assertGreater(reaction.levels["c"], reaction.levels["b"])
        self.assertEqual(raw["a"], m.hex_to_rgb(m.DEFAULT_BAND_COLORS[0]))
        self.assertEqual(raw["b"], m.hex_to_rgb(m.DEFAULT_BAND_COLORS[2]))
        self.assertEqual(raw["c"], m.hex_to_rgb(m.DEFAULT_BAND_COLORS[4]))
        self.assertGreater(
            reaction.dimming("a", 100, 100.0, 0.05),
            reaction.dimming("b", 100, 100.0, 0.05),
        )

    def test_vu_with_five_bulbs_assigns_one_band_each(self):
        reaction = m.Reaction("vu", 1.0, 0.45)
        self.update(
            reaction,
            100.0,
            audio={"rms": -20.0, "bands": [-6, -12, -18, -30, -45]},
            lights=("a", "b", "c", "d", "e"),
            names=("all",) * 5,
        )
        self.assertEqual(
            reaction.assignments,
            {"a": (0,), "b": (1,), "c": (2,), "d": (3,), "e": (4,)},
        )

    def test_audio_modes_use_the_configured_band_colors(self):
        reaction = m.Reaction("vu", 1.0, 0.45, "balanced", ["#010203"] * 5)
        raw = self.update(
            reaction,
            100.0,
            audio={"rms": -20.0, "bands": [-60.0] * 5},
            lights=("a", "b"),
            names=("all", "all"),
        )
        self.assertEqual(raw["a"], (1, 2, 3))
        self.assertEqual(raw["b"], (1, 2, 3))

    def test_beat_with_two_bulbs_pulses_the_band_that_moved(self):
        reaction = m.Reaction("beat", 1.0, 0.45)
        self.update(
            reaction,
            100.0,
            audio={"rms": -40.0, "bands": [-40, -60, -60, -60, -60]},
            lights=("a", "b"),
            names=("all", "all"),
        )
        self.update(
            reaction,
            100.2,
            audio={"rms": -38.0, "bands": [-40, -60, -60, -60, -10]},
            lights=("a", "b"),
            names=("all", "all"),
        )
        self.assertEqual(reaction.assignments, {"a": (0,), "b": (4,)})
        self.assertIsNone(reaction.band_at[0])
        self.assertEqual(reaction.band_at[4], 100.2)

    def test_vu_uses_band_peaks_to_catch_the_attack(self):
        reaction = m.Reaction("vu", 1.0, 0.45)
        self.update(
            reaction,
            100.0,
            audio={"rms": -40.0, "bands": [-40.0] * 5, "band_peaks": [-60.0] * 5},
        )
        quiet = reaction.levels["a"]
        self.update(
            reaction,
            100.1,
            audio={"rms": -40.0, "bands": [-40.0] * 5, "band_peaks": [-4.0] * 5},
        )
        self.assertGreater(reaction.levels["a"], quiet + 0.25)
        self.assertGreater(reaction.band_levels[0], quiet + 0.25)

    def test_vu_attack_is_faster_than_its_release(self):
        reaction = m.Reaction("vu", 1.0, 0.45)
        self.update(
            reaction,
            100.0,
            audio={"rms": -60.0, "bands": [-60.0] * 5},
        )
        self.assertEqual(reaction.dimming("a", 100, 100.0, 0.05), 10)
        self.update(
            reaction,
            100.05,
            audio={"rms": -6.0, "bands": [-6.0] * 5},
        )
        attacked = reaction.dimming("a", 100, 100.06, 0.01)
        self.assertGreaterEqual(attacked, 90)
        self.update(
            reaction,
            100.20,
            audio={"rms": -60.0, "bands": [-60.0] * 5},
        )
        released = reaction.dimming("a", 100, 100.21, 0.01)
        self.assertGreater(released, 70)
        self.assertLess(attacked - released, 25)

    def test_beat_detects_a_peak_transient_without_an_rms_jump(self):
        reaction = m.Reaction("beat", 1.0, 0.45)
        self.update(
            reaction,
            100.0,
            audio={"rms": -40.0, "bands": [-40.0] * 5, "band_peaks": [-60.0] * 5},
        )
        self.assertIsNone(reaction.beat_at)
        self.update(
            reaction,
            100.2,
            audio={"rms": -40.0, "bands": [-40.0] * 5, "band_peaks": [-4.0] * 5},
        )
        self.assertEqual(reaction.band_at[0], 100.2)
        self.assertEqual(reaction.beat_at, 100.2)

    def test_audio_works_with_only_band_metadata(self):
        # Some mpv builds expose only the last labelled astats, so wizstats can
        # be empty while the five bands are live.
        reaction = m.Reaction("vu", 1.0, 0.45)
        raw = self.update(
            reaction,
            100.0,
            audio={"bands": [-8.0] * 5, "band_peaks": [-4.0] * 5},
        )
        self.assertGreater(reaction.levels["a"], 0.9)
        self.assertEqual(raw["a"], m.hex_to_rgb(m.DEFAULT_BAND_COLORS[0]))

    def test_audio_modes_still_work_without_band_metadata(self):
        # Older state files and audio-only edge cases carry only the overall
        # RMS; the meter must not go dark just because `bands` is missing.
        reaction = m.Reaction("vu", 1.0, 0.45)
        raw = self.update(reaction, 100.0, audio={"rms": -8.0})
        self.assertGreater(reaction.levels["a"], 0.9)
        self.assertEqual(raw["a"], m.hex_to_rgb(m.DEFAULT_BAND_COLORS[0]))

        beat = m.Reaction("beat", 1.0, 0.45)
        self.update(beat, 100.0, audio={"rms": -40.0})
        self.update(beat, 100.2, audio={"rms": -8.0})
        self.assertEqual(beat.beat_at, 100.2)

    def test_audio_modes_ignore_nan_and_infinite_levels(self):
        reaction = m.Reaction("vu", 1.0, 0.45)
        raw = self.update(
            reaction,
            100.0,
            audio={"rms": float("nan"), "bands": [float("inf")] * 5},
        )
        self.assertEqual(raw, {})
        self.assertEqual(reaction.levels, {})

    def test_audio_amount_zero_is_a_no_op(self):
        for mode in ("beat", "vu"):
            with self.subTest(mode=mode):
                reaction = m.Reaction(mode, 0.0, 0.45)
                raw = {"a": (10, 20, 30)}
                self.update(
                    reaction,
                    100.0,
                    audio={"rms": -12.0, "bands": [-12.0] * 5},
                    raw=raw,
                )
                self.assertEqual(raw, {"a": (10, 20, 30)})
                self.assertEqual(reaction.dimming("a", 73, 100.1, 0.05), 73)


class EqTests(unittest.TestCase):
    def test_normalize_eq_bands_clamps_and_sorts(self):
        bands = m.normalize_eq_bands(
            [
                {"freq": 5000, "gain": 99, "q": 0.01, "lamp": 2},
                {"freq": 5, "gain": -99, "q": 99, "lamp": -7},
            ],
            4,
        )
        self.assertEqual(len(bands), 4)
        self.assertEqual([band["freq"] for band in bands], sorted(b["freq"] for b in bands))
        low = bands[0]
        self.assertEqual(low["freq"], m.EQ_FREQ_MIN)
        self.assertEqual(low["gain"], -m.EQ_GAIN_LIMIT)
        self.assertEqual(low["q"], 18.0)
        self.assertEqual(low["lamp"], -1)
        self.assertEqual(low["type"], "bell")
        self.assertEqual(low["slope"], m.EQ_DEFAULT_SLOPE)
        self.assertFalse(low["solo"])
        self.assertTrue(low["enabled"])
        high = next(band for band in bands if band["freq"] == 5000.0)
        self.assertEqual(high["gain"], m.EQ_GAIN_LIMIT)
        self.assertEqual(high["q"], 0.1)
        self.assertEqual(high["lamp"], 2)
        # Missing entries fall back to the log-spaced default at that slot so
        # the curve never shifts when one band is malformed.
        self.assertIn(
            round(m.default_eq_freqs(4)[2], 2),
            [band["freq"] for band in bands],
        )

    def test_normalize_eq_shapes_slopes_and_solo(self):
        bands = m.normalize_eq_bands(
            [
                {"freq": 100, "type": "LOW-PASS", "slope": 40, "solo": 1},
                {"freq": 200, "type": "band pass", "slope": 5},
                {"freq": 300, "type": "notch", "solo": "yes"},
                {"freq": 400, "type": "nonsense"},
            ],
            4,
        )
        self.assertEqual(bands[0]["type"], "lowpass")
        self.assertEqual(bands[0]["slope"], 48)
        self.assertTrue(bands[0]["solo"])
        self.assertEqual(bands[1]["type"], "bandpass")
        self.assertEqual(bands[1]["slope"], 12)
        self.assertFalse(bands[1]["solo"])
        self.assertEqual(bands[2]["type"], "notch")
        self.assertFalse(bands[2]["solo"])
        self.assertEqual(bands[3]["type"], "bell")

    def test_eq_splits_stay_between_adjacent_centres(self):
        bands = m.normalize_eq_bands(None, 8)
        splits = m.eq_splits(bands)
        self.assertEqual(len(splits), 7)
        for index, split in enumerate(splits):
            self.assertGreater(split, bands[index]["freq"])
            self.assertLess(split, bands[index + 1]["freq"])
            if index:
                self.assertGreater(split, splits[index - 1])

    def test_band_for_spreads_and_repeats(self):
        self.assertEqual(
            [m.band_for(index, 3, 5) for index in range(3)], [0, 2, 4]
        )
        self.assertEqual(
            [m.band_for(index, 7, 5) for index in range(7)], [0, 1, 2, 3, 4, 0, 1]
        )
        self.assertIsNone(m.band_for(0, 1, 8))

    def test_explicit_lamp_assignment_averages_its_bands(self):
        eq = [
            {"freq": 80, "gain": 0, "q": 4.0, "lamp": 0},
            {"freq": 160, "gain": 0, "q": 4.0, "lamp": 0},
            {"freq": 2500, "gain": 0, "q": 4.0, "lamp": 1},
            {"freq": 5000, "gain": 0, "q": 4.0, "lamp": 1},
        ]
        reaction = m.Reaction("vu", 1.0, 0.45, eq=eq)
        ReactionModeTests.update(
            self,
            reaction,
            100.0,
            audio={"rms": -10.0, "bands": [-8.0, -30.0, -60.0, -60.0]},
            lights=("a", "b"),
            names=("all", "all"),
        )
        self.assertEqual(reaction.assignments, {"a": (0, 1), "b": (2, 3)})
        self.assertGreater(reaction.levels["a"], 0.2)
        self.assertLess(reaction.levels["a"], 1.0)
        self.assertEqual(reaction.levels["b"], 0.0)
        # The stronger assigned band supplies the colour.
        self.assertEqual(
            reaction.audio_color(0, reaction.levels["a"], 100.0),
            reaction.band_colors[0],
        )

    def test_solo_makes_every_bulb_follow_the_band(self):
        eq = [
            {"freq": 80, "gain": 0, "q": 4.0, "lamp": 0},
            {"freq": 2500, "gain": 0, "q": 4.0, "lamp": 1, "solo": True},
        ]
        reaction = m.Reaction("vu", 1.0, 0.45, eq=eq)
        ReactionModeTests.update(
            self,
            reaction,
            100.0,
            audio={"rms": -10.0, "bands": [-60.0, -8.0]},
            lights=("a", "b"),
            names=("all", "all"),
        )
        self.assertEqual(reaction.assignments, {"a": (1,), "b": (1,)})
        self.assertGreater(reaction.levels["a"], 0.5)
        self.assertEqual(reaction.levels["a"], reaction.levels["b"])
        self.assertEqual(
            reaction.audio_color(1, reaction.levels["a"], 100.0),
            reaction.band_colors[1],
        )

    def test_eq_gain_drives_a_band_harder(self):
        def level(gain):
            eq = [
                {"freq": 100, "gain": gain, "q": 6.0, "lamp": 0},
                {"freq": 4000, "gain": 0, "q": 6.0, "lamp": 1},
            ]
            reaction = m.Reaction("vu", 1.0, 0.45, eq=eq)
            ReactionModeTests.update(
                self,
                reaction,
                100.0,
                audio={"rms": -30.0, "bands": [-20.0, -60.0]},
                lights=("a", "b"),
                names=("all", "all"),
            )
            return reaction.levels["a"]

        self.assertGreater(level(12.0), level(0.0))
        self.assertEqual(level(0.0), 0.0)

    def test_disabled_band_reports_nothing(self):
        eq = [
            {"freq": 100, "gain": 12, "q": 2.0, "lamp": 0, "enabled": False},
            {"freq": 4000, "gain": 0, "q": 2.0, "lamp": 1},
        ]
        reaction = m.Reaction("vu", 1.0, 0.45, eq=eq)
        ReactionModeTests.update(
            self,
            reaction,
            100.0,
            audio={"rms": -20.0, "bands": [-6.0, -20.0]},
            lights=("a", "b"),
            names=("all", "all"),
        )
        self.assertEqual(reaction.levels["a"], 0.0)
        self.assertIsNone(reaction.band_db[0])

    def test_eq_scale_multiplies_the_detection_gain(self):
        def level(scale):
            eq = [{"freq": 100, "gain": 6, "q": 2.0, "lamp": 0}]
            reaction = m.Reaction("vu", 1.0, 0.45, eq=eq, eq_scale=scale)
            ReactionModeTests.update(
                self,
                reaction,
                100.0,
                audio={"rms": -16.0, "bands": [-16.0]},
                lights=("a",),
                names=("all",),
            )
            return reaction.levels["a"]

        self.assertGreater(level(200.0), level(100.0))

    def test_eq_bypass_ignores_gain(self):
        def level(bypass):
            eq = [{"freq": 100, "gain": 12, "q": 2.0, "lamp": 0}]
            reaction = m.Reaction("vu", 1.0, 0.45, eq=eq, eq_on=not bypass)
            ReactionModeTests.update(
                self,
                reaction,
                100.0,
                audio={"rms": -10.0, "bands": [-10.0]},
                lights=("a",),
                names=("all",),
            )
            return reaction.levels["a"]

        # A bypassed EQ routes every copy through anull, so the band level is
        # the unshaped mix and the 12 dB gain no longer lifts it.
        self.assertLess(level(True), level(False))

    def test_adaptive_q_only_changes_the_analyser_plan(self):
        band = m.normalize_eq_bands(
            [{"freq": 1000, "gain": 14, "q": 1.4, "type": "bell"}], 2
        )[0]
        self.assertEqual(band["q"], 1.4)
        self.assertEqual(m.eq_effective_q(band, True), 2.8)
        self.assertEqual(m.eq_effective_q(band, False), 1.4)
        plan = m.lua_eq_bands([band], True)
        self.assertEqual(plan[0]["q"], 2.8)
        self.assertEqual(band["q"], 1.4)

    def test_eq_band_enabled_defaults_on_and_accepts_false(self):
        bands = m.normalize_eq_bands(
            [
                {"freq": 100, "enabled": False},
                {"freq": 200, "enabled": 0},
                {"freq": 300},
            ],
            4,
        )
        flags = {band["freq"]: band["enabled"] for band in bands}
        self.assertFalse(flags[100.0])
        self.assertFalse(flags[200.0])
        self.assertTrue(flags[300.0])
        self.assertTrue(all(band["enabled"] for band in bands if band["freq"] > 300))

    def test_active_bands_hold_quiet_bands_dark(self):
        eq = [
            {"freq": 100, "gain": 0, "q": 4.0, "lamp": 0},
            {"freq": 4000, "gain": 0, "q": 4.0, "lamp": 1},
        ]
        reaction = m.Reaction("vu", 1.0, 0.45, eq=eq, active_bands=True)
        # Band 1 sits above the gate but never moves, so it stays at its own
        # noise floor and is not "active"; band 0 jumps 22 dB and fires.
        ReactionModeTests.update(
            self,
            reaction,
            100.0,
            audio={"rms": -16.0, "bands": [-30.0, -16.0]},
            lights=("a", "b"),
            names=("all", "all"),
        )
        ReactionModeTests.update(
            self,
            reaction,
            100.1,
            audio={"rms": -16.0, "bands": [-8.0, -16.0]},
            lights=("a", "b"),
            names=("all", "all"),
        )
        self.assertEqual(reaction.band_levels[0] > 0.5, True)
        self.assertEqual(reaction.band_levels[1], 0.0)
        self.assertGreater(reaction.levels["a"], 0.0)
        self.assertEqual(reaction.levels["b"], 0.0)

    def test_auto_modes_shape_the_release(self):
        def release(mode):
            reaction = m.Reaction("vu", 1.0, 0.45, auto=mode)
            value = reaction.audio_release
            for _ in range(12):
                value = reaction._auto_release("a", 0.1, 1.0)
            return value

        fixed = release("off")
        self.assertEqual(fixed, m.Reaction("vu", 1.0, 0.45).audio_release)
        # SSL-style dual release grows with sustained program.
        self.assertGreater(release("ssl"), fixed)
        self.assertGreater(release("hybrid"), fixed)
        # API-style is a fixed longer release, and its soft knee lifts detail.
        self.assertAlmostEqual(release("api"), fixed * 1.35)
        api = m.Reaction("vu", 1.0, 0.45, auto="api")
        self.assertGreater(api._auto_level(0.5), 0.5)
        self.assertLessEqual(api._auto_level(1.0), 1.0)

    def test_auto_thrust_lowers_the_low_bands_only(self):
        self.assertEqual(m.eq_thrust_db(60.0), -3.0)
        self.assertEqual(m.eq_thrust_db(200.0), -1.5)
        self.assertEqual(m.eq_thrust_db(800.0), 0.0)

    def test_eq_defaults_match_the_panel(self):
        self.assertEqual(m.DEFAULT_EQ_BANDS, 8)
        self.assertEqual(m.MIN_BANDS, 2)
        self.assertEqual(m.MAX_BANDS, 16)
        self.assertEqual(len(m.BAND_COLOR_PALETTE), 16)
        self.assertEqual(m.BAND_COLOR_PALETTE[:5], m.DEFAULT_BAND_COLORS)
        freqs = m.default_eq_freqs(8)
        self.assertAlmostEqual(freqs[0], 32.0)
        self.assertAlmostEqual(freqs[-1], 16000.0)
        self.assertEqual(m.EQ_TYPE_LABELS["highpass"], "Low cut")
        self.assertEqual(m.EQ_TYPE_LABELS["lowpass"], "High cut")


class LuaAudioContractTests(unittest.TestCase):
    def test_lua_graph_builds_bands_from_the_configured_splits(self):
        source = (
            Path(__file__).resolve().parents[1] / "lua" / "wiz_ambilight.lua"
        ).read_text(encoding="utf-8")
        self.assertIn("@wizstats", source)
        self.assertIn("@wizbands", source)
        self.assertIn("@wiztail", source)
        # The graph is built at runtime: the panel and CLI pass the full band
        # plan, and the classic five-band crossover is only a fallback.
        self.assertIn("local DEFAULT_SPLITS = { 60, 250, 800, 2500 }", source)
        self.assertIn("local function sanitize_bands(value)", source)
        self.assertIn("local function bands_equal(first, second)", source)
        self.assertIn("local function sanitize_eq(value)", source)
        self.assertIn("local function eq_equal(first, second)", source)
        self.assertIn("local function band_chain(band)", source)
        self.assertIn("local function eq_filter(eq, astats, flat)", source)
        self.assertIn("local function band_filter(astats)", source)
        self.assertIn('"acrossover=split="', source)
        self.assertIn('"amerge=inputs="', source)
        self.assertIn("asplit=2[main][mon]", source)
        self.assertIn('"bandreject=f="', source)
        self.assertIn('cut_chain("lowpass", freq, band.slope, band.q)', source)
        self.assertIn('cut_chain("highpass", freq, band.slope, band.q)', source)
        self.assertIn(":width_type=q:w=", source)
        self.assertNotIn("acrossover=split=60 250 800 2500[b0]", source)
        self.assertIn("S.bands", source)
        self.assertIn("S.eq", source)
        # The band graph must measure only the two fields the meter reads.
        # Measuring every astats parameter on 2N+2 channels made a 16-band EQ
        # cost most of a core; the lean form is the fast path.
        self.assertIn("measure_perchannel=Peak_level+RMS_level", source)
        self.assertIn("measure_overall=none", source)
        self.assertIn("ASTATS_BANDS_LEGACY", source)
        # The analyser goes first and the compressor after it: `af add` would
        # append to the other script's chain, so the graph is rebuilt with
        # `af set` and an `af` observer puts it back after a profile switch.
        self.assertIn('mp.commandv("af", "set", chain)', source)
        self.assertIn('mp.observe_property("af"', source)
        self.assertNotIn('"af", "add"', source)
        # RMS and peak travel together, and the overall level can be rebuilt
        # from the band powers when wizstats is empty.
        self.assertIn('"bands":', source)
        self.assertIn('"band_peaks":', source)
        self.assertIn("sum_db(band_rms)", source)
        self.assertIn("sum_db(band_peaks)", source)
        self.assertIn("local function main_stat(suffix)", source)
        # Audio heartbeats at 30 Hz without raising the video capture rate.
        self.assertIn("local AUDIO_FPS = 30.0", source)
        self.assertIn("math.max(S.fps, AUDIO_FPS)", source)
        # The removal path must tear the whole analyser down, in any order.
        self.assertIn("{ \"@wizbands\", \"@wizstats\", \"@wiztail\" }", source)


class DirectControlTests(unittest.TestCase):
    @staticmethod
    def args(**overrides):
        values = {
            "lights": "192.168.1.5",
            "hex": None,
            "temp": None,
            "brightness": None,
            "scene": None,
            "speed": None,
            "power": None,
            "dry_run": True,
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    def run_quiet(self, args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = m.run_set(args)
        return code, out.getvalue(), err.getvalue()

    def test_sets_color_and_brightness(self):
        code, out, _err = self.run_quiet(self.args(hex="#ff8800", brightness=40))
        self.assertEqual(code, 0)
        self.assertIn("'r': 255", out)
        self.assertIn("'g': 136", out)
        self.assertIn("'dimming': 40", out)

    def test_sets_scene_and_speed(self):
        code, out, _err = self.run_quiet(self.args(scene=3, speed=120))
        self.assertEqual(code, 0)
        self.assertIn("'sceneId': 3", out)
        self.assertIn("'speed': 120", out)

    def test_power_off(self):
        code, out, _err = self.run_quiet(self.args(power="off"))
        self.assertEqual(code, 0)
        self.assertIn("setState", out)
        self.assertIn("'state': False", out)

    def test_power_on(self):
        code, out, _err = self.run_quiet(self.args(power="on"))
        self.assertEqual(code, 0)
        self.assertIn("'state': True", out)

    def test_rejects_bad_combinations(self):
        cases = [
            {"hex": "nope"},
            {"hex": "#ff8800", "temp": 3000},
            {"temp": 1000},
            {"speed": 50},
            {"scene": 1000},
            {"power": "off", "brightness": 50},
            {},
            {"lights": "not-an-ip", "hex": "#ff8800"},
        ]
        for overrides in cases:
            with self.subTest(overrides=overrides):
                code, _out, err = self.run_quiet(self.args(**overrides))
                self.assertEqual(code, 2)
                self.assertIn("error:", err)

    def test_invalid_input_does_not_scan(self):
        args = self.args(lights="", hex="nope")
        with mock.patch.dict(os.environ, {"WIZ_LIGHTS": "", "WIZ_LIGHT_IPS": ""}):
            with mock.patch.object(m, "discover_lights") as discover:
                code, _out, err = self.run_quiet(args)
        discover.assert_not_called()
        self.assertEqual(code, 2)
        self.assertIn("expected a hex color", err)

    def test_ipv4_validation(self):
        self.assertTrue(m.is_ipv4("192.168.1.5"))
        self.assertFalse(m.is_ipv4("192.168.1"))
        self.assertFalse(m.is_ipv4("example.com"))
        self.assertFalse(m.is_ipv4("999.1.1.1"))


class SenderTests(unittest.TestCase):
    def test_dry_run_deduplicates(self):
        sender = m.WizSender(dry_run=True)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            sender.set_color("127.0.0.1", (1, 2, 3), 80)
            sender.set_color("127.0.0.1", (1, 2, 3), 80)
        self.assertEqual(len(buffer.getvalue().splitlines()), 1)

    def test_dry_run_sends_changes(self):
        sender = m.WizSender(dry_run=True)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            sender.set_color("127.0.0.1", (1, 2, 3), 80)
            sender.set_color("127.0.0.1", (4, 5, 6), 80)
        self.assertEqual(len(buffer.getvalue().splitlines()), 2)

    def test_query_lights_without_ips(self):
        self.assertEqual(m.query_lights([]), {})


def _fake_decision(**over):
    base = dict(
        mood="party", confidence=0.5, reaction_pref="beat", amount_scale=1.2,
        continuous_effect="heartbeat", intensity=1.0,
        continuous_multiplier=1.2,
        transient_events=(SimpleNamespace(kind="beat_pulse"),),
        transient_multiplier=1.4, video_valid=True, audio_valid=True,
        black_confirmed=False,
    )
    base.update(over)
    return SimpleNamespace(**base)


def _neutral_decision():
    import director

    return director.Decision(
        mood="idle", confidence=0.0, reaction_pref=None, amount_scale=1.0,
        continuous_effect=None, intensity=0.0, continuous_multiplier=1.0,
        transient_events=(), transient_multiplier=1.0,
        video_valid=False, audio_valid=False, black_confirmed=False)


class DirectorHelpersTests(unittest.TestCase):
    def test_persistent_due_boundaries(self):
        due = m.director_persistent_due
        self.assertTrue(due(None, 0.0, 2))
        self.assertFalse(due(0.0, 0.49, 2))
        self.assertTrue(due(0.0, 0.5, 2))
        self.assertFalse(due(1.0, 1.99, 1))
        self.assertTrue(due(1.0, 2.0, 1))
        self.assertTrue(due(1.0, 1.25, 5))

    def test_frame_inputs_mapping(self):
        zones = {"all": [1, 2, 3]}
        audio = {"rms": -10.0}
        # fresh frame with zones+audio
        z, a, running, fresh = m.director_frame_inputs(
            {"active": True, "zones": zones, "audio": audio}, 10.0, 9.0)
        self.assertEqual((z, a, running, fresh), (zones, audio, True, True))
        # paused/eof: signals pass through, running False, not fresh
        z, a, running, fresh = m.director_frame_inputs(
            {"active": True, "paused": True, "zones": zones}, 10.0, 9.0)
        self.assertEqual((z, running, fresh), (zones, False, False))
        z, a, running, fresh = m.director_frame_inputs(
            {"active": True, "eof": True, "zones": zones}, 10.0, 9.0)
        self.assertFalse(running)
        self.assertFalse(fresh)
        # capture error: everything invalid
        self.assertEqual(
            m.director_frame_inputs({"active": True, "error": "boom"}, 10.0, 9.0),
            (None, None, False, False))
        # inactive / missing state
        self.assertEqual(m.director_frame_inputs({}, 10.0, 9.0), (None, None, False, False))
        self.assertEqual(m.director_frame_inputs(None, 10.0, 9.0), (None, None, False, False))
        # contentless but recent: not fresh, still within the stale window
        z, a, running, fresh = m.director_frame_inputs(
            {"active": True}, 10.0, 9.5)
        self.assertFalse(fresh)
        # stale: no content beyond the window
        z, a, running, fresh = m.director_frame_inputs(
            {"active": True}, 30.0, 9.5)
        self.assertEqual((z, a, running, fresh), (None, None, False, False))

    def test_stats_block_on_off(self):
        info = {"mood": "party", "confidence": 0.4, "intensity": 0.8,
                "amount_scale": 1.2, "reaction_pref": "beat",
                "continuous_effect": "heartbeat", "transient_kinds": ["beat_pulse"],
                "video_valid": True, "audio_valid": True}
        self.assertIsNone(m.director_stats_block(info, False))
        self.assertIsNone(m.director_stats_block(None, True))
        block = m.director_stats_block(info, True)
        self.assertEqual(block["mood"], "party")
        self.assertEqual(block["transient"], ["beat_pulse"])
        self.assertEqual(block["amount_scale"], 1.2)
        self.assertTrue(block["audio_valid"])

    def test_family_helper(self):
        self.assertEqual(m.director_family("beat"), "audio")
        self.assertEqual(m.director_family("vu"), "audio")
        self.assertEqual(m.director_family("color"), "video")
        self.assertEqual(m.director_family("equalize"), "video")


class DirectorImportClampTests(unittest.TestCase):
    """S3.2: graceful lazy import + sensitivity clamp hardening."""

    def test_load_director_module_missing_returns_none(self):
        saved = sys.modules.get("director")
        sys.modules["director"] = None  # import_module raises ImportError
        try:
            self.assertIsNone(m.load_director_module())
        finally:
            if saved is None:
                sys.modules.pop("director", None)
            else:
                sys.modules["director"] = saved

    def test_load_director_module_present(self):
        import director as director_mod

        loaded = m.load_director_module()
        self.assertIs(loaded, director_mod)
        self.assertTrue(hasattr(loaded, "Director"))

    def test_clamp_director_sensitivity_cases(self):
        clamp_sens = m.clamp_director_sensitivity
        self.assertEqual(clamp_sens(float("nan")), 1.0)
        self.assertEqual(clamp_sens(float("inf")), 1.0)
        self.assertEqual(clamp_sens(float("-inf")), 1.0)
        self.assertEqual(clamp_sens("bad"), 1.0)
        self.assertEqual(clamp_sens(None), 1.0)
        self.assertEqual(clamp_sens(2.5), 2.0)
        self.assertEqual(clamp_sens(-1), 0.0)
        self.assertEqual(clamp_sens(1.5), 1.5)
        self.assertEqual(clamp_sens(0.0), 0.0)


class DirectorSetDirectorTests(unittest.TestCase):
    def test_transient_plane_without_persistent_due(self):
        r = m.Reaction("color", amount=0.8)
        r.set_director(_fake_decision(), sensitivity=1.0, persistent_due=False)
        self.assertEqual(r._dir_transient, 1.4)
        self.assertEqual(r._dir_transient_kinds, ("beat_pulse",))
        self.assertEqual(r._dir_amount_scale, 1.0)
        self.assertEqual(r._dir_continuous, 1.0)
        self.assertEqual(r.mode, "color")

    def test_persistent_due_applies_amount_and_continuous(self):
        r = m.Reaction("color", amount=0.8)
        r.set_director(_fake_decision(reaction_pref=None), sensitivity=1.0, persistent_due=True)
        self.assertAlmostEqual(r._dir_amount_scale, 1.2)
        self.assertAlmostEqual(r._dir_continuous, 1.2)

    def test_persistent_same_family_set_mode(self):
        r = m.Reaction("vu", amount=0.8)
        r.set_director(_fake_decision(), sensitivity=1.0, persistent_due=True)
        self.assertEqual(r.mode, "beat")

    def test_sensitivity_zero_neutralizes_and_never_switches(self):
        r = m.Reaction("color", amount=0.8)
        r.set_director(_fake_decision(), sensitivity=1.0, persistent_due=True)
        r.set_director(_fake_decision(), sensitivity=0.0, persistent_due=True)
        self.assertEqual(r._dir_amount_scale, 1.0)
        self.assertEqual(r._dir_continuous, 1.0)
        self.assertEqual(r._dir_transient, 1.0)
        self.assertEqual(r.mode, "color")

    def test_sensitivity_zero_same_family_never_switches(self):
        # Discriminating case (S1.1/S2 micro): the preference IS reachable
        # (vu -> beat, same audio family), so only the sensitivity-0 gate
        # can be what stops the switch — remove it and this test fails.
        r = m.Reaction("vu", amount=0.8)
        strong = _fake_decision(amount_scale=1.3, continuous_multiplier=1.25,
                                transient_multiplier=1.75)
        r.set_director(strong, sensitivity=0.0, persistent_due=True)
        self.assertEqual(r.mode, "vu")
        self.assertEqual(r._dir_amount_scale, 1.0)
        self.assertEqual(r._eff_amount(), r.amount)
        self.assertEqual(r._dir_continuous, 1.0)
        self.assertEqual(r._dir_transient, 1.0)

    def test_sensitivity_two_clamps(self):
        r = m.Reaction("color", amount=0.8)
        strong = _fake_decision(amount_scale=2.0, continuous_multiplier=2.0,
                                transient_multiplier=2.0, reaction_pref=None)
        r.set_director(strong, sensitivity=2.0, persistent_due=True)
        self.assertEqual(r._dir_amount_scale, 1.3)
        self.assertEqual(r._dir_continuous, 1.25)
        self.assertEqual(r._dir_transient, 1.75)

    def test_amount_zero_vetoes_everything(self):
        r = m.Reaction("vu", amount=0.0)
        r.set_director(_fake_decision(), sensitivity=2.0, persistent_due=True)
        self.assertEqual(r.mode, "vu")
        self.assertEqual(r._dir_amount_scale, 1.0)
        self.assertEqual(r._dir_continuous, 1.0)
        self.assertEqual(r._dir_transient, 1.0)
        self.assertEqual(r._eff_amount(), 0.0)

    def test_anti_double_pulse_beat_and_cut(self):
        r = m.Reaction("beat", amount=0.8)
        r.set_director(_fake_decision(), sensitivity=1.0, persistent_due=True)
        self.assertEqual(r._dir_transient, 1.0)  # beat event ignored in beat mode
        self.assertAlmostEqual(r._dir_continuous, 1.2)  # continuous still applies
        r2 = m.Reaction("cut", amount=0.8)
        cut_dec = _fake_decision(reaction_pref=None,
                                 transient_events=(SimpleNamespace(kind="cut"),))
        r2.set_director(cut_dec, sensitivity=1.0, persistent_due=False)
        self.assertEqual(r2._dir_transient, 1.0)

    def test_group_dynamics_override_survives_set_director(self):
        r = m.Reaction("beat", amount=0.8)
        r.set_group_dynamics({"192.0.2.11": {"threshold": -12.0, "punch": 2.0}})
        r.set_director(_fake_decision(), sensitivity=1.0, persistent_due=True)
        params = r._dynamics_for("192.0.2.11")
        self.assertEqual(params["threshold"], -12.0)
        self.assertEqual(params["punch"], 2.0)


class DirectorEffectGateTests(unittest.TestCase):
    """S6: per-effect gates on the multipliers only (never amount/mood)."""

    def test_master_off_forces_multipliers_but_keeps_amount(self):
        r = m.Reaction("color", amount=0.8)
        dec = _fake_decision(reaction_pref=None)
        r.set_director(dec, sensitivity=1.0, persistent_due=True,
                       effect_gates={"master": False})
        self.assertEqual(r._dir_continuous, 1.0)
        self.assertEqual(r._dir_transient, 1.0)
        self.assertAlmostEqual(r._dir_amount_scale, 1.2)  # amount NOT gated

    def test_continuous_gate_only_blocks_its_effect(self):
        dec = _fake_decision(reaction_pref=None, continuous_effect="breathing")
        r = m.Reaction("color", amount=0.8)
        r.set_director(dec, sensitivity=1.0, persistent_due=True,
                       effect_gates={"breathing": False})
        self.assertEqual(r._dir_continuous, 1.0)
        self.assertAlmostEqual(r._dir_transient, 1.4)  # transient untouched
        r2 = m.Reaction("color", amount=0.8)
        r2.set_director(dec, sensitivity=1.0, persistent_due=True,
                        effect_gates={"heartbeat": False})
        self.assertAlmostEqual(r2._dir_continuous, 1.2)  # other gate open

    def test_beat_and_flash_gates_ignore_aggregate(self):
        beat_dec = _fake_decision(reaction_pref=None)
        r = m.Reaction("color", amount=0.8)
        r.set_director(beat_dec, sensitivity=1.0, persistent_due=False,
                       effect_gates={"beat_pulse": False})
        self.assertEqual(r._dir_transient, 1.0)
        flash_dec = _fake_decision(
            reaction_pref=None,
            transient_events=(SimpleNamespace(kind="jump_scare"),))
        r2 = m.Reaction("color", amount=0.8)
        r2.set_director(flash_dec, sensitivity=1.0, persistent_due=False,
                        effect_gates={"flash": False})
        self.assertEqual(r2._dir_transient, 1.0)
        # Same flash decision with the gate open applies normally.
        r3 = m.Reaction("color", amount=0.8)
        r3.set_director(flash_dec, sensitivity=1.0, persistent_due=False,
                        effect_gates={"flash": True})
        self.assertAlmostEqual(r3._dir_transient, 1.4)

    def test_all_on_is_identical_to_no_gates_golden(self):
        dec = _fake_decision(reaction_pref=None)
        gated = m.Reaction("color", amount=0.8)
        gated.set_director(dec, sensitivity=1.0, persistent_due=True,
                           effect_gates=m.director_effect_gates_from_args(
                               SimpleNamespace()))
        plain = m.Reaction("color", amount=0.8)
        plain.set_director(dec, sensitivity=1.0, persistent_due=True)
        self.assertEqual(gated._dir_amount_scale, plain._dir_amount_scale)
        self.assertEqual(gated._dir_continuous, plain._dir_continuous)
        self.assertEqual(gated._dir_transient, plain._dir_transient)
        self.assertEqual(gated._dir_transient_kinds, plain._dir_transient_kinds)

    def test_amount_zero_veto_precedes_gates(self):
        r = m.Reaction("color", amount=0.0)
        r.set_director(_fake_decision(reaction_pref=None), sensitivity=2.0,
                       persistent_due=True,
                       effect_gates={"master": True, "breathing": True})
        self.assertEqual(r._dir_amount_scale, 1.0)
        self.assertEqual(r._dir_continuous, 1.0)
        self.assertEqual(r._dir_transient, 1.0)

    def test_gates_from_args_mapping(self):
        gates = m.director_effect_gates_from_args(SimpleNamespace(
            director_effects=False, director_effect_candle=False,
            director_effect_beat=False))
        self.assertFalse(gates["master"])
        self.assertFalse(gates["candle_flicker"])
        self.assertFalse(gates["beat_pulse"])
        self.assertTrue(gates["breathing"])
        self.assertTrue(gates["flash"])


class SignalPayloadTests(unittest.TestCase):
    """S6 pure helpers: read/freshness/substitution/synthesis."""

    def test_read_signal_payload_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope.json"
            self.assertIsNone(m.read_signal_payload(missing))
            bad = Path(tmp) / "bad.json"
            bad.write_text("{nope", encoding="utf-8")
            self.assertIsNone(m.read_signal_payload(bad))
            nondict = Path(tmp) / "list.json"
            nondict.write_text("[1, 2]", encoding="utf-8")
            self.assertIsNone(m.read_signal_payload(nondict))
            good = Path(tmp) / "good.json"
            good.write_text('{"valid": true, "zones": {}}', encoding="utf-8")
            self.assertEqual(m.read_signal_payload(good),
                             {"valid": True, "zones": {}})

    def test_freshness_edges_and_ttl_clamp(self):
        fresh = m.signal_payload_fresh
        self.assertTrue(fresh({"ttl_s": 2.0}, 1.9))
        self.assertFalse(fresh({"ttl_s": 2.0}, 2.0))   # == ttl is stale
        self.assertFalse(fresh({"ttl_s": 2.0}, 2.1))
        self.assertTrue(fresh({}, 1.9))                # default ttl 2.0
        self.assertFalse(fresh({"ttl_s": "x"}, 2.5))
        self.assertTrue(fresh({"ttl_s": 100.0}, 9.9))  # clamped to 10
        self.assertFalse(fresh({"ttl_s": 100.0}, 10.0))
        self.assertTrue(fresh({"ttl_s": 0.1}, 0.9))    # clamped to 1

    def test_apply_screen_zones_substitutes_and_clears_mpv_flags(self):
        state = {"zones": {"all": [1, 1, 1]}, "grid_stats": {"mean": 1},
                 "error": "grab failed", "paused": True, "audio": {"rms": -20}}
        payload = {"valid": True, "zones": {"all": [9, 9, 9]},
                   "grid_stats": {"mean": 5.0}}
        eff = m.apply_screen_zones(state, payload)
        self.assertEqual(eff["zones"], {"all": [9, 9, 9]})
        self.assertEqual(eff["grid_stats"], {"mean": 5.0})
        self.assertNotIn("error", eff)
        self.assertNotIn("paused", eff)
        self.assertEqual(state["zones"], {"all": [1, 1, 1]})  # input untouched
        # Non-dict grid_stats is dropped, never passed through.
        eff2 = m.apply_screen_zones(state, {"valid": True,
                                            "zones": {"all": [2, 2, 2]},
                                            "grid_stats": [1, 2]})
        self.assertNotIn("grid_stats", eff2)

    def test_apply_screen_zones_missing_payload_invents_nothing(self):
        state = {"zones": {"all": [1, 1, 1]}, "grid_stats": {"mean": 1}}
        for payload in (None, {"valid": False, "zones": {"all": [3, 3, 3]}},
                        {"valid": True, "zones": None}, "junk"):
            eff = m.apply_screen_zones(state, payload)
            self.assertNotIn("zones", eff)
            self.assertNotIn("grid_stats", eff)
        # Screen selected but no payload -> the frame gate sees no zones:
        # Director clock does not advance on this state.
        eff = m.apply_screen_zones(state, None)
        self.assertFalse(m.director_sample_clock_updates(eff, False))

    def test_synthesize_system_audio_feeds_read_audio(self):
        payload = {
            "valid": True, "rms_db": -18.0, "peak_db": -9.0, "crest_db": 9.0,
            "bands_db": [-30.0, -24.0, -20.0, -18.0, -22.0, -26.0, -30.0, -34.0],
            "band_peaks_db": [None] * 8,
        }
        audio = m.synthesize_system_audio(payload)
        self.assertEqual(set(audio), {"rms", "peak", "crest", "zcr", "l", "r",
                                      "bands", "band_peaks"})
        self.assertEqual(audio["rms"], -18.0)
        self.assertEqual(audio["bands"], payload["bands_db"])
        self.assertEqual(audio["band_peaks"], [None] * 8)  # not copied bands
        r = m.Reaction("vu", amount=0.8)
        r._read_audio(0.0, audio, {}, ["192.0.2.11"], None)  # must not raise
        self.assertTrue(any(v is not None for v in r.band_db))
        # Missing peaks key entirely also tolerates.
        payload2 = dict(payload)
        del payload2["band_peaks_db"]
        audio2 = m.synthesize_system_audio(payload2)
        self.assertIsNone(audio2["band_peaks"])
        r2 = m.Reaction("vu", amount=0.8)
        r2._read_audio(0.0, audio2, {}, ["192.0.2.11"], None)
        # Invalid payload -> audio absent in the effective state.
        eff = m.apply_system_audio({"audio": {"rms": -1}}, {"valid": False})
        self.assertNotIn("audio", eff)
        eff = m.apply_system_audio({"audio": {"rms": -1}}, None)
        self.assertNotIn("audio", eff)


class SourceFlagParserTests(unittest.TestCase):
    def test_help_parses_with_new_boolean_optional_flags(self):
        # Regression: passing both --director-effect-X and the explicit
        # --no- form to BooleanOptionalAction raised ValueError at
        # parser construction, breaking even --help.
        with self.assertRaises(SystemExit) as caught:
            m.main(["--help"])
        self.assertEqual(caught.exception.code, 0)


class DirectorSetModeTests(unittest.TestCase):
    def test_cross_family_ignored(self):
        r = m.Reaction("vu", amount=0.8)
        self.assertFalse(r.set_mode("color"))
        self.assertEqual(r.mode, "vu")
        r2 = m.Reaction("color", amount=0.8)
        self.assertFalse(r2.set_mode("beat"))
        self.assertEqual(r2.mode, "color")
        self.assertFalse(r2.set_mode("nope"))

    def test_profile_preserved_and_params_match_fresh(self):
        r = m.Reaction("vu", amount=0.8, profile="strong")
        self.assertTrue(r.set_mode("beat"))
        fresh = m.Reaction("beat", amount=0.8, profile="strong")
        for attr in ("beat_threshold", "beat_cooldown", "beat_span",
                     "beat_attack", "beat_release", "audio_threshold",
                     "audio_ceiling", "audio_attack", "audio_release", "audio_punch"):
            self.assertEqual(getattr(r, attr), getattr(fresh, attr), attr)
        self.assertEqual(r.profile, "strong")

    def test_explicit_dyn_override_survives_set_mode(self):
        r = m.Reaction("vu", amount=0.8, threshold=-9.0)
        self.assertTrue(r.set_mode("beat"))
        self.assertEqual(r.audio_threshold, -9.0)

    def test_recalibration_no_fabricated_first_pulse(self):
        lights = ["192.0.2.11", "192.0.2.12"]
        quiet = {"audio": {"rms": -40.0, "peak": -34.0, "bands": [-40.0] * 8,
                           "band_peaks": [-34.0] * 8, "crest": 6.0}}
        loud = {"audio": {"rms": -6.0, "peak": -1.0, "bands": [-8.0] * 8,
                          "band_peaks": [-2.0] * 8, "crest": 5.0}}
        louder = {"audio": {"rms": -3.0, "peak": 0.0, "bands": [-4.0] * 8,
                            "band_peaks": [-1.0] * 8, "crest": 3.0}}
        r = m.Reaction("vu", amount=0.8)
        for i in range(3):
            r.update(i * 0.033, quiet, {}, lights, ["left", "right"])
        self.assertTrue(r.set_mode("beat"))
        r.update(0.2, loud, {}, lights, ["left", "right"])
        # first loud frame only seeds the baseline: no pulse, steady dimming
        self.assertIsNone(r.beat_at)
        steady = int(round(100 * (1.0 - r.beat_span * r.amount)))
        self.assertEqual(r.dimming(lights[0], 100, 0.2, 0.033), steady)
        # a genuine further jump then fires
        r.update(0.3, louder, {}, lights, ["left", "right"])
        self.assertIsNotNone(r.beat_at)

    def test_recalibration_beat_vu_beat_no_fabricated_pulse(self):
        # Discriminating case: without the comparator reset in set_mode,
        # the sustained loud level after vu->beat would re-fire from the
        # pre-switch baseline. With the reset, the first frame only seeds.
        lights = ["192.0.2.11", "192.0.2.12"]
        quiet = {"audio": {"rms": -40.0, "peak": -34.0, "bands": [-40.0] * 8,
                           "band_peaks": [-34.0] * 8, "crest": 6.0}}
        loud = {"audio": {"rms": -6.0, "peak": -1.0, "bands": [-8.0] * 8,
                          "band_peaks": [-2.0] * 8, "crest": 5.0}}
        louder = {"audio": {"rms": -2.0, "peak": 0.0, "bands": [-2.0] * 8,
                            "band_peaks": [-1.0] * 8, "crest": 2.0}}
        r = m.Reaction("beat", amount=0.8)
        for i in range(3):
            r.update(i * 0.033, quiet, {}, lights, ["left", "right"])
        r.update(0.132, loud, {}, lights, ["left", "right"])  # fires beat
        fired_at = r.beat_at
        self.assertIsNotNone(fired_at)
        self.assertTrue(r.set_mode("vu"))
        for i in range(2):
            r.update(0.165 + i * 0.033, quiet, {}, lights, ["left", "right"])
        self.assertTrue(r.set_mode("beat"))
        # sustained loud level: first post-switch frame only seeds baselines
        r.update(0.264, loud, {}, lights, ["left", "right"])
        self.assertEqual(r.beat_at, fired_at)
        steady = int(round(100 * (1.0 - r.beat_span * r.amount)))
        self.assertEqual(r.dimming(lights[0], 100, 0.264, 0.033), steady)
        # a genuine further jump fires (baseline seeded, cooldown elapsed)
        r.update(0.297, louder, {}, lights, ["left", "right"])
        self.assertGreater(r.beat_at, fired_at)
        r.update(0.330, louder, {}, lights, ["left", "right"])
        self.assertGreater(r.dimming(lights[0], 100, 0.330, 0.033), steady)

    def test_cooldown_timestamp_preserved_across_switch(self):
        lights = ["192.0.2.11", "192.0.2.12"]
        quiet = {"audio": {"rms": -40.0, "peak": -34.0, "bands": [-40.0] * 8,
                           "band_peaks": [-34.0] * 8, "crest": 6.0}}
        loud = {"audio": {"rms": -6.0, "peak": -1.0, "bands": [-8.0] * 8,
                          "band_peaks": [-2.0] * 8, "crest": 5.0}}
        louder = {"audio": {"rms": -2.0, "peak": 0.0, "bands": [-2.0] * 8,
                            "band_peaks": [-1.0] * 8, "crest": 2.0}}
        r = m.Reaction("beat", amount=0.8)
        r.update(0.0, quiet, {}, lights, ["left", "right"])
        r.update(0.033, loud, {}, lights, ["left", "right"])  # seeds baseline
        r.update(0.066, louder, {}, lights, ["left", "right"])  # fires beat
        fired_at = r.beat_at
        self.assertIsNotNone(fired_at)
        self.assertTrue(r.set_mode("vu"))
        self.assertTrue(r.set_mode("beat"))
        self.assertEqual(r.beat_at, fired_at)


class DirectorCompositionTests(unittest.TestCase):
    """Precedence against the real apply_mix (S2 requirement 5)."""

    def test_hold_wins_exactly_over_director_modulation(self):
        r = m.Reaction("color", amount=0.8)
        r.set_director(_fake_decision(reaction_pref=None), sensitivity=1.0,
                       persistent_due=True)
        modulated_dimming = r.dimming("192.0.2.11", 100, 0.0, 0.1)
        rgb, dimming, silent = m.apply_mix(
            (200, 100, 50), modulated_dimming,
            {"hold": {"rgb": (10, 20, 30), "dim": 44}}, {})
        self.assertEqual((rgb, dimming, silent), ((10, 20, 30), 44, False))

    def test_partial_group_hold_only_held_tracks_fixed(self):
        held = m.apply_mix((200, 100, 50), 90, {"hold": {"rgb": (1, 2, 3), "dim": 33}}, {})
        free = m.apply_mix((100, 100, 100), 80, {"gain": 0.5}, {})
        self.assertEqual(held[0], (1, 2, 3))
        self.assertEqual(held[1], 33)
        self.assertEqual(free[1], 40)  # gain still applies to the rest

    def test_mute_solo_silence_even_with_flash(self):
        # Mute/solo silence lives in mix_silenced (applied by MixOutput
        # after apply_mix); a strong dimming value changes nothing there.
        self.assertTrue(m.mix_silenced({"mute": True}, {}, {}, {}))
        self.assertTrue(m.mix_silenced({}, {}, {"a": {"solo": True}, "b": {}}, {}))
        self.assertFalse(m.mix_silenced({"solo": True}, {}, {"a": {"solo": True}}, {}))

    def test_precedence_under_director_flash_real_chain(self):
        # Real chain: Director flash installed on the Reaction -> dimming()
        # modulated -> apply_mix/MixOutput. Bus silence and master win.
        r = m.Reaction("color", amount=0.8)
        flash = _fake_decision(
            reaction_pref=None, amount_scale=1.0, continuous_multiplier=1.0,
            transient_events=(SimpleNamespace(kind="jump_scare"),),
            transient_multiplier=1.75)
        r.set_director(flash, sensitivity=1.0, persistent_due=False)
        modulated = r.dimming("192.0.2.11", 40, 0.0, 0.1)
        self.assertEqual(modulated, 70)  # 40 * 1.75, Director flash applied
        # (a) track muted in the bus: MixOutput silences despite the flash
        sender = m.WizSender(dry_run=True)
        out = m.MixOutput(sender)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            sent = out.send("192.0.2.11", (200, 100, 50), modulated,
                            {"mute": True}, None, {}, {}, {})
        self.assertFalse(sent)
        self.assertNotIn("setPilot", buffer.getvalue())
        # (b) master mute silences in apply_mix despite the flash; master
        # gain 0.5 halves the modulated dimming exactly.
        rgb, dimming, silent = m.apply_mix(
            (200, 100, 50), modulated, {}, {}, {"mute": True})
        self.assertTrue(silent)
        rgb, dimming, silent = m.apply_mix(
            (200, 100, 50), modulated, {}, {}, {"gain": 0.5})
        self.assertFalse(silent)
        self.assertEqual(dimming, 35)

    def test_master_gain_and_mute_mandate(self):
        rgb, dimming, silent = m.apply_mix(
            (100, 100, 100), 80, {}, {}, {"gain": 0.5})
        self.assertEqual(dimming, 40)
        rgb, dimming, silent = m.apply_mix(
            (100, 100, 100), 80, {}, {}, {"gain": 1.0, "mute": True})
        self.assertTrue(silent)


class DirectorStalenessTests(unittest.TestCase):
    def test_neutral_install_restores_neutral_multipliers(self):
        r = m.Reaction("color", amount=0.8)
        r.set_director(_fake_decision(reaction_pref=None), sensitivity=1.0,
                       persistent_due=True)
        self.assertNotEqual(r._dir_continuous, 1.0)
        r.set_director(_neutral_decision(), sensitivity=1.0, persistent_due=True)
        self.assertEqual(r._dir_amount_scale, 1.0)
        self.assertEqual(r._dir_continuous, 1.0)
        self.assertEqual(r._dir_transient, 1.0)
        self.assertEqual(r.mode, "color")

    def test_running_false_freezes_director(self):
        import director as director_mod

        d = director_mod.Director()
        zones = {"all": [200, 180, 160], "left": [200, 180, 160],
                 "right": [200, 180, 160], "top": [200, 180, 160],
                 "bottom": [200, 180, 160], "thirds": [[200, 180, 160]] * 3}
        dec = None
        for i in range(30):
            dec = d.step(i * 0.5,
                         director_mod.visual_from_zones(i, i * 0.5, zones=zones),
                         director_mod.audio_from_lua(
                             i, i * 0.5,
                             audio={"rms": -6.0, "peak": -1.0, "bands": [-8.0] * 8}))
        mood_before = dec.mood
        frozen = d.step(100.0, running=False)
        self.assertEqual(frozen.mood, mood_before)
        self.assertEqual(frozen.continuous_multiplier, 1.0)
        self.assertEqual(frozen.transient_multiplier, 1.0)
        self.assertEqual(frozen.transient_events, ())


class DirectorDefaultOffTests(unittest.TestCase):
    def test_fresh_reaction_neutral_director_fields(self):
        r = m.Reaction("equalize", amount=0.8)
        self.assertEqual(r._dir_amount_scale, 1.0)
        self.assertEqual(r._dir_continuous, 1.0)
        self.assertEqual(r._dir_transient, 1.0)
        self.assertEqual(r._eff_amount(), r.amount)

    def test_golden_dimming_without_director(self):
        # Golden sequence captured from the shipped engine (no Director
        # installed): equalize dimming over synthetic zone frames.
        r = m.Reaction("equalize", amount=0.8, profile="balanced")
        lights = ["192.0.2.11", "192.0.2.12"]
        out = []
        for i, rgb in enumerate([(128, 128, 128), (200, 180, 160),
                                 (90, 100, 130), (240, 230, 220)]):
            state = {"zones": {"all": list(rgb), "left": list(rgb),
                               "right": list(rgb), "top": list(rgb),
                               "bottom": list(rgb), "thirds": [list(rgb)] * 3}}
            r.update(i * 0.1, state, {ip: rgb for ip in lights},
                     lights, ["left", "right"])
            out.append(r.dimming(lights[0], 100, i * 0.1, 0.1))
        self.assertEqual(out, [90, 89, 89, 87])


class DirectorSignalClockTests(unittest.TestCase):
    """S2.1: Director staleness runs on its own last-valid-signal clock."""

    def test_sample_clock_updates_cases(self):
        upd = m.director_sample_clock_updates
        zones = {"all": [1, 2, 3]}
        audio = {"rms": -10.0}
        self.assertFalse(upd({"active": True}, False))                      # heartbeat: nothing
        self.assertFalse(upd({"active": True}, True))                       # heartbeat, audio fam
        self.assertFalse(upd({"active": True, "error": "x", "zones": zones}, True))
        self.assertFalse(upd({"active": False, "zones": zones}, True))
        self.assertFalse(upd(None, True))
        self.assertTrue(upd({"active": True, "zones": zones}, False))       # video zones
        self.assertTrue(upd({"active": True, "zones": zones}, True))
        # audio-only file under a video reaction: audio present, no zones
        self.assertFalse(upd({"active": True, "audio": audio}, False))
        self.assertTrue(upd({"active": True, "audio": audio}, True))
        # paused/eof WITH content counts (freeze semantics preserved)
        self.assertTrue(upd({"active": True, "paused": True, "zones": zones}, False))
        self.assertTrue(upd({"active": True, "eof": True, "audio": audio}, True))
        # paused/eof WITHOUT content does not (declared edge)
        self.assertFalse(upd({"active": True, "paused": True}, False))
        self.assertFalse(upd({"active": True, "eof": True}, True))

    def test_is_stale_boundaries(self):
        stale = m.director_is_stale
        self.assertTrue(stale(10.0, None))
        self.assertFalse(stale(13.0, 10.0))   # exactly 3.0 s: not stale
        self.assertTrue(stale(13.5, 10.0))
        self.assertFalse(stale(10.0, 10.0))

    def test_heartbeat_regression_neutralizes_and_recovers_clean(self):
        import director as director_mod

        d = director_mod.Director()
        r = m.Reaction("color", amount=0.8)
        last_persistent = None
        last_signal = None
        seq_v = 0
        t = 0.0

        def zones_state(rgb):
            return {"active": True, "zones": {
                "all": list(rgb), "left": list(rgb), "right": list(rgb),
                "top": list(rgb), "bottom": list(rgb), "thirds": [list(rgb)] * 3}}

        # (i) valid party session (sawtooth audio + static saturated zones,
        # the canonical party shape) installs a non-neutral override
        dec = None
        for i in range(44):
            state = zones_state((90, 80, 255))
            lift = (i % 4) * 5
            bands = [-32 + lift, -28 + lift, -22 + lift, -16 + lift,
                     -10 + lift, -6 + lift, -3 + lift, -2 + lift]
            audio = {"rms": -8.0, "peak": -1.0, "crest": 14.0, "bands": bands}
            state["audio"] = audio
            if m.director_sample_clock_updates(state, r.audio):
                last_signal = t
            seq_v += 1
            dec = d.step(t, director_mod.visual_from_zones(seq_v, t, zones=state["zones"]),
                         director_mod.audio_from_lua(i, t, audio=audio), family="video")
            due = m.director_persistent_due(last_persistent, t, 2)
            if due:
                last_persistent = t
            r.set_director(dec, 1.0, persistent_due=due)
            t += 0.5
        self.assertEqual(dec.mood, "party")
        self.assertNotEqual(r._dir_amount_scale, 1.0)
        last_signal_at_phase1 = last_signal
        self.assertIsNotNone(last_signal_at_phase1)

        # (ii) file change: bare heartbeats every 500 ms; the general
        # state-activity clock refreshes (last_state_at mirror) but the
        # Director clock must not — neutralization happens anyway.
        neutral_at = None
        last_state_at = t
        phase2_events = []
        for _ in range(14):
            hb = {"active": True}
            last_state_at = t  # general activity clock refreshes every tick
            if m.director_sample_clock_updates(hb, r.audio):
                last_signal = t
            if m.director_is_stale(t, last_signal) and \
                    m.director_persistent_due(last_persistent, t, 2):
                last_persistent = t
                frozen = d.step(t, None, None, family="video", running=False)
                phase2_events += list(frozen.transient_events)
                r.set_director(m.director_neutral_decision(director_mod.Decision),
                               1.0, persistent_due=True)
                if neutral_at is None:
                    neutral_at = t
            t += 0.5
        self.assertIsNotNone(neutral_at)
        self.assertGreater(neutral_at, last_signal_at_phase1 + 3.0)
        self.assertLessEqual(neutral_at, last_signal_at_phase1 + 3.5)
        self.assertEqual(phase2_events, [])

        # (iii) fully neutralized after the stale window
        self.assertEqual(r._dir_amount_scale, 1.0)
        self.assertEqual(r._dir_continuous, 1.0)
        self.assertEqual(r._dir_transient, 1.0)

        # (iv) recovery with very different zones: recovery re-baseline
        # step first (mirroring run_sync), then the fresh step fabricates
        # nothing despite the brightness/color jump.
        state2 = zones_state((10, 10, 40))
        if m.director_sample_clock_updates(state2, r.audio):
            last_signal = t
        d.step(t, None, None, family="video", running=False)
        seq_v += 1
        dec = d.step(t, director_mod.visual_from_zones(seq_v, t, zones=state2["zones"]),
                     None, family="video")
        self.assertEqual(dec.transient_events, ())
        self.assertEqual(dec.transient_multiplier, 1.0)
        # subsequent steps run normally
        for _ in range(6):
            t += 0.5
            seq_v += 1
            dec = d.step(t, director_mod.visual_from_zones(
                seq_v, t, zones=state2["zones"]), None, family="video")
        self.assertFalse(dec.video_valid is False and dec.mood == "party")


class DirectorGridStatsTests(unittest.TestCase):
    """S3: Lua grid_stats -> director_grid_stats -> VisualSignal -> §7."""

    BLACK = {"mean": 1.0, "std": 0.5, "p95": 2, "zero_frac": 0.99}
    DARK_ZONES = {"all": [4, 4, 4], "left": [4, 4, 4], "right": [4, 4, 4],
                  "top": [4, 4, 4], "bottom": [4, 4, 4],
                  "thirds": [[4, 4, 4]] * 3}

    def test_full_path_values(self):
        import director as director_mod

        state = {"active": True, "zones": self.DARK_ZONES, "grid_stats": dict(self.BLACK)}
        stats = m.director_grid_stats(state)
        self.assertEqual(stats, self.BLACK)
        sig = director_mod.visual_from_zones(1, 0.0, zones=state["zones"],
                                             grid_stats=stats)
        self.assertEqual(sig.grid_mean, 1.0)
        self.assertEqual(sig.grid_std, 0.5)
        self.assertEqual(sig.grid_p95, 2)
        self.assertEqual(sig.zero_frac, 0.99)

    def test_black_confirms_after_three_samples(self):
        import director as director_mod

        d = director_mod.Director()
        dec = None
        for i in range(3):
            sig = director_mod.visual_from_zones(
                i, i * 0.5, zones=self.DARK_ZONES, grid_stats=dict(self.BLACK))
            dec = d.step(i * 0.5, sig, None, family="video")
        self.assertTrue(dec.black_confirmed)
        self.assertFalse(dec.video_valid)

    def test_legit_dark_structured_scene_never_confirms(self):
        import director as director_mod

        d = director_mod.Director()
        dec = None
        for i in range(12):
            sig = director_mod.visual_from_zones(
                i, i * 0.5, zones=self.DARK_ZONES,
                grid_stats={"mean": 9.0, "std": 18.0, "p95": 55, "zero_frac": 0.35})
            dec = d.step(i * 0.5, sig, None, family="video")
            self.assertFalse(dec.black_confirmed)
            self.assertTrue(dec.video_valid)

    def test_old_lua_without_grid_stats(self):
        import director as director_mod

        state = {"active": True, "zones": self.DARK_ZONES}  # no grid_stats key
        self.assertIsNone(m.director_grid_stats(state))
        sig = director_mod.visual_from_zones(1, 0.0, zones=self.DARK_ZONES,
                                             grid_stats=m.director_grid_stats(state))
        self.assertIsNone(sig.grid_mean)
        self.assertIsNone(sig.grid_std)
        self.assertIsNone(sig.grid_p95)
        self.assertIsNone(sig.zero_frac)
        d = director_mod.Director()
        dec = None
        for i in range(5):
            dec = d.step(i * 0.5,
                         director_mod.visual_from_zones(
                             10 + i, i * 0.5, zones=self.DARK_ZONES),
                         None, family="video")
            self.assertFalse(dec.black_confirmed)
        # Reaction behaviour unchanged without grid stats (color mode:
        # dimming stays neutral on the same synthetic frame).
        r = m.Reaction("color", amount=0.8)
        raw = {"192.0.2.11": m.zone_color(self.DARK_ZONES, "left")}
        r.update(0.0, {"zones": self.DARK_ZONES}, raw,
                 ["192.0.2.11"], ["left"])
        self.assertEqual(list(raw["192.0.2.11"]), [4, 4, 4])
        self.assertEqual(r.dimming("192.0.2.11", 100, 0.0, 0.1), 100)

    def test_s31_precision_boundary_not_black(self):
        # S3.1 regression (real user case, 112x112 grid): true stats sit
        # just OUTSIDE the suspect thresholds (std 1.20428 > 1.2,
        # zero_frac 0.9799904 < 0.98) and must never confirm black. The
        # old %.2f/%.4f emission rounded them onto the thresholds
        # (std 1.20, zero_frac 0.9800) and DID confirm — see control below.
        import director as director_mod

        lua_source = (
            Path(__file__).resolve().parents[1] / "lua" / "wiz_ambilight.lua"
        ).read_text(encoding="utf-8")
        self.assertIn('"mean":%.6f,"std":%.6f', lua_source)
        self.assertIn('"zero_frac":%.6f', lua_source)
        self.assertNotIn('"mean":%.2f,"std":%.2f', lua_source)
        self.assertNotIn('"zero_frac":%.4f', lua_source)

        true_stats = {"mean": 0.17208, "std": 1.20428, "p95": 0, "zero_frac": 0.9799904}

        def reround(stats, mean_fmt, std_fmt, zero_fmt):
            return {
                "mean": float(f"{stats['mean']:.{mean_fmt}f}"),
                "std": float(f"{stats['std']:.{std_fmt}f}"),
                "p95": stats["p95"],
                "zero_frac": float(f"{stats['zero_frac']:.{zero_fmt}f}"),
            }

        # New %.6f emission: re-read values stay outside the thresholds.
        new_stats = reround(true_stats, 6, 6, 6)
        self.assertGreater(new_stats["std"], director_mod.BLACK_STD_MAX)
        self.assertLess(new_stats["zero_frac"], director_mod.BLACK_ZERO_MIN)
        d = director_mod.Director()
        dec = None
        for i in range(3):
            state = {"active": True, "zones": self.DARK_ZONES,
                     "grid_stats": new_stats}
            sig = director_mod.visual_from_zones(
                i, i * 0.5, zones=state["zones"],
                grid_stats=m.director_grid_stats(state))
            dec = d.step(i * 0.5, sig, None, family="video")
            self.assertFalse(dec.black_confirmed)
            self.assertTrue(dec.video_valid)

        # Control: old %.2f/%.4f rounds ONTO the thresholds and the same
        # case confirms black on the 3rd sample — this is what the %.6f
        # change fixes, and why the assertions above discriminate.
        old_stats = reround(true_stats, 2, 2, 4)
        self.assertLessEqual(old_stats["std"], director_mod.BLACK_STD_MAX)
        self.assertGreaterEqual(old_stats["zero_frac"], director_mod.BLACK_ZERO_MIN)
        d = director_mod.Director()
        dec = None
        for i in range(3):
            state = {"active": True, "zones": self.DARK_ZONES,
                     "grid_stats": old_stats}
            sig = director_mod.visual_from_zones(
                i, i * 0.5, zones=state["zones"],
                grid_stats=m.director_grid_stats(state))
            dec = d.step(i * 0.5, sig, None, family="video")
        self.assertTrue(dec.black_confirmed)
        self.assertFalse(dec.video_valid)

    def test_malformed_grid_stats_is_none(self):
        self.assertIsNone(m.director_grid_stats({"grid_stats": [1, 2]}))
        self.assertIsNone(m.director_grid_stats({"grid_stats": "nope"}))
        self.assertIsNone(m.director_grid_stats({}))
        self.assertIsNone(m.director_grid_stats(None))


if __name__ == "__main__":
    unittest.main()
