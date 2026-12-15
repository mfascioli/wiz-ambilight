# Panel design

The local panel pairs an Apple-style shell with the DAW device
grammar inside it: graphite layered surfaces, amber for values, teal for
the live signal path, and graded radii — cards `24px`, panels `12px`,
pills and the transport orb `999px`, with subtle shadows on cards
only. A fixed left spine carries the brand, the
`Now | Rooms | Scenes | Studio | Mixer` contents index with live previews,
and the sync facts at its foot; one fixed orb is the only primary
transport toggle in every view, and a static amber perimeter lights while
sync runs. Each view fills the screen, and the
device grammar — browser, session board, device rack and mixer —
lives inside its tab so the whole sync reads as one instrument. This
file records that language and the
layout rules;
the product documentation lives in the [README](../README.md). The distilled
Ableton reference, with sources and confidence labels, lives in
[design/ableton-reference.md](design/ableton-reference.md).

![Design strip: amber, not white](../assets/design.png)

This file and [`tests/test_design.py`](../tests/test_design.py) are the
contract. The mockups under
[`docs/mockups/`](mockups/) — the older ableton restructure and the
redesign-2026 set — are historical explorations; where they disagree with
the shipped shell, this file wins.

## Tokens

| Token | Value | Used for |
| --- | --- | --- |
| Amber | `#FCBE11` | values, titles, active keys, focus, the version chip |
| Teal | `#2DD4BF` | the live signal path, enabled devices, meters |
| Hairline | `rgba(255,255,255,.09)` | borders, rack rules, table lines |
| Shadow | `#33000000`, card `0 6px 20px rgba(0,0,0,.28)` | 20 % black behind floating surfaces (ARGB); subtle shadow on cards only, no blur over large areas |
| Background | `#08080A` | page |
| App | `#08080A` | the outer frame |
| Panel | `rgba(255,255,255,.065)` / `.10` | frost fills over the page (no backdrop blur in production) |
| Well | `rgba(255,255,255,.08)` | canvas wells, inputs, the browser list |
| Radius | `24px` cards · `32px` hero field · `16px` nested tiles · `12px` panels · `999px` pills/orb | graded radii from the Apple mockup; hero `32px` |
| Glow | one subtle amber radial, inside the Now hero field only | chrome stays plain graphite `#08080A`; colour lives in the scene field, never as chrome decoration |
| Focus | `#64D2FF`, 3px | focus ring; double ring (dark + light) over the hero gradient |

Type is **Inter Variable** (100–900, served from `web/fonts/` under the SIL
OFL), so the panel needs no network and no installed fonts. Body copy and
shell labels use the Inter/system sans stack at 12px and up — the spine
view names read at 24px bold over 12px live previews — with tabular numbers (`tnum`) wherever a value
changes; device-internal micro-data stays compact on the mono stack
(`--mono`). Shell labels are tracked uppercase (`letter-spacing: .08em`,
`text-transform: uppercase`).

Dynamic colours never use inline styles. The panel writes a `--c` custom
property through one `paintColors()` pass, driven by `data-c` attributes, so
the strict CSP (`style-src 'self'`, no `unsafe-inline`) still holds.

## Reading order

The signal path is fixed and numbered on the devices: **00 Source → 01 EQ → 02
Dynamics → 03 Mapper → 04 Group bus → 05 Color Shaper**. The spine sits
at the left (`mpv → Lua → Python → WiZ` in its foot state); the browser drives the
session board, and the mixer closes the loop back to the bulbs. The views
answer one question each: what is happening now (Now: live state, rooms,
scenes, look, device and mixer summaries as doors to their tabs), what is
available (Rooms, the browser), what is assigned (Scenes, the session
board), how it is shaped (Devices, the six-module chain), and what is
actually lit (Mixer and meters). The spine stays fixed in every view.

## Layout

The app is a two-column grid — spine, views — at `100dvh` with no page
scroll on desktop:

- **Spine** (`232px`): the brand mark (the status-square button, crazy
  trigger included), the contents index `01–05` — **Now | Rooms | Scenes |
  Studio | Mixer** as a real tablist whose entries carry live previews
  (state word, online count with bulb dots, holds, scope word, master %) —
  and at its foot the quiet facts: sync state, media name, CPU/RAM/UDP/
  reachability figures, mode/online/demo/version chips, **Activity**,
  **Log** and **Quit**. While sync runs, the app frame lights amber
  (a static inset border; no animation or blur cost).
