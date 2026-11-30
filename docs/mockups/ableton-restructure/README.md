# Ableton-style panel mockup (static)

High-fidelity, dependency-free mockup of the planned Wiz Ambilight panel restructure.
It is **not wired to the backend**: all changes live in page state and reset on reload.

> **Superseded layout.** The production panel now places the
> `EQ → Dynamics → Mapper` chain in one horizontal band at the base of the
> screen, above the mixer, and gives the Session board the whole centre
> height. This static mockup and its previews still show the earlier vertical
> rack; see [`docs/design.md`](../../design.md) and `docs/gui.png` for the
> current layout.

## View it

```bash
cd docs/mockups/ableton-restructure
python3 -m http.server 8800
```

- Desktop, 1440 × 1000: <http://127.0.0.1:8800/ableton-desktop.html>
- Desktop review, scaled 0.88: <http://127.0.0.1:8800/ableton-review.html>
- Mobile, 390 px: <http://127.0.0.1:8800/ableton-mobile.html>
- Standalone mockup: <http://127.0.0.1:8800/ableton-mockup.html>

`preview-desktop.png` (1440 × 1000) and `preview-mobile.png` (390 × 1995) are
reference captures of the current build.

## Current design

- **Transport**: brand, sync state, attach/media info, device CPU/RAM/UDP, mock badge, quit.
- **Browser**: Lights / Groups / Scenes / Colors tabs, group tree, signal path,
  Quick Scenes, Group Mix.
- **Session**: scene rows with per-group header bands, one group-launch column per
  group plus per-bulb clip columns. A group clip launches only that group's scene,
  so mixed states are possible (`Front Intro · Hall Chorus`).
- **Devices**: fixed `EQ → Dynamics → Mapper` chain, each device individually
  bypassable. Video mode hides the rack.
  - **EQ**: EQ Eight-style parametric EQ in four zones.
    - **Graph**: one summed curve from the active bands, logarithmic 20 Hz–20 kHz
      axis, linear dB axis with a 0 dB reference and a translucent real-time
      spectrum. Active bands are numbered nodes; the selected node gets an amber
      halo. A double-click on empty space reuses the next disabled band; a
      double-click on a node (or its numbered power switch) mutes it.
    - **Direct manipulation**: drag a node horizontally for frequency and
      vertically for gain, wheel or Alt-drag for Q, Shift for fine control.
      Cuts and notches ignore vertical gain, so they only move in frequency.
    - **Left knobs**: contextual Freq / Gain / Q for the selected band. Vertical
      drag, wheel, arrow keys, double-click the value for numeric entry, or
      double-click the dial to reset. Gain is disabled for cuts and notches; Q is
      disabled for cuts.
    - **Band strip**: one numbered power switch per band (8 by default, 2/4/8/16
      selectable), a filter-shape selector (low cut, band pass, bell, notch,
      high cut, flat), frequency/gain readout and a slope selector for the
      cuts.
    - **Global panel**: processing mode (Stereo / L-R / Mid-Side, display-only),
      A/B memory, adaptive Q, audition of the selected band, percentage scale and
      output gain (display-only). Audition overlays the selected band's own
      contribution.
  - **Dynamics**: Pro-G-style layout. Live input → light-drive transfer curve,
    threshold marker, unity reference, live dot, drive meter, 2 × 2 knobs
    (Threshold, Punch, Attack, Release) and GR / Ratio / Knee readouts.
    This stage only shapes the light drive; mpv audio is never compressed.
  - **Mapper**: read-only band → bulb routing grid.
- **Mixer**: group strips (collapse, power, S/M, fader) followed by their bulb
  strips, then input analyzer and master. Group dim trims bulb dim:
  `effective = bulb.dim × group.dim / 100`.
- **Inspector**: selected bulb, dimming, colour, group chip/jump, reaction,
  audio colours, white LEDs, sampling, brightness/vibrance, activity.

## Groups

Mock model:

| Group | Members | Colour |
|---|---|---|
| `Front` | Derechhh, Izq | amber |
| `Hall` | Pasillo | teal |

Group collapse is synchronised across the browser tree, Groups tab cards and
mixer strips. Group power/S/M affect every member; per-bulb S/M still works.

## EQ details

- Filter types cycle in this order: low cut, band pass, bell, notch, high cut,
  flat. Cuts cycle 12 / 24 / 36 / 48 dB per octave.
- A/B memory snapshots the whole band plan. Clicking the inactive letter saves
  the current settings into the active memory, then recalls the other one.
- Adaptive Q narrows the band as gain increases; the percentage scale multiplies
  every gain without dropping the relationship between bands.
- Output gain is a readout/compensation value; it does not redraw the response
  curve. Audition draws the selected band's own contribution as a dashed teal
  line.
- Disabled bands keep their settings but hide their node and stop contributing
  to the curve. Off band modules dim to 42 %.
- The graph sends a live redraw every animation frame, so dragging a node also
  animates the spectrum behind it.

## Implementation status

The panel in `web/` now implements this mockup: Groups replace Rooms, the
`EQ → COMP → MAPPER` rack is live, and the backend carries the keys the mockup
needed — per-band `enabled`, `react_eq_scale`, `react_eq_adaptive`, panel-side
A/B memory, audition via per-band `solo`, and a display-only output gain and
processing mode. The shipped shapes are `bell`, `bandpass`, `highpass` (Low
cut), `lowpass` (High cut), `notch` and `flat`; the earlier shelf ideas were
dropped. `tests/test_design.py` pins the shell.

## State

- `web/`, `webui.py`, `mpv_ambilight.py` and the Lua band plan now match this
  design.
- The mockup files stay as the reference artifact for the reviewed design.
