---
name: Ableton Panel
description: Design, build, review, or restyle the Wiz Ambilight web panel with its Ableton-inspired control-surface language. Use for any change to web/index.html, web/style.css, web/app.js, the device chain, mixer, session board, inspector, tokens, layout, or panel copy.
metadata:
  author: wiz-ambilight
---

# Ableton-style panel

Read, in this order:

1. `AGENTS.md` — project rules and the panel invariants.
2. `docs/design.md` — the design contract.
3. `docs/design/ableton-reference.md` — the distilled Ableton notes and sources.
4. `tests/test_design.py` — the executable contract.

If a restyle breaks one of these, the restyle is wrong.

## Non-negotiables

- English UI copy. Interface names, option values and file paths stay as they
  are.
- No runtime dependencies and no build step. The panel is plain HTML, CSS and
  JavaScript served from `web/`.
- Strict CSP: no inline `style=` or `<script>`; use classes, custom properties
  through `setVar`, and `web/app.js`.
- Keep the palette and tokens: amber `#FCBE11` for values, teal `#2DD4BF` for
  the live signal path, dark neutrals, 1 px hairlines, radius at most 2 px.
- The chain is fixed: **EQ → COMP → MAPPER**. EQ and COMP are individually
  bypassable; COMP never touches mpv's audio.
- One screen: transport, browser, session, inspector, device chain and mixer.
  Zones may hide or scroll; they do not move to another view.

## Layout

Five rows in `.app`:

| Row | Height | Content |
| --- | --- | --- |
| Transport | `52px` | brand, sync state, transport, live figures |
| Workspace | `minmax(0, 1fr)` | browser `248px` · session `1fr` · inspector `300px` (`620px` at ≥1181px wide) |
| Device chain | `220px` | EQ, Dynamics and Mapper in one horizontal band |
| Manual | `74px` | target, power, colour, white temperature, WiZ scene and speed |
| Mixer | `198px` | group and bulb strips, analyser, master |

The device chain is a sibling of `.workspace`, not part of the centre column.
It runs left to right like Ableton's Device View and scrolls horizontally when
it does not fit. The session board takes the whole centre height. The **Manual**
strip sits between the chain and the mixer, so direct control is visible without
a browser tab; the browser keeps four tabs (Lights, Groups, Scenes, Colors).

The shell fills a **1920×1080** display: `max-width: 1920px`, `100dvh`, and
`body` does not scroll at desktop. Only the browser and session scroll
internally on a wide screen. From **1181×740** up the inspector is a two-column
bank: Look takes the full height on the left, Inspector and Activity stack on
the right, so every Look control is visible with no internal scroll. From
`940px` tall the Look rows stay full width; below that they pair two per line.
Below `1000px` of viewport height a query compacts the fixed bands, the Manual
strip, inspector rows and Look rows so every zone stays on screen, and below
`820px` it compacts again for a 1366×768 laptop.

At `≤1180px` the browser becomes a drawer and the chain keeps its horizontal
layout with a scroll. At `≤720px` the app stacks vertically, but the chain stays
horizontal: EQ ~520 px, Dynamics ~400 px, Mapper ~340 px, swipe to scroll. At
`≤1320px` the Dynamics and Mapper subtitles hide so their header tools fit.

See `references/layout.md` for the wireframe and measurements.

## Devices

Each device is a title bar plus a body:

- Title bar: power lamp, `01`/`02`/`03`, name, bypass tag, device tools.
- Body: compact, flat, no cards inside cards.
- Bypassed: dim the body, show `BYPASSED`, hide the subtitle so the tag fits,
  and keep the settings and the slot.
- Mapper is read-only: static power lamp and `READ ONLY` tag.

EQ: knob rail (`FREQ`, `GAIN`, `Q`), response canvas with numbered draggable
nodes, one fader per band, a compact `BAND` readout, and a global rail
(Adapt Q, Solo, Scale).

Dynamics: scrolling transfer timeline, gate line, four knobs (Gate, Punch,
Rise, Fall), Preset and Auto selects. It is a gate and envelope for the light
drive, not an audio compressor. No ratio/knee/gain-reduction readouts.

Mapper: band → bulb routing grid, read-only. Its corner cell carries the key
(filled dot = assigned, outline = unused); each cell has a tooltip naming the
band, frequency and bulb.

See `references/devices.md` for gestures and state.

## Visual grammar

- Flat surfaces. No elevation shadows, no ornamental gradients.
- Separate with a 1 px line and a surface step, not with empty space.
- Rows 16–22 px, controls 15–22 px, 4 px alignment.
- Tabular numbers everywhere a value changes (`font-variant-numeric:
  tabular-nums`); keep the unit visible (`−6.0 dB`, `120.00`, `35 %`).
- Off is neutral grey; only active things get colour.
- One colour per role. Never use red as decoration.
- Focus is always visible. Do not remove an outline without a replacement.
- Truncate long names with ellipsis; never shrink the font to fit.

## Interaction

- Value controls: vertical drag, Shift for fine, double-click to reset or type,
  wheel for a step, arrow keys for accessibility. Knobs are `role="slider"`
  with `aria-valuetext` and PageUp/PageDown/Home/End; icon-only controls carry
  an explicit label.
- Switches are native `<button type="button" role="switch">` elements with
  `aria-checked`; Enter and Space work without a custom key handler.
- Browser tabs are a `tablist` with roving `tabindex`, `aria-selected`,
  `aria-controls` and arrow/Home/End keys.
- Modal sheets set the app `inert`, trap Tab, close on Escape and restore focus
  to the opener. A closed mobile drawer is `inert` and `aria-hidden`.
- A list re-render keeps the focused node; global shortcuts read `event.code`
  so they work on non-QWERTY layouts.
- Pointer Events, not HTML5 drag and drop, for in-panel moves.
- Do not fire shortcuts while an input has focus.
- Show a visible pending or disabled state instead of silently ignoring input.

## De-duplication

The device chain, session board, mixer and inspector each own one job. Do not
repeat the chain inside the mixer, the band readout inside the header, or a
scene launcher inside another panel. The browser keeps its own Lights, Groups,
Scenes and Colors tools; they are navigation, not a second device view.

## Performance

- Mount a list only when its structural signature changes; update values in
  place.
- Write only on change. Use `setText`, `setVar`, `setAttr` and `setColor`
  instead of unconditional `textContent`, `style`, `setAttribute` or `dataset`
  assignments. Guard `classList` and `checked`/`value` writes too when the
  value can repeat.
- A settled idle poll must produce **zero DOM mutations**; only live perf
  figures may change, and only when their numbers do. Measure with a
  `MutationObserver` over at least five seconds before calling it done.
- Canvas redraws on data or resize, never in a continuous
  `requestAnimationFrame` loop.
- Skip drawing while `document.hidden`.
- Keep node identity across polls so faders, knobs and bands do not flicker.

## Before calling it done

```bash
python3 -m unittest discover -s tests -q
python3 -m py_compile mpv_ambilight.py webui.py
lua5.4 -e 'assert(loadfile("lua/wiz_ambilight.lua"))'
node --check web/app.js
git diff --check
```

Then inspect the panel at desktop and mobile widths, re-measure idle DOM churn,
and retake `docs/gui.png` if the layout changed. Ask before touching a real
config or real bulbs; use `--demo` for interaction checks.
