# AGENTS.md

Project context and standing preferences for `wiz-ambilight`. Read this before
editing; it is the source of truth when a request and the existing files
disagree.

## Scope

DIY Philips Hue-style Ambilight: mpv decodes the video, a small Lua script
samples the frame, a Python process fades the colors and sends them to WiZ
bulbs over the local network with plain UDP. A local web panel does the same by
hand and can start or stop the sync.

- **The panel is the primary interface.** The README teaches the GUI first. The
  command line is a supported alternative for scripts and headless machines,
  documented in [`docs/cli.md`](docs/cli.md), and the README points there
  instead of repeating commands.
- Python **3.9+**, standard library only. One Lua script inside mpv, one web
  panel with no build step.
- Linux and macOS are the supported targets. Windows is beta (see the
  README): the core flows are implemented and tested, with a real-mpv
  end-to-end run still pending, so do not document it as fully supported yet.
- `VERSION` in `mpv_ambilight.py` is the single version string: the spine-foot
  version readout, `--version` and the README banner chip all follow it.

## Language

Everything that ships stays in **English**: README, `SECURITY.md`, `AGENTS.md`,
CHANGELOG, code comments, panel copy, commit messages, image labels. A Spanish
mirror (`README.es.md`) is planned but does not exist yet; when it is added,
keep the same sections, order, anchors and images, translate the prose and the
headings, and leave interface names, option values and file paths untranslated.

## Design skills

Project skills live in `.opencode/skills/` and are committed so every session
can load them without `npx`:

- **ableton-panel** — the panel's Ableton-inspired layout, devices, tokens and
  interaction rules. Load it for any `web/` change.
- **panel-review** — the accessibility, visual, responsive, CSP and performance
  audit.
- The **Director / signal-sources contract** (visual/audio signal files,
  screen and loopback backends, seams, gates, panel keys) lives in
  `docs/screen-director.md` (§2–§5, §8); shipped state is S1–S7. `director.py`
  is the pure core, `contrib/screen-analyzer.py` + `contrib/portal-helper.py`
  and `contrib/audio-analyzer.py` are the separate sidecars, and `run_sync`
  only consumes their JSON when the selected source asks for it.

The long-form context is `docs/design/ableton-reference.md`; `docs/design.md`
and `tests/test_design.py` remain the contract. The skills are distilled notes
from the supplied `ableton-ui-design` guide and public UI guidance, not copies of
third-party assets.

## Hard constraints

- **Zero dependencies.** No `pip install`, no vendored library, no `pywizlight`
  or similar. The protocol is a few JSON datagrams; keep it that way. Pillow
  and numpy are allowed for `assets/banner.py` only, which never runs at
  playback time. The two declared optional exceptions live only in the
  `contrib/` sidecars and are detected lazily there, never imported by the
  core: Pillow (Windows ImageGrab route of `screen-analyzer.py`) and
  PyAudioWPatch (Windows route of `audio-analyzer.py`).
- **Local only.** The only traffic is UDP `38899` to bulb IPs, LAN broadcast
  for discovery, and loopback HTTP for the panel. No HTTP client, no DNS, no
  account, no telemetry, no update check. The screen/audio sidecars open no
  network connection at all; they capture locally and write JSON levels/zones
  into the runtime directory.
- **Nothing downloads and runs.** `--install-script` copies a file from the
  checkout into mpv's scripts folder. Do not add a self-updater.
- **GUI first in the docs.** The README may show only the command that starts
  the panel (`./mpv_ambilight.py --gui`) and, as a name in a table, the flags
  that change how the panel starts (`--gui-port`, `--no-browser`, `--demo`).
  Every other flag, command, headless mode and automation recipe belongs in
  `docs/cli.md`; the README links it from **Getting Started** and **Command
  Line**, and may mention a flag inline as a name, never as a command block.
- **The Lua install is optional and attach-only.** A clone installs nothing
  into mpv. Launch mode passes `--script=<checkout>/lua/wiz_ambilight.lua` to
  the mpv it starts; attach mode needs a one-time copy in mpv's scripts folder
  because mpv is already running when the panel appears. The panel's **Install
  Lua** button and `--install-script` do that copy. Never imply
  **Getting Started** performs it, and never write "install the Lua script once"
  without saying that it is for attach mode.