- **Transport orb**: one fixed amber orb at the bottom-right in every view
  is the only primary transport control — a single toggle whose word and
  glyph read **Play sync** while stopped and **Stop sync** while running
  (`aria-pressed` follows). It writes through the same start/stop actions
  the old pill buttons used; the Now remote's Play is only a ghost mirror
  that focuses the orb. Every view's scroller reserves the orb's footprint
  (`--orb-reserve` bottom/right padding) so no control sits under it.
- **Views**: five full-screen tab panels. Only the active view
  is visible (`hidden` on the rest); switching tabs never re-mounts a
  panel — the existing browser, session board, six-device chain and
  mixer panels were **moved** into their views with every id intact.
  **Now** is the light field over real state (see its section
  below). **Rooms** holds the browser beside the plan: group territories
  with bulb tiles flowing inside them, group cards under the plan and
  the selected bulb's bench below them (see **Rooms** below). **Scenes** the
  posters over the session board, **Devices** the studio waterfall — a
  sentence title and sticky `00–05` path-jump nodes over six full-width terraces in signal order
  (**00 Source → 01 EQ → 02 Dynamics → 03 Mapper → 04 Group bus → 05 Color
  shaper**) — and **Mixer** the shelves, input analyser and master shelf.

The six terraces stack full-width inside the Devices scroller at every
width — no minimum-width row, no horizontal scroll of the chain; only their
inner grids collapse (the EQ graph/knobs/globals stack, Dynamics transfer
over knobs, Source and Group grids). The mode and reaction selects live only in the Now remote;
**00 Source** only shows their tags and edits file, style, strength,
brightness and vibrance, because navigation lives in the spine instead.

### Transport

The status square is a real button carrying the brand logo at the head of
the spine. It doubles as the hidden crazy trigger: three taps inside three
seconds toggle the five-second burst, and the square turns red while it
runs; the gesture is suppressed under `prefers-reduced-motion` and
deliberately undocumented in the panel copy.

At ≤1180px the spine collapses to a horizontal index on top (the index
scrolls sideways inside itself; previews go compact at ≤720px) and the orb
stays fixed bottom-right, always reachable. There is no drawer. **Quit**
closes the panel and stops the sync it started.

### Now

**Now** is the room's light field over real state. A dark remote floats
left inside the hero field — a sentence title at display size derived only
from real holds (``Movie night` is playing in Walls.`, or the bare `Stopped` /
`Sync is running.`), a vignette row under it (the real media name flowing
into one dot per group filled to its real level), the Source and Reaction
selects that live only here, and a ghost Play mirror that merely focuses
the orb — never a second primary — with the real scenes as tiles to its
right, their state in words (Playing / Partial / Not playing) derived by
`deriveSceneCardState` and their buttons worded **Play everywhere** /
**Stop this scene** so they never share the orb's bare Play/Stop. At the
foot of the field, the **Light levels** ledger gives each real group a
filled amber slider writing the same `data-group-dim` / `setGroupDim` trim
as the Rooms bench and the Mixer fader; selecting a group name drives the
same `setSelectedGroup` funnel as the browser. Below the field, the EQ summary
draws the real curve as an SVG with numbered nodes and the selected band
highlighted, its scope shown as a readout word (Global or the group) that
opens Devices — scope itself is set in the EQ device, never duplicated
here — and the shaping-chain card restates `00 Source → 05 Color Shaper`
with the real state in words. **Brightness** and **Vibrance** sliders
write the same `patchConfig` fields as the Source module's sliders and
sync back from the snapshot in both directions without stepping on the
focused slider, and the mixer strip stays a door to the **Mixer** tab.
Anything in a mockup with no real field behind it stays out of the summary
rather than faking a control.

### Browser

