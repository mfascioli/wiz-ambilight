# Changelog

Releases before 1.4.0 were never tagged; their history is in `git log`.

## Unreleased

## 2.0.0-beta.5 - 2026-12-15

- **Handoff release (documentation):** no behaviour changes since
  beta.4. The substantive change is the pending-corrections roadmap
  added as §13 of `docs/screen-director.md` — every verified open item
  from the S1–S7 audits (live-evidence gates LIVE-1/LIVE-2 and the
  MINOR-D/W/P/S/A fixes) recorded with severity, location, fix
  direction and suggested acceptance for the next session.
- **Known live gates still pending:** LIVE-1 (run the Lua `loadfile`
  check and the extracted `grid_stats_finish` tests on a machine with
  a Lua interpreter — they skip by design where none exists) and
  LIVE-2 (one real capture per backend route on its native
  OS/session, results recorded in the §13 table). Neither was run for
  this release either; both remain declared open gates, not passes.

## 2.0.0-beta.4 - 2026-12-15

- **Design contract for screen and system audio:** `docs/screen-director.md`
  defines the decoupled signal sources this release ships: the
  `VisualSignal`/`AudioSignal` file contract (`visual-signal.json` /
  `audio-signal.json`, monotone `seq`, `ttl_s`, `null` never `0`),
  platform capture backends in Linux > Windows > macOS order, one shared
  loopback analyser, and the exact seam where the sync may substitute
  sidecar signals.
- **Heuristic Director core (no AI/ML):** `director.py` is pure stdlib
  computation over signals — persistent moods (hysteresis, dwell,
  triple-confirmed idle exit) kept separate from immediate transient
  events, a black-frame detector over full-grid statistics, and a
  tested canonical-vector suite. No model, no inference, no new
  dependency.
- **Director wired into the engine, default off:** `--director` (lazy,
  graceful when the module is unavailable), sensitivity 0–2 with
  non-finite values falling back to neutral 1.0, persistent plane at a
  1–5 Hz install rate, transient plane per fresh sample, and amount-0
  vetoing everything. With the flag off the shipped behaviour is
  unchanged and nothing is imported or polled.
- **Freshness by valid signal, grid stats end to end:** the Lua analyser
  accumulates full sampled-grid luma statistics inline (256-bin
  histogram, population mean/std, nearest-rank p95, zero fraction) at
  6-decimal emission precision so threshold-adjacent scenes are never
  rounded into the black detector; the Director's staleness clock
  advances only on usable samples for the active family, so heartbeats
  without zones/audio neutralize instead of holding stale overrides.
- **Screen sidecars:** `contrib/screen-analyzer.py` captures the desktop
  locally per platform — Linux `grim` (with best-effort wlroots monitor
  enumeration), the XDG portal ScreenCast helper
  (`contrib/portal-helper.py`, system python + PyGObject/GStreamer,
  `0600` restore token, never in argv/logs), ffmpeg `x11grab` preferred
  over a ctypes per-cell X11 grabber; Windows Pillow ImageGrab
  (optional, lazily detected) else ffmpeg `gdigrab`; macOS
  `screencapture` BMP parsed with the stdlib, else ffmpeg AVFoundation.
  Frames never leave the machine and no sidecar opens a network
  connection.
- **System-audio loopback sidecar:** `contrib/audio-analyzer.py` runs
  one biquad analyser mirroring the Lua EQ band graph for every route —
  Linux `parec` on the default sink monitor (reconnect on sink change)
  else `pw-cat`; Windows PyAudioWPatch (optional, lazy) else ffmpeg
  `dshow` Stereo Mix; macOS unsupported in auto, AVFoundation only with
  an explicit virtual-driver device. Digital silence publishes as
  invalid (`null` levels), never as zeros.
- **Panel backend and surface:** normalized config keys for the
  Director, its per-effect gates and the signal sources; mood readouts
  (Now chip + Source tag) driven by directed snapshot updates with the
  `director` block as a volatile path; the 00 Source terrace carries
  the Director switch, sensitivity, rate, six effect gates and the
  source selects. Screen/system lighting stays opt-in: selection is
  explicit, stale payloads read as absent, and there is never a silent
  fallback between sources.
- **Source consumption in the sync:** with `--video-source screen` /
  `--audio-source system` the sync substitutes sidecar zones/audio at
  the existing seam (polling only on state-file changes, freshness by
  payload ttl against file mtime); with the `mpv`/`mpv` defaults no new
  file is read. Effect gates force only effect multipliers to neutral.
- **Docs and security aligned:** exhaustive CLI reference for the new
  flags, the shipped Director wiring in `docs/design.md`, and the
  sidecar surface in `SECURITY.md` (separate user-launched processes,
  argv lists without a shell, no network, portal token at `0600`; the
  Lua still opens no microphone or capture device).

## 2.0.0-beta.3 - 2026-12-15

- **Complete redesign from tournament ZERO:** the beta.2 synthesis is
  superseded by a from-scratch tournament (10 designers × 2 proposals plus
  the beta.2 incumbent, scored by 10 jurors). The user chose designer-
  apple's "The Stage" after seeing the winners PDF, and the synthesis was
  rebuilt around that choice, keeping the reaction algorithms, setters and
  contracts unchanged.
- **Shell — spine and one orb:** the pill topbar, segmented tabs and status
  footer are gone. A fixed left spine carries the contents index with live
  previews from the snapshot (state word, online count with bulb dots,
  holds, EQ scope, master %) and the quiet facts at its foot; one fixed
  orb is the only primary transport toggle in every view (`Play sync` /
  `Stop sync` by state, same start/stop path; the old `stopBtn` is
  retired), a static amber perimeter lights while sync runs, and every
  view reserves the orb's footprint so no control sits under it.
- **Now as a stage:** the sentence title (derived only from real holds)
  leads, a vignette row flows the real media name into one dot per group
  at its real level, the Source and Reaction selects live only here, the
  remote Play is a ghost mirror that only focuses the orb, the level bank
  is a ruled ledger through the existing setter, scene tiles read
  **Play everywhere** / **Stop this scene**, and the EQ summary keeps its
  real curve with the scope as a readout into Studio.