- **Panel invariants.** Bind to `127.0.0.1`; check `Host` and `Origin`; require
  the per-run `X-Wiz-Token`; keep the CSP at `default-src 'none'` with only
  its own sources; never use a shell string or interpolate a path into a
  command; reject paths that start with `-`; only act on bulbs the panel knows;
  range-check every value; write config `0600` inside a `0700` directory.
- **Design tokens (Stage system, T1–T5).** Amber `#FCBE11` (values, the
  selected spine entry and scope segment fills, the orb, the lit perimeter),
  teal `#2DD4BF` (live signal path), focus `#64D2FF`. Surfaces are frost fills
  over the `#08080A` page
  (`--panel` rgba(255,255,255,.065), `--panel-2` .10, `--well` .08; no
  backdrop blur in production); `--line` is decorative hairlines between
  panels, while `--line-2` (rgba(255,255,255,.44)) is the border of
  interactive controls and stays ≥3:1 against the surfaces it delimits.
  Radii are graded from the Apple mockup and tokenized: cards `24px`, the
  Now hero field `32px`, nested tiles `16px`, panels `12px`, pills and the
  transport orb `999px`; `--orb`/`--orb-reserve` size the orb and the
  anti-overlap reserve every view scroller carries; spacing uses
  the 8pt token scale (`--space-1`…`--space-4`). The single amber glow lives
  in the Now scene field — the chrome stays plain graphite, the lit
  perimeter is a static inset border with no animated blur — and
  every word over a gradient sits on a dark scrim. Type is Inter Variable (100–900)
  served from `web/fonts/` under the SIL OFL; the panel no longer ships
  Merriweather. The current contract is `docs/design.md` and
  `tests/test_design.py`, and the shipped spine shell in them wins over
  every mockup under `docs/mockups/` (all historical). If a restyle
  breaks the contract, the restyle is wrong.
- **Panel ergonomics.** The shell is a fixed left spine (`232px`): brand,
  the `Now | Rooms | Scenes | Studio | Mixer` contents index as a real
  tablist whose entries carry live previews from the snapshot (state word,
  online count with bulb dots, holds, EQ scope word, master %), and at its
  foot the quiet facts (sync state, media, CPU/RAM/UDP/reachability, chips,
  Activity, Log, Quit). One fixed amber orb at the bottom-right is the only
  primary transport toggle in every view — **Play sync** while stopped,
  **Stop sync** while running (`aria-pressed` follows, same start/stop
  endpoints; the old `stopBtn` is retired) — and a static amber perimeter
  lights while sync runs. Every view's scroller reserves the orb footprint
  (`--orb-reserve` padding) so no control sits under it; the only primary **Play**
  lives in the Now remote as a ghost mirror that only focuses the orb),
  five full-screen tab views at `100dvh` and no topbar or status footer.
  The page itself never scrolls at
  any width: each view scrolls internally (Now's field column, the Rooms
  browser/stage/bench, the Scenes posters and board, the Devices waterfall
  centre, the Mixer shelves), the shell fills a 1920×1080 viewport with no centred cap, and
  only the active view is visible — switching tabs never re-mounts a
  panel. There is no drawer: at ≤1180px the spine collapses to a horizontal
  index on top (previews compact, hidden at ≤720px) and narrow navigation is
  the spine index itself. Every control is reachable and operable by keyboard:
  switches are buttons, both tablists (spine and browser) follow the tablist
  pattern, dialogs
  trap focus and restore it (falling back to the active shell tab), and
  open modals inert the app siblings outside `.app` too. The browser has
  **Lights**, **Groups** and **Devices** tabs behind one search field. The
  Rooms bench absorbs the selected bulb's single-target fields (colour
  hold and picker, white temperature, WiZ scenes, zone, sync inclusion,
  Identify, two-step Forget) with their popover setters; the track popover
  survives only as the residual broad-target surface — its **TARGET**
  select (bulb/group/all) for colour, power, white temperature and WiZ
  scenes to a whole group or every bulb, plus direct dimming — opened from
  the bench's **Open track controls** button (and the browser's conserved
  `⋯` door), and closing it returns focus to its
  opener (except on an outside click, which leaves focus where it landed).
  Zones are explained by the preview on each bulb row, never only with the raw
  name; do not add a separate Zone map column. Each bulb row also has identify,
  inclusion and a two-step **Forget** action; forgetting removes the row and its
  group membership from `lights.json`, never the bulb itself, and a later scan
  may add it back.
  `--demo` uses only the eight named fixtures and never merges them into the
  saved setup: it also replaces the groups, saved colours and scenes with the
  demo library, and fills the Activity chart with a synthetic waveform where
  the platform cannot read process stats. The status square is a real button
  carrying the hidden five-second crazy trigger (three taps in three
  seconds, suppressed under `prefers-reduced-motion`); do not document the
  gesture in copy aimed at users.