Three tabs — **Lights**, **Groups** and **Devices** — share one search field
(`Search lights, groups, devices`), the scan action and an online count. Direct
control lives in the track popover, not in a browser tab: its **TARGET** select
starts on the selected bulb and widens to a group or all bulbs, sending colour,
power, white temperature, WiZ scenes and their speed, plus **All** / **None** for
sync membership. Selecting a bulb in the browser or the session board retargets
the popover to that bulb.
**Groups** is where the user creates, names, colours and fills groups; there is
no Room concept. A group is a named set of IPs, stored separately from
`group_colors` and `group_dims`. The editor is a modal sheet with a name, a
palette swatch row, a bulb checklist and Save/Delete; checking a bulb that lives
in another group moves it here, and a group left empty is dropped. The popover's
**Group** select moves the selected bulb in one step, including **+ New
group…** with the bulb already checked; a bulb belongs to at most one group.

The group, scene, **Setup** and **Log** sheets are modal: the rest of the app is
`inert` while one is open, Tab cycles inside the sheet, Escape closes it, and
focus returns to the control that opened it.

The lights list shows name, IP, zone and model; each row carries the select
pick, range-order steppers in range mode, a meter, the track-popover door and
the power toggle. Identify, the inclusion switch and the two-step **Forget**
live in the track popover. The Devices tab lists the six chain modules and
scrolls the chain to the selected one. Saved scenes live in the session board;
saved `{hex, brightness}` pairs live in the Color Shaper palette.

### Rooms

Rooms is the plan. Beside the browser, every group is a territory cell in
normal flow — a `TV — screen` marker above the zones, `Sofa` below — and its
bulb tiles flow inside their own zone (`flex-wrap`), never absolutely
positioned, so no two tiles can overlap at any width. The window title is a
sentence derived from the selected bulb (`Desk Lamp is on in Walls.`) with
real counts under it. A tile click only selects the bulb: the always-visible
bench under the plan shows it, with no overlay. The zone header (the whole
row delegates, pill and count included) and the group cards under the plan
select the group through `setSelectedGroup`, the only group-selection
writer, with pressed/current state derived from `selectedGroup`; the head
line still derives the shown group the R2 way (the selected bulb's group
wins).

The bench under the plan edits the selected bulb with the setters that
already own each control: saved-colour swatches hold the colour at its
saved brightness (`holdTrack`, as in the shaper palette) while the colour
picker sends its hex directly (`sendControl` at the bulb, no hold),
Power/Mute/Solo as `role=switch` toggles with the ON/OFF word
visible (`toggleBulbPower`, `toggleTrackFlag`), membership chips
(`assignGroup`, plus `+ New group…` into the group editor), the range-order
stepper (`moveRangeLight`, disabled at both bounds), group trim
(`data-group-dim` / `setGroupDim`) and Level as track gain only
(`setTrackGain` — the note on the bench says group trim multiplies after).
A **Direct — this bulb only** row absorbs the popover's single-bulb fields
with their own setters: white temperature (`sendControl` temp), WiZ scene +
speed + Apply (`sendControl` scene/speed), the zone select and the sync
inclusion checkbox with All/None (`/api/light`, `setAllEnabled`),
**Identify** (`/api/identify`) and **Forget** as a visible inline two-step
(first click arms the button in place, second click deletes; the popover
keeps its `confirm` version). Hardware fields (model, firmware, RSSI,
watts) appear only when the light object carries them, RSSI falling back
to the online marker the popover already showed.

The track popover survives only as the residual broad-target surface,
opened from the bench's **Open track controls** button (focus returns to
that button on close; the browser rows' ⋯ door keeps its exact wiring):
its target select (bulb/group/all) still drives direct power, colour and
saved-swatch sends, white temperature and WiZ scenes to a whole group or
every bulb, and direct dimming stays there too — none of that fits the
single-bulb bench without breaking its contract. Group power/mute/solo
keep their existing homes (browser group cards, Mixer shelves).

The browser's fold buttons are gone: plan tiles and browser members are
always visible. The persisted `collapsed` group-UI state
(`wiz.groups.ui.v1`) is conserved untouched — the Mixer strips still fold
and unfold with it; no browser surface reads it any more.

### Session

