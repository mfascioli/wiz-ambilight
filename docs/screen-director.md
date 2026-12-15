# Audiovisual evolution — screen source + heuristic Director (design)

Status: **design only (Phase S0).** Nothing here is implemented yet. This
document designs, on top of the shipped pipeline, (a) a full-screen frame
source alongside mpv's video, (b) a system-audio loopback source, and
(c) a purely heuristic mood Director that chooses among the *existing*
reactions and procedural effects from measured content signals.

## 0. Summary and non-negotiable constraints

- **Zero AI/ML of any kind.** No CLIP/CLAP, no PyTorch/Transformers, no
  models, no Claude, no cloud. The Director is arithmetic over measured
  signals (§4–§5) — tables, EMAs, thresholds, hysteresis. Nothing in the
  core learns, infers, or phones home.
- **Core stays stdlib-only.** No new mandatory dependency is introduced
  anywhere. Optional external helpers are detected at runtime and the
  feature is simply not offered when absent (§2.2, §3) — the Auto Lux
  bridge precedent (§1.3).
- **Local-only.** Frames and audio never leave the machine; the only
  network traffic remains bulb UDP and the panel's loopback HTTP (§9).
- **The shipped engine stays the only executor.** Reactions, fade,
  mix bus and UDP sending are unchanged in authority: `Reaction.update`
  (`mpv_ambilight.py:3500`), the smoother, `apply_mix` (`:905`) and
  `MixBus` (`:1015`) keep the last word on every bulb.
- **Director default OFF = byte-identical behaviour (Python side).** With
  the feature disabled, the Python engine imports/instantiates no
  `Director`, polls nothing new, and the loop changes no code path
  (identity ×1.0 multipliers only); idle output is net-zero by
  construction (§10 acceptance). One precision: since S3 the Lua
  accumulates `grid_stats` unconditionally as state-file telemetry
  (bounded O(1) per sampled cell) even with the Director off — that is
  Lua-side cost, not Python behaviour change.
- **mpv integration and the Stage architecture are preserved.** Attach/
  launch, the Lua analyser, the panel views and every current feature
  keep working exactly as shipped; the new surface lives in 00 Source
  (§8) without moving a single existing id.

Platform priority fixed by the user: **Linux > Windows > macOS**, with
**Linux (CachyOS) as the first implementation**. All three platforms keep
architectural compatibility (same contracts and seams, §2–§3); only the
implementation and real-testing order differs: 1) Linux/CachyOS,
2) Windows — second priority with bounded but real scope (§3.2, §4.1) —
3) macOS — third priority on its documented path (§3.3).

## 1. Verified current map

### 1.1 Video: Lua zones → `state.json` → fade loop → UDP

- `grab()` (`lua/wiz_ambilight.lua:791`) runs mpv's `screenshot-raw`
  command (`scaled`, falling back once to `video`).
- `analyze()` (`lua/wiz_ambilight.lua:807`) block-averages a fixed grid.
  `auto_sampling()` (`:779`) picks the ladder: ≤1200p → grid 80, block 1,
  ≤30 fps; ≤1600p → 96×2 at ≤12 fps; larger → 112×2 at ≤8 fps. Zones are
  `all/left/right/top/bottom/thirds[3]`, emitted by `emit()`
  (`:742–759`) into the state file (default `~~cache/wiz-ambilight/state.json`,
  `:1116`) with `capture/grid/fps` metadata. The same cell loop also
  accumulates full-grid luma statistics inline (S3, no second pass):
  a 256-bin histogram (bin = `floor(l+0.5)` clamped), sum, sum of
  squares, zero count (`l < 0.5`) over the sampled grid *pre-crop*;
  `grid_stats_finish()` reduces them to `mean`/`std` (population),
  `p95` (nearest-rank: smallest bin whose cumulative count reaches
  `ceil(0.95·n)`) and `zero_frac`, emitted in `state.json` as
  `grid_stats` only when present (old scripts omit it; Python treats
  absence as `None`, never as zeros).
- `run_sync()` (`mpv_ambilight.py:3253`) polls it via `read_state()`
  (`:3216`; default path `runtime/state.json`, `:3731`), maps zones with
  `zone_color()` (`:3139`), and calls
  `reaction.update(now, state, raw, lights, zone_names)` (`:3500`).
  Targets pass `adjust_color()` (saturation/gamma, `:3509`) and the
  wall-clock smoother (`smoother.step`, `:3522`).
- Sends run at `send_interval = 1/audio_send_hz` computed **once at
  launch** (`:3302–3303`); `reaction.dimming()` advances on the send tick
  (`:3545`).
- `MixBusOut.send` (`:1000`) → `apply_mix()` (`:905`): a track hold
  replaces rgb/dimming first, then track×group saturation and hue add,
  track×group×master gain multiply into dimming (clamped 10–100),
  `mix_silenced()` (`:934`) gates mute/solo, and survivors go out via
  `WizSender.set_color` (`setPilot` UDP, `:219`). `MixBus` (`:1015`)
  follows `runtime/mix.json` by mtime, keeping the last valid mix on any
  bad read; the panel writes it atomically via `/api/mix`
  (`_hold_scene()` `webui.py:2947`, `_release_holds()` `:2928`).

### 1.2 Audio: lavfi `astats` inside mpv (beat/vu only)

While an audio reaction is selected (`AUDIO_REACTIONS = {beat, vu}`,
`mpv_ambilight.py:1265`), the Lua script installs a labelled lavfi chain
(`wiz_chain()` `lua/wiz_ambilight.lua:480`): a stats tap plus a band bank
(`band_chain()` per band at `:385`, assembled by `eq_filter()`/`band_filter()`
at `:411/:464`). This is **pre-loudnorm metadata only** — the audible
signal is untouched. `audio_json()` (`:761` call, `:586` reads) emits
overall/per-channel RMS and peak dBFS, zero-crossing rate, crest, and
per-band RMS **and** peak levels (louder channel per band), at ~30 Hz
(`AUDIO_FPS` emission with cached zones, `:1041–1047`). Python consumes it
as `state["audio"]` only for audio reactions (`has_audio` gate,
`mpv_ambilight.py:3473`); the gate that matters for §2 is at `:3474`:
a tick with neither zones nor audio is dropped entirely — **frames
without mpv currently produce nothing.**