- **Rooms plan + absorbing bench:** a sentence title, corporeal plan with
  in-flow tiles (zero overlap measured), group cards, and an always-visible
  bench that absorbs the selected bulb's popover fields inline (colour
  hold and direct picker, white temperature, WiZ scene + speed, zone,
  sync inclusion, Identify, two-step Forget) through their real setters.
  The popover survives only for broad targets and direct dimming, opened
  from the bench button; the browser is conserved with its exact wiring,
  and its fold stays retired with the persisted state intact.
- **Scenes posters over the board:** gradient poster cards in a flowing
  grid (state pill, real holding count, Play everywhere / Stop this scene /
  Delete always visible) above the canonical clip board, which keeps its
  per-group/per-bulb granularity, STOP row and R7a labels. The window
  sentence counts only holds carrying a scene clip and reads loaded vs
  playing by the real sync state. Stop all and Capture stay in the head.
- **Studio signal path:** a sentence title and large numbered path-jump
  nodes (aria-current, Alt+0–5, reduced-motion) over full-width terraces
  with flow arrows. The EQ scope is a full-width DAW bar with a consequence
  phrase (same setter; the header segmented pill is retired) and the EQ
  body flows graph-first with no side rails. Dynamics keeps only its real
  fields (Gate, Punch, Rise, Fall, existing Preset/Auto); the tournament's
  Ratio/Knee/Makeup were not invented.
- **Mixer native horizontal rows:** the vertical vf faders are retired
  (grep-verified zero live references); bulb rows, shelf trims and the
  master are native fat ranges reusing the `vfSet` quantize/commit logic
  (260 ms debounce, immediate commit on pointer release, Shift+arrows
  coarse step, dblclick reset, anti-remount drag guard). The master still
  reads back its session-written value — the snapshot does not project
  master, a declared pre-existing limit.
- **Responsive close-out:** the final matrix is measured clean (1920×1080,
  1600×900, 1440×1000, 1180×900, 900×900, 390×844 × five views: no page
  scroll or overflow, orb and sampled controls hit-testable, tiles at zero
  overlap), including two fixes found by measuring: the orb reserve
  restored at ≤720px (the Mixer RESET was stranded under the orb at
  390px) and Source label/value stacking at 390px. Performance contracts
  (snapshot-diff, view gating, signature-guarded renders) and accessibility
  floors carry over unchanged. The README intentionally keeps its restored
  v1.14.0 text for this beta, by express user request.

## 2.0.0-beta.2 - 2026-12-14

- **Complete redesign from the tournament:** the beta.1 Apple shell is
  superseded by a from-scratch synthesis. Five designer proposals in
  `docs/mockups/complete-2026/` were scored by three jurors (hierarchy,
  visual craft, accessibility); the user approved synthesizing from
  designer-cinema's "Living Field" — the room's light as the interface —
  after reviewing the captures. The reaction algorithms and setters are
  unchanged.
- **Now as a light field:** the hero gradient is derived from the real
  scene state, with a dark remote floating over it — a sentence title
  derived only from real holds (for example "Movie night is playing in
  Walls."), the Source and Reaction selects only here, one primary Play
  and a ghost Stop. Scene tiles with derived state words stand to the
  right, a Light Levels bank (amber-filled group sliders through the
  existing group-dim setter) closes the field, and below it the EQ
  summary draws the real curve as an SVG whose scope is a readout that
  opens Studio instead of a second selector. The topbar transport steps
  down to ghost; graphite chrome carries one subtle amber glow, in the
  hero only.
- **Rooms as a corporeal plan:** group territories in normal flow with
  bulb tiles wrapping inside their zone (zero overlap measured at
  1920/1180/390), full group cards under the plan, and the selected
  bulb's bench below them (colour holds, Power/Mute/Solo word switches,
  membership, range order, group trim, track-gain Level) reusing the
  existing setters. The browser is conserved; its fold buttons are gone
  while the persisted collapse state still drives the Mixer strips.
- **Scenes as horizons over the board:** one full-width gradient horizon
  per scene (Play everywhere, Stop this scene through the existing
  stopClips route, Delete scene with its confirm flow intact) above the
  canonical clip board, which keeps its per-group/per-bulb granularity,
  focus retention and R7a labels.
- **Studio as a signal waterfall:** the six modules stack full-width in
  signal order under a sticky 00–05 chapter index that replaces the old
  rail (same jump targets, Alt+0–5 and active-state derivation). Source
  gains fat sliders and ON/OFF switch words; Dynamics keeps only its
  real fields (Gate, Punch, Rise, Fall, Preset, Auto — the mockup's
  Ratio/Knee/Makeup do not exist and were not invented); Group bus power
  becomes a real switch through the existing setter.
- **Mixer as shelves:** the input analyser becomes the top shelf with
  real meter heights, each group a shelf (bus trim vf in the header,
  bulb faders inside, collapse persisted as before) and the Master on
  its own elevated shelf last. Wiring fixes found in passing: the
  static master fader's commit attribute (its writes now land), the
  RESET repaint, and track-level readbacks from the derived `level`
  projection (bench, Shaper and strips). The snapshot still does not
  project master or hue/sat — a pre-existing backend limit, declared in
  `docs/design.md`.