The session board is **scenes × groups × bulbs**, drawn like a DAW clip grid.
Above it, a sentence title derived from the real holds (`Movie night is
playing on 8 of 8 bulbs.`) introduces one gradient poster per stored scene
in a flowing grid (stacked to one column at ≤1180px) — the scene's own
colours over a dark scrim, its name at poster size, state in words
(`Playing on <groups>` / `Partial` / `Not playing`, derived by
`deriveSceneCardState`) plus the real count of bulbs holding it — with
**Play everywhere**, **Stop this scene** (this scene's holds only, released
bulb by bulb through `stopClips`; worded apart from the orb's Stop sync)
and **Delete scene** always visible at ≥44px, through the same confirm flow
as before. First you launch, then you fine-tune: the board below, in the
same continuous surface, remains the canonical granular surface (group and
bulb heads, the STOP row, per-group and per-bulb launches and releases).
**Stop all** keeps its head placement and wiring (`stopClips("all")`), and
**Capture scene** keeps its head placement and dialog flow, prominent beside
it without competing with the poster Play actions.
Each row is a scene, each group is a column head, and each cell is the clip for
one bulb in that group. A cell launches the scene into that bulb only; the group
head launches it across the group. The indicators come from `mix.json` after
every poll and reload: a lamp is playing when its `hold` carries that clip name,
and a group head shows **partial** when only some of its bulbs agree. **Capture
scene** snapshots the effective colour each bulb is showing — hold, shaper and
group bus included — without releasing or rewriting any hold. **Stop** releases
one lamp, one group or all clips and clears only those references; the status
line shows one name when every held lamp shares it, otherwise the clip and held
counts. Scene launches respect the same mute/solo/dim gating as direct control.

### Device rack

The chain fills the **Devices** view as a waterfall: six full-width terraces
in signal order — **00 Source → 01 EQ → 02 Dynamics → 03 Mapper → 04 Group
bus → 05 Color shaper** — separated by flow arrows, inside one vertical
scroller. Above the scroller, a sentence derived from the EQ scope
(«The whole room shares one EQ plan.» / «`<group>` has its own EQ plan.»)
heads a sticky path of six large numbered nodes (`00–05`) that jump to each
terrace (`scrollIntoView`, instant under `prefers-reduced-motion`, and
`Alt+0`–`Alt+5`); the active node carries `aria-current` and follows the
terrace at the top of the scroller. This path is the old vertical rail's
functional equivalent — same jump targets, same pin-then-derive active
state, same shortcuts — minus the prev/next chevrons, which the nodes make
redundant. **01 EQ** and **02 Dynamics** have
individual bypass/power controls; **00 Source**, **03 Mapper** and **05
Color Shaper** keep their static readouts, and **04 Group bus** power is a
real switch through the existing group-power setter. The Mapper is
read-only. Teal marks the live path, amber marks values. Terraces flow at
natural height (no fixed card boxes): each module body distributes its
controls — EQ graph and band strip, dynamics transfer and knobs, mapper
rows, group members and shaper rows — and nothing is clipped by a hidden
overflow box. Dynamics keeps only its real fields — Gate, Punch, Rise,
Fall, Preset and Auto — because those are the parameters the setter exposes;
the mockup's Ratio/Knee/Makeup knobs do not exist in the motor and are not
invented here.

**01 · EQ** (parametric, 2–16 bands, default 8). The terrace body flows:
the response canvas spans the full width with the band fader strip under
it, and the `FREQ` / `GAIN` / `Q` knobs and the **Scale** / **A/B** /
**Adapt Q** / **Solo** blocks sit in a row beneath — no side rails. The
header holds the band-count buttons, **Detect active bands** and
an assignment summary. Each band node carries its number; the selected band is
amber and its shape, slope, frequency, Q, gain and lamp sit in a compact
**BAND** readout directly under the header.

EQ gestures:

- **Drag a node** to move frequency on the horizontal axis and gain on the
  vertical. The node, the composite curve and its fader move together. Every
  shape has a gain, including the cuts: on a cut or notch it trims how much of
  the removed band still reaches the lights.
- **Wheel or Alt-drag** changes Q. On a cut, Q is the resonance at the corner;
  the first filter section follows it. **Shift** is fine adjust.
- **Double-click empty canvas** adds the next free band at that frequency.
- **Double-click a node or its power lamp** toggles that band between its shape
  and `anull` (disabled), keeping its slot, colour and assignment.
- **Right-drag** is the explicit Q gesture; the faders and knobs accept
  vertical drag with the same Shift-fine and arrow-key behaviour. Knobs expose
  `role="slider"` with `aria-valuetext`, and support PageUp/PageDown plus
  Home/End; icon-only controls carry explicit labels.

**Bands** resets the count and pads missing slots. **Adapt Q** widens the
effective Q with gain (baked into the Lua plan only). **Solo** isolates the
selected band so its colour can be checked alone. **Scale** sets the percentage
applied to every gain, and band enable, scale and adaptive Q are persisted with
the band plan. **A/B** stores the band plan, scale and adaptive flag in the
browser's `localStorage`; the memory is not part of `mix.json` or the persisted
motor configuration. Storing does not touch Sync; recalling sends the values
through the normal `/api/config` path. It is a memory of light-relevant fields,
not an audio-console rail. There is no processing-mode or output-trim rail:
those controls never reached the lights. EQ bypass keeps the band plan, colours
and assignments but sends every filter copy through `anull`, so each band
reports the full mix.

Low cut is the `highpass` shape and high cut is the `lowpass` shape; the ids and
the CLI stay backward compatible, only the labels changed.

The module is **scope-aware** (Stage 6.2c), following the Dynamics
pattern. A full-width scope bar at the terrace's top edge replaces the old
header segmented pill (declared): the active segment is filled amber, the
other outlined, and a consequence phrase under the bar states what the
choice affects («Editing the shared band plan — every group follows.» /
«`<group>` band gains + scale only — the shared plan stays untouched.»),
through the same `setEqScope` setter. GLOBAL edits
the shared band plan above. With a group selected, GROUP edits only
that group's sparse gain overrides and EQ scale (`groups[name].eq`
in the mix bus): the first edit materializes the object seeded with
the effective global scale and stores only the edited bands, and a
group save prunes orphan keys against the normalized plan. Geometry,
power, detection, adaptive Q, Solo, assignments, band count and A/B
remain global and are unavailable for editing in GROUP scope. The
canvas draws the effective curve for the selected scope over the
shared geometry, without a ghost global curve. The gain control
edits the stored base gain; the canvas shows the effective result
after scale. Pending GROUP saves follow the same rename/delete/
disappearance lifecycle as Dynamics.
Full contract: [`stage-6.2c-eq-scope.md`](stage-6.2c-eq-scope.md).

