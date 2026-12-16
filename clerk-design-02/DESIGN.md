# Clerk AI Lab — developer handoff

Clerk AI Lab redlines contracts. A user picks a playbook (contract type), uploads a Word contract, waits 2–4 minutes, and downloads a `.docx` with tracked changes and margin comments. **The download is the product.** The web app has no in-app redline editor or preview.

The users are legal teams working on a laptop, often several contracts in a row. The app is **laptop-first**. Below 1024px it falls back to a single centred column.

---

## 1. What's in this folder

| Path | What it is |
|---|---|
| `DESIGN.md` | This spec. The source of truth for behaviour and states. |
| `screens/laptop/` | Laptop layout reference at 1440 × 900: `1` start review, `1b` dropdown open, `2` review in progress, `3` redline ready, `3b` "How this ran" drawer open. |
| `screens/narrow/` | The same flow below 1024px, plus `2b`, the upload error. |
| `screens/states/missing-states.html` | Ten edge states: empty, dragging, uploading, wrong type, too large, optional file added, slow, failed, no changes, expired. |
| `tokens.css` / `tokens.json` | Colours, type, radii, shadows, layout sizes and motion. |
| `background.css` / `background.html` | The page shell: moving light, grain, paper texture, wordmark, buttons, workspace and drawer. Copy these rather than rebuilding them. |

The screens are **static snapshots** exported from the design canvas, with inline styles. Use them to check pixels and copy. Build real components with the tokens instead of copying the inline styles. The interactive prototype (dropdown, finding list, J/K keys, drawer) lives on the design canvas in Play mode.

---

## 2. Visual language

- The page is black (`--clerk-ink`), with one slow, soft white-to-coral light behind it and film grain over everything.
- Content sits on warm off-white paper (`--clerk-paper #f4f3ef`, **never pure white**) with a subtle paper texture.
- Rows are separated by full-width 1px black rules instead of boxes or cards. Lists inside the drawer and the findings list use a soft rule (`--clerk-rule-soft`).
- Primary buttons are black, and every button carries a faint grain texture.
- **Coral is used sparingly.** It appears only in:
  - the wordmark (bar and "AI Lab")
  - the severity tags
  - error text (deep coral)

### Colour rules

| Meaning | Treatment |
|---|---|
| Done / selected | Black disc (`--clerk-ink`) with a white check. File names are black, followed by "Uploaded · 214 KB" in `--clerk-text-3`. **Never coral**: early feedback read coral success as an error. |
| Problem / error | Deep coral `--clerk-coral-deep #c13b2a` text, with an outlined "!" circle in the same colour. This is the only red text in the product. |
| Not started | Grey outline circle, `--clerk-line-muted`. |
| Current step | Laptop timeline: black ring (5px border). Narrow stepper: grey pill `--clerk-chip`. |
| Severity | Critical `#ff7a6b` on `#0a0a0a`; High `#ffc9c1` on `#6e2218`; Medium `#fbe7e3` on `#6e2218`; Low `#e6e5e0` on `#3a3f45`. Each tag is uppercase 10–11px, 600 weight, 0.08em tracking and 4px radius. |

Never use `#ff7a6b` as text on paper; it fails contrast. Status is never shown by colour alone: "Uploaded" is written out, and errors always have the "!".

### Type

**Geist** is used for UI text. **Geist Mono** is used for file names, clause numbers, timers, token counts and key hints.

| Role | Size / line-height / weight / tracking |
|---|---|
| Page title (laptop) | 36 / 1.12 / 500 / -0.025em. On Redline ready, 32. |
| Drawer title | 22 / 1.2 / 500 / -0.015em |
| Finding title (detail pane) | 24 / 1.2 / 500 / -0.015em |
| Intro line | 15 / 1.55, `--clerk-text-2` |
| Row label (e.g. CONTRACT TO REVIEW) | 13 / 1.4 / 600 / 0.05em, uppercase |
| Section label (CONTRACT TYPE, DOCUMENTS, STAGES…) | 11 / 1.4 / 500 / 0.08em, uppercase |
| Body in rows | 13–15 / 1.55 |
| Helper text, timeline sub-lines | 12 / 1.45, `--clerk-text-3` |
| Mono values | 12–13 / 1.4 / 500 |
| Stat numbers | 22 / 1 / 400, `tabular-nums` |

---

## 3. Layout

### Laptop (≥ 1024px): primary

```
┌ header 64px: wordmark ─────────────────────────── Shortcuts [?] ┐
│ ┌ workspace (paper, radius 16, 48px side margin, 40px bottom) ┐ │
│ │ sidebar 280px │ main (padding 40 48 36)                      │ │
│ │  timeline     │                                              │ │
│ │  …            │                                              │ │
│ │  bottom block │                                              │ │
│ └───────────────┴──────────────────────────────────────────────┘ │
└──────────────────────────────────────────────────────────────────┘
```

