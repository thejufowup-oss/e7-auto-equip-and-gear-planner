# Design notes

Short rules for how the planner looks, so later changes stay consistent. The styles live in one `<style>` block at the
top of `app/E7 Gear Planner.html`; the values below are the tokens defined there.

## Direction

A dense desktop tool for people comparing numbers, in the spirit of the Fribbels optimizer: flat panels, tight
spacing, tables first. Nothing decorative. If an element does not help someone read a stat, pick a piece or start an
action, it does not belong.

## Colour

| Token | Dark | Light | Used for |
|---|---|---|---|
| `--base` | `#1c1d20` | `#eef1f6` | page background |
| `--rail` | `#17181a` | `#ffffff` | top bar |
| `--panel` | `#232428` | `#ffffff` | panels, dialogs |
| `--raised` | `#2d2f34` | `#f2f4f9` | buttons, chips |
| `--well` | `#18191c` | `#f6f7fb` | inputs and inset areas (darker than their panel) |
| `--line`, `--line2` | `#34363c`, `#474a52` | `#dde2ec`, `#c3cbdb` | borders, stronger borders |
| `--text`, `--muted`, `--faint` | `#e6e7ea`, `#a8abb3`, `#7b7e87` | `#1a1f33`, `#4f5873`, `#737c95` | three text levels |
| `--acc` | `#4a90e8` | `#1668dc` | the one accent: primary action, selection, focus |
| `--good`, `--warn`, `--bad` | green, amber, red | | status only |

- Dark mode is charcoal: neutral greys with no blue tint, so the blue accent and the status colours stand out.
- One accent. It marks the primary action on a screen (Start), the current tab or row, and keyboard focus.
- Element colours (`--fire`, `--ice`, `--earth`, `--light`, `--dark`, `--aether`) colour a character's portrait ring
  and the element icons. They never restyle the interface.
- No gradients, glows, blur or coloured shadows, anywhere in the interface.

## Depth

Borders only. A panel is a solid fill with a 1px `--line` border; there are no drop shadows on panels or buttons.
Dialogs and pop-ups keep one plain dark shadow so they separate from the page.

## Shape and spacing

- Radius: `--r-s` 3px (inputs, buttons), `--r-m` 4px (chips, tiles), `--r-l` 6px (panels, dialogs). Only portraits
  and status dots are round.
- Control height `--ctl` 30px. Base text 14px; tables 13px.
- Spacing in steps of 4px. Panels use 12 to 16px padding; related controls sit 4 to 8px apart.

## Type

Three system fonts, following Fribbels: Arial for the interface, Segoe UI in table cells, and Calibri on table
headings. No font files are loaded for the interface. Tabular figures everywhere so numbers line up. Hierarchy comes from weight and the three
text colours before size: values 600 in `--text`, labels in `--muted`, notes in `--faint`.

## States and content

- Every control has hover, pressed, disabled and a visible `:focus-visible` outline in `--acc`.
- Long names clamp to two lines or truncate with the full text in a tooltip; numbers never truncate.
- The layout holds from 910px wide: the stat strip and priority boxes wrap, and the tab row drops under the top bar.
- Motion is limited to short colour and border transitions, and is off under `prefers-reduced-motion`.

## Wording

Plain sentences, sentence case, numerals for counts. A message that reports a problem says what to do next.
