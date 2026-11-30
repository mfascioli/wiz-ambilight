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
<footer class="mixer panel">…</footer>
```

`.devices` must stay outside `.center`: the chain spans the full app width and
the session column keeps the whole workspace height.

## Measurements

| Token | Value |
| --- | --- |
| `.app` rows | `52px minmax(0, 1fr) 220px 198px` |
| `.workspace` columns | `248px minmax(0, 1fr) 300px` |
| Device band | `220px` |
| Mixer | `198px` |
| Device title bar | `26px` |
| EQ band readout | `20px` |
| Device columns | `minmax(480px, 1.45fr) minmax(360px, 1.15fr) minmax(280px, 0.9fr)` |
| Gap | `6px` |

The EQ is the widest device because it carries the graph; the Mapper is the
narrowest because its grid can scroll internally.

## Responsive

| Width | Behaviour |
| --- | --- |
| `>1180px` | Full three-column workspace, chain in one row. |
| `≤1320px` | Dynamics and Mapper subtitles hide so the header tools fit. |
| `≤1180px` | Browser becomes a fixed drawer; `.center` gets a `240px` session; chain keeps `480/380/320` columns and scrolls. |
| `≤720px` | App stacks; session `200px`; chain becomes a flex row with fixed device widths (`520/400/340`) and horizontal scroll; inspector and mixer stack. |

At no breakpoint may the chain become a vertical stack. Ableton's Device View
is a horizontal chain; the small screen keeps that metaphor and scrolls.

## Height

The app keeps a `960px` minimum height. On a short desktop viewport the
inspector scrolls as one column: the bulb panel keeps its rows, the Look body
scrolls on its own, and the Activity chart stays reachable. Do not hide a
panel to make the column fit.

## Anti-patterns

- Moving the chain back inside `.center` or into a sidebar.
- Replacing the chain with cards, tabs, or a modal.
- A vertical device stack on mobile.
- Fixed heights that clip the EQ graph or the band strip.
- A second copy of the chain in the mixer footer.