- **Panel layout.** The **Scenes** tab opens with a sentence title derived
  from the real holds, then one gradient poster per scene in a flowing grid
  (its colours over a dark scrim; **Play everywhere**, **Stop this scene**
  and **Delete scene** always visible) over the canonical **Session** board,
  which stays the granular surface below in the same continuous scroller.
  The **Devices** tab holds the fixed **00 Source → 01 EQ → 02 Dynamics →
  03 Mapper → 04 Group bus → 05 Color Shaper** chain as a waterfall: six
  full-width terraces in signal order separated by flow arrows, under a
  sentence title and a sticky `00–05` path-jump chain of large numbered
  nodes (`Alt+0`–`Alt+5`, wheel) that
  carries `aria-current` for the visible terrace — the old rail's jump
  equivalent, with no lateral rail. There is exactly one instance of each module: do not clone
  EQ, Dynamics or Mapper per track or per group. The Devices centre scrolls
  vertically; terraces flow at natural height full-width at every width —
  there is no minimum-width row and no horizontal scroll of the chain. **00 Source** keeps
  the look: source mode and video path, profile, reaction and strength, **Auto
  Lux**, **Color mode**, **White LEDs**, capture/fade preset, style,
  **Brightness**, **Vibrance**, **Dry Run** and the attach **Install Lua**
  action; layout, reaction profile/target, manual sampling and the Auto Lux
  target live in its **Setup** dialog — the mode/reaction selects themselves
  live only in the Now remote. **01 EQ** and **02 Dynamics** are
  audio-only: they keep their power/bypass switch, dim and tag **AUDIO ONLY**
  in Video mode, and never run for a video reaction. **03 Mapper** is a read-only
  grid (bands → bulbs) with a static power lamp and a **READ ONLY** tag. **04
  Group bus** carries the selected group's trim, tint, mute/solo and member
  levels; **05 Color Shaper** carries the selected track's Hue, Saturation,
  Level and Hold, with Follow/Hold, Capture/Release and the saved palette, as
  the last stage before the lamp. **Activity** is a drawer from the spine foot,
  not a panel in the workspace, and opens the session log. In the **Mixer**
  view the shelves stack in one scroller under a sentence title — analyser
  shelf on top, one shelf
  per group (native trim range in the header, horizontal bulb rows with
  native fat ranges inside), then the master
  on its own elevated shelf — and the panel head carries a display-only
  master/holds summary. The vertical vf faders are retired: every Mixer
  fader is a native horizontal range reusing the `vfSet` quantize/commit
  path (260 ms debounce, immediate commit on pointer release, Shift+arrows
  coarse step, dblclick reset). The mixer's read-only **Input analyser**
  mirrors the same `state.meter` bands the Mapper uses and adds RMS, peak,
  crest, capture fps and resolution; it is a view, never a second analysis
  pass. Teal marks the live signal path and amber stays the value colour.
  **01 EQ** is the parametric device: band count (2–16), active-band detection, a
  response canvas with draggable numbered nodes, one fader per band, the
  selected band's shape, slope, frequency, Q, gain and lamp in a compact readout
  under the header, and **Adapt Q**, **Solo**, **Scale** and
  **A/B** memory flowing under the full-width graph (no side rails). The EQ
  scope is the full-width DAW bar at the terrace top (GLOBAL/GROUP through
  `setEqScope`, consequence phrase beneath); the old header segmented pill
  is retired. A/B stores the band plan, scale and adaptive flag in local
  storage and recalls it; it never sends audio-console settings. Drag a node to
  move frequency and gain (every shape has both; on a cut or notch the gain is
  a detection trim), wheel or Alt-drag for Q, Shift for fine, double-click
  empty canvas to add the next free band, double-click a node or its power lamp
  to disable it (`anull`, keeping its slot). EQ bypass keeps the band plan and
  colours but sends every filter copy through `anull`.
  **02 Dynamics** is the gate + envelope for the light drive: a scrolling
  five-second transfer timeline on a −36…0 dBFS scale with an amber input trace,
  a red light-drive curtain attached to the top border and descending by the
  brightness the bulbs are asked for, a draggable amber gate line, a Preset
  select (a starting point, not a locked mode), an Auto release select (off /
  SSL / API 2500 / Hybrid) with a one-line hint, and four small round knobs in
  Gate, Punch, Rise, Fall order over hidden range inputs. The
  gate knob carries the live input on an outer ring on the same −36…0 dB
  scale: the dot walks toward 0 as the song gets louder, turns red above the
  gate and crosses an amber gate tick. Gate level itself stays −36…0 dB, so its
  minimum sits at the left end. This stage is a gate, an envelope follower and a
  punch curve for the light drive; it is not an audio compressor and never
  touches mpv's audio. Auto release shapes only the lamp envelope, which is why
  it lives here and not in the EQ. **02 Dynamics** bypass skips the gate and
  punch curve and follows a plain −48…−6 dBFS window; Rise/Fall still smooth it.
  **00 Source** keeps flat key/value rows (paired two per line on short
  desktops; two columns in its terrace, one at ≤720px): source mode, video path, the reaction group (dropdown, then
  strength), **Auto Lux**, **Color mode**, **White LEDs**, capture/fade preset,
  style, Brightness, **Vibrance**, **Dry Run** and the attach **Install Lua**
  action. **Color mode** is a mode select —
  `bands`, `spectrum`, `rainbow`, `range`, `level` or `single` — plus the
  swatches that mode reads: an eight-stop gradient row for `range` (one
  numbered, directly editable colour per stop, bass to treble), a Soft/Loud
  row for `level`, one swatch for `single`, and no swatch row for the generated
  modes (`bands`, `spectrum`, `rainbow`), whose colours come from the bands and
  the spectrum. A swatch is outlined only when it is the colour actually
  applied, so `single` never shows two outlines. The **White LEDs** switch
  moves `min(r, g, b)` onto the bulb's `c`/`w` channels (cB-Sigma/wiz), is
  opt-in, and never changes the RGB the panel stores and shows.
