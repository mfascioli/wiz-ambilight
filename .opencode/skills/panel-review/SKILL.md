---
name: Panel Review
description: Review the Wiz Ambilight panel for accessibility, visual hierarchy, responsive behaviour, CSP safety and idle performance. Use after a UI change, before a screenshot or release, or when asked to audit the panel.
metadata:
  author: wiz-ambilight
---

# Panel review

Review the changed files, not the whole repository by default. Read
`docs/design.md` and `tests/test_design.py` first; they define the intent.

## Workflow

1. Read the diff and the affected markup, styles and render functions.
2. Check the panel against the rules below.
3. Report findings as `path:line — severity — problem → correction`.
4. Fix only what the user asked for; list the rest.

Severity: **critical** (breaks the model or the task), **important** (degrades
the feel), **polish**.

## Accessibility

- Icon-only buttons have `aria-label`.
- Every input has a `<label>` or `aria-label`.
- Sliders and knobs expose `role="slider"`, `aria-valuemin/max/now`,
  `aria-valuetext` with units, and respond to arrow keys, Home/End, Page Up/Down
  and double-click reset.
- Read-only grids explain their key in the UI and label each cell.
- Switches expose `role="switch"` and `aria-checked` and are native buttons.
- Browser tabs follow the tablist pattern: roving `tabindex`, `aria-selected`,
  `aria-controls`, and arrow/Home/End keys.
- Dialogs trap Tab, set the background `inert`, close on Escape and restore the
  opener; a closed drawer is `inert` and `aria-hidden`.
- List re-renders preserve focus; shortcuts read `event.code`, not `event.key`.
- Focus is always visible; `outline: none` is allowed only with a replacement.
- Actions are `<button>`; navigation is `<a>`; no clickable `<div>`.
- Async status and errors use `aria-live="polite"`.
- Colour is never the only signal; pair it with text, shape or position.
- Contrast: text ≥ 4.5:1, controls and borders ≥ 3:1.
- `prefers-reduced-motion` is respected.

## Visual

- Flat surfaces, 1 px hairlines, radius ≤ 2 px, no elevation shadows.
- Rows 16–22 px; 4 px alignment; no decorative whitespace.
- Amber only for values; teal only for the live path; red only for danger.
- Off states are neutral grey, not a dimmed role colour.
- Tabular numbers with units; no font shrinking to fit.
- Long names truncate with ellipsis.

## Layout

- Stable zones: transport, workspace, device chain, mixer and status.
- The chain is horizontal at every width; it scrolls instead of stacking.
- No horizontal overflow outside an intentional scroller.
- No duplicated chain, band readout or scene launcher.
- Test at 1920×1080, 1600×900, 1440×1000, 1180×900, 900×900 and 390×844. At
  desktop the page itself must not scroll; only the named panel lists and the
  device chain may.

## Performance

- Lists mount only when their structural signature changes.
- Values update in place; node identity survives polls.
- All poll-time writes are change-guarded; a settled idle poll produces zero
  DOM mutations over five seconds (live perf figures may change when their
  numbers do).
- Canvas draws on data or resize, not every frame; skip when hidden.
- No `setTimeout` loop for rendering; no layout thrashing.
- No new dependency, no build step, no external asset.

## Security and CSP

- No inline `style=` or `<script>` in `web/index.html`.
- No `unsafe-inline`; keep `style-src 'self'` and `script-src 'self'`.
- No `http://` or `https://` asset URLs in the panel.
- No `innerHTML` with unescaped user or bulb data.

## Output

```
Result: ready | with reservations | do not ship
Critical: 1) path:line — problem → correction
Important: …
Polish: …
[A] measurements to calibrate: …
```

Keep it short. A finding without a concrete correction is noise.
