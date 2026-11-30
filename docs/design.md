# Panel design

The local panel is an Ableton-inspired control surface: one dense rack on a
dark neutral field, amber for values, teal for the live signal path, and
square corners throughout. It borrows the grammar of a DAW — transport bar,
browser, session board, device rack, manual strip, inspector and mixer — so the
whole sync reads as one instrument. This file records that language and the
layout rules;
the product documentation lives in the [README](../README.md). The distilled
Ableton reference, with sources and confidence labels, lives in
[design/ableton-reference.md](design/ableton-reference.md).

![Design strip: amber, not white](../assets/design.png)

The reviewed mockup in
[`docs/mockups/ableton-restructure/`](mockups/ableton-restructure/) is the
canonical design. When this file and the mockup disagree, the mockup wins.

## Tokens

| Token | Value | Used for |
| --- | --- | --- |
| Amber | `#FCBE11` | values, titles, active keys, focus, the version chip |
| Teal | `#2DD4BF` | the live signal path, enabled devices, meters |
| Hairline | `#1F1F1F` | borders, rack rules, table lines |
| Shadow | `#33000000` | 20 % black behind floating surfaces (ARGB) |
| Background | `#09090A` | page |
| App | `#0D0D0E` | the outer frame |
| Panel | `#141415` / `#1A1A1C` | rack surfaces and raised slots |
| Well | `#0F0F10` | canvas wells, inputs, the browser list |
| Radius | at most `2px` | every control, never pills or bubbles |

Headings and titles are **Merriweather Bold 700**, served from `web/fonts/`
under the SIL OFL, so the panel needs no network and no installed fonts. Body
copy and labels use the system sans stack; numbers use a system mono stack
(`--mono`). UI labels are tracked uppercase (`letter-spacing: .14em`,
`text-transform: uppercase`), which is what makes the rack read as hardware.

Dynamic colours never use inline styles. The panel writes a `--c` custom
property through one `paintColors()` pass, driven by `data-c` attributes, so
the strict CSP (`style-src 'self'`, no `unsafe-inline`) still holds.

## Reading order

The signal path is fixed and numbered on the devices: **01 EQ → 02 Dynamics →
03 Mapper**. The transport sits above it (`mpv → Lua → Python → WiZ`), the
browser drives the session board, and the mixer closes the loop back to the
bulbs. The panels answer one question each: what is playing (transport), what
is available (browser), what is assigned (session), how it is shaped (devices),
and what is actually lit (inspector and mixer).

## Layout

The app is a five-row grid, then a three-column workspace:

- **Row 1 — transport** (`52px`): brand and status square, **Browse**, sync
  state, stop/start, the media name, live CPU/RAM/UDP figures, the version and
  demo badges, and **Quit**.
- **Row 2 — workspace**: the browser drawer, the centre session column, and the
  inspector.
- **Row 3 — device chain** (`220px`): the fixed **EQ → COMP → MAPPER** chain in
  one horizontal band across the full width, like Ableton's Device View.
- **Row 4 — manual** (`74px`): direct control of the target bulbs.
- **Row 5 — mixer** (`198px`): group and bulb channel strips and the master
  fader, pinned to the right like a DAW master.

The workspace is `248px | 1fr | 300px`. The centre column is the **Session**
board alone, so it keeps the whole workspace height. The device chain is a
sibling of the workspace, not part of it: it scrolls sideways when the three
devices do not fit and never stacks vertically.

### Transport

The status square is the brand logo. It doubles as the hidden crazy trigger:
three taps inside three seconds toggle the five-second burst, and the square
turns red while it runs. The gesture is deliberately undocumented in the panel
copy; never turn it back into a visible button.

**Browse** opens the browser drawer at mid widths. The centre shows stop before
play, the current mode (`ATTACH` / `LAUNCH`) and the media name. The three
figures follow the Activity series and update on every poll. **Quit** closes the
panel and stops the sync it started.

### Browser