- The workspace fills the viewport height (`100vh − 64 − 40`, minimum 640px). Only inner panes scroll, never the page.
- The sidebar has a 1px black rule on its right edge.
- **The sidebar timeline** has three steps:

  | Step | Sub-line on screen 1 | Sub-line on screen 2 | Sub-line on screen 3 |
  |---|---|---|---|
  | Contract & documents | "Pick the playbook, add files" | "Consultancy (General) · 1 file" | "Consultancy (General) · 1 file" |
  | Review | "Usually 2–4 minutes" | "Checking the playbook · 1:29" (live) | "Finished in 3:18" |
  | Download redline | "Word file with tracked changes" | "Word file with tracked changes" | "Ready to download" |

  - The circles are 18px. A 2px line runs from one circle to the next: black once the step above is done, `#cfcecb` otherwise.
  - Step labels are 14px, and 600 weight on the current step.
  - The list is an `<ol>` with `aria-current="step"` on the current step.
- **The sidebar bottom block** changes by screen:
  - **Start review:** a **Recent** list (file name in mono, then "Yesterday · 4 changes"). Clicking an item reopens that redline.
  - **Review in progress and Redline ready:** **This review**, showing contract type, contract (with black check and "Uploaded · size"), standard template, and deal notes ("Not added" in grey when missing).
  - **Redline ready** also shows a "Review another contract" outline button under the timeline.

### Narrow (< 1024px): fallback

This is a single centred card, 760px wide at most, full width minus 16px gutters on phones. It has a horizontal stepper (Contract type → Documents), and each step is its own page. See `screens/narrow/`. The flow is the same:

| Laptop | Narrow |
|---|---|
| Dropdown for contract type | Radio list, one row per playbook |
| Findings split view | Findings as a single list of cards |
| Drawer | Full-screen sheet |

---

## 4. Screens

### 4.1 Start review (`laptop/1`, `1b`)

This screen combines choosing the playbook and uploading files, so it takes one click instead of two pages.

- **Title:** "Start review". Intro: "Pick the playbook, add the contract, then start the review."
- **Contract type:**
  - A dropdown, 480px wide and 48px tall. Its label reads CONTRACT TYPE, with the helper text "Selects the playbook".
  - It defaults to the last-used playbook.
  - Closed, it looks like an outline field with a chevron. When open, the chevron rotates 180°, the border turns black, and a menu appears 6px below it: paper background, 1px black border, 8px radius and a shadow.
  - The selected option is 600 weight, with a `--clerk-hover-row` background and a tick on the right.
  - Selecting an option closes the menu.
  - The two options are:
    - Consultancy agreement (General)
    - Non-disclosure agreement (NDA)
- **Documents:** three full-width rows, each with a label, a tag and a description on the left and actions on the right.

  | Row | Tag | Empty state | Filled state |
  |---|---|---|---|
  | Contract to review | REQUIRED | Browse | check + mono name + "Uploaded · size"; actions **Remove** (text link) and **Replace** |
  | Standard template | OPTIONAL | Browse ⌘O | as above |
  | Deal notes | OPTIONAL | Browse | as above |

  - The helper text reads: "Drop files anywhere on this page — they're sorted into the right row". While dragging, show a full-window overlay reading "Drop to add". Auto-sort by file name: `template` goes to Standard template, `notes` or `.txt` goes to Deal notes, and anything else goes to Contract.
- **Footer:**
  - **Left:** the demo notice in italics.
  - **Right:** "Usually 2–4 minutes" and a **Start review ↵** primary button. It's disabled until a valid contract has been added.

### 4.2 Review in progress (`laptop/2`)

- **Title:** "Reviewing the contract".
- **Sub-line:** "Consultancy agreement (General) · playbook applied · no template".
- **Top right:** total elapsed time (mono, 20px), with "elapsed · usually 2–4 min" under it.
- **Progress bar:** 3px, filled `--clerk-ink` on a `--clerk-chip` track. The value is the share of steps done, with `role="progressbar"`.
- **Step list:** five rows with 1px black rules:
  - Reading the document
  - Finding the clauses
  - Checking clauses against the playbook
  - Drafting tracked changes
  - Building the Word file

  | Step status | What it shows |
  |---|---|
  | Done | Black check and its duration in grey mono |
  | Current | Spinner, 600 weight label, a live sub-line (e.g. "Weighing clause 27 of 42 — Intellectual property", `aria-live="polite"`), and a counting timer in black |
  | Not started | Grey circle and grey label |

