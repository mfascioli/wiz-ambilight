# Review checklist

Condensed from the project contract and from public UI guidance. It is a
checklist, not a copy of those guides.

## Structure

- [ ] Transport, workspace, device chain, mixer and status are stable zones.
- [ ] The chain is one horizontal row at every width.
- [ ] The desktop shell fits 1920×1080 without page scroll; only the browser,
      session board and device chain scroll internally.
- [ ] From 1600 px the six modules fit without scrolling; below that the chain
      scrolls sideways with its navigation strip.
- [ ] Session fills the centre; the chain is not inside it.
- [ ] Direct control lives in the track popover, not in a browser tab, a
      permanent inspector or a second strip; the browser keeps three tabs.
- [ ] No panel repeats another panel's job.
- [ ] The selected band drives the EQ readout; the selected group and track
      drive the Group bus and Color Shaper.

## Visual

- [ ] Every colour comes from a token.
- [ ] Amber = value, teal = live path, red = danger.
- [ ] Off states are neutral.
- [ ] Hairlines, radius ≤ 2 px, no elevation.
- [ ] Rows 16–22 px, 4 px alignment.
- [ ] Tabular numbers with units.
- [ ] Text over a coloured surface has ≥ 4.5:1 contrast.
- [ ] Long names truncate, not shrink.

## Interaction

- [ ] Value controls drag vertically, fine with Shift, reset on double-click,
      accept the keyboard.
- [ ] Knobs expose `role="slider"`, `aria-valuetext`, arrows, PageUp/PageDown
      and Home/End.
- [ ] Destructive actions confirm; frequent actions do not open modals.
- [ ] Focus is visible and follows a logical order.
- [ ] Shortcuts ignore focused inputs.
- [ ] Disabled and pending states are visible.

## Accessibility

- [ ] Icon buttons have labels.
- [ ] Inputs have labels.
- [ ] Sliders, switches and dialogs have the right roles and values.
- [ ] Read-only grids explain their key and label their cells.
- [ ] Status changes are announced with `aria-live`.
- [ ] Colour is never the only signal.
- [ ] `prefers-reduced-motion` is respected.

## Performance

- [ ] Lists use a structural signature.
- [ ] Values update in place.
- [ ] No unconditional `textContent`, `style`, `setAttribute` or `dataset`
      writes on a poll.
- [ ] A settled idle poll produces zero mutations over five seconds (live perf
      figures may change when their numbers do).
- [ ] Canvas redraws on data or resize.
- [ ] Hidden tabs do not draw.
- [ ] No continuous animation loop.

## Security

- [ ] No inline styles or scripts.
- [ ] CSP stays strict.
- [ ] No remote assets.
- [ ] User and bulb strings are escaped before `innerHTML`.

## Sources

- Anthropic, `frontend-design` (Apache-2.0): subject-grounded design,
  distinctive point of view, typography and layout as identity.
- Vercel Labs, `web-design-guidelines` (pinned snapshot): labels, focus,
  keyboard handlers, semantic HTML, contrast, reduced motion.
- Uizze, `uizze-ui` / `anti-ui-slop` (MIT / Apache-2.0): inspect the existing
  product first, preserve working behaviour, cover empty/loading/error states,
  run a finish gate.
- Ableton Live 12 UI notes, `docs/design/ableton-reference.md`: stable zones,
  horizontal Device View, flat hardware-like surfaces, colour with meaning.