### 1.3 Where state lives; the Auto Lux sidecar precedent

- Config: `CONFIG_KEYS`/`DEFAULT_CONFIG`/`normalize_config()`
  (`webui.py:41/83/405`) — range-checked on load and patch, unknown keys
  dropped, missing keys take defaults.
- Mix bus (`mix.json` v2): tracks (`gain/hue/sat/mute/solo/group/hold/clip`),
  group buses, `master {gain, mute}`. The panel snapshot projects only
  `mix: {clip, groups}` (`webui.py:1933`) — a declared limit (§8, S2/S5).
- Snapshot (`webui.py:1906`): version, demo, full config, light rows,
  derived tracks (exposing `level`, not mix-entry `gain/hue/sat`), scenes,
  reactions/profiles, session. Live meter is separate:
  `meter()` (`webui.py:1690`) reads the newest Lua state via
  `_fresh_state()` (`:1413`, 4 s freshness) and returns `db` (via
  `hot_db()`, `mpv_ambilight.py:2209`), `rms`, `peak`, `ceiling`,
  `window`, `bands` — the same values the Mapper and Mixer analyser draw.
- **Auto Lux is the decoupled-sidecar pattern to copy:**
  `contrib/lux-bridge.py` `write_lux()` (`:45`) writes one file atomically
  (`os.replace`); the sync consumes it via `read_lux()`
  (`mpv_ambilight.py:1672`) only while fresher than
  `LUX_STALE_SECONDS = 5.0` (`:1425`) — stale means *missing*, never a
  zero reading.

### 1.4 Rates today

Media-side sampling is the Lua ladder above (≤30/12/8 fps). The new
Director analysis rate (§4) is **1–5 Hz, independent** of both the media
sampling rate and the send rate — it observes signals, it does not drive
sends.

### 1.5 Flow (text)

```
mpv video ──screenshot-raw──▶ Lua analyze() ──zones+grid_stats──┐
mpv audio ──lavfi astats───▶ Lua audio_json() ─audio─┤
                                                      ▼
                                          state.json (runtime/)
                                                      │ read_state() poll
screen sidecar (§2) ──VisualSignal──┐                 ▼
audio sidecar (§3) ───AudioSignal──┴──▶ run_sync → Reaction.update()
                                                      │ targets → smoother
                              mix.json ──▶ apply_mix() (hold→bus→master)
                                                      ▼
                                          WizSender UDP setPilot/setState
Director (§4): reads signals, writes reaction/effect overrides at the
Reaction.update inputs only — never past apply_mix (§5).
```

## 2. Decoupled signal sources

### 2.1 Contract: `VisualSignal` / `AudioSignal`

Two structured, per-family signal records — the *only* new inter-process
shape. Both are produced either in-process (screen backend running as a
managed subprocess of the sync, §2.2) or by a sidecar writing runtime
files à la `lux.json` (§1.3); the consumer cannot tell the difference.

`VisualSignal` fields: `seq` (monotone per source), `ts` (monotonic
seconds), `ttl_s` (clamped 1–10 s at read), `mean_luma` (0–1),
`luma_std` (0–1), `sat_mean` (0–1), `hue_dom` (0–360 or `None`),
`motion` (0–1), `scene_cut` (bool), `valid` (bool — false = unusable
frame, §7), `zones` (the Lua-shaped dict, when lighting from screen),
plus the S3 emitted grid stats in 8-bit units when the source provides
them (`grid_mean`, `grid_std`, `grid_p95`, `zero_frac`; absent ⇒ `None`,
the §7 detector stays inert and `luma_std` falls back to the zone proxy).

`AudioSignal` fields: `seq`, `ts`, `ttl_s`, `rms_db`, `peak_db`, `crest_db`,
`bands_db` (list, ≤ `MAX_BANDS`), `flux`, `onset` (bool), `beat_phase`
(seconds since last onset, or `None`), `valid`.

Rules: `ttl_s` clamped to `[1, 10]` on read; expired ⇒ treated as absent;
**`None` is never 0** — missing ≠ silence ≠ black; `seq` is monotone per
source so stale replays are detectable. Files are family-separated in the
runtime dir (`visual-signal.json`, `audio-signal.json` beside `lux.json`
and `mix.json`), each written atomically like `write_lux()`.

### 2.2 Combination matrix and precedence

Video source: `mpv | screen`. Audio source: `mpv | system` (shipped values; there is no `off`/`none` setting).
Precedence: **mpv wins whenever it is the selected source and fresh.**
Screen/system only fill in when selected, or automatically when the mpv
signal expires (§7 fallback is explicit, never silent invention).
Source switches carry hysteresis: a switch needs the new source fresh for
≥2 consecutive ticks before the old one is dropped, mirroring the mood
hysteresis in §4.3 — no flapping between sources on a single dropped tick.
Combined mode (screen video + system audio, or mpv video + system audio)
is defined by this matrix, one row per tick; there is never a blend of two
video sources or two audio analyses.

### 2.3 The exact seam in `run_sync`

When the screen is the video source, the backend emits **the same zones
dict shape the Lua emits** (`all/left/right/top/bottom/thirds`), and
`run_sync` substitutes it at the single read point: `state` zones at
`mpv_ambilight.py:3468–3499`. `zone_color()` (`:3139`), `Reaction.update()`
(`:3500`), the smoother and `MixOutput`/`apply_mix()` are not touched —
the fade pipeline cannot tell where zones came from. When neither mpv nor
screen produces zones but audio exists, today's audio-only path
(`has_audio`, `:3473`) already carries the tick.

Shipped note (S6): the substitution is applied to the effective state
before the Director sample clock, the frame gate and the Director
observation. The poll runs only on state-file changes, so with mpv
closed (no heartbeats) no new signal is consumed until the state file
changes again; in screen mode the analysis cadence is set by the
sidecar's own `--fps`, not by the sync.

## 3. Screen capture backends (Linux > Windows > macOS)

