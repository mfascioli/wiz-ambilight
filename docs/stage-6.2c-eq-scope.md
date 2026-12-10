# Stage 6.2c — EQ GLOBAL/GROUP scope (design closure)

Status: **approved design, not yet implemented.** Baseline
`36eaa36a525345ca822d74ab00223095dbacb4f5` ("feat: add per-group EQ
processing"). Stages 6.1 (per-group Dynamics) and 6.2b (backend per-group
EQ gains) are implemented and published; this document closes the design
for the EQ panel scope (6.2c) before any of it is coded.

Throughout, **[existing]** marks behavior that already ships,
**[approved]** marks the agreed 6.2c design, and **[future]** marks
behavior that will only exist once 6.2c lands. Nothing below marked
approved/future is implemented yet.

## 1. Architecture (unchanged)

- **[existing]** Tier P: one shared Lua analyser bank in mpv; filter
  geometry (frequency, type, slope, Q, count) is global. Per-group EQ is
  a Python transform over the shared measurements, installed with the
  Dynamics generation immediately before each valid `reaction.update()`
  and applied from the next processed frame.
- **[existing]** The six DAW modules and the Mix Bus semantics are
  unchanged: `00 Source → 01 EQ → 02 Dynamics → 03 Mapper → 04 Group bus
  → 05 Color Shaper`; track → group trim/tint → master after the reaction
  stage.
- **[approved]** 6.2c adds no module, no new shell and no second chain.
  The 01 EQ module gains the same kind of scope selector Dynamics got in
  6.1. No per-group Lua filter bank is ever created.

## 2. Schema recap (Stages 6.2a/6.2b, consolidated)

There is no separate 6.2a schema document; this section is now the
consolidated record. All of it is **[existing]**:

- `groups[name].eq` is optional. Absent or `null` inherits the live
  global gain curve. A present object must be **complete**:
  `{scale, gains}` with `scale` in 0–200; anything else rejects the
  whole mix document (all-or-nothing, same policy as `dyn`).
- `gains` maps **canonical band keys** to absolute replacement gains
  (−18…+18 dB). The key is `band_key(band)` in `mpv_ambilight.py`:
  `f<freq>|<type>|<slope>|<q>` built from normalized values with
  fixed two-decimal frequency/Q. Identity is geometric, never
  positional; two bands with identical geometry intentionally share
  one key (and therefore one group gain).
- `gains` may be **sparse by design**: a band without an entry uses
  the current global gain, multiplied by the group's scale. Resolution
  per band is `g_effective = g_base × scale/100`, where `g_base` is the
  group gain when an entry exists and the global gain otherwise. API
  thrust stays a global offset and never keys on a group's Dynamics.
- Keys are validated for canonical *syntax* without reference to the
  current plan: malformed keys reject the document; structurally valid
  orphans (left by a global geometry edit) are preserved verbatim by
  the backend **[existing]**. Panel-side pruning on group save is
  **[approved]/[future]** (§4.5), not existing behavior.
- `eq_on` (EQ power) is global: with EQ bypassed, group gains/scale
  have no effect, matching the flat `anull` graph.
- One inherited path stays global by design (documented in
  `development.md`): a lamp with no assigned band follows the global
  overall level, so its brightness does not take the group curve even
  though its dominant colour band does. Reconstructing a per-group
  overall is out of scope.
- Older versions that do not know `groups[name].eq` drop it when they
  rewrite `mix.json`; override preservation across a downgrade is not
  guaranteed.

Two different gains must not be conflated (**[existing]** backend
behavior): the **Python per-band gain offset** is effective and editable
for every enabled band of every current type (`EQ_GAIN_TYPES` includes
bell, bandpass, highpass, lowpass, notch and flat) — that is the gain
the panel edits, in GLOBAL and GROUP scope alike. The **Lua
filter-internal gain parameter** does not exist for cut/notch/flat
shapes: those Lua filters shape by frequency/Q/slope only, so for them
any audible difference from the band gain comes solely from the Python
offset. The UI may therefore let users edit the Python band gain on
such bands, but must not represent it as an internal Lua filter
parameter. Group gain editing is fully effective on them through the
Python offset. No DSP redesign is part of 6.2c.

## 3. Scope model

**[approved]** Everything in §§3–7 below is approved future behavior
for Stage 6.2c; §2 is the only section describing existing behavior.