**02 · Dynamics** (gate + rise/fall, light drive). The left side is a scrolling
five-second transfer timeline on a canvas: a −36…0 dBFS grid in 6 dB steps, the
amber input trace, a red light-drive curtain attached to the top border and
descending by the same `pulse_level` percentage the bulbs receive, and a
draggable amber gate line. The header pairs the live dBFS value with
**LIGHT n %**, red once the drive is above zero. The right side holds **Preset**,
**Auto** release (off / SSL / API 2500 / Hybrid) and four round knobs in
Gate, Punch, Rise, Fall order. The gate knob is a side-chain meter: an outer
−36…0 dB ring with a live dot that turns red above the gate and crosses an
amber tick at the gate, and an inner amber dial on the same scale, so the
minimum always sits at the left end. Each knob is a hidden range input over a
conic dial; vertical drag changes the value, Shift is fine, and the arrows work
when focused.

This stage shapes the **light envelope only** — the drive and the punch curve —
and never touches mpv's audio. A permanent note says so. There are no
ratio/knee/gain-reduction readouts; they were compressor decoration. Bypass
skips the gate and punch curve and follows a plain −48…−6 dBFS window; Rise and
Fall still smooth it. Auto release shapes only the lamp envelope, which is why
it lives here and not in the EQ.

Since Stage 6.1 the module is **scope-aware**: the header carries a
`GLOBAL | GROUP` selector. GLOBAL is the shared configuration above,
edited through the normal config path. With a group selected, the same
knobs read and write only that group's Dynamics (`groups[name].dyn` in the
mix bus): the scope state reads `INHERIT GLOBAL` while the group has no
override — knobs then show the global values — and the first edit
materialises a complete override seeded from them, applied by the
running sync from the next processed frame, with no restart. **Inherit
global** removes the override.
`Reaction` remains one global instance: detection and the Lua analyser
stay global and singular, while envelope history is stored independently
per lamp (kept across group moves) — there is no shared global envelope.
Only the drive/envelope parameters resolve per group. Audio-only, like
the shared module.

**03 · Mapper** (bands → bulbs) is a read-only grid. It shows which band drives
which bulb under the current spread, explicit lamp assignments and solo
overrides. The corner cell carries the key: a filled dot means the band is
assigned to that bulb, an outline means it is unused. Every cell has a tooltip
naming the band, its frequency and the bulb. It has no controls — a static teal
power lamp and a **READ ONLY** tag — because mapping is edited through band
lamps and colours elsewhere.