Four tabs — **Lights**, **Groups**, **Scenes** and **Colors** — share one
search field (`Search lights, groups, scenes`), the scan action and an online
count. Direct control lives in the **Manual** strip above the mixer, not in a
browser tab: it targets all bulbs, a group or one bulb and sends colour, power,
white temperature, WiZ scenes and their speed, plus **Include all** / **Include
none** for sync membership. Selecting a bulb in the browser or the session board
retargets the Manual strip and the Inspector to that bulb.
**Groups** is where the user creates, names, colours and fills groups; there is
no Room concept. A group is a named set of IPs, stored separately from
`group_colors` and `group_dims`. The editor is a modal sheet with a name, a
palette swatch row, a bulb checklist and Save/Delete; checking a bulb that lives
in another group moves it here, and a group left empty is dropped. The
Inspector's **Group** select moves the selected bulb in one step, including
**+ New group…** with the bulb already checked; a bulb belongs to at most one
group.

The group, scene, **Setup** and **Log** sheets are modal: the rest of the app is
`inert` while one is open, Tab cycles inside the sheet, Escape closes it, and
focus returns to the control that opened it.

The lights list shows name, IP, zone and model; each row carries identify, an
inclusion switch and a two-step **Forget** that removes the row from
`lights.json` (never the bulb). Scenes list saved looks with a launch and delete
action; colors list saved `{hex, brightness}` pairs.

### Session

The session board is **scenes × groups × bulbs**, drawn like a DAW clip grid.
Each row is a scene, each group is a column head, and each cell is the clip for
one bulb in that group. A cell launches the scene into that group only; the
group head launches it across the group. **Capture scene** snapshots the current
per-bulb colours, **Clear** resets the playing state. The status line names the
scene that is live, and scene launches respect the same mute/solo/dim gating as
direct control.

### Device rack

The chain is a full-width horizontal band at the base of the screen, above the
mixer: **01 EQ → 02 Dynamics → 03 Mapper**, each individually bypassable except
the read-only Mapper. Teal marks the live path, amber marks values. The devices
share one height and sit side by side; the band scrolls horizontally instead of
stacking when it is narrow.

**01 · EQ** (parametric, 2–16 bands, default 8). The main body is a three-zone
grid: a knob rail (`FREQ` / `GAIN` / `Q`), the response canvas with the band
fader strip under it, and a global rail with **Scale**, **Adapt Q** and
**Solo**. The header holds the band-count buttons, **Detect active bands** and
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
the band plan. **A/B** stores the band plan, scale and adaptive flag in local
storage and recalls it, so two EQ shapes can be compared without touching the
sync; it is a memory of light-relevant fields, not an audio-console rail. There
is no processing-mode or output-trim rail: those controls never reached the
lights. EQ bypass keeps the band plan, colours and assignments but sends every
filter copy through `anull`, so each band reports the full mix.

Low cut is the `highpass` shape and high cut is the `lowpass` shape; the ids and
the CLI stay backward compatible, only the labels changed.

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

**03 · Mapper** (bands → bulbs) is a read-only grid. It shows which band drives
which bulb under the current spread, explicit lamp assignments and solo
overrides. The corner cell carries the key: a filled dot means the band is
assigned to that bulb, an outline means it is unused. Every cell has a tooltip
naming the band, its frequency and the bulb. It has no controls — a static teal
power lamp and a **READ ONLY** tag — because mapping is edited through band
lamps and colours elsewhere.

### Inspector

The right column holds three panels:

- **Inspector** — the selected bulb: swatch and name, its on/off state, dimming,
  colour (chip and hex, read-only), zone, a group select that moves the bulb,
  sync inclusion, **Forget**, and RSSI / firmware / model. Colour and power are
  changed in the Manual strip, not here, so the two panels do not repeat the
  same controls. Power and metered watts
  live here as readouts, never on a browser row; a bulb that does not report
  metering shows `On` with no number, and no draw is invented.
- **Look** — source mode (`Attach` / `Launch`), the video path and picker, the
  reaction select with a one-line hint, strength, **Auto Lux**, **Color mode**
  (mode select plus the swatches that mode uses), **White LEDs**,
  capture/fade preset, style, **Brightness**, **Vibrance**, **Dry Run** and the
  attach **Install Lua script** action. **Setup** opens a dialog for the
  advanced fields that would not fit inline: layout, reaction profile and target
  luma, manual sampling (fps, columns, block average, frame) and the Auto Lux
  target. The Auto Lux readout shows the live value and its target. Rows are
  flat key/value pairs, never nested boxes.