- **Groups and saved colours.** Groups replace rooms. A group is a named set of
  known bulbs, created, named, coloured and filled by the user; a bulb belongs
  to at most one group. `groups` (name → IPs), `group_colors` (name → `#rrggbb`),
  `group_dims` (name → 0–100, legacy direct-control fallback) and `colors`
  (saved `{hex, brightness}` pairs, legacy bare hex at 100 %) live in
  `lights.json`; changing them never restarts the sync. The running Group Bus
  uses `mix.json → groups[name].gain` and multiplies the track output; when no
  Mix Bus exists, direct-control UI falls back to `group_dims`. Group mute/solo
  and bulb mute gate every direct-control send. Power is available as the
  bench switch, in the residual popover's target row, the mixer rows and
  the browser row; selected-bulb state and metered watts appear in the bench
  meta rows (and the popover stats)
  (`pc` from `getPilot`, then `getPower` on older metering firmware, following
  cB-Sigma/wiz). Bulbs without metering show `On` with no number; never invent a
  draw or claim a reading for a model that did not answer.
- **Reactions and audio.** `react` is one of `color`, `equalize`, `cut`,
  `motion`, `duotone`, `beat`, `vu`; `color` stays the default. Every reaction
  is scaled by `react_amount`, so `0` is a no-op. Video reactive modes share
  `react_profile` (`soft` / `balanced` / `strong`); audio modes use the same
  profile as a starting bundle but are driven by explicit dynamics
  `react_threshold`, `react_attack`, `react_release` and `react_punch`
  (`AUDIO_PRESETS` holds the four named points). `pulse_level` keeps at least
  `AUDIO_WINDOW_DB` (12 dB) of range above the gate, so a high threshold stays
  expressive instead of becoming a switch. Audio modes split the mix into an
  EQ of 2–16 bands (default 8, `react_eq_bands` / `react_eq`) with one color
  each via `react_bands`. Each band has `freq`, `type`, `slope`, `gain`, `q`,
  `lamp`, `solo` and `enabled`; `type` is one of `EQ_BAND_TYPES` (`bell`,
  `bandpass`, `lowpass`, `highpass`, `notch`, `flat`), `slope` snaps to
  12/24/48 dB/oct and only applies to the cuts and the band pass, `q` is
  0.1–18 and sets the resonance of a cut or the width of a bell, notch or band
  pass, and gain shapes detection only, never mpv's output. Every shape carries
  that detection gain: on a cut or notch it trims how much of the removed band
  still reaches the lights. `highpass` is the
  panel's **Low cut** and `lowpass` its **High cut**; keep the ids. A band with
  `enabled: false` keeps its slot but runs through `anull` and reports the full
  mix. `react_eq_scale` (0–200 %) scales every gain and `react_eq_adaptive`
  widens Q with gain; both are baked into the plan. One bulb follows the overall
  volume; otherwise bands
  spread over the bulbs, repeat when there are more bulbs than bands, and an
  explicit `lamp` overrides the spread so several bands can share one bulb
  (averaged, strongest band's color). A soloed band makes every bulb follow it
  and ignores the lamp assignments until solo is cleared. `react_auto`
  (`off` / `ssl` / `api` / `hybrid`) shapes the envelope with SSL-style dual
  release and API-style soft knee plus low-end thrust, and
  `react_active_bands` holds a band dark until it rises 4 dB above its own
  noise floor for 180 ms. `react_color_mode` can instead use a fixed spectrum, a
  time-rotating rainbow, an eight-stop gradient spread from bass to treble
  across the bulbs, a two-color blend driven by the live level, or one fixed
  color; `range` reads `react_color_range` and the per-bulb `range_order`
  supplied by the panel, while `level` reads `react_color_a` and
  `react_color_b`, `single` reads `react_color_a`, and `Reaction.audio_color`
  is the single decision point. Audio modes are `beat` and `vu` only: the Lua
  script builds a labelled `lavfi`/`astats` analyser from the EQ band plan while
  one is selected, removes all its labels on exit and never touches a user's
  `af` chain. Each band filters a copy of the mix (2N+2 channels), the
  untouched mix is merged back and `pan` selects only it, so the audio path stays
  transparent;
  configs without an EQ keep the `acrossover` fallback, which recombines slices
  and adds an all-pass phase shift. Never describe either graph as
  bit-identical. The Lua itself adds no audio dependency and opens no
  microphone; system-audio capture, when used, is only the separate
  `contrib/audio-analyzer.py` process the user launches (`--audio-source
  system`, S4b/S6).
  **Auto Lux** is an optional measured-light layer over every reaction, on by a
  checkbox in **00 Source** or `--auto-lux`: `contrib/lux-bridge.py` writes
  `lux.json`, and `--lux-file` / `--lux-target` consume it only while the file
  is under `LUX_STALE_SECONDS` old. The `contrib/esp32-lux/` sketch drives a
  BH1750, VEML7700, MAX44009, OPT3001 or TSL2591 over raw I2C (`SENSOR_MODEL`
  selects one); keep it library-free and document any new sensor in
  `contrib/lux-sensor.md` and the README. Auto Lux multiplies `dimming()` after
  the mode's own colors and pulses, always uses the Equalize profile's `span` /
  `tau` / `floor`, and holds Equalize's luma gain at `1.0` while a reading is
  fresh; a stale or missing file is a no-op (Equalize falls back to luma). Keep
  the parser, the 5 s freshness window, the per-mode layer and the fallback
  tested before widening the contract, and do not move the bridge into the sync
  process.
- **Performance chart.** Activity holds one frame with three unit lanes —
  CPU %, RAM MB, UDP KB/s — one series per CPU lane member (mpv and panel), one
  RAM line and one UDP line. CPU is a share of the whole processor, said so in
  the legend tooltip; never merge the lanes onto one axis. Video and capture
  resolution, read fps and the process count stay visible above the chart, not
  only in a tooltip. mpv is sampled by the pid the Lua script writes into its
  state file, so attach mode works without a parent link.
- **Live mix and clips.** The panel and the running sync share the runtime
  `mix.json` (version 2). The panel writes it atomically through `/api/mix`;
  the sync re-reads it by mtime every 250 ms, so gains, mutes and clips apply
  without restarting playback. `tracks[ip]` owns `gain`, `hue`, `sat`,
  mute/solo, group and a `hold` (`rgb`/`dim` or `off`); `tracks[ip].clip` only
  exists beside a hold, and the global `clip` is derived from the held tracks,
  never stored as a second source of truth. A scene launched while the sync
  runs becomes one hold per targeted lamp; **Stop** releases one lamp, one
  group or all, and the board shows partial group states. **Capture scene**
  stores the effective colour after hold, shaper and group bus without
  releasing or rewriting holds. The sync never reads the clip label. The
  contract and migration are in `docs/development.md#mix-bus`; do not invent
  client-side playback state.

## Terminology

- **bulb** — one physical WiZ device. **lights** — the set, or the panel
  section that lists them. Do not mix them in the same sentence.
- **sync** — the process that samples, fades and sends. **panel** — the local
  web UI. **daemon** only for the background sync started with `--attach`.
- **zone** — what one bulb shows; **layout** — the rule that assigns zones;
  **style** — a preset for capture/fade/send; **reaction** — how the bulbs
  react and to what (video or audio); **scene** — a saved look, or a WiZ scene
  id (say which); **clip** — the scene name attached to a lamp's hold;
  **hold** — the per-lamp RGB/dimming that wins over the source while it
  exists; **mix bus** — the live `mix.json` document that carries per-track
  gains, holds and group buses; **group** — a named set of bulbs the user
  creates and fills, used as a direct-control and session-board target. Never
  call a group a room. **Rooms** (capitalised) is the exception that proves
  it: it is the name of the shell tab/view holding the browser, the corporeal
  plan and the selected-bulb bench — a view name, not a domain entity.
  There is no room object, editor or target anywhere; the entity is **group**.
- **Ambilight** is the effect, capitalised as a proper-style name; `wiz-hack`
  is the upstream project, `mpv-config` the design source.

## README structure

1. `# wiz-ambilight`, badges, hero banner, one-paragraph summary, the
   `mpv → Lua → Python → WiZ` line.
2. **Overview** → **Features** → **Requirements & Compatibility** →
   **Getting Started** (installation, first run, Launch vs Attach) →
   **Web Panel & Operating Modes** (with **Attach to your own mpv** under it)
   → **Configuration** (with **Capture, Fade & Send**, **Styles**,
   **Sampling**, **Layouts & Zones**, **Reactions**, **Audio Dynamics**,
   **Graphic EQ**, **Audio Colors** and **Audio Processing** under it) →
   **Performance** →
   **Architecture** → **Privacy & Security** → **Environment** →
   **Command Line** → **Troubleshooting** → **Development** → **Roadmap** →
   **Credits & License** → **Related Projects**.

- The page follows the user's path: what it is, what it needs, how to start,
  how to use it from the panel, how to configure it, then how it works inside,
  what it costs, and what it guarantees. Environment has its own top-level
  table after the security section; it is not repeated under Configuration.
- **Getting Started** is one clone plus `--gui`. It must say that the clone
  does not copy the Lua script into mpv, that launch mode needs no install at
  all, and link **Attach to your own mpv** for the attach-only copy. Its
  **First run** subsection is a numbered panel walkthrough (scan, choose,
  launch), not a list of commands.
- **Web Panel & Operating Modes** explains the panel first: transport, browser
  with **Lights** / **Groups** / **Devices**, the **Session** board, the
  six-module Device View, the track popover and the mixer, with **The six
  devices** and **Clips, holds and the live mix** under it. It keeps **Launch a
  video**, **Attach to mpv** and direct control. **Attach** explains why the Lua
  copy exists, uses the panel's **Install Lua** button and mentions reinstalling
  after an update. The systemd user service lives in `docs/cli.md`.
- **Command Line** is a short pointer to `docs/cli.md` with the `control.png`
  strip. No command blocks in the README except `--gui` (and `--gui-port`);
  everything else — discovery, launch and attach, `--set`, style, reaction and
  sampling flags, the systemd service and scripted looks — is in
  `docs/cli.md`. `docs/cli.md` must stay exhaustive: every flag, its default
  and its range, because the README no longer duplicates that catalogue.
- **Environment** is a single table for every environment variable; other
  sections refer to it instead of repeating paths.
- One strip per `##` heading, directly under it; Styles and Layouts keep their
  own strips under Configuration, and Attach keeps its strip under Operating
  Modes. The overview answers "what is this" before Features.
- Exactly **one** UI screenshot: `docs/gui.png`, under **Web Panel & Operating
  Modes**. Do not add more screenshots; a strip per heading replaces them.
- Tables over prose, bold lead-ins, no marketing tone, no repetition between
  the summary, Features, Performance, Architecture and Security.
- Keep capture fps, fade ms and send Hz distinct: they are explained once in
  **Capture, Fade & Send** and only referenced elsewhere.
- Aesthetic and layout detail lives in `docs/design.md`; repository structure,
  runtime files, config schemas and the audio path live in
  `docs/development.md`. The README links both and summarises only what a user
  needs.
- Emojis only as section markers, one per `##` heading, never in body text.
- The fork note lives in **Credits**, not in the intro: the summary says what
  the tool does, the credits say what came from where.
- **Related Projects** closes the page with one short pointer to `mpv-config`
  and its own `related.png` strip.

## Images

- `assets/banner.py` (Pillow + numpy) draws the 1600×470 hero
  (`banner.png`) and one 1200×158 strip per section, including
  `related.png`. The only other images are the reference crop described below
  and the architecture diagram. `design.png` is used by `docs/design.md`, not
  by the README.
- Type is Fira Sans Condensed from `assets/banner-fonts/` (SIL OFL). Those
  files belong to the generator; the panel serves `web/fonts/` and nothing
  else.
- Deterministic output: same input, same bytes. Never generate these with an
  image model — exact text matters more than style.
- `banner.png` carries the version chip; link it as
  `assets/banner.png?v=<version>` and bump the query when `VERSION` changes so
  GitHub's image proxy refetches. `--version` defaults to the current release.
- `assets/mpv-config.png` is a 1200×340 crop of `assets/keys.png` from
  `mfascioli/mpv-config`, kept for reference. The README now uses
  `assets/related.png`; if you switch back, re-crop the current `keys.png`
  instead of drawing a look-alike.
- `docs/gui.png` is a real screenshot of the panel. If the panel's layout
  changes, retake it — do not mock one up.
- `docs/architecture.mmd` is the Mermaid source; `docs/architecture.svg` is the
  committed render linked from **How it works** and `SECURITY.md`. Keep both in
  step, and keep the exposed-interface callout accurate.

## Privacy and security docs

`SECURITY.md` is the user-facing summary: trust model, what the code touches,
panel guarantees, provenance, what was reviewed and what was not, and the
limits. Keep it in step with the code.

- Never claim a scan, a vendor count or a clean result that did not happen.
  State the date and scope of any review.
- The README's **Privacy and security** section names only verified behaviour;
  the detail stays in `SECURITY.md`.
- The **How it was written** note records the workflow: generated with
  DeepSeek V4.1 Flash Free in OpenCode. Do not add other models unless they
  were actually used in this repository.
- If a change touches the network, process control, the file picker or a
  persisted file, update `SECURITY.md` in the same commit.

## Testing checklist

```bash
python -m unittest discover -s tests -v
python -m py_compile mpv_ambilight.py webui.py
lua5.4 -e 'assert(loadfile("lua/wiz_ambilight.lua"))'
```

Before calling a change done:

- the three commands above pass, on the oldest supported Python you have;
- `--demo` shows the panel and never sends UDP;
- `--set` rejects bad input with status `2` and an unreachable bulb with `1`;
- a config written by an older version still loads and is range-checked;
- `mix.json` version 1 migrates its global clip onto the held tracks, a clip
  without a hold is dropped, and a partial stop clears only its scope;
- capturing a scene while clips play leaves every hold and clip reference
  intact;
- `--install-script` is idempotent and needs `--force` to replace;
- the panel still refuses a foreign `Host`, a foreign `Origin` and a wrong
  token;
- the README shows only the panel start command and links `docs/cli.md` for the
  rest; installation never claims to install the Lua script, and `docs/cli.md`
  lists every flag with its default and range;
- `python assets/banner.py` reproduces the committed PNGs byte for byte.

## Git

- Conventional Commits: `feat:`, `fix:`, `docs:`, `chore:`, `test:`, `ci:`,
  `release:`. Imperative subject, body explaining what and why, no emoji.
- Do not commit, tag or push unless the user asks. Report uncommitted changes.
- Bumping `VERSION`, tagging and publishing a release are separate decisions
  from a code change: ask first, then bump `VERSION`, regenerate the banners,
  move the `?v=` query, add the CHANGELOG entry and tag.
- Keep `AGENTS.md` current when a preference changes.

## File map

| Path | Purpose |
| --- | --- |
| `mpv_ambilight.py` | CLI, discovery, style/layout/reaction resolution, fade loop, UDP sender, `--discover`, `--set`, `--attach`, `--install-script` |
| `webui.py` | panel server, session control, bulb control, scenes, clips, mix bus, config, file picker |
| `web/index.html` `web/style.css` `web/app.js` | panel UI (Now living field, Rooms plan+browser+bench, Scenes posters+board, Devices waterfall, Mixer shelves with native rows), no build step |
| `web/fonts/` | Inter Variable + SIL OFL licence, served to the panel |
| `lua/wiz_ambilight.lua` | runs inside mpv, samples the frame, manages the optional audio analyser and writes the state file, including mpv's pid |
| `tests/test_design.py` | pins the design tokens, the spine/orb shell, both tablists, Session clips, the six-module Devices view and navigation, CSP-safe markup, responsive rules, computed contrast ratios and the activity chart |
| `tests/test_mix.py` | pins the `mix.json` v2 schema, migration, clip/hold invariants and decode rules |
| `tests/test_security.py` | pins loopback, process and architecture-doc invariants |
| `tests/test_mpv_ambilight.py` | CLI, parsing, colors, discovery helpers |
| `tests/test_webui.py` | config shape, panel handlers, ranges, token |
| `assets/banner.py` | generator for the README banners |
| `assets/banner-fonts/` | Fira Sans Condensed + OFL, generator only, never served |
| `assets/*.png` | hero, one strip per section, `mpv-config.png` reference crop |
| `docs/architecture.mmd` | architecture source, kept next to the render |
| `docs/architecture.svg` | architecture diagram linked from README and SECURITY |
| `docs/cli.md` | user-facing command line reference: discovery, launch/attach, `--set`, flags, service, scripts |
| `docs/design.md` | panel design language, layout, clips and the device chain contract |
| `docs/development.md` | repository layout, runtime/config files, reactions and audio internals |
| `docs/gui.png` | the one panel screenshot in the README |
| `director.py` | pure heuristic Director core (signals in, Decision out); imported lazily by the sync only with `--director` |
| `contrib/screen-analyzer.py` | screen sidecar: writes `visual-signal.json` (grim/portal/X11 ctypes, Windows ImageGrab/gdigrab, macOS screencapture/AVFoundation) |
| `contrib/portal-helper.py` | Wayland ScreenCast helper for the screen sidecar (system python + PyGObject/GStreamer, `0600` restore token) |
| `contrib/audio-analyzer.py` | system-audio loopback sidecar: writes `audio-signal.json` (parec/pw-cat, PyAudioWPatch/dshow, AVFoundation) |
| `tests/test_director.py` | Director core vectors, blockers, active-time and timing budgets |
| `tests/test_screen_analyzer.py` | screen sidecar: frame processing, parsers, session/backend selection, atomic write |
| `tests/test_audio_analyzer.py` | audio sidecar: biquad bank, flux/onset, parsers/builders, selection, atomic write |
| `contrib/` | optional systemd units and env examples, the lux bridge, the screen/audio sidecars above, and the ESP32 sensor sketch (BH1750, VEML7700, MAX44009, OPT3001, TSL2591) |
| `upstream/` | original wiz-hack toolkit, reference only, never imported |
| `SECURITY.md` | trust model, guarantees, review status, limits |
| `CHANGELOG.md` | one entry per release, grouped by feature |
| `README.md` | user-facing documentation |
