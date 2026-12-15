# Ableton reference for the panel

> Historical disposition note: the zone mapping below describes the
> pre-redesign panel this project started from. The shipped layout is the
> Stage synthesis defined in [`docs/design.md`](../design.md) (left spine
> with live previews, single transport orb, five views; Studio as a
> signal-order waterfall under path-jump nodes, Mixer as horizontal
> native-range shelves); where the mapping here
> disagrees with that contract, `design.md` wins. The Live notes themselves
> are unchanged.

Distilled notes from Ableton Live 12's UI grammar. They guide this project; they
are not a specification of Live and do not copy its assets, font, icons or
screenshots.

Confidence labels:

- **[M]** stated in the Live manual.
- **[O]** observed in the product or in secondary sources.
- **[A]** a proposal for this web panel, calibrated by review.

## Sources

- Ableton Live 12 manual: themes and colours, Session and Arrangement, Clip and
  Device View, mixer, browser, keyboard access.
- Ableton UI design notes bundled with the `ableton-ui-design` skill supplied by
  the project owner.
- Public reviews and user reports about Live 12's flatter, quieter interface.

No official hex values or pixel measurements are published; every number below
is **[A]** unless marked otherwise.

## Stable zones

Live keeps the same zones and hides or resizes them instead of moving them
between views. [M/O]

| Zone | Position | Job |
| --- | --- | --- |
| Control Bar | top | transport, tempo, sync, CPU, view switches |
| Browser | left | sounds, samples, devices, user files |
| Session / Arrangement | centre | the musical surface |
| Detail View | bottom | the selected clip or device chain |
| Status Bar / Info View | bottom edge | context, hints, current values |

Mapping to this panel:

| Live | Panel |
| --- | --- |
| Control Bar | `.transport` |
| Browser | `.browser` with Lights / Groups / Devices |
| Session | `.session` scene × group × track board |
| Detail / Device View | `.devices`, horizontal 00 Source → 01 EQ → 02 Dynamics → 03 Mapper → 04 Group bus → 05 Color Shaper |
| Mixer | `.mixer` footer |
| Status / Info | panel subtitles, activity note, toast |

## Detail View (Clip View / Device View)

- The Detail View occupies a band at the bottom of the window and shows the
  selected track's content. [M/O]
- **Device View** lays the device chain out **horizontally, left to right**, with
  one title bar per device and horizontal scrolling when the chain is wider than
  the window. [O]
- A device is roughly 160–220 px tall in the default view; the chain header sits
  above the devices and names the track and the chain. [O/A]
- Selecting a track changes the chain; selecting a device shows its controls in
  the same band. [M]
- The Detail View can be resized and can expand to full height. [M]
- The Mixer and the Detail View share the bottom region in Live; they are two
  projections of the set, not two permanent rows. [O]

For this panel the chain is global (one light-drive chain), so it is always
visible in its own 220 px row above the mixer. The last two modules follow the
selected group or track; the rest is shared. The panel keeps both the chain and
the mixer on one screen instead of toggling them.

## Control Bar

- Dense, one row, divided into functional groups by 1 px separators. [O]
- Transport is stop, play, record; the play button is the largest target. [O]
- Numeric fields show their unit and accept drag, wheel and typing. [O]
- CPU meter uses segments and turns amber/red under load. [O]

## Browser

- A tree of sources with a search field, preview and metadata. [M/O]
- Rows are 16–22 px; selection is a full-row highlight, not a checkbox. [O]
- The browser is navigation, not a second copy of the main view. [A]

## Session View

- A grid of scenes (rows) × tracks (columns), with clip slots at the
  intersection. [M]
- Track headers stay at the top of each column; the mixer controls for the
  track sit at the bottom of the column. [O]
- A clip slot shows identity colour, launch state and progress; empty slots show
  a stop square. [M/O]
- Scene launch is a separate column; launching is quantised and shows a pending
  state. [M/O]

## Mixer

