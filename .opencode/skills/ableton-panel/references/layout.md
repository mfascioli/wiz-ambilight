# Layout reference

Current target for `web/index.html` and `web/style.css`.

## Wireframe

```
┌──────────────────────────────────────────────────────────────────────┐
│ TRANSPORT 52                                                         │
├──────────┬────────────────────────────────────────┬──────────────────┤
│ BROWSER  │ SESSION                                │ INSPECTOR        │
│ 248      │ scenes × groups × bulbs                │ 300              │
│          │ fills the centre height                │                  │
├──────────┴────────────────────────────────────────┴──────────────────┤
│ DEVICE CHAIN 220 · horizontal · scroll if needed                     │
│ ┌─ 01 EQ ───────────────┐┌─ 02 DYNAMICS ────────┐┌─ 03 MAPPER ────┐ │
│ │ knobs │ graph │ global ││ scope │ 4 knobs     ││ bands → bulbs  │ │
│ └───────────────────────┘└──────────────────────┘└────────────────┘ │
├──────────────────────────────────────────────────────────────────────┤
│ MANUAL 74 · target · power · colour · white · scene · include        │
├──────────────────────────────────────────────────────────────────────┤
│ MIXER 198                                                            │
└──────────────────────────────────────────────────────────────────────┘
```

## DOM order

```html
<header class="transport">…</header>
<div class="workspace">
  <aside class="browser panel">…</aside>
  <main class="center"><section class="session panel">…</section></main>
  <aside class="inspector">…</aside>
</div>
<div class="devices">…EQ… …Dynamics… …Mapper…</div>
<section class="manual panel" id="manualPanel">…</section>
<footer class="mixer panel">…</footer>
```

`.devices` must stay outside `.center`: the chain spans the full app width and
the session column keeps the whole workspace height. `.manual` is its own row
between the chain and the mixer; direct control never returns to a browser tab.

## Measurements

| Token | Value |
| --- | --- |
| `.app` rows | `52px minmax(0, 1fr) 220px 74px 198px` |
| `.app` rows, ≤1000px tall | `52px minmax(0, 1fr) 196px 66px 176px` |
| `.app` rows, ≤820px tall | `48px minmax(0, 1fr) 190px 56px 132px` |
| `.workspace` columns | `248px minmax(0, 1fr) 300px` (`620px` inspector from 1181px) |
| Device band | `220px` |
| Manual strip | `74px` |
| Mixer | `198px` |
| Mixer strips | `84px` bulb, `96px` group, `96px` master |
| Device title bar | `26px` |
| EQ band readout | `20px` |
| Device columns | `minmax(480px, 1.45fr) minmax(360px, 1.15fr) minmax(280px, 0.9fr)` |
| Gap | `6px` |

The EQ is the widest device because it carries the graph; the Mapper is the
narrowest because its grid can scroll internally.

## Responsive

| Width | Behaviour |
| --- | --- |
| `≥1181px` and `≥740px` tall | Inspector widens to `620px` and becomes a two-column bank: Look full height on the left, Inspector + Activity stacked on the right. Look shows every control with no internal scroll; below `940px` tall its rows pair two per line. |
| `>1180px` | Full three-column workspace, chain in one row. |
| `≤1320px` | Dynamics and Mapper subtitles hide so the header tools fit. |
| `≤1180px` | Browser becomes a fixed drawer; `.center` gets a `240px` session; chain keeps `480/380/320` columns and scrolls. |
| `≤720px` | App stacks; session `200px`; chain becomes a flex row with fixed device widths (`520/400/340`) and horizontal scroll; inspector and mixer stack. |

At no breakpoint may the chain become a vertical stack. Ableton's Device View
is a horizontal chain; the small screen keeps that metaphor and scrolls.

## Height

The app fills the viewport (`100dvh`, no page scroll). On a short desktop
viewport the fixed bands, the Manual strip, inspector rows and Look rows compact
so every zone stays on screen. From `1181×740` up the two-column inspector lets
Look fit at full height; below that gate the inspector stays one column and may
scroll. Do not hide a panel to make the column fit.

## Anti-patterns

- Moving the chain back inside `.center` or into a sidebar.
- Replacing the chain with cards, tabs, or a modal.
- A vertical device stack on mobile.
- Fixed heights that clip the EQ graph or the band strip.
- A second copy of the chain in the mixer footer.
