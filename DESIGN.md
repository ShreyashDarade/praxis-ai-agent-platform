# Praxis design system

The console and the launch page share these tokens. They live in code at
`frontend/src/styles/tokens.css`; pages use the names, never raw values.

**Direction.** Editorial and quiet, in the manner of a model-launch page: a
near-monochrome palette, black pill actions, one large split wordmark
(product name + edition) and generous whitespace. Colour is reserved for
state (live, waiting, failed), so an operator's eye goes to what needs them.
This direction comes from the brief's reference (OpenAI's launch pages), not
from a library of compared sites.

## Colour

| Token | Light | Dark | Role |
|---|---|---|---|
| `--bg` | `#FFFFFF` | `#0B0B0A` | page background |
| `--surface` | `#F6F5F2` | `#151513` | cards, rails, inputs at rest |
| `--surface-2` | `#EFEEEA` | `#1D1D1A` | hover rows, selected nav, code blocks |
| `--line` | `#E4E3DE` | `#2A2A26` | borders, dividers |
| `--ink` | `#0D0D0C` | `#F2F1EC` | text, primary buttons |
| `--ink-2` | `#45443F` | `#B8B6AE` | secondary text |
| `--ink-3` | `#76756E` | `#8C8A82` | captions, placeholders, meta (≥4.5:1 on `--bg`) |
| `--accent` | `#0B6E5F` | `#41C7B0` | live state, focus ring, links in running text |
| `--accent-soft` | `#E3F2EF` | `#12302B` | live badges, selected chips |
| `--ok` | `#1A7F37` | `#4AC26B` | completed, healthy |
| `--warn` | `#8A5A00` | `#E3B341` | awaiting approval or input |
| `--bad` | `#C2242F` | `#FF7B72` | failed, denied, destructive actions |

Rules: text on `--bg` and `--surface` meets 4.5:1; status colour never carries
meaning alone (a word or icon goes with it); no gradients on text, no violet.

## Typography

| Token | Value | Use |
|---|---|---|
| `--font-sans` | Inter (variable) | all UI text |
| `--font-display` | Instrument Serif | the edition half of the wordmark and page titles' accent word |
| `--font-mono` | JetBrains Mono | IDs, code, SQL, JSON, logs |

Scale (size / line height): `12/16` meta · `14/20` dense UI · `16/24` body ·
`18/28` lead · `22/28` h3 · `28/34` h2 · `40/44` h1 · `clamp(64px, 11vw, 168px)/0.9`
wordmark. Weights 400, 500, 600. Body text 16px; long text capped at 68ch.

**The wordmark** is two spans in one `h1` with an `aria-label`: the product name
set in Inter 600 with tight tracking (−0.04em), the edition set in Instrument
Serif italic 400 at the same size. Used once per screen at most.

## Spacing and layout

4-px base: `4 8 12 16 24 32 48 64 96 128`. Console: a 248-px left rail, content
max 1200px with 32px gutters (16px under 768px). Launch page: content width
1200px, sections at least one screen tall, equal left and right edges.

## Shape and depth

Radius: `--r-sm 6px` (inputs, chips), `--r-md 12px` (cards, panels),
`--r-pill 999px` (buttons, badges). One shadow, `--shadow-pop`, for menus,
dialogs and toasts only; cards are flat with a 1px line.

## Components

- **Button**: primary = ink pill with `--bg` text; secondary = 1px line pill;
  quiet = text only; danger = `--bad` text, pill on confirm. Hover steps the
  background one shade, press scales to 0.98, focus shows a 2px `--accent`
  ring offset 2px, disabled at 40% opacity with no pointer events. Labels are
  a verb and an object ("Run task", "Issue key").
- **Input / textarea / select**: `--surface` fill, 1px `--line`, 6px radius,
  44px tall, a visible label above, the error in `--bad` under the field.
- **Card**: flat `--bg`, 1px `--line`, 12px radius, 24px padding; a linked card
  lifts 2px on hover.
- **Status badge**: pill, 12px text, icon + word; colour from the state table.
- **Table**: 14px rows, 44px tall, sticky header, row hover `--surface-2`.
- **Navigation**: left rail grouped by job (Run, Know, Build, Govern,
  Operate); the active item is `--surface-2` with an ink bar.
- **Toast**: bottom right, `--shadow-pop`, auto-dismiss 5s, pause on hover.
- **Code / JSON view**: `--font-mono` 13px on `--surface-2`, copy button.

## Imagery and icons

One icon set: Lucide, 1.5px stroke, 16px in UI and 20px in the rail. No
illustrations or stock photography in the console; the launch page shows the
real console UI rendered live. No emoji as icons.

## Motion

120ms for hover and press, 200ms for panels and dialogs, `ease-out`. Live
states pulse once per 2s. Everything rests under `prefers-reduced-motion`.