### Source, group bus and Color Shaper

- **00 · Source** is the look stage: media path and attach mode, profile, style,
  brightness, vibrance, reaction and strength, **Auto Lux**, **Color mode** and
  its palette (eight numbered gradient stops for `range`); when `range` is
  selected, bulb rows expose the persisted physical rank and compact move
  controls, **White LEDs**,
  **Dry Run** and the Lua install action.
  **Setup** opens the dialog for the advanced fields (layout, reaction profile
  and target, manual sampling, Auto Lux target); the readout shows the live lux
  beside its target. Rows stay flat key/value pairs, never nested boxes.
  Below Dry Run, the **Director** block (S5b) carries the Director switch,
  sensitivity and analysis-rate controls, the master effects switch, six
  compact per-effect gates and the source selects (`video_source`,
  `screen_monitor`, `screen_fps`, `audio_source`); switching any of them
  restarts the sync by the existing patch rule.
- **04 · Group bus** carries the selected group's trim and tint, its mute/solo
  and the per-lamp offsets, with an explicit group scope so a bus edit never
  leaks into another group.
- **05 · Color Shaper** works on the selected track: **Follow** or **Hold**
  mode, Hue, Saturation, Level and Hold, a live fill swatch, Capture/Release
  and the saved palette. Hue, Saturation and Level are `tracks[ip].hue`,
  `tracks[ip].sat` and `tracks[ip].gain` in `mix.json`; Hold is
  `tracks[ip].hold`. It is the last stage before the lamp. Known backend
  projection limit (pre-existing): the snapshot's derived tracks expose
  Level as `level` but do not project `hue`/`sat`, so Hue/Saturation writes
  persist in the mix while their sliders read back the defaults after a
  poll or reload; Level reads back correctly from `level`.

Direct bulb control — power, colour, white temperature, WiZ scene and speed,
group move, sync inclusion, **Forget**, metered watts and RSSI — lives in the
track popover, which the browser and the session board select.

### Director and signal sources

The Director core (`director.py`) is pure computation over two signal
families; outside demo mode the panel never computes a mood (in demo it
synthesizes a deterministic director block instead). Its shipped wiring:

- **Signal files.** `visual-signal.json` (screen sidecar) and
  `audio-signal.json` (loopback sidecar) live in the shared runtime dir,
  written atomically with a monotone `seq`, a `ttl_s`, and `valid` plus
  `error` fields. Missing data is `null`, never `0`: absent ≠ silence ≠
  black. The snapshot's `director` block (mood, confidence, intensity,
  amount scale, continuous effect, transients, validity) comes from the
  sync's stats payload — it is not part of `/api/meter`; in demo mode the
  panel synthesizes a deterministic cycling block instead.
- **Substitution seam.** With `video_source=screen` or
  `audio_source=system`, `run_sync` substitutes zones/grid-stats/audio
  from the sidecar payloads into the effective state **before** the
  Director sample clock, the frame gate and the Director observation, so
  substituted signals count exactly like Lua signals. The poll happens
  only when the state file changes (see the design contract), and with
  `mpv`/`mpv` defaults no sidecar file is read at all. Freshness is the
  payload `ttl_s` (clamped 1–10 s) against the file's mtime age; an age
  exactly equal to the ttl is stale. Stale/invalid means absent — never a
  silent fallback to the other source.
- **Signal clock.** The Director's own clock advances only on a usable
  sample (`director_sample_clock_updates`: zones count for any reaction,
  audio only for audio reactions), never on mere state-file activity: heartbeats
  without a usable sample stop renewing overrides, which neutralize
  after 3 s and re-baseline on recovery without fabricated events.
- **Effect gates.** Per-effect gates resolved from args force only the
  effect multipliers to neutral (master, continuous effect, beat, flash
  budget); amount scale, mood and reaction preference are ungated, and
  a base amount of `0` vetoes everything before any gate is consulted.
- **Sidecars are separate processes.** The user launches
  `contrib/screen-analyzer.py` and `contrib/audio-analyzer.py`;
  `contrib/portal-helper.py` is spawned as a child of the screen
  analyzer. The sync, panel and Lua never start any of them; the sync
  only reads their JSON. A dying or hung sidecar
  reads as an invalid/expired signal — it can never crash the core,
  whose loop keeps the last word on every bulb through the existing
  smoother and mix bus.