- **GLOBAL** edits the existing shared EQ configuration through the
  current path (`/api/config`, sync restart semantics unchanged).
- **GROUP** edits only, for the selected group:
  - per-band gain overrides (sparse, §4);
  - the group EQ scale.
- The following stay global and are **unavailable for editing in GROUP
  scope**: EQ power, filter geometry (frequency, Q, type, slope), band
  count/topology, detection (`eqDetect`), adaptive Q, Solo, band→lamp
  assignments, and A/B memories.
- The canvas always displays the **effective curve for the selected
  scope**: the shared geometry with the scope's gains and scale
  applied. There is no ghost global curve drawn behind a group curve
  in GROUP scope. GLOBAL scope draws the global curve exactly as
  today.
- The band **gain control edits the stored base gain** of the selected
  band; the canvas shows the **effective result after scale**. The two
  differ whenever the effective scale is not 100 %, and the UI copy
  must keep that distinction legible (value readouts show the base
  gain; the curve is the effective one).

## 4. Sparse gain inheritance (binding policy)

**[approved]** This section overrides any earlier “materialize the
complete gains map on first edit” idea.

1. The outer group object is always saved complete: `{scale, gains}`.
2. On first materialization, `scale` starts at the currently effective
   global scale, so nothing visually jumps.
3. `gains` starts **empty of implicit entries**: it contains only
   explicit group overrides. Materializing every band is forbidden —
   untouched bands must keep inheriting live global gain changes.
4. Editing a band adds or updates only that band's key. Editing scale
   never materializes band entries.
5. On every group save, the payload's keys are derived from the
   **normalized snapshot plan** (the plan the server last normalized
   and returned), never from mutable working-copy geometry. Entries
   whose keys are no longer in that plan are pruned at that moment —
   and only then.
6. A global-only save never prunes, rewrites or otherwise touches any
   group's stored override, orphans included.
7. Bands without an explicit entry therefore keep following global
   gain edits indefinitely (test S34).

## 5. Selection synchronization (R7)

**[approved]**

All selected-group assignment paths go through one centralized setter
(or an equivalent funnel), covering every path the audit found:

| Path | Location |
|---|---|
| Snapshot clears a vanished selection | `applySnapshot` |
| Initial fallback to the first group | `renderGroupBus` |
| Browser group-row click | group list handler |
| Group-card click | group list handler |

The setter must, atomically from the UI's perspective:

- update `selectedGroup`;
- immediately resynchronize the EQ working copy for the new effective
  group (geometry from the snapshot plan; gains/scale effective per
  scope) and refresh the scope UI;
- end or cancel any active EQ editing gesture (drag/knob) so a drag in
  progress on the previous group can never land on the new one.

No rendering side effects and no recursion: the funnel must not call
render functions that re-enter selection. `renderGroupBus`'s current
fallback assignment is folded into the setter rather than remaining a
second, render-time mutation site. Captured pending saves (below) are
**not** cancelled by a selection change — they keep their captured
target; only the working copy resyncs.

## 6. EQ save lifecycle

**[approved]** A dedicated EQ pending slot, independent of the Dynamics
slot, with the same semantics 6.1 established:

- Immutable capture at schedule time: scope, group name (GROUP), and
  the complete payload values. The eventual write goes exactly there,
  regardless of later selection/scope changes.
- Same target: coalesce into one debounce. Different target: flush the
  captured write first, then schedule the new one.
- Cancellation is target-scoped (a GROUP cancel never touches GLOBAL
  or another group, and vice versa).
- High-level ordering is guaranteed by the existing serialized
  `action()` queue on the client and the panel lock around
  `update_mix` on the server. No second queue or lock is introduced.
- **Global-geometry ordering:** a group save must never be built from
  a stale plan. If a global geometry save is pending or in flight,
  the group payload is built only after it resolves, from the
  resulting normalized snapshot plan. Band keys always come from that
  plan (see §4.5), never from mutable working-copy geometry.
- Failed requests never poison the queue and never silently discard a
  captured edit: the existing cancel/restore rules below apply.

## 7. Rename, delete and external disappearance

**[approved]** The EQ pending slot joins the existing group lifecycle
exactly as Dynamics does:

| Event | Pending EQ save for that group |
|---|---|
| Rename success | Retargeted to the new name, resumed |
| Rename failure | Reconciled against a fresh snapshot, then restored |
| Delete success | Discarded |
| Delete failure | Reconciled, then restored |
| Group vanishes externally (another client) | Cancelled if still pending; if already in flight, reconciled against server state |

