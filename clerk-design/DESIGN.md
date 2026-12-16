# Clerk AI Lab — UI design handoff

Clerk AI Lab turns a Word contract into a redlined Word file. The flow has four screens:
**choose contract type → add documents → review in progress → redline ready (download)**.
The download is the product. There is no in-app redline preview.

## What's in this folder

| File | Use it for |
|---|---|
| `screens/01-choose-contract-type.html` … `04-redline-ready.html` | Pixel reference for each screen. Open in a browser. Layout, copy and spacing are final. |
| `screens/05-missing-states.html` | Empty, drag, uploading, error, slow, failed, no-changes and expired states. |
| `tokens.css` | Colours, fonts, radii, shadow and layout values as CSS variables. |
| `background.css` + `background.html` | The page shell: moving light, grain, the paper card, wordmark and textured buttons. Copy as-is. |
| `tokens.json` | The same tokens as JSON, for Tailwind or any theme config. |

The reference HTML files use inline styles because that's how the design tool exports them. Build real components with classes or tokens. Don't copy the inline styles.

## Look in one line

A black-and-white editorial style. Black page with a slow, soft white-to-coral light behind a white paper card. Everything has film grain. Rows are separated by full-width black rules instead of boxes. Primary buttons are black. **Coral is the only colour.**

## Colour rules

- `--clerk-ink #0a0a0a`: the page, primary buttons, 1px row rules and main text.
- `--clerk-coral #ff7a6b`: **fills only.** Used for done/selected check discs (with a black check), the wordmark bar and "AI Lab", and the CRITICAL tag.
- `--clerk-coral-deep #c9402f`: coral **text** on white. Used for uploaded file names, finished-step timers and error messages. Bright coral is too light for text on white.
- Greys: `#3a3f45` secondary text, `#4f555c` muted text, `#6f747a` outline buttons and empty circles, `#e8e8e6` current-step pill and disabled fill.
- Severity tags use a single-hue coral ramp from strong to faint: Critical `#ff7a6b`/`#0a0a0a`, High `#ffc9c1`/`#6e2218`, Medium `#fbe7e3`/`#6e2218`, Low `#efeeec`/`#3a3f45`.
- Errors use deep-coral text plus an outlined "!" circle. They never use a filled coral disc, because that means "done".

## Type

Use **Geist** for all UI text and **Geist Mono** for file names, clause references and timers. IBM Plex Sans Thai is the fallback for Thai.

| Role | Size / line-height / weight / tracking |
|---|---|
| H1 on screen 1 | 56 / 1.04 / 400 / -0.025em |
| H1 on screens 2–4 | 40 / 1.12 / 500 / -0.025em |
| Body / intro | 16 / 1.6 / 400 |
| Row description | 14 / 1.55, colour `#4f555c` |
| Row label (e.g. CONTRACT TO REVIEW) | 15 / 1.4 / 600 / 0.05em, uppercase |
| Tag (REQUIRED, OPTIONAL, stat labels) | 11 / 1.4 / 500 / 0.08em, uppercase, `#4f555c` |
| Small hint next to buttons | 13 / 1.55, `#3a3f45` |
| File names, clause refs, timers | Geist Mono 13 / 1.4 / 500 |
| Stat numbers | 32 / 1.1 / 400, `font-variant-numeric: tabular-nums` |
| Step pill | 13 / 600 |

## Layout

- The header is 72px tall with 40px side padding and **no background band**. The wordmark floats on the grain.
- The card is 760px wide, centred, 40px below the header. It has 16px radius, padding `56px 64px 64px`, a 40px gap between blocks, the card shadow and the paper texture.
- Rows run full width inside the card. There's a 1px `#0a0a0a` rule on top of the group and under each row. Row padding is `28px 0 32px`, with a label and description on the left and the action on the right.
- Buttons are 44px tall with 6px radius, 14px/600 text and 20px side padding (16px for outline buttons). Every button carries a faint grain texture (`background.css`). **The primary button is black; don't turn it coral.**
- The progress stepper (Contract type → Documents) sits top-left in the card. A done step gets a coral disc with a black check, and the current step is a grey pill.

## Background (don't simplify this)

The page background has three layers: `background.html` and `background.css` contain the exact values.

1. **Light:** a large white-to-coral radial circle, with a slightly faint blue-black circle overlapping it to make a soft crescent. Both circles are blurred at 130px.
2. **Motion:** three nested animations with unrelated durations, so the motion never visibly repeats:
   - rotation: 75s
   - wandering drift: 117.5s
   - independent drift of the shadow circle: 57.5s
3. **Grain:** an SVG noise layer blended with `overlay` at 50%, which adds texture without lifting the blacks, plus a faint 8% normal layer for texture in the dark areas.

With `prefers-reduced-motion`, all motion stops and the background stays static.

**Performance:** 1200px elements blurred at 130px and animated are heavy for the GPU. Use `transform`-only animation (already set up), pause the animations when the tab is hidden, and test on a modest laptop. If it stutters, pre-render the light as a blurred image and animate only its transform.

## Screens: behaviour

1. **Choose contract type:** a radio list with one row per playbook. The selected row has a coral disc and a black check, and its text is 600 weight. Unselected rows have a grey outline circle and a hover fill of `#f4f4f3`. Continue goes to screen 2. The two playbooks are:
   - Consultancy agreement (General)
   - Non-disclosure agreement (NDA)
2. **Add documents:** three rows.
   - **Contract to review** is required and must be a .docx file.
   - **Standard template** is optional.
   - **Deal notes** are optional.

   Once a file is added, the row shows a coral check, the file name in deep coral and the size, and the button changes from "Browse" to "Replace". "Start review" is disabled until the contract has been added.
3. **Review in progress:** five steps:
   - Reading the document
   - Finding the clauses
   - Checking clauses against the playbook
   - Drafting tracked changes
   - Building the Word file

   A done step shows a coral check and a deep-coral elapsed time. The current step shows a spinner, bold text, a live status line (`aria-live="polite"`) and a counting timer. Steps that haven't started have a grey outline circle. "Cancel review" is a black button.
4. **Redline ready:**
   - The download row comes first and matters most.
   - Below it are stats: clauses reviewed, changes proposed, run time, and token cost in USD.
   - A "Not checked" note appears when no template was given.
   - Then the findings, with severity tags, clause ref, quote, reason and proposed change.
   - A final line counts the findings that are only in the Word file.
   - At the end is a "Review another contract" button.

## Missing states (see `screens/05-missing-states.html`)

Build all ten:

1. Upload empty (Start disabled, hint: "Add the contract to start.")
2. Drag over (dashed outline, "Drop to add as the contract to review")
3. Uploading (thin black progress bar with a percentage, and Cancel)
4. Wrong file type
5. File too large
6. Optional file added (with Remove)
7. Review taking longer than usual
8. Review stopped (Try again keeps the files; Start over)
9. No changes needed (download still offered)
10. File no longer available

## Placeholders to replace before launch

- `[WHAT HAPPENS TO UPLOADED FILES — where they're processed and when they're deleted]` on the Upload screen
- The upload size limit: `[X] MB`
- The slow-review threshold and maximum: `[X] minutes`
- How long files are kept: `[X hours]`

## Accessibility checklist

- Every control is at least 44px tall. The focus ring is a 2px black outline with a 2px offset.
- Never use coral `#ff7a6b` as text on white; use `#c9402f`.
- Contract types are a proper `radiogroup`, and the current step uses `aria-current="step"`.
- Decorative layers (light, grain, paper) are `aria-hidden` and `pointer-events: none`.