- **Note below the list:** "You can switch tabs or keep working — the redline will be ready here when it's done."
- **Footer:** **Cancel review Esc** (primary). Cancelling returns to Start review with the files still loaded.

### 4.3 Redline ready (`laptop/3`, `3b`)

- **Header row:**
  - **Left:** title "Your redline is ready", then the output file name in mono with "· tracked changes + margin comments".
  - **Right:** the **Download .docx D** primary button.
- **Stats line:** CLAUSES, CHANGES, RUN TIME and TOKEN COST (USD), with thin vertical dividers between them. A **How this ran I** outline button is on the right of the line.
- **Not checked note:** shown in italics under the stats line, only when something was skipped. Example: "Not checked: departures from your standard form (no template)."
- **Split view** (fills the remaining height):
  - **Left list, 360px wide:**
    - **Filter tabs:** All 9 · Critical 1 · High 3 · Medium 3 · Low 2. The active tab is 600 weight with a 2px black underline. Tabs with a count of 0 can be hidden.
    - **Rows:** a severity tag and clause number in mono on the first line, and a short title (14px) on the second.
    - **Selected row:** `--clerk-hover-row` background, a 2px black inset bar on the left, and a 600 weight title.
    - The list scrolls on its own. Changing the filter selects the first item in that filter.
  - **Right detail pane:**
    - tag + "Clause 9.2"
    - title (24px)
    - the quoted clause (italic, 2px black rule on the left)
    - **Why it matters**
    - **Proposed change**
    - **Footer:** key hints (J K or ↑ ↓ to move), "1 of 9", and the **Previous** and **Next** buttons.

### 4.4 "How this ran" drawer (`laptop/3b`)

This is diagnostic detail most users don't need, so it stays hidden until someone asks for it.

- **Opening it:** the **How this ran** button or the **I** key.
- **Closing it:** the close button, **Esc**, or a click on the scrim.
- **Size and position:** 440px wide, full viewport height, sliding in from the right over a `--clerk-scrim` backdrop. It uses the same paper colour and texture as the workspace.
- **Accessibility:**
  - It's a `role="dialog"` with `aria-modal="true"`, and focus moves into it when it opens.
  - Focus is trapped inside the drawer while it's open, and returns to the trigger when it closes.
  - The finding list's J/K keys are ignored while it's open.
- **Header:**
  - "How this ran" (22px) plus a summary line: `total stage time · total tokens · cost`.
  - A close button: ✕ with an Esc hint.
- **Body:** three sections. Each has an 11px uppercase label over a black rule. Rows are 13px labels on the left and 12px mono values on the right, with soft rules between them. The body scrolls if it's too long.
  - **STAGES:** each stage and its duration, e.g. "Reading the document 1.0s".
  - **FINDINGS:**
    - returned by the analyst
    - placed in the document
    - could not be anchored
    - skipped (no template supplied)
    - playbook ID
    - re-anchoring pass
  - **TOKENS:**
    - model
    - input
    - output
    - thinking (part of output)
    - **Total**, with a 600 weight label

  At 1440 × 900 all 15 rows fit without scrolling.

> **Data consistency (please confirm with product):**
> - RUN TIME on the stats line must equal the sum of the stage durations in the drawer.
> - CHANGES should be "placed in the document", not "returned". If they differ, the "Not checked" note should explain the gap, e.g. "2 couldn't be placed in the document, 2 skipped — no template".

---

## 5. States (see `screens/states/` and `narrow/2b`)

| # | Where | State | Spec |
|---|---|---|---|
| 1 | Start review | Nothing added | Start review is disabled (`--clerk-chip` fill, `--clerk-line-muted` text). The hint reads "Add the contract to start." |
| 2 | Start review | Dragging | Full-window overlay with a 1.5px dashed black outline, a `--clerk-hover-row` fill and "Drop to add". |
| 3 | Row | Uploading | Mono file name with "Uploading… 62%", a 3px black progress bar under it, and a Cancel link. Start review stays disabled. |
| 4 | Row | Wrong file type | REQUIRED turns deep coral. Under the description: "!" + **This file can't be reviewed**, then "<name>.pdf is a PDF. Save it as a Word .docx and add it again." The action becomes Browse. Announce it with `role="alert"`. |
| 5 | Row | Too large | Same pattern: "<name> is 28 MB. The limit is [X] MB — try removing embedded images or schedules." |
| 6 | Row | Optional file added | Black check, name, "Uploaded · size", Remove, Replace. |
| 7 | Review | Slow (over [X] min) | A calm grey sub-line under the current step: "Taking longer than usual…". No alarm colour. |
| 8 | Review | Failed | The failed step gets "!" and deep-coral text: "The review stopped here. Your files are still loaded." The actions are **Try again** (primary) and **Start over**. |
| 9 | Redline ready | No changes | Title "No changes needed". The download is still offered (a cover comment, no tracked changes). The findings pane shows an empty state. |
| 10 | Recent / redline | Expired | "!" + "This file was deleted [X hours] after the review." Action: **Review again**. |

