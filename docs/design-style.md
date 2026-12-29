# Design style

**Sea**, picked by the owner on 29/12/2026 after rounds of previews. Light and dark, following the device. On later UI
work, "keep Sea" is the first option.

- **Feel**: calm paper surfaces, serif headlines, one deep blue for what you can do and one warm brown (gold in the dark)
  for what is good about a price. No category colours, no shadows on cards, no decoration that says nothing.
- **Type**: headlines and the big price in the system serif (New York on Apple devices, else Iowan or Georgia), all other
  text in the system font. No web fonts.
- **Shape**: round buttons, tiles of 22 px, cards of 24 to 28 px. The chosen tile and its card share one surface.
- **Layout**: one column of at most 640 px. Today fits the screen without scrolling, down to 390 by 664; photos are the
  same size for one deal or many.
- **Motion**: springs that follow the finger, can be caught, and carry a flick. With reduced motion things change
  in place.

| Token in `style.css` | Light | Dark | For |
|---|---|---|---|
| `--canvas` | `#e1eaee` | `#0f1416` | the page |
| `--surface`, `--alt` | `#f6f9fb`, `#dfe8ec` | `#1d2428`, `#2b3439` | cards and fields, a chosen row |
| `--text`, `--muted` | `#1a2024`, `#535f65` | `#e4ebee`, `#9dacb4` | text |
| `--line`, `--line2`, `--edge` | `#ccd8dd`, `#9fb1ba`, `#abbcc4` | `#313b40`, `#536269`, `#4b5f69` | rules, bars, button edges |
| `--accent`, `--on-accent` | `#154e6e`, `#f3f8fa` | `#9ccae1`, `#121f25` | links, buttons, the chosen bar |
| `--good` | `#7a4a0b` | `#e0b066` | savings and the usual price |
| `--bad` | `#9a2b2b` | `#f2a39b` | errors and delete |

Before a UI change is done: both themes, text contrast of at least 4.5:1, a 390 px wide phone, tap targets of at least
44 px, a button for every gesture, reduced motion, and the page without scripts.
