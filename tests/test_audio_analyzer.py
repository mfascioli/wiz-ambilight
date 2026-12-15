"""Tests for contrib/audio-analyzer.py (S4b sidecar, deterministic).

No audio server required: the biquad bank, flux/onset tracking, parsers
and command builders are fed synthetic PCM. The real-capture integration
test runs only on a Linux host with parec+pactl and skips otherwise.
"""

import importlib.util
import io
import json
import math
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "audio_analyzer", ROOT / "contrib" / "audio-analyzer.py"
)
aa = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(aa)

RATE = 32000


def sine_pcm(freq, seconds, amplitude=0.5, rate=RATE):
    """Stereo s16le frames of a sine at `freq` Hz (both channels)."""
    count = int(rate * seconds)
    frames = bytearray()
    for i in range(count):
        value = amplitude * math.sin(2.0 * math.pi * freq * i / rate)
        sample = max(-32768, min(32767, int(round(value * 32767))))
        frames += struct.pack("<hh", sample, sample)
    return bytes(frames)


def chunkify(pcm, frames=1024):
    size = frames * 4
    return [pcm[i:i + size] for i in range(0, len(pcm), size) if pcm[i:i + size]]


def feed(analyzer, pcm):
    window = None
    for chunk in chunkify(pcm):
        result = analyzer.process_pcm16(chunk)
        if result is not None:
            window = result
    return window