- One strip per track, then returns and master. [M/O]
- A strip reads top to bottom: name, input/output, sends, pan, volume fader,
  meter, mute/solo/arm. [O]
- Faders are vertical; the cap position is the value; the meter is beside the
  fader. [O]
- Group and master strips are visually distinct but use the same grammar. [O]

## Visual language

- **Tool, not showpiece.** The interface disappears behind the work. [O]
- **Neutral surfaces, functional colour.** Grey surfaces; colour only for state,
  signal type, track identity or scale. [M/O]
- **Flat.** No elevation shadows, no ornamental gradients, radius 0–2 px, 1 px
  low-contrast borders. [O]
- **Enough contrast, not maximum.** High contrast is reserved for the active
  element and the high-contrast theme. [M]
- **Density.** 16–22 px rows; 4 px alignment; separate with a surface step and a
  hairline, not with empty space. [A]
- **Type.** Neutral sans at 10–14 px, tabular numbers for every changing value,
  sentence case, units always visible. [A]

### Colour roles

| Role | Direction | Use |
| --- | --- | --- |
| `accent-on` | amber | a generic on state, value emphasis |
| `play` | green | playback, running |
| `record` | red | recording, danger |
| `solo` | blue | solo/cue |
| `scale` | purple | musical scale awareness |
| selection | border/surface step | focus and selection, not a new hue |

Rules: one role per colour; off is neutral; colour is never the only signal;
reserve a hue for its meaning.

## Components

### Device

- Title bar: power, name, preset/chain tools.
- Body: the device's own controls, flat on the panel surface.
- Bypass keeps the device in the chain, dims it and labels it; it does not
  remove it. [O/A]
- The chain order is part of the signal path and is numbered. [A]

### Rack / chain

- Devices sit side by side; the chain scrolls horizontally.
- A chain header names the track and the chain.
- Empty space at the end of the chain is normal; do not stretch devices to fill
  it. [A]

### Mixer strip

- Name, value, fader, meter, mute/solo.
- Group strips and child strips share the grammar; the group is a trim, not a
  container that hides its children. [A]

### Fader

- Vertical, cap rides the value, `role="slider"`, keyboard and pointer support.
- Double-click resets; Shift is fine. [A]

### Knob

- Vertical drag, not a circular gesture.
- Fixed sensitivity; Shift fine; double-click reset; typed entry.
- Value and unit under the dial; label smaller and dimmer. [A]

## States

| State | Treatment |
| --- | --- |
| Off | neutral surface, no role colour |
| Hover | one step lighter, pointer cursor |
| On | role colour fill, high-contrast text |
| Pressed | one step darker, no movement |
| Focus | visible 1–2 px ring |
| Selected | border or full-row highlight |
| Disabled | dim text, no hover, `aria-disabled` |
| Pending | blink the control until the quantised action fires |
| Mixed | dash or intermediate indicator |

## Anti-patterns

- A dashboard of rounded cards with shadows and generous padding.
- Decorative colour with no meaning; everything "on".
- Vertical device stacks in a Device View.
- The Detail View competing with the main view instead of following selection.
- Duplicating the same controls in two panels.
- Fixed numbers that dance because the font lacks tabular figures.
- Canvas drawn every frame with no dirty check.
- Copying Ableton's font, icons or screenshots.

## Review checklist

- [ ] Stable zones; hide or resize, do not move.
- [ ] Selection drives the detail.
- [ ] Chain horizontal, numbered, scrollable.
- [ ] Flat surfaces, hairlines, radius ≤ 2 px.
- [ ] Colour roles respected; off is neutral.
- [ ] Rows 16–22 px; tabular numbers with units.
- [ ] Focus visible; sliders and switches have roles and values.
- [ ] Canvas on demand; no continuous loop.
- [ ] No duplicated chain or readout.

## Attribution

The ideas above are distilled from Ableton's public documentation and product
behaviour, plus the `ableton-ui-design` skill supplied by the project owner.
They are paraphrased engineering notes, not redistributed Ableton content. The
Ableton name is used only to describe the design lineage.
