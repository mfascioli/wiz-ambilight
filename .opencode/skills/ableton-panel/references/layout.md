# Layout reference

Current target for `web/index.html` and `web/style.css`.

## Wireframe

```
┌──────────────────────────────────────────────────────────────────────┐
│ TRANSPORT 52                                                         │
├──────────┬───────────────────────────────────────────────────────────┤
│ BROWSER  │ SESSION                                                   │
│ 248      │ scenes × groups × tracks                                  │
│          │ fills the height                                          │
├──────────┴───────────────────────────────────────────────────────────┤
│ DEVICE CHAIN 220 · nav 18 · horizontal · scroll if needed             │
│ 00 SOURCE │ 01 EQ │ 02 DYNAMICS │ 03 MAPPER │ 04 GROUP │ 05 SHAPER   │
├──────────────────────────────────────────────────────────────────────┤
│ MIXER 192                                                            │
├──────────────────────────────────────────────────────────────────────┤
│ STATUS 24                                                            │
└──────────────────────────────────────────────────────────────────────┘
```

## DOM order

```html
<header class="transport">…</header>
<div class="workspace">
  <aside class="browser panel">…</aside>
  <main class="center"><section class="session panel">…</section></main>
</div>
<section class="chain">
  <div class="chain-nav">…</div>
  <section class="devices">…Source… EQ… Dynamics… Mapper… Group… Shaper…</section>
</section>
<footer class="mixer panel">…</footer>
<footer class="status">…</footer>
```

`.chain` must stay outside `.workspace`: the band spans the full app width and
the session column keeps the whole workspace height. Direct control lives in
the track popover, not in a browser tab and not in a permanent side column.

## Measurements

| Token | Value |
| --- | --- |
| `.app` rows | `52px minmax(0, 1fr) 220px 192px 24px` |
| `.app` rows, ≤1000px tall | `52px minmax(0, 1fr) 220px 172px 24px` |
| `.app` rows, ≤820px tall | `48px minmax(0, 1fr) 218px 150px 22px` |
| `.workspace` columns | `248px minmax(0, 1fr)` |
| Device band | `220px`, nav strip `18px` |
| Mixer | `192px` |
| Status | `24px` |
| Mixer strips | `84px` bulb, `96px` group, master pinned right |
| Device minimums | `300 / 372 / 282 / 200 / 180 / 200px` |
| Gap | `4px` |

The six modules share one height and fit at `1600px`. Source and EQ are the
widest because they carry the look controls and the response graph; Mapper can
scroll its grid internally.

## Responsive

| Width | Behaviour |
| --- | --- |
| `≥1600px` | All six modules visible without scrolling. |
| `<1600px` | The chain scrolls sideways with its navigation strip, never stacks. |
| `≤1320px` | Dynamics and Mapper subtitles hide; jump chips drop their names to `00–05`; the wheel hint hides. |
| `≤1180px` | Workspace becomes one column; browser becomes a fixed `272px` drawer; the chain keeps its horizontal row. |
| `≤720px` | App stacks; transport wraps; the chain stays a horizontal scroller at Source `420px`, EQ `520px`, Dynamics `400px`, Mapper `340px`, Group bus and Color Shaper `300px`; channels narrow to `88px` (`96px` for groups). |

At no breakpoint may the chain become a vertical stack. Ableton's Device View
is a horizontal chain; the small screen keeps that metaphor and scrolls.

## Height

The app fills the viewport (`100dvh`, no page scroll). Below `1000px` of
viewport height the mixer compacts first; below `820px` the status bar and
transport tighten. The session board, browser and device chain keep their own
internal scroll. Do not hide a panel to make the column fit.

## Anti-patterns

- Moving the chain back inside `.center` or into a sidebar.
- Replacing the chain with cards, tabs, or a modal.
- Duplicating EQ, Dynamics or Mapper per track or group.
- A vertical device stack on mobile.
- A permanent inspector column or a second direct-control surface.
- Fixed heights that clip the EQ graph or the band strip.
- A second copy of the chain in the mixer footer.