- **Activity** — one canvas (see below) with a four-item legend, and a **Log**
  action that opens the last lines of the session log in a dialog.

From 1181px wide and 740px tall the column becomes a two-column bank: Look takes
the full height on the left, Inspector and Activity stack on the right. Look
then fits every control without an internal scrollbar at 1280×900, 1440×900,
1536×864 and 1920×1080. On shorter or narrower desktops the three panels stack
and the column scrolls as one surface.

### Manual

A single strip between the device chain and the mixer, in the same workflow
order as the rest of the panel: group or designate the bulbs, shape the Look,
set EQ and Dynamics, then override by hand. It carries the target select, a
power button, a colour picker with the saved-colour swatches, the white
temperature slider, the WiZ scene and speed, **Apply scene**, and **Include
all** / **Include none**. The power lamp follows the whole target; the colour
and hex readout follow its first lit bulb. It is the only place direct control
lives, so it is visible without opening a tab.

### Mixer

The footer is the mixer: one channel per group, then one per bulb child, then
the master pinned to the right. A channel has a colour dot, name, power, its
zone/IP line, a fader beside a level meter, the value and its buttons. Strips
stay narrow so a few bulbs do not spread across the footer: `84px` per bulb,
`96px` per group and for the master.
Group dim multiplies the bulb dim for direct control
(`bulb.dim × group.dim / 100`): the panel derives the untrimmed base dim from
the live value and re-sends `base × trim / 100`, so a retrim never compounds.
Mute, solo and bulb mute gate every direct-control send, including group-dim
sends. **ALL** snaps the master to every bulb. The read-only **Input analyser**
sits between the channel list and the master: one bar per EQ band driven by the
same `state.meter.bands` the Mapper consumes, plus RMS, peak, crest, capture fps
and resolution. It is a view of the existing meter, never a second audio
analysis pass.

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
  **1920×1080** screen: content caps at `1920px`, the app uses `100dvh`, and
  the page itself never scrolls (`body` overflow hidden). Zones with long
  content — browser, session board and, below the desktop breakpoints, the
  inspector — keep their own scroll.
- From **1181px** wide and **740px** tall the inspector is a **two-column
  bank**: Look takes the full height on the left, Inspector and Activity stack
  on the right, and Look shows every control without an internal scrollbar.
  From `940px` tall Look returns to full-width key/value rows; below that the
  rows pair up two per line and tighten so the same controls still fit.
- Below `1000px` of viewport height the fixed bands, inspector rows and Look
  rows compact so every zone stays on screen, including on a 1080p monitor
  after browser chrome. Below `820px` the bands, Manual strip and Look controls
  compact again for a 1366×768 laptop.
- At **≤1320px** the Dynamics and Mapper header subtitles hide so their device
  tools fit; the chain keeps its three columns. A bypassed device also hides
  its subtitle, because the `BYPASSED` tag takes its place.
- At **≤1180px** the workspace becomes one column and the browser turns into a
  fixed drawer that slides in from the left (`translateX(-105%)`, `.browser.open`
  shows it); the transport **Browse** button appears to reopen it. A closed
  drawer is `inert` and `aria-hidden`, so its tabs and rows leave the tab order;
  opening focuses the selected tab and closing returns focus to **Browse**. The
  close button is visible at this width too. The session keeps a `240px` height
  and the device chain keeps its horizontal row.
- At **≤720px** the device chain stays horizontal and scrolls sideways (EQ
  `520px`, Dynamics `400px`, Mapper `340px`), the inspector stacks its panels,
  and channels narrow to `88px` (`96px` for groups).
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
transport/workspace/mixer grid, the browser tabs, keyboard focus and tab
semantics, the Groups workflow, the
EQ → COMP → MAPPER order, the mapper read-only rule, the CSP-safe markup, the
responsive rules and the chart IDs. A restyle that drifts back to a generic
card dashboard or a Rooms workflow fails CI; change the test only when the
design decision changes.

`docs/gui.png` is a real screenshot of the panel in `--demo` mode at
**1920×1080**. Retake it at that size when the layout changes instead of
mocking one up; the whole shell must fit without page scrolling.