- **Deferred, declared.** `director_audio_analyzer` is config-only and
  inert. Unverified on the development host (evidence gates, not
  promises): the portal helper against a live compositor, ffmpeg
  `x11grab`/`gdigrab`/AVFoundation streaming, PyAudioWPatch against a
  real WASAPI device, `pw-cat`, and capture on macOS. ImageGrab on the
  Windows development host and the pure parsers/builders are tested.

### Mixer

The Mixer view stacks shelves in one scroller under a sentence title
derived from the same state the head summary shows (`Movie night is
playing · master 140%.`): the **Input analyser** on top (fixed-height
chart), one shelf per group — native trim range, power and Mute/Solo in
the header, the group's bulb rows inside — then the Master on its own
elevated shelf last. A bulb row keeps its colour dot, name button,
two-line zone/IP, level meter, value and Power/Solo/Mute/swatch buttons,
with a native horizontal fat range (46px hit height) as its fader; rows
stack full-width inside the shelf (at ≤720px the name/zone line takes its
own row and the range follows full-width; titles carry the full text).
The panel head carries a display-only summary — master gain in words
(`Muted` when muted) plus the clips currently holding.
Group gain multiplies track output in the running Sync; the panel writes it only
to `groups[name].gain` in `mix.json`. With Sync stopped the value is stored and
will apply when Sync resumes; the panel does not send per-lamp brightness
commands as a fallback.
The individual bulb fader writes that track's `gain` to `mix.json`; it is not a
direct brightness command. Direct bulb dimming remains available in the track
popover and is a physical, non-mix control.
All three fader families (bulb rows, shelf trims, master) are native
horizontal ranges since T5: their `input` events quantize and mirror
through the same `vfSet` logic the vertical faders used (equality guard,
dataset mirror, paint), and `change` commits through the same 260 ms
debounce into `commitVf` — the vertical vf paint/drag/keyboard machinery
(`vfPaint`, `vfDrag`, pointer handlers) is retired with zero live
references; shelf trims additionally ride the shared `data-group-dim`
preview/commit path, and double-click resets any of them to its
`data-reset` through the same debounce. Native keys (arrows, PageUp/Down,
Home/End) replace the custom vf keyboard handler.
The Master fader writes `master.gain` and Master power writes `master.mute`;
both are applied after the track and group buses. Master mute silences output
without changing individual tracks, holds or clips. Known projection limit
(pre-existing): the snapshot's `mix` carries only `clip` and `groups`, so
the Master range's readback comes from its own just-written value until the
next changing poll; the write itself persists in the mix server-side.
**RESET** repaints the range to 100 in-session through that same path.
Mute, solo and bulb mute gate every direct-control send, including group-dim
sends. The read-only **Input analyser**
is the top shelf: one bar per EQ band at real heights from the same
`state.meter.bands` the Mapper consumes, plus RMS, peak, crest, capture fps
and resolution. It is a view of the existing meter, never a second audio
analysis pass. Track levels read back from the derived snapshot `level`
(the projection does not expose mix-entry `gain`; same forward-compatible
fallback as the Shaper Level).

### Rendering

The panel keeps its DOM between polls. Text, custom properties, ARIA state and
colours are written only when they change (`setText`, `setVar`, `setAttr`,
`setColor`), and lists re-mount only when their structural signature changes.
A settled idle poll therefore produces no DOM mutations; only live perf
figures update, and only when their numbers change. Canvases redraw on meter
ticks or when their data changes, not on every animation frame.

A re-mount also preserves keyboard focus: before replacing a list the panel
records the focused node's `id`, `data-*` attributes and child path, and after
the replacement it focuses the matching node again. Toggling a bulb, selecting
a row or re-rendering the EQ therefore never drops focus to `body`.

### Responsive