**Loading:** the Recent list and the findings list show 3 skeleton rows at the row heights above. Don't use spinners for lists.

**Long text:**
- File names in the sidebar wrap anywhere (`overflow-wrap: anywhere`). In Recent they truncate with an ellipsis.
- Finding titles wrap to two lines at most, then show an ellipsis.
- The quote and detail text wrap freely, and the detail pane scrolls.

---

## 6. Interactions and keyboard

| Key | Where | Action |
|---|---|---|
| ⌘/Ctrl + O | Start review | Opens the file picker for the next empty document row |
| ↵ | Start review | Start review (only when enabled) |
| Esc | Review in progress | Cancel review (ask for confirmation first) |
| Esc | Drawer / dropdown open | Close it |
| J / ↓, K / ↑ | Redline ready | Next / previous finding |
| D | Redline ready | Download the .docx |
| I | Redline ready | Toggle "How this ran" |
| ? | Anywhere | Shortcuts sheet (not designed yet; a simple list modal is fine) |

- Ignore single-letter shortcuts while focus is in an input.
- Show key hints as `.kbd` chips inside or next to their buttons.

**Hover and focus:**

| Element | Hover | Focus |
|---|---|---|
| Primary button | `#2e2e2e` | 2px black outline, 2px offset, on everything |
| Outline button | border turns black | as above |
| Rows and list items | `--clerk-hover-row` | as above |
| Text links | `--clerk-text-3` | as above |

All controls are at least 36px tall. The main actions are 44px.

---

## 7. Motion

| Element | Animation | Duration | Easing |
|---|---|---|---|
| Background light | rotate + wander + shadow drift | 75s / 117.5s / 57.5s | linear / ease-in-out alternate |
| Drawer | translateX(100% → 0) | 240ms | cubic-bezier(0.2, 0.8, 0.2, 1) |
| Scrim | opacity 0 → 1 | 200ms | ease |
| Dropdown chevron | rotate 180° | 120ms | ease |
| Buttons and rows | background and border colour | 120ms | ease |
| Spinner | rotate | 0.9s | linear |

With `prefers-reduced-motion`, turn off all of these. The background stays still and the drawer appears without sliding.

**Performance:** the background uses 1200px circles blurred at 130px.
- Animate `transform` only (already set up).
- Pause the animation when `document.hidden` is true.
- If it stutters on low-end laptops, swap the circles for a pre-blurred image.

---

## 8. Accessibility checklist

- **Landmarks:** `header`, the sidebar `aside` (labelled "Progress"), `main`, and the drawer `aside role="dialog"`.
- **Focus order:**
  - Start review: header → dropdown → document rows (Remove, Replace/Browse) → Start review.
  - Redline ready: Download → How this ran → filter tabs → list → Previous/Next.
- **Dropdown:** a button with `aria-haspopup="listbox"` and `aria-expanded`, and a menu with `role="listbox"` whose options use `aria-selected`. The arrow keys move through the options, Enter picks one, and Esc closes the menu.
- **Filters:** `role="tablist"` with `aria-selected` on the tabs.
- **Findings list:** the selected row has `aria-current="true"`, and the detail pane is `aria-live="polite"`.
- **Upload errors:** use `role="alert"`, and the error text is linked to its row.
- **Contrast:** all text is at least 4.5:1 on `--clerk-paper`. `#4f555c` on `#f4f3ef` is about 6.8:1, and error text `#c13b2a` is about 4.8:1. The design canvas still uses the older `#c9402f`, which is only 4.4:1 on the new paper, so **use the token value**. `--clerk-line-muted #6f747a` (4.25:1) is only for borders, empty circles and disabled text, never for body text.
- **Decorative layers:** the light, grain and paper texture are all `aria-hidden` with `pointer-events: none`.

---

## 9. Placeholders to confirm before launch

- `[WHAT HAPPENS TO UPLOADED FILES — where they're processed and when they're deleted]`: the demo notice
- The upload size limit, `[X] MB`
- The slow-review threshold, `[X] minutes`
- How long files are kept, `[X hours]`
- The six sample findings after 11.3 are made up. Replace them with real output.
- RUN TIME and CHANGES must come from the same data as the drawer (see §4.4).
