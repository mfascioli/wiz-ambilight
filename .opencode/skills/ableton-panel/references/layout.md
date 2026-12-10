# Layout reference

Current target for `web/index.html` and `web/style.css`.

## Wireframe

```
┌──────────────────────────────────────────────────────────────────────┐
│ TOP BAR 56 · brand · sync · Stop/Start · [Now|Rooms|Scenes|Mixer| │
│ Devices] segmented · DEMO/version/Quit                                │
├──────────────────────────────────────────────────────────────────────┤
│ ONE VIEW AT A TIME (100dvh, no page scroll)                           │
│  Now      hero · rooms · scenes · light · devices · mixer summary    │
│  Rooms    browser (Lights/Groups/Devices tabs inside)                │
│  Scenes   session board · scenes × groups × tracks                   │
│  Mixer    channel strips · input analyser · master                   │
│  Devices  rail 00…05 · EQ hero · bottom row · scroll if needed       │
├──────────────────────────────────────────────────────────────────────┤
│ STATUS 28 · global in every view                                      │
└──────────────────────────────────────────────────────────────────────┘
```

## DOM order

```html
<header class="transport">…brand…sync…Stop/Start…
  <div class="shell-tabs" role="tablist">…five tabs…</div>…DEMO/version/Quit…</header>
<main class="views">
  <section class="view" id="view-now" role="tabpanel">…Now summary…</section>
  <section class="view" id="view-rooms" role="tabpanel" hidden>
    <div class="workspace"><aside class="browser panel" id="browser">…</aside></div>
  </section>
  <section class="view" id="view-scenes" role="tabpanel" hidden>
    <main class="center"><section class="session panel">…</section></main>
  </section>
  <section class="view" id="view-devices" role="tabpanel" hidden>
    <section class="chain">
      <div class="chain-nav">…</div>
      <section class="devices">…Source… EQ… Dynamics… Mapper… Group… Shaper…</section>
    </section>
  </section>
  <section class="view" id="view-mixer" role="tabpanel" hidden>
    <footer class="mixer panel">…</footer>
  </section>
</main>
<footer class="status">…</footer>
```

Panels were **moved** into their views with every id intact — nothing is
duplicated or re-mounted on a tab switch, and the status bar stays global.
Direct control lives in the track popover, not in a browser tab and not in
a permanent side column.

## Measurements

| Token | Value |
| --- | --- |
| `.app` rows | `56px minmax(0, 1fr) 28px` |
| `.app` rows, ≤1000px tall | `52px minmax(0, 1fr) 24px` |
| `.app` rows, ≤820px tall | `48px minmax(0, 1fr) 22px` |
| Radii | cards `24px` · panels `12px` · pills/segmented `999px` (hero `32px`) |
| Device band | fills the Devices view, nav strip `18px` |
| Mixer strips | `84px` bulb, `96px` group, master pinned right |
| Device minimums | `300 / 372 / 282 / 200 / 180 / 200px` |
| Gap | `10px` shell, `16px` Now cards, `4px` inside devices |

The six modules share the Devices view height and fit at `1600px`. Source
and EQ are the widest because they carry the look controls and the response
graph; Mapper can scroll its grid internally.

## Responsive

| Width | Behaviour |
| --- | --- |
| `≥1600px` | All six modules visible without scrolling. |
| `<1600px` | The chain scrolls sideways with its navigation strip, never stacks. |
| `≤1320px` | Dynamics and Mapper subtitles hide; jump chips drop their names to `00–05`; the wheel hint hides. |
| `≤1180px` | Top bar scrolls sideways as one row (tabs stay reachable, no wrap of the page); each view scrolls internally; no drawer — Rooms is the narrow navigation. |
| `≤720px` | Top bar keeps one scrolling row; Now cards stack; the chain stays a horizontal scroller at Source `420px`, EQ `520px`, Dynamics `400px`, Mapper `340px`, Group bus and Color Shaper `300px`; channels narrow to `88px` (`96px` for groups). |

At no breakpoint may the chain become a vertical stack. Ableton's Device View
is a horizontal chain; the small screen keeps that metaphor and scrolls.

## Height

The app fills the viewport (`100dvh`, no page scroll). Below `1000px` of
viewport height the top bar and status bar tighten; below `820px` to
`48px`/`22px`. The flexible view row gives up the pixels. Now, the browser,
the session board and the device chain keep their own internal scroll. Do
not hide a panel to make the column fit.

## Anti-patterns

- Moving the chain back inside `.center` or into a sidebar.
- Replacing the chain with cards, tabs, or a modal.
- Duplicating EQ, Dynamics or Mapper per track or group.
- A vertical device stack on mobile.
- A permanent inspector column or a second direct-control surface.
- Fixed heights that clip the EQ graph or the band strip.
- A second copy of the chain in the mixer footer. (The Now device strip is
  a summary of doors to the Devices tab, not a second chain.)
- A drawer overlay for the browser; narrow navigation is the Rooms tab.
- A fifth-row layout: the shell is top bar, views, status bar.