Common shape: a **helper child process** grabs frames, downscales to a
thumbnail (long edge ≤192 px, RGB24), and streams them over a pipe to a
**1-slot mailbox** in the sync process (latest frame only; the consumer
never blocks the producer and never averages full frames in Python —
stride/grid sampling only, exactly like the Lua grid). Detection is
runtime probing; selection is explicit (`screen_monitor`, §8) — `auto`
tries the order below and **fails explicitly** (panel readout names the
missing backend) instead of silently falling back to a consent dialog.

### 3.1 Linux

**Session discovery (prerequisite, declared):** a backend is only usable
inside the user's graphical session. Detection requires the session env
(`DISPLAY`/`WAYLAND_DISPLAY`/`XDG_RUNTIME_DIR`) **only when the socket
actually exists** (`$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY`, X11 socket under
`/tmp/.X11-unix/`) — env vars alone are not proof. If the panel/sync runs
outside the session (SSH, sudo), detection reports *in-session required*
and documents the SSH-into-live-session route (run the sync from inside
the graphical session). For systemd user services, the unit must declare
`ImportEnvironment=DISPLAY WAYLAND_DISPLAY XDG_RUNTIME_DIR` (documented
in the shipped env examples when S4 lands).

**X11 path:** ffmpeg `x11grab` probed first (`ffmpeg -devices` contains
`x11grab`); fallback is a small helper process using ctypes `Xlib`/
`Xrandr` (get image + geometry) with **X error handlers installed before
any request** in that helper — never in the main sync process, so a bad
request cannot kill the loop. Helper death = signal invalid (§7).

**wlroots path:** `grim` per grab with timeout-kill (a hung grabber is
killed and counted as invalid frames, §7), monitor enumeration via
`swaymsg`/`wlr-randr` (wlroots), `niri` (`niri msg outputs`), `hyprctl`
(Hyprland), cached with a TTL and refreshed on failure.

**Generic Wayland:** XDG Desktop Portal ScreenCast — the system picker is
the consent UI; `restore_token` is single-use, stored `0600`, never
logged and never passed in `argv` (env/file only). The helper runs under
the **system python with PyGObject/GStreamer** (the portal APIs are not
in stdlib; the helper is a separate program, like the lux bridge, so the
core stays stdlib-only). `persist_mode` is declared per session; the
token is never reused across boots (§8, D6).

**Auto order (Linux):** wlroots `grim` → portal → X11 (`x11grab`,
then ctypes helper).

### 3.2 Windows (second priority)

Bounded but real scope, on the already-documented paths: Pillow
`ImageGrab` when importable, otherwise ffmpeg `gdigrab` when on `PATH`
(primary display, §3.4). Same mailbox/thumbnail contract as Linux; no
further Windows-specific investment beyond these two backends in this
plan.

### 3.3 macOS (third priority)

1. **`screencapture -x` stills, parsed with stdlib** — zero-install route:
   BMP frames are parsed by hand (no Pillow), downscaled by stride-sampling
   in the mailbox consumer. Ready before any dependency exists.
2. ffmpeg `avfoundation` screen capture when present (smoother, one pipe).
3. ScreenCaptureKit helper — **deferred, declared future work** (native
   helper binary, outside the Python deliverable shape).

Both live routes need the **Screen Recording TCC permission**: without it
frames come back black or the grab fails. That is a *usable-frame*
problem, not a crash: the §7 detector classifies it (black = invalid),
and the panel readout must say “permission missing” rather than pretending
the screen is dark (§8).

### 3.4 Multi-monitor and cost

