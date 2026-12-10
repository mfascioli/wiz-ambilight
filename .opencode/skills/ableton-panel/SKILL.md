---
name: Ableton Panel
description: Design, build, review, or restyle the Wiz Ambilight web panel with its Ableton-inspired control-surface language. Use for any change to web/index.html, web/style.css, web/app.js, the device chain, mixer, session board, track popover, tokens, layout, or panel copy.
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
  the live signal path, Apple-mockup surfaces (page `#08080A`, frost fills
  `rgba(255,255,255,.065)`, borders `.09`, text `#F5F5F7`, muted `#A8A8AD`),
  Inter Variable type, graded radii (cards `24px`, panels `12px`,
  pills/segmented `999px`), focus `#64D2FF` at 3px, and subtle shadows on
  cards only — never blur over large areas.
- The chain is fixed: **00 Source → 01 EQ → 02 Dynamics → 03 Mapper → 04 Group
  bus → 05 Color Shaper**. There is one global instance of each module; do not
  clone EQ, Dynamics or Mapper per track or group. EQ and Dynamics are
  audio-only and bypassable, Mapper is read-only, and the Group bus and Color
  Shaper follow the selected group or track.
- One screen behind five tabs — Now, Rooms, Scenes, Mixer, Devices — under a
  pill top bar, with the status bar global in every view. Panels were
  **moved** into their views with all ids intact; switching tabs never
  re-mounts anything. Now is a summary over real state only (hero state,
  rooms, scenes per group, Brightness/Vibrance bound to the Source fields,
  device and mixer strips as doors to their tabs) — never invent a control
  with no real field behind it.

## Layout

Three rows in `.app`: top bar, views, status bar.

| Row | Height | Content |
| --- | --- | --- |
| Top bar | `56px` | brand, sync state, Stop/Start, segmented `Now/Rooms/Scenes/Mixer/Devices` tablist, media name, DEMO/version/Quit |
| Views | `minmax(0, 1fr)` | five full-screen tab panels, only the active one visible |
| Status | `28px` | run state, rates, live UDP/CPU/RAM, Activity and Log (global) |

Rooms holds the browser (its own Lights/Groups/Devices tabs), Scenes the
session board, Devices the chain — a navigation strip over Source, EQ,
Dynamics, Mapper, Group bus and Color Shaper in one horizontal band — and
Mixer the channel strips, input analyser and master. Direct control lives
in the track popover, opened from the `⋯` button in the browser, the
Session board or a hardware row.

The shell fills a **1920×1080** display edge to edge: `100dvh`, no centred
cap, and `body` does not scroll at desktop. Each view scrolls internally
(Now, browser body, session board, the chain sideways). All six modules
fit at `1600px` in the Devices view; below that the band scrolls
horizontally and never stacks. Below `1000px` of viewport height the top
bar and status bar tighten (`52px`/`24px`); below `820px` to
`48px`/`22px`. At `≤1320px` the Dynamics and Mapper subtitles hide, the
jump chips drop their names to `00–05` and the wheel hint hides.

At `≤1180px` the top bar scrolls sideways as one row and each view
scrolls internally — there is no drawer; narrow navigation is the Rooms
tab. At `≤720px` the chain stays horizontal: Source `420px`, EQ `520px`,
Dynamics `400px`, Mapper `340px`, Group bus and Color Shaper `300px`,
swipe to scroll.

See `references/layout.md` for the wireframe and measurements.

## Devices

Each device is a title bar plus a body:

- Title bar: power lamp, `00`–`05`, name, scope, bypass tag, device tools.
- Body: compact, flat, no cards inside cards.
- Bypassed: dim the body, show `BYPASSED`, hide the subtitle so the tag fits,
  and keep the settings and the slot.
- Mapper is read-only: static power lamp and `READ ONLY` tag.

Source: the global look. Media path, reaction and strength, profile hint,
`Color mode` and palette, capture preset, style, brightness, vibrance,
`Auto Lux`, `White LEDs`, `Dry Run`, Lua status and `Install Lua`. Layout,
reaction profile and target, sampling and the Auto Lux target live in the
`Setup` sheet.

EQ: knob rail (`FREQ`, `GAIN`, `Q`), response canvas with numbered draggable
nodes, one fader per band, a compact `BAND` readout, and a global rail
(Adapt Q, Solo, Scale). Audio-only: dim it and tag `AUDIO ONLY` in Video mode.

Dynamics: scrolling transfer timeline, gate line, four knobs (Gate, Punch,
Rise, Fall), Preset and Auto selects. It is a gate and envelope for the light
drive, not an audio compressor. No ratio/knee/gain-reduction readouts.
Audio-only.

Mapper: band → bulb routing grid, read-only. Its corner cell carries the key
(filled dot = assigned, outline = unused); each cell has a tooltip naming the
band, frequency and bulb.

Group bus: the selected group's trim and tint sliders, member list, mute/solo
and meter. It is a bus, not a second mixer strip.

Color Shaper: the selected track's Follow/Hold mode, Hue, Saturation and Level,
the hold swatch and label, Capture/Release, and the saved palette. It is the
last stage before the lamp.

See `references/devices.md` for gestures and state.

## Visual grammar

- Layered graphite surfaces; subtle shadows on cards only, no blur over
  large areas, no ornamental gradients.
- Separate with a 1 px line and a surface step, not with empty space.
- Shell labels at 12px and up (segmented tabs 13px semibold) on the
  Inter-first stack; device-internal micro-data stays compact but tabular. Rows
  16–22 px in devices, 4 px alignment.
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
- Both tablists (shell views and browser sections) are a full `tablist`
  pattern: roving `tabindex`, `aria-selected`, `aria-controls`, arrow/
  Home/End keys with automatic activation, focus always visible.
- Modal sheets set the app `inert`, trap Tab, close on Escape and restore focus
  to the opener. There is no drawer anymore: narrow navigation is the Rooms
  tab.
- A list re-render keeps the focused node; global shortcuts read `event.code`
  so they work on non-QWERTY layouts.
- Pointer Events, not HTML5 drag and drop, for in-panel moves.
- Do not fire shortcuts while an input has focus.
- Show a visible pending or disabled state instead of silently ignoring input.

## De-duplication

The device chain, session board, mixer and track popover each own one job. Do
not repeat the chain inside the mixer, the band readout inside the header, or a
scene launcher inside another panel. The browser keeps its own Lights, Groups
and Devices tools; they are navigation, not a second device view. Clips live on
the Session board; the popover is the only direct-control surface. Now is a
summary: its sliders write the same Source fields through the same setters,
its room/scene/device/mixer strips reuse the owning views' state and are
doors back to their tabs — never a second control surface.

## Performance

- Mount a list only when its structural signature changes; update values in
  place.
- Write only on change. Use `setText`, `setVar`, `setAttr` and `setColor`
  instead of unconditional `textContent`, `style`, `setAttribute` or `dataset`
  assignments. Guard `classList`, `checked`/`value` and direct
  `title`/`tabIndex`/`hidden`/`disabled` writes too when the value can
  repeat — a settled panel polls constantly, and every unguarded assignment
  is idle DOM churn.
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