- **Responsive close-out and docs:** the full view × width matrix is
  measured clean (1920×1080, 1600×900, 1440×1000, 1180×900, 900×900,
  390×844: no page scroll, no clipped or unreachable controls outside
  each view's own scrollers), and AGENTS/README/design docs are
  resynchronized to the shipped structures. The performance contracts
  (snapshot-diff, view gating, signature-guarded renders) and
  accessibility floors (semantics, keyboard, computed contrast 4.5:1 /
  3:1, 24px/44px targets) carry over unchanged.

## 2.0.0-beta.1 - 2026-12-10

- **Apple tab shell:** the panel is rebuilt around five full-screen views —
  **Now**, **Rooms**, **Scenes**, **Mixer**, **Devices** — under a pill
  transport and a global status bar, following the reviewed designer-apple
  mockup. **Now** is a summary over real state (hero with the mode and
  reaction selects, live look, rooms, scenes and doors to the other views);
  the page never scrolls at any width and each view scrolls internally.
- **Panel typeface:** Inter Variable is served self-hosted from `web/fonts/`;
  Merriweather is no longer part of the panel. Frost surfaces, graded radii
  (24px cards, 12px panels, pill tabs) and the amber/teal system carry over.
- **Rooms view:** the browser beside a group stage with per-bulb tiles
  (power/Level/popover), group cards including a functional Ungrouped, and a
  read-only selected-bulb detail (state in words, hardware fields only when
  present) whose group trim reuses the existing group-bus wiring.
- **Scenes view:** a strip of scene cards above the canonical session board —
  state in words, real scope, launch/delete via the existing setters, and no
  invented per-scene stop. The board keeps its per-group/per-bulb granularity.
- **Devices studio interior:** a vertical `00–05` rail, the EQ hero with a
  full-height graph and legible band strip, and module bodies that
  distribute their height (Dynamics transfer and knobs, Mapper rows, Group
  bus members, Color Shaper rows) inside a centre scroller; the bottom row
  keeps its minimum width and scrolls horizontally, never stacking.
- **Mixer view:** strips grow to fill the view with two-line zone labels, a
  display-only master/holds summary in the panel head, and the input
  analyser as a legible full-height card.
- **Performance:** identical snapshots skip the structural render pass via a
  stable hash (volatile perf/lux paths stay fresh through directed updates),
  view-owned renders run only for the active view and are forced fresh on
  tab entry, drags coalesce per animation frame with cached rects, and the
  EQ graph and meter scans cache their work. Idle DOM churn stays at the
  guarded figures only.
- **Accessibility:** EQ knobs are fully keyboard-operable, band selection
  never loses focus, mixer names are real buttons, dialogs/popover/drawer
  restore focus with inert siblings behind modals, computed contrast meets
  4.5:1 for text and 3:1 for control borders (pinned by a computed-ratio
  test), and interactive targets meet 24px / 44px floors.
- **Responsive close-out:** layout measured and fixed across desktop and
  small widths — the transport scrolls instead of clipping or overlapping
  its controls, Rooms stacks under 1180px with reachable tiles, the solid
  track popover is clamped inside the viewport, and the device chain stays
  horizontal with internal scroll at every width.

## 1.14.0 - 2026-12-10

- **Per-group EQ scope (Stage 6.2c):** the EQ module gained a
  GLOBAL/GROUP selector. In GROUP scope only per-band gains and the
  group scale of the selected group are editable, stored as sparse
  overrides (`groups[name].eq`) with captured, serialized persistence;
  untouched bands keep inheriting live global gains and orphan keys
  are pruned only when the affected group's save lands. Geometry,
  detection, assignments and the other global controls stay inert in
  GROUP scope.
- **Per-group EQ gains (Stage 6.2, Tier P):** a group can carry its own EQ
  gain curve and scale (`groups[name].eq` in the mix bus) over the shared
  global analyser bank, applied per lamp from the next processed frame in
  launch and attach alike — no restart, no Lua change, no extra analyser
  channels. Filter geometry, detection, assignments, solo and colours stay
  global; the dominant band is picked per group after its gains. Groups
  without an override inherit the global curve exactly.
- **Per-group Dynamics (Stage 6.1):** the Dynamics module gained a
  GLOBAL/GROUP scope. A selected group can carry its own gate, punch,
  rise/fall, auto-release and bypass (`groups[name].dyn` in the mix bus),
  applied per lamp from the next processed frame — no restart, no second
  engine. Groups without an override inherit the global Dynamics exactly,
  ungrouped lamps always use it, and moving a lamp keeps its envelope
  history. Detection, assignments and the Lua analyser remain global.
- **Windows support (beta):** shared Python/Lua path resolution, the Lua
  install path and launch-mode script copy on Windows (no Developer Mode
  needed), and a Lua state writer that moves the previous document aside
  and rolls it back on failure instead of failing every update after the
  first. POSIX behaviour is unchanged.
- **Private files on Windows:** `platform_acl.py` (standard library only)
  gives the runtime/config files real DACL protection — the current user,
  SYSTEM and Administrators under a protected DACL, verified after
  creation — instead of POSIX mode bits Windows ignores. Temporary files
  are created private before the first byte so `os.replace` carries the
  intended DACL; Lua state paths are refused outside an already-private
  directory; reparse points and network paths fail closed. Administrators
  retain access by design. On POSIX, `write_json_atomic` now requests
  `0600` and `write_json` no longer hides a failed `chmod`.
- **Panel on Windows:** PID adoption now verifies a restarted panel's sync
  by its real command line (read from the process parameters, no shell),
  and the file picker uses the native common dialog. Both refuse
  fail-closed when they cannot verify or can be cancelled.
- **Transport:** Windows UDP resets (`WinError 10054` from an ICMP
  port-unreachable) count as missing replies instead of aborting
  discovery, queries and manual commands. New `--diagnose` mode measures
  packets sent, replies, drops and latency per bulb with read-only
  `getPilot` probes (`--diagnose-count`, `--json`).
- **Physical ordering:** range-mode lights keep a persistent physical
  order (`range_order`) across rescans and restarts.
- **Compatibility fixes from CI:** cube root no longer requires
  `math.cbrt` (Python 3.11+), so the declared 3.9 floor works again;
  Administrators-group ownership is recognised on filtered UAC tokens;
  CI now covers Ubuntu, macOS and Windows.

## 1.13.0 - 2026-12-01

- **Restored controls:** the panel brings back capabilities that still existed
  in the backend but had disappeared from the redesign. The **Inspector**'s bulb
  panel owns direct control: a **Target** select starts on the selected bulb and
  widens to a group or all bulbs for colour, power, white temperature, WiZ scenes
  and speed, with **All** / **None** for sync inclusion, so it is visible without
  opening a tab. **Look** gains a **Setup** dialog for layout, reaction profile
  and target luma, manual sampling and the Auto Lux target, and its reaction hint
  and sampling tag read the active profile and layout. The EQ regains **A/B**
  memory for the band plan, scale and adaptive flag, stored locally. The mixer
  regains a read-only **Input analyser** (RMS, peak, crest and one bar per band)
  fed by the same meter as the Mapper. **Activity** gains a **Log** dialog for
  the session log, the Inspector shows metered watts, and Auto Lux shows its live
  reading next to the target. Colour and power live only in the bulb panel, so
  the Inspector no longer repeats the same picker and power button in a second
  strip. Mixer strips are narrower, with the fader and meter closer together, so
  the light channels take less width. Quick scenes, quick group mix, signal-path
  repeats and the fake GR/Ratio/Knee readouts stay removed.
- **Keyboard and focus:** switches are real buttons, the browser tabs follow the
  tablist pattern with arrow keys, and every control has an accessible name.
  The group and scene dialogs trap focus and return it to their opener, list
  re-renders keep the focused row, and a closed mobile drawer is `inert` with a
  visible close button. `--dim` now clears AA contrast, form controls declare a
  dark color scheme, and numeric values use tabular figures.
- **Panel clarity:** removed the audio-console leftovers that never reached the
  lights. The browser no longer repeats the chain as **Signal path**, the scenes
  as **Quick scenes** or the faders as **Group mix**; the Lights tab is just the
  bulb tree plus a one-line note. The EQ drops processing mode and output trim,
  and **Audition** becomes **Solo**. Dynamics drops the fake GR/Ratio/Knee
  readouts and relabels its knobs **Gate / Punch / Rise / Fall** (config keys
  unchanged). The transport drops the duplicate mode tag, and Look renames
  **Audio colors** to **Color mode**. Copy now speaks in levels and colour
  instead of audio processing.
- **Audio:** the threshold knob, its live side-chain ring and the timeline all
  share a **−36…0 dBFS** scale, so the minimum sits at the left end and the
  knob stops at −36 dB. **Low cut** removes the low end (stored as `highpass`)
  and **High cut** removes the top end (stored as `lowpass`), keeping old
  configs and `--react-eq` arrays compatible. The analyser graph is now
  installed **before** audio-norm's compressor and restored after a profile
  switch, so the EQ runs first and the compressor second.
- **Graphic EQ:** bell handles now ride the composite curve instead of sitting
  at each band's raw gain, so a vertical drag moves the dot, the line and its
  fader together even when bands overlap. Every shape keeps a working **Gain**
  and **Q**: on a cut or notch the gain trims how much of the removed band still
  reaches the lights, and Q is the resonance of the cut's first filter section,
  so the handle moves vertically and the curve shows the peak instead of looking
  stuck at the filter's −12 dB corner. A drag follows the pointer's travel and
  no longer makes the handle jump or drift.
- **Grouping:** the Inspector's **Group** select moves the selected bulb in one
  step, with **+ New group…** preselecting it, and the group editor now moves a
  bulb out of any other group instead of refusing it. A group left without
  members is dropped with its colour and dim.
- **Dynamics:** **Auto release** moved out of the EQ header and into the
  Dynamics strip, next to **Preset**, because it shapes the light envelope and
  never the EQ. The strip reads **Dynamics** instead of **Signal**, and its
  hint makes clear that the stage is a gate plus an envelope follower for the
  bulbs, not an audio compressor: mpv's audio is untouched.
- **Device chain:** audio modes now show an Ableton-style **EQ → COMP → MAPPER**
  rack above the strips, with a power switch per device. **EQ** bypass keeps the
  band plan, colors and assignments but sends every filter copy through `anull`;
  **COMP** bypass skips the gate and punch curve and follows a plain
  −48…−6 dBFS window. The EQ strip now precedes Dynamics to match the chain,
  teal marks the live signal path, and both switches persist as
  `react_eq_enabled` / `react_comp_enabled` (`--no-react-eq` /
  `--no-react-comp`).
- **Panel layout:** the device chain now sits in one horizontal band at the base
  of the screen, above the mixer, like Ableton's Device View. The **Session**
  board keeps the whole centre height, the chain scrolls sideways at narrow
  widths instead of stacking, and the EQ band readout moved under its header.
  The mixer no longer repeats the chain order. The inspector scrolls as one
  column on short windows, the Dynamics/Mapper subtitles hide below 1320 px,
  and a bypassed device now dims its body and shows a neutral tag.
- **Panel fit:** the shell now fills a **1920×1080** display edge to edge
  (`max-width: 1920px`, `100dvh`) and the page itself never scrolls; only the
  browser, session and inspector (below the desktop breakpoints) scroll
  internally, and Look shows every control without a scrollbar from 1181×740 up.
  A height query
  compacts the fixed bands and inspector rows below `1000px` of viewport
  height, so a 1080p monitor keeps every zone on screen even after browser
  chrome takes its share.
- **Look fit:** the inspector is a two-column bank from **1181×740** up — Look
  takes the full height on the left while Inspector and Activity stack on the
  right — so every Look control is visible at once with no internal scroll.
  From `940px` tall the rows stay full width; below that they pair up two per
  line, so a 1280×900 or 1366×768 screen keeps the same fit.
- **Panel:** lists and strips now keep their DOM across polls and only re-mount
  when their structure changes; faders, knobs and meters update in place, and
  the canvases redraw on demand instead of every animation frame. This removes
  the periodic flicker in the mixer and EQ and the idle cost the restructure
  introduced.
- **Panel performance:** every poll-time writer is now change-guarded
  (`setText`, `setVar`, `setAttr`, `setColor`), including the bypass, solo,
  mute and power lamps that used to rewrite `aria-pressed` every cycle. A
  settled panel now measures **zero DOM mutations** over five seconds (down
  from about 78 per four seconds); only live perf figures change, and only
  when their numbers do. The chain, mixer and inspector no longer do hidden
  work while nothing changes.
- **Panel clarity:** the Mapper corner now carries the grid key (filled dot =
  assigned, outline = unused) and every cell has a tooltip naming its band,
  frequency and bulb. The four Dynamics knobs are proper sliders with
  `aria-valuetext`, PageUp/PageDown and Home/End support, and icon-only
  controls gained explicit labels. The inspector and Look lists share the
  mixer's thin scrollbar, and knobs brighten on hover and show a clear focus
  ring. A bypassed device swaps its subtitle for the `BYPASSED` tag, so every
  header still fits at the 1321 px edge above the mobile breakpoint.
- **Panel fix:** the selected bulb's swatch and colour chip now keep the live
  bulb colour; the palette pass no longer overwrote them with the static
  placeholder.
- **Activity:** the CPU lane no longer starts at a 5 % floor, so mpv and the
  panel stay readable when hardware decoding keeps their whole-processor share
  under one percent. Each line ends in a dot at the newest sample, idle UDP
  reads as a dash instead of a measured zero, and a running dry run is labelled
  `dry run` in the legend and the meta line. The cores note now only appears on
  the CPU tooltips, where it belongs.
- **Demo:** `--demo` now opens on a complete example instead of an empty rack.
  Eight named bulbs in four groups, six saved colours and three scenes (**Warm
  evening**, **Focus**, **Movie night**) replace the saved setup while the panel
  runs, so every list, the session board and the inspector show real content on
  the first load, and nothing is written back. Where the platform cannot read
  process stats, the Activity chart gets a small synthetic waveform so demo mode
  still shows the panel working.
- **Docs:** the panel screenshot is retaken in demo mode with a scene playing,
  and the caption walks through the workflow left to right instead of listing
  the areas.

## 1.12.0 - 2026-11-24

- **Graphic EQ:** each band now has a **shape** instead of only a bell. `bell`
  stays the default, and `bandpass`, `lowpass`, `highpass`, `notch` and `flat`
  let a band isolate the part of the mix it should hear, Pro-Q3 style. The
  analyser applies the shape on a copy of the mix, merges the untouched stereo
  pair back beside the filtered bands and reads both with `astats`, so the audio
  mpv plays is unchanged. Configs without a band plan keep the `acrossover`
  fallback.
- **Graphic EQ:** `slope` (12, 24 or 48 dB/oct) sets how hard a band pass, low
  pass or high pass falls away, and a per-band **solo** makes every bulb follow
  the soloed bands and ignore their lamp assignments until it is cleared. Both
  are stored per band and passed to the sync.
- **Panel:** the EQ strip gains a **Shape** select, a **Slope** select that
  only shows for the shapes that use it, a **Solo** checkbox and a small **S**
  button on each fader. The curve draws each shape, a soloed band gets a dashed
  amber ring, the summary counts soloed bands, and Q hides for the cuts. The
  shape list and slopes come from the snapshot.
- **Sensor:** `contrib/esp32-bh1750/` becomes `contrib/esp32-lux/`, and its
  sketch now drives a **BH1750**, **VEML7700**, **MAX44009**, **OPT3001** or
  **TSL2591** over raw I2C, selected with `SENSOR_MODEL` and still without an
  Arduino sensor library. `contrib/lux-sensor.md` gains a model table with
  addresses, ranges and wiring, and the README names the supported sensors.
  The BH1750 stays the default.
- **White LEDs:** an opt-in **White LEDs** switch in **Look → Send** (or
  `--white-leds`, `white_leds` in `lights.json`) sends the grey part of each
  color, `min(r, g, b)`, on the bulb's `c` and `w` channels and subtracts it
  from RGB, following `cB-Sigma/wiz` (Apache-2.0). Whites come out cleaner and
  saturated colors are unchanged. The panel still stores and shows the original
  RGB: `pilot_rgb()` folds `c`/`w` back for swatches and saved scenes.
- **Power:** **Direct control** adds the target's metered draw to its power
  state (`On · 4.2 W`, with `(n/m)` when only some bulbs answer). Newer
  firmware reports `pc` in `getPilot`; older metering models answer `getPower`
  with milliwatts; bulbs without metering just show `On`. The panel polls at
  most every 30 s in a daemon thread, keeps a reading for 90 s and stops asking
  a device after three silent answers until a manual scan. The protocol
  behaviour follows `cB-Sigma/wiz`; neither feature was validated on hardware
  here.

## 1.11.0 — 2026-11-24

- **Auto Lux:** an optional measured-light layer for **every** reaction. A
  checkbox in **Look** (or `--auto-lux`) makes `contrib/lux-bridge.py` receive
  `POST /lux` from an ESP32 and write `{"lux": …}` to `lux.json` atomically at
  `0600`; while the reading is under 5 s old it sets the base brightness and
  the chosen reaction keeps its colors and pulses. A missing, malformed or
  stale file leaves the reaction untouched, and Equalize falls back to its
  luma target. `contrib/esp32-bh1750/` holds the sketch and
  `contrib/lux-sensor.md` the wiring, service and limits; the panel shows the
  reading and its age.
- **Audio:** `beat` and `vu` now share a compressor-style level stage.
  `pulse_level` gates levels below a dBFS threshold, maps the window up to a
  ceiling onto 0…1 and applies a punch curve, so a solid hit reaches full
  brightness instead of drifting halfway. The default window is −18…−6 dBFS
  with a 1 ms attack, 55 ms release and punch 3.0; `beat` covers 75 % of the
  range with the flash and `vu` uses the full swing. The window keeps at least
  12 dB above the gate, so a high threshold stays expressive instead of turning
  into an on/off switch. Quiet ticks no longer trigger beats, and a hit scales
  with its band level but any solid hit reaches full scale.
- **Panel:** a full-width dynamics strip under the three Look columns — not a
  fourth column and not a second card — shows a scrolling five-second **Signal**
  timeline on a **−36…0 dBFS** scale, matching Pro-C 2 instead of the old −60
  floor. The amber trace is the input; a red curtain attached to the top
  border descends by the light drive (the brightness `pulse_level` asks for,
  inverted like a compressor's gain-reduction meter), and the header reads
  **LIGHT n %**. The draggable amber threshold line writes `react_threshold`.
  **Preset** is renamed from **Dynamics preset** and described as a starting
  point for the knobs; the four small knobs sit in Threshold, Punch, Attack,
  Release order. The threshold knob carries the plugin's **−60…0 dB**
  side-chain ring: the dot walks toward 0 as the input rises, turns red above
  the gate and crosses an amber tick at the threshold, while the amber dial
  shows the threshold itself and the range is now −60…0 dB. A permanent note
  explains that Punch sets how hard hits above the threshold drive the bulbs.
  Four presets ship as **Smooth**, **Steady**, **Punchy** (default) and
  **Strobe**. Audio modes show the strip instead of the profile select; video
  modes keep the profile. The timeline and readouts use `GET /api/meter`,
  which now returns the profile ceiling and window and samples the live Lua
  state at 40 ms without restarting the sync.
- **CLI:** `--react-threshold`, `--react-attack`, `--react-release` and
  `--react-punch` expose the same four values; `--react-profile` still works as
  a starting bundle for audio modes.
- **Graphic EQ:** audio modes now feed from a selectable **2–16 band** EQ
  (default 8). Each band stores `freq`, `gain`, `q` and `lamp`; bands are kept
  in frequency order and a malformed entry keeps its log-spaced default without
  shifting the rest of the curve. Gain moves ±18 dB of detection only and never
  changes mpv's audio. An explicit `lamp` maps a band to an enabled bulb, with
  several bands averaged per bulb and unassigned bulbs following the overall
  mix. A second full-width **EQ** strip under Dynamics adds a draggable response
  canvas, one fader per band, a band-count select, and frequency/Q/gain/lamp
  detail controls. `--react-eq-bands`, `--react-eq` (JSON) and the matching
  `react_eq_bands` / `react_eq` config keys carry the plan; the 16-colour
  palette cycles after the five legacy colours.
- **EQ detection and auto:** **Detect active bands** holds a band dark until it
  rises 4 dB above its own slow noise floor for 180 ms, so a steady bed under a
  kick no longer keeps a bulb lit. **Auto release** adds compressor-inspired
  `ssl`, `api` and `hybrid` modes: SSL-style dual program-dependent release,
  API-style soft knee plus a gentle low-end thrust, and a combination of both.
  These shape the lamp envelope only. `--react-auto` and
  `--react-active-bands` expose them; the defaults stay `off` and disabled.
- **Analyser:** the Lua `acrossover` graph is built at runtime from the EQ split
  points, so it handles 2, 8 or 16 bands without a hard-coded five-band chain.
  The classic `60 250 800 2500` split remains the fallback when no plan is
  passed.
- **Performance:** the band graph asks `astats` for only the two fields the
  meter reads (`measure_perchannel=Peak_level+RMS_level`,
  `measure_overall=none`). Measuring every statistic across the 2N+2 channels
  made a 16-band EQ cost about a full core; the lean graph drops that to a few
  percent. Older ffmpeg builds fall back to the full filter.
- **Audio colors:** six modes replace the fixed five-band-only palette. `bands`
  keeps per-band swatches, now one per EQ band; `spectrum` spreads a fixed hue
  across the bands; `rainbow` rotates the hue over time with a per-bulb offset;
  `range` blends two colors across the bands; `level` blends the same two
  colors by the live level; `single` uses one color. **Look → Audio colors**
  shows a mode select and only the controls that mode needs, and the same
  values are `react_color_mode`, `react_color_a` and `react_color_b` in
  `lights.json`, with `--react-color-mode`, `--react-color-a` and
  `--react-color-b` on the command line. The two colors default to `#fcbe11`
  and `#38bdf8`.
- **Docs:** README, `docs/development.md`, `docs/design.md` and `AGENTS.md`
  describe the dynamics stage, the timeline, the knobs and the graphic EQ. The
  roadmap now includes the UI/UX redesign as its last item.
- **Docs:** the README follows one reading path and teaches the panel first.
  **Getting Started** absorbs the old Installation and Quick Start: one clone
  plus `--gui`, and cloning never copies the Lua script into mpv — only attach
  mode needs that one-time copy because mpv is already running. **Web Panel &
  Operating Modes** absorbs Attach, and **Configuration** groups
  Capture/Fade/Send, Styles, Sampling, Layouts & Zones, Reactions, Audio
  Dynamics, Graphic EQ, Audio Colors and Audio Processing. Environment is a
  single
  top-level table and now includes `XDG_CONFIG_HOME`. The panel table documents
  **Quit**, **Identify** and the sync dry-run switch. The terminal reference —
  discovery, launch and attach, `--set`, style, reaction and sampling flags,
  the systemd service and scripted looks — moved to `docs/cli.md`, linked from
  **Getting Started** and **Command Line**; it gains the exhaustive flag,
  default, range and exit-code tables, so the README no longer duplicates the
  catalogue. `AGENTS.md` records the GUI-first and attach-only install rules.

## 1.10.0 — 2026-11-22

- **Audio:** `beat` and `vu` now react on the first transient instead of
  waiting for a smoothed RMS window. Beats have an instant attack, a 3 dB
  threshold over a fast baseline and twice the headroom, so the flash is a
  visible jump rather than a tremble. The VU meter follows RMS plus sample
  peaks with an 8 ms attack and a 110 ms release, raises the level to the 1.4
  power to darken quiet passages, and uses the full brightness range. The
  envelope is now timed by the send tick instead of the polling loop, which
  was stretching its release by roughly six times. The Lua analyser exposes
  per-band peaks, and audio state updates and sends run at 30 Hz even when
  video capture stays at 12–20 fps. Some mpv builds only expose the last
  `astats`; the Lua script rebuilds the overall level from the band powers
  instead of going silent.
- **Panel:** **Preset** now leads with the reaction group; the style bundle is
  called **Capture & fade preset** and explains what it sets. A new
  **Vibrance** slider multiplies the style's saturation from 50 % to 200 %
  (`--vibrance` on the CLI). It composes with the style and every reaction
  without changing fade, edge or send rate.

## 1.9.0 — 2026-11-22

- **Reactions:** `equalize`, `cut`, `motion`, `beat` and `vu` now share three
  profiles — `soft`, `balanced` and `strong` — exposed as **Reaction profile**
  in **Look → Preset** and `--react-profile` on the CLI. A profile moves span,
  speed, threshold and rate limit together, and still composes with **Reaction
  strength** (`react_amount`), which the panel now exposes as a slider.
- **Reactions:** every mode has a plain-language description in the panel and
  the README. `cut` now explains that it reacts to one hard edit, not camera
  motion, and what the dimmed interval between flashes is for.
- **Audio:** `beat` and `vu` split the mix into five bands — `sub`, `low`,
  `low-mid`, `mid`, `high` — each with its own color picker in **Look →
  Preset** or `--react-bands '#…,#…,#…,#…,#…'`. One bulb follows the overall
  volume (0–100 %); 2–5 bulbs spread the bands from sub to high, and more than
  five repeat. The Lua analyser now uses a labelled
  `acrossover`/`amerge`/`astats` graph that recombines the slices before
  output: magnitude is preserved, with an all-pass phase shift.
- **Panel:** Reaction strength, profile, Equalize target and the five band
  color swatches live inside **Preset** as flat rows; the three-column Look
  contract is unchanged. Controls appear only for the reactions that use them.
- **Docs:** README Reactions, `docs/development.md`, `docs/design.md` and
  `SECURITY.md` describe the profiles, bands and the corrected audio path.
- **Tests:** cover band assignment for 1–7 bulbs, profile parameter changes,
  reaction descriptions, the Lua band graph, config normalization, command
  flags and snapshot metadata.

## 1.8.0 — 2026-11-22

- **Reactions:** six new modes on top of plain color — `equalize`, `cut`,
  `motion` and `duotone` follow the video; `beat` and `vu` follow the audio.
  One **Reaction** dropdown in **Look → Preset** groups Video and Audio, and
  `--react`, `--react-amount` and `--react-target` expose the same choice on the
  CLI. Audio modes add a labelled `astats` pass-through filter to mpv only
  while selected and remove it when they end; no dependency is added. The
  light-sensor `lux.json` path is documented for a future real-lux Equalize.
- **Panel:** each light row has a two-step **Forget** action. It removes the
  row from `lights.json` and from every room; **Scan network** can add a
  reachable bulb back, so deleting is for stale addresses and duplicates,
  while the inclusion switch keeps a bulb out of the sync.
- **Panel:** demo mode now replaces the saved bulb list with three named
  fixtures instead of merging into it. Real and demo addresses no longer
  appear twice, once unnamed, when a real config exists.
- **Panel:** Session and Look share the left stack, Direct control gets its own
  right stack, so a short Session no longer stretches to match a tall card.
  Below 1000 px the stacks flatten to 02 → 03 → 04.
- **Panel:** Session is one compact row — mode, start and stop — and only shows
  its start time while a sync runs. Lights and Activity are renumbered 01 and
  05; the separate Zone map column and its legend are gone.
- **Panel:** Look is flat and modular — Preset, Sample and Send in three equal
  hairline columns with key/value rows instead of nested boxes.
- **Panel:** one performance chart in Activity replaces the strip under the
  cards, with three unit lanes (CPU %, RAM MB, UDP KB/s) and a line each for
  mpv and for the panel; CPU is a share of the whole processor, stated in the
  legend tooltip. Video and capture resolution, read fps and the process count
  are now visible above the chart instead of hidden in a tooltip.
- **Panel:** power lives only in Direct control; Lights keeps naming, zones and
  inclusion. Rooms are direct-control targets: clicking a room selects it,
  opens the card and leaves editing to its own pencil button. Saved scenes are
  a small disclosure inside Direct control.
- **Panel:** a saved color now stores its brightness too. Clicking a chip
  reapplies both; legacy bare-hex entries load at 100 %. Changing **White**
  maps the Kelvin value to an approximate hex and updates the field live.
- **Panel:** rooms group bulbs, Direct control uses a power switch, and a
  saved-colors row reapplies or deletes a color in one click. Rooms and colors
  live in `lights.json` and never restart the sync; RGB and white temperature
  are kept mutually exclusive.
- **Lua:** the state file carries mpv's pid, so the panel can sample a player
  it did not launch in attach mode.
- **Panel:** hardware ids stay in an IP tooltip, a name/IP/model filter trims
  long lists, and the dry-run checkbox now says it applies to the sync.
- **Discovery:** a deep scan sweeps the local /24 before starting its listen
  window, so the ARP delay no longer expires the timeout and drops one of two
  live bulbs.
- **Panel:** capture size and video resolution are reported separately, and a
  stale mpv state file no longer leaves the last movie's size on screen.
- **Tests:** pin the two-column stacks, the slim Session, the integrated scenes
  menu, the room targets, the saved-color brightness schema and the chart
  payload.
- **Docs:** the README now follows the user's path — overview, features,
  requirements, installation, quick start, panel, operating modes,
  configuration, direct control, architecture, performance, security,
  troubleshooting, development, roadmap, credits and related projects.
  Aesthetic and layout detail moved to `docs/design.md`; repository layout,
  runtime files, config schemas and scripted recipes moved to
  `docs/development.md`. Capture fps, fade ms and send Hz are explained
  separately, and the duplicated passages between Features, Performance,
  Architecture and Security are gone.
- **Docs:** refresh `docs/gui.png`, add the new section strips and update the
  banner generator.

## 1.7.0 — 2026-11-18

- **Panel:** crazy mode now pauses an attach-mode sync, restores every bulb's
  previous `getPilot` state after the burst and then resumes the sync. If the
  state cannot be read, the burst still ends on a full-brightness amber frame
  instead of the dim end of the sweep. Launch mode still asks you to stop the
  player first.
- **Panel:** the hidden gesture is more forgiving — three clicks within three
  seconds, with a small tap animation on the status dot.
- **Panel:** compact Apple-like pass over the existing mpv-config tokens: the
  three-step intro strip is gone, the header and cards are shorter, light rows
  are dense lists, buttons and sliders are smaller, the active sync mode is a
  solid amber segment and Activity spans the full width.
- **Tests:** pin `restore_params`, the attach pause/resume path and the
  three-second gesture window.
- **Performance:** sampling is now separate from the style preset and
  resolution-aware. `auto` (default) uses `scaled` capture and picks 80/96/112
  columns, 1×1 or 2×2 blocks and the style rate / 12 / 8 fps from the captured
  height; `lean`, `balanced` and `quality` are fixed trade-offs; `manual`
  exposes `--fps`, `--sample-grid`, `--sample-block` and `--capture`. An
  explicit `--fps` or `--capture` still wins over the profile, so `--style`
  keeps controlling fade, edge, saturation and send rate independently.
- **Capture:** `screenshot-raw scaled` copies the window-size frame instead of
  the decoded source (a 4K movie in a 720p window copies one ninth of the
  pixels) and falls back to `video` once if the output refuses the flag.
- **Panel:** the Look card gets a **Sampling** menu with the same profiles and
  manual controls; values are saved in `lights.json` and applied on start.
- **Panel:** a thin resource strip under the cards graphs CPU, RAM and WiZ UDP
  for the panel and its sync child. CPU/RSS come from `/proc` (graceful `n/a`
  elsewhere); UDP counts real datagrams from the new `stats-<pid>.json`, so
  dry runs and demo mode stay at zero.
- **Tests:** cover sampling normalization and `build_command`, the profile
  resolver, sender byte/packet counters, the resources payload and the new UI
  contracts.
- **Docs:** refresh `docs/gui.png` and document the profiles and the resource
  strip in the README; `SECURITY.md` lists `stats-<pid>.json`.

## 1.6.0 — 2026-11-18

- **Panel:** every card collapses. Direct control and Activity start closed,
  so the first screen is lights, session and look; the quick start is three
  short steps instead of three sentences.
- **Panel:** zones are explained with a miniature video frame that highlights
  the sampled region, in each bulb row and in the zone map. The misleading
  `t1/t2/t3 → top-left/top-centre/top-right` labels are gone: thirds are
  left, middle and right.
- **Panel:** Direct control is more compact — two-column fields, shorter
  sliders and the target pill in the collapsed header.
- **Panel:** crazy mode is now a hidden five-second burst on the grey status
  dot (three clicks), at the 20 updates/s ceiling, with brightness sweeping
  from 10% to 100% and back instead of only changing hue.
- **Security:** stopping a sync no longer calls `os.killpg` unconditionally;
  it uses the process group when available and falls back to
  `terminate()`/`kill()`. PID adoption now verifies `/proc/<pid>/cmdline` or
  `ps -p <pid> -o command=` and refuses to trust a stale `gui-daemon.json`.
- **Docs:** new architecture diagram (`docs/architecture.mmd` and
  `docs/architecture.svg`) covering components, data exchanged, dependencies,
  local vs internet, exposed interfaces and trust boundaries; `SECURITY.md`
  gets an exposed-interface table and a review-status update.
- **Docs:** the AI note now claims only DeepSeek V4.1 Flash Free in OpenCode,
  which is what was used in this repository.
- **Tests:** new `tests/test_security.py` pins loopback-only binding, no
  wildcard binds, portable process control, PID verification, the five-second
  crazy defaults and the architecture docs. `tests/test_design.py` now pins
  the collapsible layout, the concise quick start and the zone previews.
- **Docs:** the README is restructured around the mpv-config layout — hero
  banner, one strip per section, and a single panel screenshot instead of
  three. The fork note moves from the intro to **Credits**, which now names
  mpv, `wiz-hack`, `mpv-config` and Merriweather.
- **Docs:** new **Privacy and security** section (local UDP, no cloud, panel
  guarantees, how the code was written) and a **Roadmap** that lists the
  Windows gaps and the pending transport measurement.
- **Docs:** new **Also check out** closing pointer to
  [`mpv-config`](https://github.com/mfascioli/mpv-config), with a crop of its
  keyboard map.
- **Repository:** `SECURITY.md` (trust model, what the code touches, review
  status, limits) and `AGENTS.md` (context for future agents), plus
  `assets/banner.py` and its bundled Fira Sans Condensed for the README images.
- **Repository:** `docs/gui-launch.png` and `docs/gui-control.png` are removed;
  `docs/gui.png` is the only screenshot left.

## 1.5.0 — 2026-11-17

- **Panel:** inherits the mpv-config design language — amber `#FCBE11`,
  charcoal HUD grid, `1px` `#1F1F1F` hairlines, square corners, bracket
  corners on cards and Merriweather Bold for headings, served from
  `web/fonts/`.
- **Panel:** sections are numbered in reading order (`01` Lights → `06`
  Activity) with a three-step quick start at the top.
- **Tests:** `tests/test_design.py` pins the palette, the type, the HUD and the
  numbering, so a generic restyle fails CI.

## 1.4.0 — 2026-11-17

- **Panel:** first release of the local web UI — bulb scanning and naming,
  zone map, layout, style and brightness, attach or launch mode, and the
  activity log, all served from `127.0.0.1` with a per-run token and a strict
  CSP.
- **Panel:** **Direct control** for one bulb or all — power, brightness, white
  temperature, color picker and hex field, WiZ scenes with speed — plus saved
  scenes and a hex chip to resend a color.
- **Panel:** manual commands wait for the bulb's reply, and a silent bulb is
  greyed out and named instead of failing quietly, with **Panel network**
  explaining a bulb that sits outside the computer's subnet.
- **Panel:** **Crazy 20 s**, capped at 20 updates/s and refused while the sync
  owns the bulbs.
- **Discovery:** a manual scan probes the broadcast three times and then every
  address on the local `/24`, which finds bulbs that ignore broadcast.
- **Control:** quicker cuts — a large color jump snaps on the next frame while
  gentle camera moves still fade.
- **CLI:** `--set` for the same controls without a browser, `--dry-run` to
  print the payloads, and `--demo` for a panel that never sends UDP.
