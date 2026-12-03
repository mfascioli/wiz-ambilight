# DAW restructure: audit and staged plan

Proposal document for turning the panel from a dashboard into an Ableton-style
light DAW. Stages 0–2 are implemented; the rest is still the staged plan.
[`docs/design.md`](../../design.md) is the current contract and
[`../ableton-restructure/`](../ableton-restructure/) is the earlier mockup.

- Full document with wireframes: [`audit.html`](audit.html) — self-contained,
  no build step.
- Written against `v1.13.0` (`4f3a890`), 2 December 2026.

## View it

```bash
python3 -m http.server 8800
```

Then open <http://127.0.0.1:8800/audit.html>. The wireframes need 1100 px of
width; the figure scrolls horizontally below that.

## What the audit found

The panel already has the Ableton skeleton — transport, browser, session, device
chain, mixer — but three surfaces claim more than the engine does:

| Finding | Evidence |
|---|---|
| The chain is **global**, not per track | One `Reaction`; one `--react-eq`, `--react-eq-bands`, `--react-comp` and `--react` for every bulb. Only the band assignment (`lamp`, `solo`) and the dimming envelope are per bulb. |
| The **mixer does not mix the sync** | Faders go to `/api/control` → `setPilot`; `run_sync` never reads groups, mute or solo. Group mute/solo/on live in `localStorage`. |
| Scenes are snapshots, and the **per-bulb target is broken** | `apply_scene()` understands only `all` and `group:name`; the board emits `data-scene-target="<ip>"`, so a bulb clip applies the whole scene to every light. |
| EQ and Dynamics are **audio-only** | Video reactions never read band levels; `react_eq`/`react_comp` do not run, yet the UI always shows them active. |
| The **Inspector is a second console** | It duplicates Browser, Mixer and the whole Look panel, and takes 300 px from the Session. |

## The proposal

Keep the panel and the backend, remove the Inspector as a second configuration
centre, and add three small backend contracts. The chain becomes
`Source → Global process → Group bus → Per-track shaper → UDP output`, and every
module declares its scope in the header.

1. **`runtime/mix.json`** — a live bus the sync re-reads by mtime (~250 ms).
   Faders, mute/solo, group trim/tint and clips write there; the sync applies it
   at the output with the existing `hue_shift()` and `adjust_color()`. No restart,
   no new threads, no protocol change. Identity by default: if the file is
   missing or corrupt, the sync behaves exactly as today.
2. **`snapshot().tracks`** — a derived track object so the frontend stops
   inventing playback and mix state.
3. **`apply_scene()` as a clip** — accepts a per-bulb target; with the sync
   running it writes `hold` into the bus instead of `setPilot`.

## Stages

| Stage | Deliverable | Acceptance |
|---|---|---|
| 0 · Bus | `mix.json`, mtime read in `run_sync`, `/api/mix`, `snapshot().tracks`, per-IP scene target | Missing file behaves identically; `gain=0.5` halves a lamp with no restart; the per-bulb scene test passes |
| 1 · Shell | Compact transport, status bar, Activity drawer, 3-tab Browser, no Inspector | 1080p without scrolling; focus and shortcuts intact; no duplicated control |
| 2 · Session | Track headers, group buses, clip states, STOP row, capture | A track clip changes one bulb; STOP returns that track to the source |
| 3 · Device View | Chain per selection, SHARED modules, Source absorbs Setup, Color Shaper | EQ/Dynamics disabled in video; the shaper holds a colour while the sync runs |
| 4 · Mixer | Real trim, per-bus M/S, master, meters, INPUT | A fader moves without restarting the sync and survives a refresh |
| 5 · Contract | `design.md`, `test_design.py`, `ableton-reference.md`, README, CHANGELOG | Suite green with rewritten tests; the README no longer mentions the Inspector |

## Open decisions

1. Group processing: trim/tint/M-S bus now, or real EQ/Dynamics per group.
2. Scenes as clips, or keep the direct send the sync overwrites.
3. Remove the Inspector, or keep a read-only strip.
4. Shaper scope: hue/sat/level/hold, or temperature as well (it collides with RGB
   in the same `setPilot`).
5. Show shared modules dimmed in each track chain, or as a separate GLOBAL track.

## Deliberately out of scope

Per-track EQ/Dynamics (the singleton `Reaction` is the model), per-group DSP
(stage 6 at the earliest), adding or reordering devices, recording clips or
automation, and a preset library. The document explains each with its reason.
