# Device reference

The chain is **01 EQ → 02 Dynamics → 03 Mapper**. Teal marks the live path,
amber marks values. Each device keeps its settings and slot when bypassed.

## EQ (`#eqDevice`)

- **Header**: power (`#eqPower`), `01`, `EQ`, band-count buttons (2/4/8/16),
  **Detect active bands**, assignment summary (`#eqAssign`).
- **Band readout** (`#bandDetail`): selected band number, shape, frequency, Q,
  slope, gain and state. It sits directly under the header, not at the bottom of
  the device. The gesture hint is a `.sub` on the right and hides on mobile.
- **Body**: three zones.
  - Knob rail: `FREQ`, `GAIN`, `Q` for the selected band.
  - Graph: response canvas with numbered nodes and one fader per band below it.
  - Global rail: processing mode (display only), A/B memory, Adapt Q, Audition,
    Scale, Output (display only).
- **Gestures**:
  - Drag a node: frequency horizontally, gain vertically.
  - Wheel or Alt-drag: Q. Shift: fine.
  - Double-click empty canvas: add the next free band.
  - Double-click a node or its power lamp: toggle the band between its shape
    and `anull`, keeping its slot and assignment.
  - Right-drag: explicit Q gesture.
- **Bypass**: keeps the band plan, colours and assignments; every filter copy
  runs through `anull`.

## Dynamics (`#compDevice`)

- **Header**: power (`#compPower`), `02`, `DYNAMICS`, Preset and Auto selects.
- **Body**: scrolling five-second transfer timeline on a −36…0 dBFS scale, amber
  input trace, red light-drive curtain, draggable amber threshold line, and four
  knobs in Threshold, Punch, Attack, Release order.
- The threshold knob carries the live input on an outer ring on the same scale;
  it turns red above the gate and crosses an amber gate tick.
- **Readouts**: GR, Ratio, Knee.
- **Bypass**: skips the gate and punch curve and follows a plain −48…−6 dBFS
  window; Attack/Release still smooth it.
- **Domain**: this is a gate and envelope follower for the light drive. It is
  not an audio compressor and never touches mpv's audio.

## Mapper (`#mapperDevice`)

- **Header**: static power lamp, `03`, `MAPPER`, assignment summary
  (`#mapAssign`), `READ ONLY`.
- **Body**: band → bulb routing grid. Each row is a band with its frequency;
  each column is a bulb. A hit shows the band colour; auto assignment is an
  outlined dot.
- **Read only**: no controls, no bypass. The chain ends here.

## State and persistence

- `eqPower` writes `react_eq_enabled`.
- `compPower` writes `react_comp_enabled`.
- The Mapper has no switch.
- Bypass dims the body, shows `BYPASSED` and leaves every control in place.
- Never reorder the devices or renumber them; the numbers are part of the
  signal-path grammar.

## Performance

Keep the node identity of knobs, band rows, faders and map cells across polls.
Update text and custom properties in place. Redraw the EQ and transfer canvases
only when their data or size changes, and never while the tab is hidden.