No delayed write may resurrect a renamed-away or deleted group; the
server's unknown-group rejection is the backstop, the UI lifecycle is
the mechanism. GLOBAL and unrelated groups' pending saves are never
cancelled by these operations.

**Scope fallback on external disappearance [approved]:** if the
vanished group is the selected one and EQ scope is GROUP, scope returns
to GLOBAL immediately and only that group's pending EQ save is
cancelled (GLOBAL and other groups' pendings survive). If
`renderGroupBus` later selects a fallback group, EQ stays in GLOBAL —
external deletion never silently moves the user into editing a
different group.

## 8. Test matrix

| ID | Scenario |
|---|---|
| S23 | GROUP save changes only the selected group's EQ override |
| S24 | Group without an override displays inherited effective values; first edit materializes `{scale: global, gains: {edited band only}}` |
| S25 | Orphan pruning happens only on the affected group's save; global saves never prune |
| S26a | Selecting group B immediately resynchronizes the visible EQ working copy to B (6.2c.1–6.2c.2) |
| S26b | Pending edit for A, select B before expiry: the captured save still writes to A (6.2c.3) |
| S27 | GLOBAL↔GROUP target changes preserve both writes in order |
| S28 | Rename/delete success, failure and ambiguous reconciliation (mirror of the 6.1 scenarios) |
| S29 | Geometry/global-only controls (freq, Q, type, slope, count, power, detect, adaptive, solo, assignments, A/B) are inert in GROUP |
| S30 | Concurrent/delayed GLOBAL+GROUP writes serialize; rejected request does not poison the queue; final persisted state correct |
| S31 | External deletion of the selected group: EQ scope returns to GLOBAL, only its pending EQ save is cancelled, and a later fallback selection does not re-enter GROUP |
| S32 | Initial-render fallback selects a group and synchronizes EQ immediately |
| S33 | Global band additions/removals: new bands inherit global gain × group scale; removed bands' gains become orphans until the next group save |
| S34 | Sparse override: a group with one explicit gain keeps inheriting later global gain changes on all other bands; scale edits materialize no band entries |

Backend behavior is already covered by the 6.2b tests; 6.2c tests are
UI/persistence behavior (Node harness over the extracted production
blocks, following the 6.1 precedent) plus the server-side concurrency
and unknown-group cases.

## 9. Staged implementation plan

| Stage | Deliverable | Acceptance |
|---|---|---|
| 6.2c.1 | Scope state, centralized selection funnel, header selector; GROUP editing controls stay **disabled** until sync and persistence exist | S32, S26a (funnel half) |
| 6.2c.2 | Scoped effective working-copy derivation; immediate gain/scale synchronization on selection changes; canvas renders the effective curve | S24, S26a, S33 (display half) |
| 6.2c.3 | Captured EQ persistence over `action()` | S26b, S27, S30 |
| 6.2c.4 | GROUP gain/scale editing enabled, sparse overrides, orphan pruning on group save | S23, S25, S29, S34 |
| 6.2c.5 | Rename/delete/external-disappearance lifecycle | S28, S31 |
| 6.2c.6 | Regression pass, visual QA, documentation closure | Full suite green; `docs/gui.png` retake stays a separate task |

Each stage lands with its tests; no stage changes the engine, the Lua
analyser, or the six-module layout. During 6.2c.1 GROUP editing
controls remain disabled — enabling them against a global-only or stale
working copy would write the wrong group's values — and 6.2c.1 must
not touch persistence behavior beyond what the funnel requires.

## 10. Explicit non-goals

Per-group Lua filter banks or geometry; per-group assignments/solo;
redesigning filter DSP for cut/notch/flat; record automation; the
global preset library; `docs/gui.png` updates (separate visual-docs
task); any change to Mix Bus semantics.

## 11. Closure

Stages 6.2c.1–6.2c.5 landed as specified above: scope selector and
centralized selection, scoped effective derivation, captured EQ
persistence over `action()`, sparse GROUP gain/scale editing with
orphan pruning on group saves, and the rename/delete/external
disappearance lifecycle mirroring Dynamics. Stage 6.2c.6 closes with
full regression, the S23–S34 matrix covered by tests, visual QA of
the GROUP state (live controls at full opacity, inert controls
disabled), and documentation updated to the landed behavior. This
document remains the approved design record for the stage.