class BandPlanTests(unittest.TestCase):
    def test_default_plan_mirrors_engine(self):
        plan = aa.default_band_plan()
        self.assertEqual(len(plan), 8)
        expected_freqs = aa.default_eq_freqs(8)
        self.assertEqual([b["freq"] for b in plan],
                         [round(f, 2) for f in expected_freqs])
        self.assertEqual(plan[0]["freq"], 32.0)
        self.assertEqual(plan[-1]["freq"], 16000.0)
        for band in plan:
            self.assertEqual(band["type"], "bell")
            self.assertEqual(band["slope"], 24)
            self.assertEqual(band["q"], 1.4)
            self.assertTrue(band["enabled"])

    def test_custom_eq_plan_valid_and_sanitized(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            path.write_text(json.dumps([
                {"freq": 1000, "type": "lowpass", "slope": 48, "q": 0.9,
                 "gain": 6, "solo": True},
                {"freq": 100, "type": "weird", "slope": 12, "enabled": False},
                {"freq": 5000, "type": "high pass", "slope": 30, "q": 99},
            ]), encoding="utf-8")
            plan = aa.load_band_plan(path)
        self.assertEqual([b["freq"] for b in plan], [100.0, 1000.0, 5000.0])
        self.assertEqual(plan[0]["type"], "bell")       # unknown -> bell
        self.assertFalse(plan[0]["enabled"])
        self.assertEqual(plan[1]["type"], "lowpass")
        self.assertEqual(plan[1]["slope"], 48)
        self.assertNotIn("gain", plan[1])               # gain/lamp/solo ignored
        self.assertEqual(plan[2]["type"], "highpass")   # space removed
        self.assertEqual(plan[2]["slope"], 24)          # 30 snaps to 24
        self.assertEqual(plan[2]["q"], 18.0)            # clamped

    def test_malformed_eq_plan_raises_clearly(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ValueError):
                aa.load_band_plan(bad)
            one = Path(tmp) / "one.json"
            one.write_text(json.dumps([{"freq": 1000}]), encoding="utf-8")
            with self.assertRaises(ValueError):  # below the 2-band clamp
                aa.load_band_plan(one)
            with self.assertRaises(ValueError):
                aa.load_band_plan(Path(tmp) / "missing.json")


class BiquadBankTests(unittest.TestCase):
    def test_sine_at_band3_center_is_max_and_level(self):
        plan = aa.default_band_plan()
        center = plan[3]["freq"]
        analyzer = aa.AudioAnalyzer(plan, rate=RATE)
        window = feed(analyzer, sine_pcm(center, 1.0, amplitude=0.5))
        if window is None:
            window = analyzer.flush_window()
        bands = window["bands_db"]
        self.assertEqual(bands.index(max(bands)), 3)
        expected = 20.0 * math.log10(0.5 / math.sqrt(2.0))  # -9.03 dBFS
        self.assertAlmostEqual(bands[3], expected, delta=1.0)
        self.assertAlmostEqual(window["crest_db"], 3.01, delta=0.6)

    def test_lowpass_and_highpass_attenuation_sides(self):
        plan = [
            {"freq": 200.0, "type": "lowpass", "slope": 24, "q": 1.4, "enabled": True},
            {"freq": 200.0, "type": "highpass", "slope": 24, "q": 1.4, "enabled": True},
        ]
        low = aa.AudioAnalyzer(plan, rate=RATE)
        window_low = feed(low, sine_pcm(60.0, 0.5)) or low.flush_window()
        self.assertGreater(window_low["bands_db"][0], window_low["bands_db"][1] + 12)
        high = aa.AudioAnalyzer(plan, rate=RATE)
        window_high = feed(high, sine_pcm(5000.0, 0.5)) or high.flush_window()
        self.assertGreater(window_high["bands_db"][1], window_high["bands_db"][0] + 12)

    def test_disabled_band_reports_full_mix(self):
        plan = [
            {"freq": 200.0, "type": "bell", "slope": 24, "q": 1.4, "enabled": False},
            {"freq": 200.0, "type": "bell", "slope": 24, "q": 1.4, "enabled": True},
        ]
        analyzer = aa.AudioAnalyzer(plan, rate=RATE)
        window = feed(analyzer, sine_pcm(3000.0, 0.5)) or analyzer.flush_window()
        # Disabled (anull) sees the whole mix; the enabled bell at 200 Hz
        # barely passes a 3 kHz sine.
        self.assertAlmostEqual(window["bands_db"][0], window["rms_db"], delta=0.5)
        self.assertGreater(window["bands_db"][0], window["bands_db"][1] + 12)

    def test_notch_attenuates_its_center(self):
        plan = [
            {"freq": 1000.0, "type": "notch", "slope": 24, "q": 1.4, "enabled": True},
            {"freq": 1000.0, "type": "flat", "slope": 24, "q": 1.4, "enabled": True},
        ]
        analyzer = aa.AudioAnalyzer(plan, rate=RATE)
        window = feed(analyzer, sine_pcm(1000.0, 0.5)) or analyzer.flush_window()
        self.assertLess(window["bands_db"][0], window["bands_db"][1] - 20)

    def test_exact_silence_is_null_and_invalid(self):
        analyzer = aa.AudioAnalyzer(aa.default_band_plan(), rate=RATE)
        window = feed(analyzer, bytes(1024 * 4 * 10))
        if window is None:
            window = analyzer.flush_window()
        self.assertFalse(window["valid"])
        self.assertEqual(window["error"], "silent capture")
        self.assertIsNone(window["rms_db"])
        self.assertIsNone(window["peak_db"])
        self.assertIsNone(window["crest_db"])
        self.assertTrue(all(v is None for v in window["bands_db"]))
        self.assertTrue(all(v is None for v in window["band_peaks_db"]))

    def test_near_silence_but_nonzero_is_valid(self):
        analyzer = aa.AudioAnalyzer(aa.default_band_plan(), rate=RATE)
        # +-1 LSB alternating: power > 0, so levels exist (very low dB).
        pcm = struct.pack("<hh", 1, -1) * 1024 * 5
        window = feed(analyzer, pcm) or analyzer.flush_window()
        self.assertTrue(window["valid"])
        self.assertIsNotNone(window["rms_db"])
        self.assertLess(window["rms_db"], -80.0)


class FluxOnsetTests(unittest.TestCase):
    def test_calm_then_burst_fires_once_with_refractory(self):
        analyzer = aa.AudioAnalyzer(aa.default_band_plan(), rate=RATE,
                                     publish_interval_s=10.0)
        silence = bytes(1024 * 4)
        for _ in range(10):  # ~320 ms of digital calm (flux baseline 0)
            analyzer.process_pcm16(silence)
            self.assertFalse(analyzer.last_onset)
        burst = sine_pcm(440.0, 1024 / RATE, amplitude=0.4)
        analyzer.process_pcm16(burst)
        self.assertTrue(analyzer.last_onset)
        self.assertGreater(analyzer.last_flux, 0.5)
        self.assertIsNotNone(analyzer.beat_phase_s)
        phase_after_burst = analyzer.beat_phase_s
        # Louder burst immediately after (within the 120 ms refractory):
        # flux rises again but must NOT re-fire.
        analyzer.process_pcm16(silence)
        louder = sine_pcm(440.0, 1024 / RATE, amplitude=0.95)
        analyzer.process_pcm16(louder)
        self.assertFalse(analyzer.last_onset)
        # beat_phase keeps growing after the (single) onset.
        analyzer.process_pcm16(silence)
        analyzer.process_pcm16(silence)
        self.assertGreater(analyzer.beat_phase_s, phase_after_burst)

    def test_no_onset_means_no_beat_phase(self):
        analyzer = aa.AudioAnalyzer(aa.default_band_plan(), rate=RATE,
                                     publish_interval_s=10.0)
        for _ in range(5):
            analyzer.process_pcm16(bytes(1024 * 4))
        self.assertIsNone(analyzer.beat_phase_s)


class TrimTests(unittest.TestCase):
    def test_trim_db_adds_exactly(self):
        pcm = sine_pcm(440.0, 0.5, amplitude=0.25)
        plain = aa.AudioAnalyzer(aa.default_band_plan(), rate=RATE)
        window_plain = feed(plain, pcm) or plain.flush_window()
        trimmed = aa.AudioAnalyzer(aa.default_band_plan(), rate=RATE, trim_db=6.0)
        window_trim = feed(trimmed, pcm) or trimmed.flush_window()
        self.assertAlmostEqual(window_trim["rms_db"] - window_plain["rms_db"],
                               6.0, places=2)
        self.assertAlmostEqual(window_trim["peak_db"] - window_plain["peak_db"],
                               6.0, places=2)
        for a, b in zip(window_trim["bands_db"], window_plain["bands_db"]):
            if a is not None and b is not None:
                self.assertAlmostEqual(a - b, 6.0, places=2)


class ParserBuilderTests(unittest.TestCase):
    def test_pactl_sink_parser(self):
        self.assertEqual(
            aa.parse_default_sink("alsa_output.pci.analog-stereo\n"),
            "alsa_output.pci.analog-stereo")
        self.assertEqual(aa.parse_default_sink(""), "")
        self.assertEqual(aa.parse_default_sink("  \n"), "")
        # pactl's no-default-sink literal is empty, never a device name.
        self.assertEqual(aa.parse_default_sink("@DEFAULT_SINK@\n"), "")
        self.assertEqual(aa.parse_default_sink("alsa_output.foo\n"),
                         "alsa_output.foo")

    def test_dshow_device_parser_and_stereo_mix(self):
        text = (
            '[dshow @ 000001] "Microphone (Realtek)" (audio)\n'
            '[dshow @ 000001] "Stereo Mix (Realtek(R) Audio)" (audio)\n'
            '[dshow @ 000001] "Desktop" (video)\n'
        )
        devices = aa.parse_dshow_devices(text)
        self.assertEqual(devices, ["Microphone (Realtek)",
                                   "Stereo Mix (Realtek(R) Audio)"])
        self.assertEqual(aa.find_stereo_mix(devices),
                         "Stereo Mix (Realtek(R) Audio)")
        self.assertIsNone(aa.find_stereo_mix(["Microphone (USB)"]))

    def test_avfoundation_device_parser(self):
        text = (
            "[AVFoundation indev @ 0x1] [0] FaceTime HD Camera\n"
            "[AVFoundation indev @ 0x1] [2] BlackHole 2ch\n"
        )
        self.assertEqual(aa.parse_avfoundation_audio_devices(text),
                         [(0, "FaceTime HD Camera"), (2, "BlackHole 2ch")])

    def test_command_builders_exact_no_shell(self):
        self.assertEqual(
            aa.parec_command("alsa_output.x.monitor", 32000),
            ["parec", "--raw", "--format=s16le", "--rate=32000",
             "--channels=2", "--device=alsa_output.x.monitor"])
        self.assertEqual(
            aa.dshow_command("Stereo Mix (Realtek)", 32000),
            ["ffmpeg", "-hide_banner", "-f", "dshow",
             "-audio_buffer_size", "50", "-i", "audio=Stereo Mix (Realtek)",
             "-ar", "32000", "-ac", "2", "-f", "s16le", "-"])
        self.assertEqual(
            aa.avfoundation_audio_command("BlackHole 2ch", 32000),
            ["ffmpeg", "-hide_banner", "-f", "avfoundation",
             "-i", "BlackHole 2ch:none", "-ar", "32000", "-ac", "2",
             "-f", "s16le", "-"])
        for argv in (aa.parec_command("d", 32000), aa.pwcat_command("", 32000),
                     aa.dshow_command("d", 32000),
                     aa.avfoundation_audio_command("d", 32000)):
            self.assertNotIn("shell", " ".join(argv))


class PyAudioWPatchFakeTests(unittest.TestCase):
    def _fake_module(self, read):
        class FakeStream:
            def read(self, frames, exception_on_overflow=False):
                return read(frames)

            def stop_stream(self):
                pass

            def close(self):
                pass

        class FakeLoopback:
            def open(self, format, channels, rate, frames_per_buffer):
                self.opened = (format, channels, rate, frames_per_buffer)
                return FakeStream()

        loopback = FakeLoopback()

        class FakePyAudio:
            def get_default_wasapi_loopback(self):
                return loopback

        return type("FakeModule", (), {
            "paInt16": 8, "PyAudio": FakePyAudio, "_loopback": loopback})()

    def test_fake_stream_publishes_valid_window(self):
        pcm = sine_pcm(440.0, 1024 / RATE, amplitude=0.5)
        module = self._fake_module(lambda _n: pcm)
        source = aa.PyAudioWPatchSource(
            rate=RATE, module_factory=lambda: module)
        analyzer = aa.AudioAnalyzer(aa.default_band_plan(), rate=RATE)
        window = None
        for _ in range(10):
            result = analyzer.process_pcm16(source.read_chunk())
            if result is not None:
                window = result
                break
        self.assertIsNotNone(window)
        self.assertTrue(window["valid"])
        self.assertEqual(module._loopback.opened[1:], (2, RATE, 1024))
        source.close()

    def test_fake_stream_exception_becomes_grab_error(self):
        def boom(_n):
            raise IOError("device lost")

        module = self._fake_module(boom)
        source = aa.PyAudioWPatchSource(module_factory=lambda: module)
        with self.assertRaises(aa.GrabError):
            source.read_chunk()
        source.close()


class ParecReconnectTests(unittest.TestCase):
    """Reconnect failure must degrade to SourceEOF, never AttributeError."""

    class _FakeProc:
        def __init__(self):
            self.stdout = io.BytesIO(bytes(1024 * 4))

        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

    def _make_source(self):
        def popen(argv, **_kw):
            return self._FakeProc()

        def healthy(argv, timeout=3.0):
            return 0, b"sink-one\n", b""

        return aa.ParecSource(runner=healthy, popen=popen)

    def test_failed_reconnect_then_read_is_source_eof_and_recovers(self):
        source = self._make_source()
        self.assertEqual(source.device, "sink-one.monitor")
        # Resolver starts failing (no default sink): reconnect raises
        # GrabError and leaves _proc=None...
        source._runner = lambda argv, timeout=3.0: (1, b"", b"")
        with self.assertRaises(aa.GrabError):
            source.reconnect()
        self.assertIsNone(source._proc)
        # ...and the next read must be the loop-handled SourceEOF,
        # never an AttributeError on None.stdout.
        with self.assertRaises(aa.SourceEOF):
            source.read_chunk()
        # Resolver healthy again: a second reconnect recovers the proc.
        source._runner = lambda argv, timeout=3.0: (0, b"sink-two\n", b"")
        source.reconnect()
        self.assertIsNotNone(source._proc)
        self.assertEqual(source.device, "sink-two.monitor")
        data = source.read_chunk()
        self.assertEqual(len(data), 1024 * 4)
        source.close()

    def test_spawn_failure_on_reconnect_also_source_eof(self):
        source = self._make_source()

        def exploding_popen(argv, **_kw):
            raise OSError("parec vanished")

        source._popen = exploding_popen
        with self.assertRaises(aa.GrabError):
            source.reconnect()
        self.assertIsNone(source._proc)
        with self.assertRaises(aa.SourceEOF):
            source.read_chunk()
        source.close()  # safe on a dead source

    def test_read_after_close_is_source_eof(self):
        source = self._make_source()
        source.close()
        with self.assertRaises(aa.SourceEOF):
            source.read_chunk()


class FluxClampTests(unittest.TestCase):
    def test_published_flux_clamped_after_silence_to_sound(self):
        analyzer = aa.AudioAnalyzer(aa.default_band_plan(), rate=RATE,
                                     publish_interval_s=10.0)
        analyzer.process_pcm16(bytes(1024 * 4))  # digital silence chunk
        analyzer.process_pcm16(sine_pcm(440.0, 1024 / RATE, amplitude=0.9))
        # Raw epsilon-normalized flux here is astronomical; the
        # published value must be clamped to [0, 1].
        self.assertGreater(analyzer.last_flux, 1.0)
        window = analyzer.flush_window()
        self.assertGreaterEqual(window["flux"], 0.0)
        self.assertLessEqual(window["flux"], 1.0)


class SelectionTests(unittest.TestCase):
    def test_linux_auto_without_backends_is_clear_error(self):
        with self.assertRaisesRegex(aa.GrabError, "no usable Linux audio backend"):
            aa.resolve_audio_backend(
                "auto", platform="linux",
                available={"parec": False, "pw-cat": False})
        self.assertEqual(
            aa.resolve_audio_backend("auto", platform="linux",
                                     available={"parec": True}), "parec")
        self.assertEqual(
            aa.resolve_audio_backend("auto", platform="linux",
                                     available={"pw-cat": True}), "pw-cat")

    def test_windows_order(self):
        self.assertEqual(
            aa.resolve_audio_backend("auto", platform="win32",
                                     available={"pyaudiowpatch": True}), "pyaudiowpatch")
        self.assertEqual(
            aa.resolve_audio_backend("auto", platform="win32",
                                     available={"dshow": True}), "dshow")
        with self.assertRaisesRegex(aa.GrabError, "no usable Windows audio backend"):
            aa.resolve_audio_backend("auto", platform="win32", available={})

    def test_macos_auto_unsupported_declared(self):
        with self.assertRaisesRegex(
                aa.GrabError,
                "system audio loopback unsupported on macOS: install "
                "BlackHole and pass --backend avfoundation"):
            aa.resolve_audio_backend("auto", platform="darwin", available={})
        self.assertEqual(
            aa.resolve_audio_backend("avfoundation", platform="darwin",
                                     available={"avfoundation": True}),
            "avfoundation")

    def test_explicit_never_cascades(self):
        with self.assertRaises(aa.GrabError):
            aa.resolve_audio_backend("parec", platform="win32",
                                     available={"pyaudiowpatch": True})
        with self.assertRaises(aa.GrabError):
            aa.resolve_audio_backend("dshow", platform="linux",
                                     available={"parec": True})


class AtomicWriteTests(unittest.TestCase):
    def test_contract_keys_monotone_seq_no_tmp(self):
        window = {"rms_db": -9.0, "peak_db": -6.0, "crest_db": 3.0,
                  "bands_db": [-9.0] * 8, "band_peaks_db": [-6.0] * 8,
                  "flux": 0.25, "onset": True, "beat_phase_s": 0.5,
                  "valid": True, "error": None}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "audio-signal.json"
            aa.write_payload(path, aa.make_payload(3, "parec", "sink.monitor",
                                                   RATE, window=window))
            first = json.loads(path.read_text(encoding="utf-8"))
            aa.write_payload(path, aa.make_payload(4, "parec", "sink.monitor",
                                                   RATE, valid=False,
                                                   error="silent capture"))
            second = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(list(path.parent.glob("*.tmp")), [])
        expected = {"version", "source", "seq", "ts", "ttl_s", "valid",
                    "backend", "device", "sample_rate", "rms_db", "peak_db",
                    "crest_db", "bands_db", "band_peaks_db", "flux", "onset",
                    "beat_phase_s", "error"}
        self.assertEqual(set(first), expected)
        self.assertEqual(first["source"], "system-audio")
        self.assertEqual(first["ttl_s"], 1.0)
        self.assertEqual(first["bands_db"], [-9.0] * 8)
        self.assertEqual(second["seq"] - first["seq"], 1)
        self.assertFalse(second["valid"])
        self.assertIsNone(second["rms_db"])
        self.assertEqual(second["bands_db"], [])


class RunLevelTests(unittest.TestCase):
    def test_malformed_eq_plan_exits_2_without_valid_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text("{nope", encoding="utf-8")
            out = Path(tmp) / "audio-signal.json"
            args = aa.parse_args(["--eq-plan", str(bad), "--once",
                                  "--out", str(out), "--backend", "parec"])
            rc = aa.run(args)
            payload = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(rc, 2)
        self.assertFalse(payload["valid"])
        self.assertIn("eq plan", payload["error"])


class RealCaptureIntegrationTests(unittest.TestCase):
    def test_parec_real_once_when_available(self):
        if sys.platform != "linux" or not shutil.which("parec") \
                or not shutil.which("pactl"):
            self.skipTest("no parec/pactl on this host")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "audio-signal.json"
            rc = aa.main(["--once", "--out", str(out)])
            payload = json.loads(out.read_text(encoding="utf-8"))
        # A live sink may legitimately be silent; either way the file
        # must be a well-formed contract payload.
        self.assertIn(rc, (0, 2))
        self.assertEqual(payload["backend"], "parec")
        self.assertEqual(payload["source"], "system-audio")


if __name__ == "__main__":
    unittest.main()
