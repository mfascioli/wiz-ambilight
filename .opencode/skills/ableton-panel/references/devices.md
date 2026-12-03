# Device reference

The chain is **00 Source → 01 EQ → 02 Dynamics → 03 Mapper → 04 Group bus →
05 Color Shaper**. Teal marks the live path, amber marks values. There is one
global instance of each module; only the Group bus and Color Shaper follow the
selected group or track. Each device keeps its settings and slot when bypassed.

## Source (`#sourceDevice`)

- **Header**: static global power lamp, `00`, `SOURCE`, the current mode tag,
  `GLOBAL`, the reaction type and **Setup**.
- **Body**: two columns plus a footer row. Media path, reaction, profile hint,
  strength, `Color mode` and palette; capture preset, style, brightness,
  vibrance, `Auto Lux`, `White LEDs`; then `Dry Run`, the Lua status and
  **Install Lua** across both columns.
- **Setup** opens the Source sheet: layout, reaction profile and target,
  sampling columns/block/frame, read fps and the Auto Lux target.

## EQ (`#eqDevice`)

- **Header**: power (`#eqPower`), `01`, `EQ`, band-count buttons (2/4/8/16),
  **Detect active bands**, assignment summary (`#eqAssign`).
- **Band readout** (`#bandDetail`): selected band number, shape, frequency, Q,
  slope, gain and lamp. It sits directly under the header. The gesture hint is a
  `.sub` on the right and hides on mobile.
- **Body**: a knob rail (`FREQ`, `GAIN`, `Q`), the response canvas with numbered
  nodes and one fader per band, and a global rail with Adapt Q, Solo and Scale.
- **Gestures**: drag a node for frequency and gain, wheel or Alt-drag for Q,
  Shift for fine, double-click empty canvas to add a band, double-click a node
  or its power lamp to toggle it to `anull` while keeping its slot.
- **Bypass**: keeps the band plan, colours and assignments; every filter copy
  runs through `anull`.
- **Domain**: audio-only. In Video mode it dims and shows `AUDIO ONLY`.

## Dynamics (`#compDevice`)

- **Header**: power (`#compPower`), `02`, `DYNAMICS`, Preset and Auto selects.
- **Body**: scrolling five-second transfer timeline on a −36…0 dBFS scale, amber
  input trace, red light-drive curtain, draggable amber gate line, and four
  knobs in Gate, Punch, Rise, Fall order.
- The gate knob carries the live input on an outer ring on the same scale; it
  turns red above the gate and crosses an amber gate tick.
- **Bypass**: skips the gate and punch curve and follows a plain −48…−6 dBFS
  window; Rise/Fall still smooth it.
- **Domain**: a gate and envelope follower for the light drive. It is not an
  audio compressor and never touches mpv's audio. Audio-only; dims and shows
  `AUDIO ONLY` in Video mode.

## Mapper (`#mapperDevice`)

- **Header**: static power lamp, `03`, `MAPPER`, assignment summary
  (`#mapAssign`), `READ ONLY`.
- **Body**: band → bulb routing grid. Each row is a band with its frequency;
  each column is a bulb. A hit shows the band colour; auto assignment is an
  outlined dot.
- **Read only**: no controls, no bypass.

## Group bus (`#groupDevice`)

- **Header**: static bus power lamp, `04`, `GROUP`, the selected group name,
  `BUS` and **Edit**.
- **Body**: the group trim and tint sliders, the member list, mute/solo and a
  meter.
- **Scope**: the selected group. It is a bus, not a second mixer strip.

## Color Shaper (`#shaperDevice`)

- **Header**: static track power lamp, `05`, `COLOR SHAPER`, the selected track
  name and `TRACK`.
- **Body**: `Follow` / `Hold`, Hue, Saturation and Level, the hold swatch and
  label, **Capture** / **Release**, and the saved palette with **+ Save
  colour**.
- **Scope**: the selected track. It is the last stage before the lamp.

## State and persistence

- `sourceDevice` writes the look: reaction, profile, capture, style, brightness,
  vibrance, `Auto Lux`, `White LEDs` and `Dry Run`.
- `eqPower` writes `react_eq_enabled`; `compPower` writes `react_comp_enabled`.
- `groupDevice` writes the group trim/tint and mute/solo for the selected group.
- `shaperDevice` writes the per-track `hue`, `sat`, `level` and `hold` in the
  live mix.
- The Mapper has no switch.
- Bypass dims the body, shows `BYPASSED` and leaves every control in place.
- Never reorder the devices or renumber them; the numbers are part of the
  signal-path grammar.

## Performance

Keep the node identity of knobs, band rows, faders and map cells across polls.
Update text and custom properties in place. Redraw the EQ and transfer canvases
only when their data or size changes, and never while the tab is hidden.