- The desktop layout is the screenshot and the test contract. It fills a
  **1920×1080** screen edge to edge (no centred cap), the app uses `100dvh`,
  and the page itself never scrolls (`body` overflow hidden). Zones with
  long content — the Now field, the Rooms stage, the Scenes posters and
  board, the Devices waterfall centre and the Mixer shelves — keep their
  own internal scroll. Measured clean at the T6 closeout (no page scroll,
  no horizontal page overflow, no clipped control outside those scrollers,
  orb and sampled controls hit-testable at centre in every view, Rooms
  tiles at zero overlap) at 1920×1080, 1600×900, 1440×1000, 1180×900,
  900×900 and 390×844 across all five views — 30 combinations.
- The spine is `232px` wide at desktop widths and its entries are 58px
  rows; the transport orb is `118px` (96px at ≤1180px) fixed bottom-right
  at 36px/32px offsets, with every view reserving its footprint
  (`--orb-reserve`: 134px at desktop and kept at 134px at ≤1180px so the
  smaller orb plus its offsets stays fully reserved — measured by centre
  hit-tests in all five views at 1180/900/390), so no control sits under
  it. Below `1000px` of viewport height only the
  Now hero compacts; the flexible view column gives up the pixels, so a
  view never loses its content to a shorter neighbour.
- At **≤1320px** the Dynamics and Mapper header subtitles hide and the
  studio-index hint hides; the analyser chart shrinks to `120px` (110px at
  ≤720px). A bypassed device also hides its subtitle, because the
  `BYPASSED` tag takes its place.
- At **≤1180px** the spine collapses to a horizontal index on top (it
  scrolls sideways inside itself; the orb stays fixed and reachable), the
  page still never scrolls, and each view scrolls internally. There is no
  drawer: narrow navigation is the spine index itself, and the legacy
  drawer state machine never engages.
- At **≤720px** the spine previews hide (measured `display: none` at 390px;
  compact at ≤1180px). The studio terraces keep stacking full-width in signal
  order; their inner grids collapse to one column (the EQ graph/knobs/globals
  stack in that order — canvas measured 219px tall at 390px — Dynamics
  transfer over knobs, Source and Group grids single-column). Mixer bulb
  rows wrap name/zone onto their own line with the range full-width below,
  and the master range takes its own full-width row over value/RESET (the
  scroller keeps the full orb reserve at this width); the Rooms
  plan zones stack to one column and the bench under the plan stacks its
  columns.
- `prefers-reduced-motion: reduce` collapses animation and transition
  durations; the panel has no decorative motion of its own.

## Activity chart

**Activity** holds one frame with three unit lanes — CPU %, RAM MB, UDP KB/s —
and a line per series that shares a lane. CPU is a share of the whole processor
and the legend says so. Each lane scales to its busiest sample with a small
floor, so a low but real line stays readable, and every line ends in a dot at
the newest sample. Idle UDP is a dash, and a running dry run is labelled.

| Series | Colour |
| --- | --- |
| mpv CPU | `#e08c82` |
| panel CPU | `#9fcf9f` |
| RAM | `#fcbe11` |
| WiZ UDP | `#b9a0d8` |

There is one RAM series (the meters the panel reports), not separate mpv and
panel RAM lines. The three lanes are never merged onto one axis: percent,
megabytes and kilobytes per second cannot share a scale honestly. The time
window is relative and redraws on resize. A small line above the chart names the
video and capture resolution, the read rate and the process count, so the
resolution is readable without hovering.

The mixer's **Input analyser** is a read-only mirror of the same live band
levels the **Mapper** shows as pulsing dots, plus RMS, peak, crest, capture fps
and resolution. Both read `state.meter`; the analyser never runs its own audio
pass. The Activity chart owns the system figures and the Dynamics scope owns
the input level.

## Contract

[`tests/test_design.py`](../tests/test_design.py) pins the tokens, the
spine/orb shell, both tablists (spine and browser) with
their keyboard focus and tab semantics, the Groups workflow, the
EQ → Dynamics → Mapper → Group bus → Color Shaper order and its navigation,
the mapper read-only rule, the CSP-safe markup, the
responsive rules and the chart IDs. A restyle that drifts back to a generic
card dashboard or a Rooms workflow fails CI; change the test only when the
design decision changes.

`docs/gui.png` is a real screenshot of the panel in `--demo` mode at
**1920×1080** on the default load state, so it shows the shell as a first
visit sees it. Demo mode installs eight bulbs, four groups, six colours
and three scenes; retake the still at that size when the layout changes
instead of mocking one up, and keep the whole shell inside the frame
without page scrolling.