Selection by name/index where the backend exposes it (X11 Xrandr names,
`grim -o`, portal = the system picker's choice); default is the primary
monitor. X11/portal users without a name keep the backend default.
Cost at 1–5 Hz analysis with ≤192 px thumbnails: the grabbers only copy
and downscale (single-digit % of one core at 1080p; `grim` is a one-shot
per grab), and Python never touches full frames — stride-sampled grid
only (§2.3 mailbox).

## 4. System audio loopback

### 4.1 Paths per OS (detected, optional, same shape as §3)

| OS | Primary | Fallback | Notes |
| --- | --- | --- | --- |
| Linux | `parec` on `<sink>.monitor` resolved via `pactl` | `pw-cat` (PipeWire) | Sink change/suspend ⇒ silence treated as **no signal** (§2.1), never as zeros; reconnect on `pactl` default-sink change |
| Windows | PyAudioWPatch if `find_spec` succeeds | ffmpeg `dshow` Stereo Mix | Stock ffmpeg `dshow` is **not** WASAPI loopback — it only sees a Stereo-Mix-style device if one exists; documented workaround, not a guarantee. Raw ctypes WASAPI: discarded for v1 (COM apartment + callback discipline in-process is the wrong risk shape) |
| macOS | — | — | No stdlib loopback exists. BlackHole is an external, user-installed virtual driver — declared in docs, **never bundled**. ScreenCaptureKit audio belongs to the same deferred native helper as §3.3 |

### 4.2 Common contract and the single analyser

All loopback paths deliver **PCM 48 kHz stereo s16le in 10–20 ms chunks**
to **one** Python analyser. Primary decision: a **biquad band bank mirroring
the Lua `band_chain` (`lua/wiz_ambilight.lua:385`)** — same shelf/hp/lp/bp
shapes — so loopback band levels are commensurable with mpv's
`audio.bands` by construction. Goertzel analysis is rejected as primary:
it must reinvent the shaped-band geometry to match levels the panel and
Director already consume; it stays available only if a future feature
needs unshaped band energies (noted, not built).

The analyser emits the §2.1 `AudioSignal` (`rms_db`, `peak_db`, `crest_db`,
`bands_db`, flux, onset). Onset tracking runs **inside the analyser at
≥20–30 Hz** (chunk cadence); if onsets cannot be tracked (source gaps),
`beat_phase` is `None` with confidence 0 — a fabricated phase is worse
than none (§4.4 of the Director contract).

Shipped reconciliation (S6/D2): the sync synthesizes the Lua-shaped audio
dict (`rms/peak/crest/bands/band_peaks`) from the sidecar payload and the
Director re-derives flux/onset from that band sequence in `audio_from_lua`;
the sidecar's own `flux`/`onset`/`beat_phase_s` fields remain published
telemetry available to other consumers, not the Director's input.

### 4.3 Calibration and precedence

mpv levels are **pre-loudnorm** (the analyser taps the chain before any
volume normalisation) while loopback is **post-system-volume**. The two
are not commensurable until trimmed: one per-source trim in dB lives in
config (`audio_trim_db`, §8, default 0), applied to loopback levels only;
mpv thresholds must never be reused on loopback silence-as-zero (again:
missing ≠ 0, §2.1). Precedence follows §2.2: mpv audio wins when mpv is
the source; `system` fills screen/no-audio cases; freshness ≈300 ms with
the §2.2 switch hysteresis; analysis is never duplicated — exactly one
band source feeds `Reaction` per tick.

## 5. Heuristic Director

Pure computation over §2 signals at **1–5 Hz** (configurable, §8). No ML,
no learned weights: a fixed scoring table, EMAs, thresholds and dwell
rules, all constants in code and covered by synthetic-vector tests (§10).

### 5.1 Feature extraction (formulas + initial constants)

From `VisualSignal` (zones/grid):

- `mean_luma` — Rec.709 luma of `zones.all`, normalized 0–1.
- `contrast` — stddev of grid lumas (`luma_std`), 0–1.
- `sat_mean` — mean HSV saturation of the grid/zones.
- `hue_dom` — saturation-weighted circular mean hue (0–360°), `None`
  when mean saturation is negligible (<0.05).
- `motion` — mean absolute per-cell luma diff tick-over-tick (grid when
  exposed; zone-vector diff as the v1 proxy, §8 D4), normalized 0–1 with
  a soft clip at the 95th-percentile scale learned-by-fixed-constant
  (initial: full-scale at mean abs diff 0.25).
- `scene_cut` — motion spike above a fixed multiple of its own EMA
  baseline (initial: `> 4×` baseline and `> 0.35` absolute).

From `AudioSignal` (via existing `hot_db`, `mpv_ambilight.py:2209`):

- `loud_db` — `hot_db(rms, peak)`; `loud_slow` — EMA in the **power**
  domain (`10^(dB/10)`, τ=400 ms), reported back in dB.
- `flux` — Σ positive increments of `bands_db` per tick, normalized;
  `onset` — flux crossing with a 120 ms refractory (analyser-internal,
  §4.2), `beat_phase` from the last onset.
- `low_ratio/mid_ratio/high_ratio` — band energy shares from
  `bands_db` split at the existing band layout thirds.
- `crest` — `peak_db − rms_db` (already emitted by the Lua analyser).

### 5.2 Mood fusion

Ten moods: `horror, suspense, action, comedy, romance, sad, drama, calm,
party, idle`. Each mood has a fixed weight vector over the features above
(drivenness↑ for action/party, brightness↓+sat↓ for horror/sad, warm hue
for romance, low motion/flux for calm/idle, …). Score = weighted sum of
normalized features, clamped 0–1.

| Mood | Preferred reaction (by family, §5.4) | Effect (§6) | Intensity | `amount_scale` |
| --- | --- | --- | --- | --- |
| horror | video:`cut` · audio:`beat` | jump-scare flash | 0.9 | 1.15 |
| suspense | video:`color` · audio:`beat` | suspense swell | 0.6 | 0.8 |
| action | video:`motion` · audio:`beat` | beat pulse | 1.0 | 1.15 |
| comedy | video:`equalize` · audio:`vu` | — | 0.7 | 1.0 |
| romance | video:`color` · audio:`vu` | breathing | 0.4 | 0.85 |
| sad | video:`duotone` · audio:`vu` | breathing (slow) | 0.35 | 0.8 |
| drama | video:`motion` · audio:`equalize` | candle flicker | 0.55 | 1.0 |
| calm | video:`color` · audio:`vu` | breathing | 0.3 | 0.75 |
| party | video:`equalize` · audio:`beat` | heartbeat | 1.0 | 1.2 |
| idle | none (hold current) | — | 0 | 1.0 |

**Confidence** = top score − runner-up score. **Smoothing:** every feature
and score is an EMA with `alpha = 1 − exp(−dt/τ)` (features τ≈0.4 s,
scores τ≈1.5 s).

**Persistent mood layer.** Scoring/fusion, the **+0.12 hysteresis** margin
(a challenger must beat the incumbent by that much) and the **10 s minimum
dwell** apply *only* to mood changes — which in turn fix the preferred
reaction (by family, §5.4), `amount_scale` and base intensity while that
mood incumbents. Two documented exceptions around `idle`: entering `idle`
is immediate (no dwell, no margin), and leaving `idle` requires 3 s of
valid signal before any other mood may take over. The Director publishes
`{mood, confidence, intensity}` as a directed, TTL-bound signal (§2.1
rules); the panel reads it through the volatile path (§8), never per-tick
DOM churn.

**Transient event layer.** Beats/onsets, flashes and abrupt changes
(scene cuts, loudness/brightness spikes) react **immediately**, in the
analyser/Director tick that observes them — no dwell, no hysteresis — each
under its own limits/cooldowns (§6: 120 ms onset refractory, flash budget
≤6/min with ≥1.5 s cooldown, the engine's existing cut discipline). A
transient event **never changes the incumbent mood, never resets or
consumes its dwell**, and may fire inside any mood that permits it (a
jump-scare needs the event *and* a current `horror`/`suspense` mood;
beat-pulse needs a valid onset/phase): the persistent mood enables and
caps intensity, the event fires instantly. Acceptance criterion (also a
§10 test): alternating synthetic inputs produce **at most one mood change
per dwell**, while every valid event still passes on its onset within its
own cooldown.

### 5.3 Analysis rate vs onset tracking

Director ticks at 1–5 Hz for *persistent mood* decisions (§5.2). Onset/phase
tracking is a separate, faster concern **inside the analyser** (≥20–30 Hz,
§4.2) — the Director consumes its outputs (`flux`, `onset`, `beat_phase`),
it does not re-derive them at 1–5 Hz. Transient events (§5.2) are evaluated
on analyser ticks, not mood ticks: an onset fires its pulse in that tick,
inside whatever mood currently incumbents. When tracking is unavailable,
`beat_phase` is `None` and beat-driven effects report confidence 0 (§6) —
never invented.

### 5.4 v1 family restriction (evidence-driven)

`react` is fixed when the sync launches: `Reaction(...)` is constructed
once in `run_sync` (`mpv_ambilight.py:3269`) and the send rate is computed
once from it (`audio_send_hz`, `:3302`). Switching reaction families
mid-run would invalidate that rate and the analyser arming. Therefore in
v1 the Director chooses **only within the active family**: video moods map
to video reactions, audio moods to audio reactions (§5.2 table), and the
user's configured reaction remains the base (mood picks among family
siblings + effects + `amount_scale`; when the Director is off — default —
the configured reaction runs untouched, §0). Base amount 0 stays 0:
`amount_scale` multiplies, never resurrects, a zeroed reaction.

### 5.5 S1.1 hardening decisions (accepted 2026-12-15)

1. **Discrimination over lax bounds (B1 test).** The immediate-idle-entry
   test now switches inside the incumbent's dwell window with ≥5 s of
   dwell remaining and asserts the switch step itself, so the test fails
   if the exemption regresses.
2. **Absent fields decay, never retain (EMA policy).** A feature that
   stops arriving while its family stays valid decays toward neutral with
   its own τ each step and is pruned below `1e-4`; absent ≠ evidence, and a
   retained last value would keep voting stale (the M1 class).
3. **Idle exit by triple confirmation.** Leaving `idle` requires (i) 3 s of
   continuous *evidenced* signal, (ii) the same raw-score candidate
   (margin ≥0.03 tie-break floor, no 0.12 hysteresis on exit) sustained
   over ≥0.5 s of evidenced steps, and (iii) agreement with the EMA top;
   any disagreement stays idle. Constants stay `TODO(calibrate)`.
4. **Active-time clocks; caller-owned beat phase.** Every Director clock
   (dwell, valid-since, cooldowns, flash budget, envelope ages) runs in
   active time that only advances while running; resuming re-baselines
   prev-band/prev-zone comparators so the pause jump fabricates no onset,
   cut or flash. Beat *phase* excess exists only from an explicit caller
   `beat_phase` — internal onsets may fire the pulse event, never a phase.

## 6. Procedural effects

Pure functions `f(now, intensity, features) -> multiplier` with hard
bounds, applied **on the source side, before the mix bus** — the binding
order is: Director/effects shape source colour/dimming → smoother →
`apply_mix()` (holds, group/track gain, master). An effect therefore
**cannot** override holds, clips, mute/solo, gains or master: `apply_mix`
(`mpv_ambilight.py:905`) still replaces held colours wholesale and still
multiplies dimming by track×group×master with the final clamp to
10–100. Effects compose as multipliers folded *into* dimming alongside
Auto Lux (`reaction.dimming(...)`, `:3545`), clamped at the same final
10–100. **Mute/solo silence from `mix_silenced()` (`:934`) is absolute and
last** — no effect can un-silence a lamp. Paused/EOF freezes observation
(the loop already holds colour, `:3464`): Director EMAs and effect clocks
pause with it, so mood cannot drift while nothing is playing.

Layer classification (§5.2): the first four rows are **persistent overlays**
modulated by the incumbent mood; the last two are **transient event pulses**
with decay envelopes, fired instantly by their event under their own
limits inside any permitting mood.

| Effect | Layer | Math (bounded) | Gate |
| --- | --- | --- | --- |
| breathing | persistent | `1 + 0.20·sin(2π·t/T)`, T = 6–12 s by mood | romance/sad/calm |
| candle flicker | persistent | seeded smooth noise (random-walk, low-passed), dimming ±15 %, saturation ±5 % | drama |
| heartbeat | persistent | double-pulse envelope (two Gaussians per ~1.1 s cycle), dimming `1 + 0.25·pulse` | party/horror only |
| suspense swell | persistent | slow gain swell tied to `loud_slow` slope, capped ±20 % | suspense |
| beat pulse | transient | onset-triggered decay from analyser `onset`/`beat_phase`; confidence 0 ⇒ multiplier 1.0 | action/party (high), horror (low) |
| jump-scare flash | transient | single ~120 ms desaturating dimming spike on loudness/luma spike; **budget ≤6 flashes/min, cooldown ≥1.5 s**, intensity-capped | horror only (event also needs the mood) |

Every effect is independently disableable (§8 gates) and the whole layer
is off unless the Director is on (§0 default-off rule).

## 7. Unusable-capture fallback (DRM/black frames)

Detector over the emitted grid stats (§1.1, 8-bit scale), per tick: **suspect** when
`mean ≤ 2.5 AND std ≤ 1.2 AND p95 ≤ 5 AND zero_frac ≥ 0.98` (8-bit
scale); **confirmed** after 3 consecutive suspect ticks; **clears** when
`mean > 10 OR std > 5`. While confirmed, video is *invalid*: it does not
vote for any mood and no colour is invented from it. Surface rules:

- Combined sources: lighting falls back to the other source (audio-led:
  bands drive the audio family; see §5.4).
- Screen-only: hold last colours (the shipped paused semantics,
  `mpv_ambilight.py:3464`) — never a fabricated scene.
- Any capture error (backend died, permission denied, portal revoked) =
  invalid **immediately**, no confirmation count needed.
- Audio also absent ⇒ low confidence only; the Director stays at `idle`
  rather than inventing a mood.
- Repeated identical frames are **not** a trigger by themselves — a static
  desktop is legitimate content and keeps voting normally.

## 8. Panel surface and config

New controls live **only in the 00 Source terrace** (Mode/Reaction selects
stay only in Now — shipped contract): a Director switch, sensitivity
slider, analysis-rate selector (1–5 Hz), per-effect gates,
`video_source` (`mpv|screen`), `screen_monitor` (name/index where the
backend exposes one; free-text otherwise), and `audio_source`
(`mpv|system`) — all using the terrace's existing switch/select
idioms. Readouts: mood word as a chip beside the Now sentence title and a
`DIRECTOR · <mood>` tag in Studio (same readout pattern as the EQ scope
word). Director state enters the snapshot through the volatile path —
`director` joins `VOLATILE_SNAPSHOT_PATHS` (`web/app.js:212`, today
`["resources", "lux"]`) and updates via directed writes in the lux style;
a confidence tick must never re-render a view.

Shipped config keys (added via `CONFIG_KEYS`/`DEFAULT_CONFIG`/
`normalize_config()` — old files migrate by defaults, range-checked like
every shipped key). These shipped names prevail over the originally
proposed ones (`screen_source`, `screen_director`, `screen_analysis_hz`,
`screen_effects`, `screen_effect_flicker`, …):

| Key | Type / range | Default |
| --- | --- | --- |
| `director_enabled` | bool | `false` |
| `director_sensitivity` | 0.0–2.0 (non-finite → 1.0) | 1.0 |
| `director_rate_hz` | 1–5 | 2 |
| `director_effects` | bool (master gate) | `true` |
| `director_effect_breathing` / `_candle` / `_heartbeat` / `_suspense` / `_beat` / `_flash` | bool each | `true` |
| `video_source` | `mpv` / `screen` | `mpv` |
| `screen_monitor` | string (backend name/index, no leading `-`) | `""` (backend default/primary) |
| `screen_fps` | 1–5 | 2 |
| `audio_source` | `mpv` / `system` | `mpv` |
| `director_audio_analyzer` | bool (config-only, inert) | `false` |

Changing any source key restarts the sync by the existing rule
(keys outside `groups`/`colors` restart, `webui.py:2270`) — declared, not
special-cased. New ids are additive only; no existing id moves or is
renamed. Device names coming from backends are argv-safe by construction:
validated, never shell-joined, rejected if they start with `-` (the same
rule the panel applies to paths).

## 9. Performance and privacy

Budget per phase: capture helpers only copy/downscale a ≤192 px thumbnail
at ≤30 fps worst-case (typically 1–5 Hz grabs); the Director is O(bands)
arithmetic per tick (negligible); sidecars are bounded, killed-with-parent
subprocesses like today's mpv child. Python never averages full frames
(stride/grid sampling only, §3). The Director step target is **<1 ms p95**
over 10k synthetic steps (§10).

Privacy: grabbed frames, thumbnails and detections never leave the
machine — no new network traffic in the core (bulb UDP + panel loopback
HTTP remain the only flows). Portal restore tokens are `0600`, never
logged, never in `argv`. `SECURITY.md` impact per phase (§11): the shipped
promise about microphone/capture is revisited **only when a real loopback
path lands** (S4b), and frames-stay-local is stated from S4a onward.

## 10. Test strategy

New `tests/test_director.py` (synthetic signals only — no real capture in
CI), reusing `test_mix.py` patterns (real `apply_mix` precedence checks):

- Feature extraction from synthetic zone/audio vectors (each formula in
  §5.1 against hand-computed expectations).
- Signal expiry: stale ⇒ treated as missing; **`None` ≠ 0** (missing
  loudness never reads as silence, missing hue never reads as red).
- Each mood from its canonical synthetic vector; confidence = margin.
- Hysteresis (+0.12) and 10 s dwell — scripted tick sequences, no
  wall-clock sleeps beyond injected `now`; `idle` enters immediately and
  exits only after 3 s of valid signal. Alternating inputs change the mood
  at most once per dwell while valid transient events still pass on every
  onset within their cooldowns (the §5.2 acceptance criterion).
- Family clamp: video tick cannot select an audio reaction and vice versa.
- Effect bounds: multiplier clamps, flash budget (≤6/min), cooldown 1.5 s,
  heartbeat gated to party/horror.
- Precedence against the real `apply_mix`: holds/clips/mute/solo/master
  always win over Director outputs.
- Black-frame detector: positive on synthetic black/uniform sequences;
  negative on a legitimately dark-but-structured scene and on repeated
  identical non-black frames.
- Backend fakes: scripted thumbnail/PCM producers; capture-error paths.
- Design pins (in `test_design.py`) for the new ids/contracts of §8.

Acceptance per phase (measurable): full suite green; idle net-zero DOM
writes with Director on **and** off (the R6 contract); Director step
<1 ms p95 / 10k steps; capture CPU sampled and recorded at S4.

## 11. Roadmap by stages (writer sets + rollback)

Default OFF at every stage ⇒ nothing can break shipped behaviour; each
stage is independently revertible by deleting its writer set.

| Stage | Writer set | Breaks temporarily | Rollback |
| --- | --- | --- | --- |
| **S0** | this doc | nothing | delete doc |
| **S1** | `director.py` (pure) + `tests/test_director.py`; imported nowhere | nothing (inert) | delete both files |
| **S2** | `run_sync` wiring (default OFF, byte-identical Python behaviour when off; Lua `grid_stats` telemetry since S3 is unconditional O(1)/cell, see §0) + `director` in snapshot (volatile path) | nothing with defaults | revert the wiring hunks |
| **S3** | Lua grid stats end-to-end: inline accumulation in `analyze()` + `grid_stats_finish()` + conditional `emit()` field → `director_grid_stats()` in `run_sync` → `visual_from_zones(grid_stats=…)` → `VisualSignal.grid_*` → §7 detector; tolerant of old scripts (field absent ⇒ `None`, detector inert, zone proxy for `luma_std`) | nothing (additive JSON) | revert Lua/Python hunks; old scripts still parse |
| **S4a-1** | Linux screen sidecar (`contrib/screen-analyzer.py`): `grim` (wlroots) + X11 ctypes per-cell grabs → `visual-signal.json` (§2.1 contract); **not consumed by the core yet** (that seam is S6) | nothing (standalone helper, no core wiring) | delete the sidecar |
| **S4a-2** | Rest of the Linux screen backends: wlroots monitor enumeration (swaymsg/wlr-randr/niri/hyprctl, best-effort + 30 s cache, pins grim `-o`), ffmpeg `x11grab` preferred over the ctypes fallback inside `--backend x11`, and the generic Wayland portal ScreenCast helper (`contrib/portal-helper.py`, system python + PyGObject/GStreamer, `restore_token` 0600 file) | screen mode only | remove the new backends; grim/ctypes paths stay |
| **S4a-3** | Windows + macOS screen backends in the same sidecar: Windows Pillow `ImageGrab` (optional, lazily imported) else ffmpeg `gdigrab`; macOS `screencapture` BMP (stdlib parser) first, ffmpeg AVFoundation second; platform dispatch in `resolve_backend` | screen mode only | remove the platform backends; Linux routes stay |
| **S4b** | System audio loopback sidecar (`contrib/audio-analyzer.py`, §4): one shared biquad analyser mirroring the Lua `band_chain` for every route — Linux `parec` (default-sink monitor, reconnect on sink change) → `pw-cat`; Windows PyAudioWPatch (optional, lazy) → ffmpeg `dshow` Stereo Mix; macOS unsupported in auto, AVFoundation only with an explicit BlackHole-style `--device` | loopback mode only | remove the sidecar; mpv audio untouched |
| **S5a** | Panel backend (`webui.py`): normalized config keys (`director_enabled/sensitivity/rate_hz`, per-effect gates, `video_source/screen_monitor/screen_fps/audio_source`, `director_audio_analyzer`) + `--director*` flags in `build_command` when enabled + snapshot `director` block (live stats passthrough, deterministic demo synthesis); source/effect keys are persisted but **not yet passed** (they travel in S6) | config surface only | revert the backend hunks; keys ignored by older builds |
| **S5b** | Panel surface (§8, done): 00 Source terrace Director/source controls (switches, sensitivity/rate, per-effect gates, video/screen/audio source selects, monitor text) + mood readouts (Now chip + Source tag) updated by directed writes (`director` joins the volatile snapshot paths; idle ticks mutate nothing) | config surface only | revert panel hunks; keys ignored by older builds |
| **S6** | Source consumption in `run_sync` (done): `visual-signal.json`/`audio-signal.json` substituted at the §2.3 seam only when screen/system is selected (freshness by payload ttl vs file mtime, age == ttl is stale; nothing polled at mpv/mpv defaults), per-effect gates on the Director multipliers in `Reaction.set_director`, and the new source/effect flags passed by `build_command`; `director_audio_analyzer` stays inert (D3 deferred). Real DRM verification rides the release check. | screen/audio source modes only | flip the source flags back to mpv / revert the seam hunks |
| **S7** | Docs polish (done): `docs/cli.md` exhaustive flags incl. Director/sources + sidecar launches, `design.md` Director-wiring section, `SECURITY.md` sidecar surface, shipped key names in §8, AGENTS pointers/file map — aligned with S1–S6 as shipped | docs only | revert docs |

`SECURITY.md`/`design.md` updates land **in the same commit** as the first
stage that ships each new surface (S4a frames-local promise, S4b loopback
listen-only, S5 panel controls), never ahead of the code.

## 12. Decisions (accepted by the owner, 2026-12-15)

All six decisions below are **closed** — accepted by the owner on
2026-12-15, respecting the platform priority Linux (CachyOS) > Windows >
macOS. They are design constraints for S1+, not open recommendations.

| # | Decision | Decision (accepted) |
| --- | --- | --- |
| D1 | Primary backend per OS | Linux (CachyOS, first implementation): wlroots `grim` → portal → X11 (ffmpeg `x11grab` first, ctypes helper fallback). Windows (second): screen — Pillow `ImageGrab` if importable, else ffmpeg `gdigrab`; audio — PyAudioWPatch primary when detected, dshow Stereo Mix as documented workaround. macOS (third): `screencapture` BMP first (zero-install), ffmpeg AVFoundation second |
| D2 | Onset authority: Director vs existing beat detection | **One onset source.** The analyser (§4.2) owns onset/phase; the Director consumes it. Existing `beat` reaction detection keeps its own internal state for its envelope, but no second flux computation is introduced — if both need onsets, they share the analyser's output |
| D3 | Arm the Lua analyser in video reactions just for the Director? | **No by default.** The 2N+2-channel bank costs CPU on every frame; arm it only when the Director is on *and* a mood/effect actually consumes audio features, declared in config (`screen_director` implies "analyser may arm") |
| D4 | `/api/meter` vs snapshot `director` stats | **Separate volatile `director` snapshot key** (§8): `/api/meter` stays the Lua-frame mirror for panel meters; Director state is its own TTL'd signal (§2.1), read through the volatile path |
| D5 | Portal monitor default | **System picker decides** (primary-by-default in the portal UI); no pre-enumeration, `screen_monitor` is ignored (recorded but unused) on the portal path |
| D6 | Portal `restore_token` lifetime | Single-use, `0600`, re-prompt on reuse failure; never logged, never in `argv` (§3.1) |

## 13. Pending corrections roadmap (handoff)

Verified in the S1–S7 audits and deliberately not fixed in those stages.
This table is the work list for the next session: fix top-down, record the
result in the row when done, and do not add items here without evidence.

| ID | Item | Severity | Where | Fix direction | Suggested acceptance |
| --- | --- | --- | --- | --- | --- |
| LIVE-1 | Lua host gate: run `lua5.4 -e 'assert(loadfile('lua/wiz_ambilight.lua'))'` and `tests.test_install.LuaRuntimeTests::test_grid_stats_finish_values` on a machine with Lua (the development host has no interpreter; the tests skip by design) | release gate | `lua/wiz_ambilight.lua`; `tests/test_install.py` | Run both; if `loadfile` fails, minimal Lua fix and re-verify | Both run and pass |
| LIVE-2 | Real captures per backend: one minimal real grab per route on its native OS/session, recording the result in this table — grim wlroots; portal generic Wayland (incl. restore_token resume and picker cancel without re-prompt); ffmpeg-x11grab; X11 ctypes multi-monitor; gdigrab on Windows; ImageGrab negative-origin bbox multi-monitor; macOS screencapture (incl. TCC behaviour); macOS AVFoundation; Linux parec (incl. hot sink switch); pw-cat; Windows PyAudioWPatch (verify the real `get_default_wasapi_loopback`/`open` kwargs + terminate on close); dshow Stereo Mix | real-use gate per route | `contrib/screen-analyzer.py`; `contrib/portal-helper.py`; `contrib/audio-analyzer.py` | Run each route natively; record outcome per route here | One recorded real grab (or recorded failure with its error) per route |
| MINOR-D1 | Idle-product prune discontinuity: pruning an absent factor (quiet) jumps the idle product from ~0 to ~0.85 at ~3.7 s; fail-safe direction but discontinuous | minor | `director.py` (feature EMA prune in `_ema_into`) | Smooth or bound the idle-product transition on prune | Test with rms dropout in a quiet video mood showing a transition without a jump, or the jump documented and bounded |
| MINOR-D2 | `_valid_since` pre-satisfaction: not reset when entering idle via B1; exit can credit evidenced time under the previous mood | minor | `director.py` (`_valid_since` / idle entry) | Reset or re-baseline the evidenced-time clock on idle entry, or document the contrary decision | Test calm→idle(B1)→strong content exits only after 3 s evidenced post-idle (or documented contrary decision pinned by a test) |
| MINOR-D3 | Retained cut after resume: decay skipped at dt=0 can keep a pre-pause cut term that re-fires after resume in a non-idle mood | minor | `director.py` (dt=0 decay skip / resume) | Decay or clear retained cut terms across a frozen/resumed gap | Resume-with-accumulated-cut test with no fabricated event |
| MINOR-D4 | dt=0 bursts replace whole EMAs (standalone robustness; unreachable via monotonic `run_sync`) | minor | `director.py` (dt=0 step handling) | Guard duplicate-timestamp steps or document the contract | Duplicate-ts frames do not flip mood instantaneously, or contract documented + test |
| MINOR-D5 | Duplicate seq accepted and future ts never expires (`director.py` standalone) | minor | `director.py` (`_accept` / expiry) | Treat duplicate seq as replay (or document); expire or clamp future ts | Duplicate seq rejected or documented; future ts expires/clamps, test-pinned |
| MINOR-D6 | Standalone numeric robustness: `bands_db=None` crashes the power listcomp; `10**(loud/10)` overflows on absurd dB values that `_finite` accepts | minor | `director.py` (audio power computation) | Tolerate None bands; bound the exponent before exponentiating | Hostile inputs yield None/0 fields without exceptions |
| MINOR-W1 | Graceful Director import misses the module-imports-but-no-`Director`-attribute case (`AttributeError` fail-fast under explicit `--director`) | minor | `mpv_ambilight.py` (`load_director_module`) | Also validate `hasattr(module, 'Director')` and degrade with the existing warning | Missing-attribute module degrades to OFF with warning, tested |
| MINOR-W2 | Sensitivity `OverflowError` on giant numerics (10**400) uncaught in `clamp_director_sensitivity` (direct API only; CLI float already fails in argparse) | minor | `mpv_ambilight.py` (`clamp_director_sensitivity`) | Catch `OverflowError` alongside `TypeError`/`ValueError` | Helper returns 1.0 for 10**400, tested |
| MINOR-W3 | Stale comment in the `run_sync` stale-tail block contradicts the new guard ("re-stepped + re-neutralized on each tick") | minor | `mpv_ambilight.py` (stale block comment) | Align the comment text with the `not director_neutral` guard | Comment matches shipped behaviour |
| MINOR-W4 | `screen_fps` resolved but unused in the core: design decision required — wire real sync-side pacing (own clock decoupled from the state file) or remove the flag/key from the surface | minor (design decision) | `mpv_ambilight.py` (`run_sync` poll + `screen_fps` resolution) | Decide and implement one of the two; today cadence is the sidecar's `--fps` and the poll follows the state file (no poll while mpv is closed) | Decision recorded here + implemented, tests pin the chosen semantics |
| MINOR-W5 | Audio sidecar `flux`/`onset`/`beat_phase_s` fields unconsumed (S6 synthesizes bands/levels and the Director re-derives flux/onset per D2) | minor | `contrib/audio-analyzer.py` (payload); `mpv_ambilight.py` (`synthesize_system_audio`) | Either consume them in the synthesis or remove them from the contract | One of the two, documented and tested |
| MINOR-W6 | Signal-payload cache not cleared when the file is deleted (theoretical resurrection with same mtime_ns+size; negligible) | minor | `mpv_ambilight.py` (`_fresh_signal_payload`) | Clear the cache entry when stat fails | Stat failure clears cache, tested |
| MINOR-W7 | ffmpeg x11grab death mid-stream has no fallback to ctypes and no respawn (visible invalid loop; wedge without storm) | minor | `contrib/screen-analyzer.py` (`FfmpegX11Grabber` EOF path) | Fall back to the ctypes grabber or respawn with backoff on EOF | Mid-stream ffmpeg death recovers or fails over, tested with a fake child |
| MINOR-P1 | `.switch` off-state track contrast inherited panel-wide (~1.24:1, WCAG 1.4.11) — verified by the S5b a11y pass as inherited, not introduced there | minor | `web/style.css` (`.switch` track) | System fix: `--line-2` border + dark ring on the knob, contrast pins updated | Off-state track meets the 1.4.11 floor in computed-contrast pins |
| MINOR-P2 | Line citations in §1.1 stale after insertions (`analyze()` no longer at the cited line) | minor (cosmetic) | `docs/screen-director.md` §1.1 | Refresh the cited line numbers (or drop them in favor of symbol names) | Citations match current lines |
| MINOR-S1 | Screen sidecar: `grab()` after `close()` dereferences None privates in `_FfmpegStreamGrabber`/`PortalGrabber` (unreachable today: the loop never calls after close; one-line guards each, defense in depth) | minor | `contrib/screen-analyzer.py` (both grabbers) | Guard `grab()` on closed state → `GrabError` | Grab after close raises `GrabError`, tested |
| MINOR-A1 | PyAudioWPatch: `terminate()` never called in `close()`; API shape (device object with `.open`) verified only against a fake — goes with LIVE-2, but the terminate is a direct code fix | minor | `contrib/audio-analyzer.py` (`PyAudioWPatchSource.close`) | Call `terminate()` in `close()` (guarded like stop/close) | Fake-module test asserts terminate called; real API verified under LIVE-2 |
