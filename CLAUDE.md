# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Clerk AI Lab redlining pipeline. Given a contract to review as a `.docx` — optionally alongside an
approved standard form and a reviewer checklist — produces a redlined `.docx` with native Word
tracked changes and review comments.

Work is organised by **contract type**. Each type ships `prompts/analyze_<type>.md` (required: the
framing and method) and usually `prompts/playbooks/<type>.md` (optional: the domain checks). See
"Contract types and playbooks" below — that split is the main thing to understand before changing
anything here. `nda` and `consultancy_agreement` ship today.

## Commands

```bash
cp .env.example .env   # then add GEMINI_API_KEY from https://aistudio.google.com/app/api-keys
uv sync                # install deps (Python >=3.12, managed by uv)

# Only --contract and --contract-type are required.
uv run contract-review -t consultancy_agreement \
  --contract client_agreement.docx --out reviewed.docx

uv run contract-review -t nda --template nda_template.docx \
  --checklist nda_checklist.docx --contract nda_to_review.docx --out reviewed.docx

# Web UI over the same pipeline: pick a type, drag in the documents, download the redline.
uv run uvicorn contract_review.web.app:app --port 8080 --reload

uv run pytest                        # all tests — no API key needed, no network calls
uv run pytest tests/test_redline.py  # single file
uv run pytest tests/test_redline.py::test_ambiguous_anchor_is_rescued_by_the_first_match_retry  # single test

uv run ruff check .    # lint
uv run ruff format .   # format (not currently run in CI, but the codebase is formatted this way)
```

`contract-review` is a Typer app (`cli.py`) with one command (`review`) today, which Typer collapses
to the top-level invocation shown above. `--contract-type`/`-t` is required with no default, and its
choices are built at import from `list_contract_types()` — so `--help` can never disagree with what
the package supports. No default is deliberate: defaulting to a jurisdiction-specific type would let
a contract reviewed without the flag come back citing the wrong law as though it applied, and nothing
downstream would catch that. The output filename is automatically given a `_redlined` suffix
if it doesn't already have one (see `_ensure_redlined_stem` in `pipeline/review.py`) — Adeu only
allows overwriting a file in place when its stem already ends in `_processed`/`_redlined`.

## Architecture

The pipeline (`pipeline/review.py::run_review`) runs in stages, mixing deterministic Python and LLM
agents deliberately — know which is which before touching a stage:

1. **Extract** (no LLM) — `tools/docx_context.py::extract_clean_text` projects each `.docx` to clean
   Markdown via [Adeu](https://github.com/dealfluence/adeu), so the analyst doesn't spend tool-call
   turns reading reference documents itself.
2. **Analyst agent** (LLM, read-only, no tools) — `agents/graph.py::build_analyst_agent` compares the
   contract against the template, the contract type's playbook, and any checklist supplied, and
   returns a Pydantic-validated `ClauseFindings` list
   (`schemas.py`), each finding anchored to an exact quote (`target_text`) from the contract and
   classified two ways: `severity` (low/medium/high/critical — how much risk) and `issue_type` (what
   kind of defect: typo, missing_field, missing_clause, inconsistency, template_deviation,
   unfavorable_term, ambiguous_language, compliance_risk). An `inconsistency` finding must also set
   `conflicts_with`, a verbatim quote of the passage it contradicts — enforced by a model validator.
   This is the one stage that should stay LLM-driven — it's where the actual judgment is.
3. **Grounding** (no LLM) — `pipeline/review.py::_ground_findings` drops any finding whose
   `target_text` doesn't occur verbatim in the contract, before it can waste a redline attempt.
   `_ground_cross_reference` applies the same rule to `conflicts_with`, but *softly*: the misquote is
   cleared and the finding survives, because that field reaches a lawyer as an exact quotation and a
   quote they can't find in the document is indistinguishable from a fabrication.

   `_drop_unsupported_template_deviations` is the third guard in this family, and the one that is
   about a *claim* rather than an anchor. When no usable template reached the run it removes every
   `template_deviation` finding from the redline stream. Note what grounding does **not** cover:
   `target_text` and `conflicts_with` are validated, `rationale` never is — and `rationale` is the
   text that actually lands in the Word comment. With no approved standard form in the run, "this
   departs from the standard form" is unfalsifiable and would reach a lawyer as fact. The finding is
   *dropped, not reclassified* (relabelling leaves the fabricated prose intact under a tidier
   `issue_type`) and it stays in `ReviewReport.findings` regardless, so the JSON consumer still sees
   everything the analyst said — only the document is kept clean. The guard is **conditional, and
   that is load-bearing**: `_finding()` in `tests/test_review.py` defaults to `TEMPLATE_DEVIATION`,
   so making the drop unconditional hollows out five other tests while leaving them green.

   `_repair_clause_numbering` is the fourth, and runs *after* grounding — a finding whose anchor
   isn't in the document is already dead, so its `proposed_text` isn't worth repairing. It strips a
   clause number a replacement carries but its anchor never had, which is the signature of TEMPLATE
   wording pasted across wholesale: a real run replaced clause 4.2 with text still numbered 4.1 and
   left two contradictory clauses sharing a number. **Asymmetric on purpose** — "both sides start
   with a number and they differ" reads as the obvious rule and is nearly useless, because
   `## Anchoring` tells the analyst to prefer short unique anchors, so `target_text` is usually bare
   body text. It repairs rather than drops (the finding is sound, one field is wrong), except where
   stripping makes the replacement identical to the anchor: the only proposed change *was* the
   renumber, and `model_copy` doesn't re-run validators, so letting it through would slip past
   `_proposed_differs_from_target` and emit a silent comment-only edit. Keep the pattern narrow —
   the Thai fixture numbers clauses as `**ข้อ 4.**` and carries bare `1.` sub-list items that a
   greedy match would mangle. It cannot prove numbers are unique document-wide; no per-finding guard
   can.
   Three more guards exist because **Adeu has no insert operation** — `ModifyText` is the only text
   edit in `adeu.models`, so "add a clause" can only mean "replace an anchor with something larger".
   All three were written from scored real runs, not from reading the code:

   - `_preserve_insertion_anchor` requires an additive (`missing_clause`) finding's replacement to
     contain its anchor, and puts the anchor back when it doesn't. Without it, inserting a clause
     deletes whatever it was anchored to — a real run overwrote an unrelated clause.
     It repairs rather than drops because the failure modes aren't symmetric: a deleted clause is
     invisible once accepted, while a duplicated one is obvious in tracked changes.
   - `_repair_clause_numbering` also refuses a number the document already uses. Renumbering the
     clauses that follow would be the complete fix and is deliberately **not** attempted — it needs
     a parsed clause tree, real documents' numbering schemes vary too much to parse reliably, and it
     would emit a tracked change on every subsequent clause. Not creating the contradiction is the
     part that can be done safely.
   - `_refuse_content_dropping_edits` catches the too-wide anchor — quoting a whole clause, fixing
     one sentence, losing the others. It pairs **two** weak signals (fewer sentences *and* under
     `_KEPT_LENGTH_RATIO` of the text) because either alone misfires: a merge legitimately reduces
     sentence count, and a fair clause displacing an unfair one is legitimately shorter. Verbatim
     survival was tried first and does not work — the sentence the analyst cared about was itself
     rewritten, so nothing survived word for word.

   Every repair appends to `rationale` via `_note`, because that is what `format_comment` renders:
   a repair the reviewer cannot see is a repair they cannot check.

4. **Deterministic redline** (no LLM) — `pipeline/redline.py::apply_findings` drives Adeu's
   `RedlineEngine` directly. A grounded finding is a mechanical mapping onto an Adeu `ModifyText`: no
   reasoning left to do, so no model call. Comment-only findings (`proposed_text is None`) set
   `new_text == target_text` — that's how Adeu itself encodes "annotate, don't change the wording";
   an empty string would instead track a deletion. Ambiguous anchors (`target_text` matches more than
   once) get one deterministic retry with `match_mode="first"`, per Adeu's own error-message advice.
   Failure semantics mirror `langchain_adeu/apply_changes.py`: a batch where nothing landed is a
   rejection that writes **no** file, so a failed run stays indistinguishable from a transactional
   one; the whole `RedlineEngine.process_batch()` call is wrapped so a `BatchValidationError` from any
   internal raise site — not just the "nothing applied" case — is caught uniformly.
5. **Redliner agent** (LLM, tool-using, last resort) — `agents/graph.py::build_redliner_agent`, called
   only via `pipeline/review.py::_escalate_to_agent` on findings that survived step 4 unresolved (an
   anchor still ambiguous after `match_mode="first"`, or wording that's drifted). It gets
   `adeu_read_docx`/`adeu_apply_changes` tools plus the reason each finding was rejected, and is
   expected to run rarely — never on a clean pass. Its output (`RedlineOutcomes`) is reconciled
   against what it was asked for by `clause_ref`, not trusted positionally: a finding the model
   forgot to report on gets a synthesized "did not report" outcome rather than silently vanishing
   from the final report, and an exception from `.invoke()` degrades to unresolved outcomes instead
   of crashing `run_review` and losing edits the deterministic pass already wrote to disk.
6. **Summary** (no LLM) — `pipeline/summary.py::build_summary` rolls findings and outcomes up into a
   `ReviewSummary`: overall risk (worst severity present), a weighted review-effort band, counts by
   severity and issue type, and the critical/high items to open first. It is arithmetic over data the
   analyst already produced, so it costs no tokens. The one exception is `ContractAssessment` — the
   narrative — which is a judgment across the whole document, so it comes from the **analyst's**
   structured output (`ClauseFindings.assessment`) and is passed through here, not generated by a
   second call.

   The audience is a legal team: they reason in steps and won't accept a conclusion without its
   basis, so the narrative is split along that chain rather than left as one paragraph —
   `position` (the conclusion: balanced or skewed, toward whom), `basis` (the evidence, **citing
   clause references** so it can be verified), `impact` (exposure if signed as drafted), and
   `recommendation` (a `SigningRecommendation` enum — the one line they act on, and the one that can
   be machine-checked). Every field defaults to empty/None: the findings are the deliverable, and a
   validation bounce over the narrative would cost the entire analysis. Empty sections are skipped
   at render time rather than printed as bare headings.

   `check_coherence` guards the seam between narrative and findings — they come from the same model
   in the same call, so nothing makes them agree. A recommendation *softer* than the findings
   support (`acceptable` above open critical findings) renders a `[!]` note. Only understatement is
   flagged; erring toward caution is a safe direction.

   `_wrap` only breaks at existing spaces — Thai has no inter-word spaces, so breaking inside a run
   would separate vowel/tone marks from their base consonant. Section labels are English (matching
   the surrounding block) while the prose inside is in the contract's language; `_ASSESSMENT_LABELS`
   is the single place to localise them. `render_summary` formats it for the terminal; the
   CLI prints that to **stderr** and the report JSON to stdout, so `> report.json` doesn't swallow the
   human-readable half.

`Severity` needs `SEVERITY_ORDER` for comparisons — `StrEnum` compares alphabetically, which would
rank `critical` below `low` and make the headline understate the risk.

The Word comment bubble is built by `pipeline/redline.py::format_comment`, not from `rationale`
alone: it leads with `[SEVERITY | issue_type] clause_ref` because a reviewer in the Review pane is
triaging many bubbles at once, and appends the `Conflicts with:` quote for inconsistencies. Anything
matching advisories back to an edit must probe against `format_comment(...)`, not the bare rationale.

Both agents are built with [deepagents](https://docs.langchain.com/oss/python/deepagents/overview) on
top of Gemini (via `langchain-google-genai`). `create_deep_agent` auto-adds a `general-purpose`
subagent plus the `task` tool that spawns it unless told not to; since neither agent here is
configured with one, `agents/graph.py` disables it at import via a process-global, provider-keyed
`register_harness_profile("google_genai", ...)` call (`deepagents.profiles` is beta — API may shift
on upgrade). With that default off and no synchronous subagents passed, `task` isn't exposed to
either agent at all.

Prompts live as standalone `.md` files in `prompts/`, loaded via `prompts/loader.py::load_prompt`
(supports `.format(**kwargs)`, e.g. `contract_type`), so wording can be tuned for cost/behavior
without touching pipeline code. `generate_redline.md` is written for the last-resort framing above —
it assumes the file it's handed is already partially redlined and that `match_mode="first"` has
already failed on any ambiguous match it's given.

### Contract types and playbooks

A contract type is **two files**, with different owners:

| File | Required | Holds | Owner |
|---|---|---|---|
| `prompts/analyze_<type>.md` | yes | Framing and method: anchoring rules, the severity and issue_type definitions, the assessment spec | Engineering |
| `prompts/playbooks/<type>.md` | no | Domain checks: which party we represent, jurisdiction, recurring risks | A lawyer |

**The prompts directory is the registry** — a type exists exactly when its analyst prompt does.
`loader.py::list_contract_types()` globs `analyze_*.md` and drives the CLI's `--contract-type`
choices, so **adding a type is adding a file, no code**. There is deliberately no shared fallback
prompt.

The split exists so a lawyer can edit a playbook's domain checks without touching a file that also
carries pipeline-critical anchoring rules. Keep it that way.

`loader.py::load_playbook` returns `None` for a type that ships none — and for a whitespace-only
file, because an empty "Playbook" heading reads to the analyst as guidance deliberately left blank.
A missing playbook warns (`logger.warning` in `run_review`, plus a stderr line from `cli.py`) rather
than failing: the type still reviews on its template and checklist, just less sharply, and that must
never be mistaken for a thorough review.

`list_playbooks()` is **content-aware for that reason** — it is not a bare filename glob. `cli.py`
warns off it while `run_review` records `load_playbook`, so if the two disagreed, a blanked-out
playbook would produce no CLI warning *and* `playbook: null` in the report — silence in exactly the
case the warning exists for. Keep them keyed on the same rule.

`run_review` **resolves the contract type before any `.docx` parsing** (`build_analyst_agent` first,
which is graph construction, no model call). The type is the only argument that can be *invalid*
rather than merely absent. Built later, an unknown type costs three full extractions before failing —
and the "no playbook, proceeding on template and checklist alone" warning fires first, telling the
operator the run is continuing when it is about to die.

Anything that decides "is there a template?" must key on the extracted **text**, not the path.
`review.py` normalises a template that extracts to blank into `None`: keyed on the path, a blank
`.docx` would hand the analyst an empty TEMPLATE section while still permitting `template_deviation`
against it — both halves of the guard off at once, in precisely the case they exist for.

`pipeline/review.py::_build_checklist_section` **stacks** the playbook and the user's `--checklist`
into the single `## CHECKLIST` input, playbook first, `###` subsections so they stay subordinate to
the task's `##` inputs. They stack rather than override because a one-off checklist that silently
discarded the playbook's checks would produce a visibly normal report missing its
highest-value findings. The prompt states that the reviewer checklist wins on conflict, and the
physical order matches the rule — a model follows position as much as instruction.

`loader.py::validate_contract_type` guards a hole this design opens: `contract_type` used to be the
hardcoded literal `"nda"` and is now user input interpolated into a path, so `--contract-type
../generate_redline` would otherwise load the redliner's system prompt into the analyst. It raises
rather than returning a miss, so a traversing value can't be mistaken for an unknown type.

Per-type prompts duplicate the method sections, and drift there **fails silently** — `_ground_findings`
drops findings that break the anchoring rules without raising, so a reworded copy shows up as
findings quietly going missing. `test_prompts.py::test_shared_sections_are_identical_across_analyst_prompts`
pins those sections byte-for-byte across every shipped prompt. If a fourth type lands, reconsider
whether the shared sections should be a fragment the loader concatenates.

`run_review` is **keyword-only**: `template_path` and `contract_path` are both `Path`, and
transposing them positionally would review the wrong document and look entirely plausible doing it.

### Web UI

`web/app.py` (routes), `web/jobs.py` (the registry), `web/uploads.py` (the boundary checks),
`web/static/` (one page, vanilla JS, no build step). It is a thin shell over `run_review` — the
pipeline does not know it exists, beyond the optional `on_progress` callback in
`pipeline/progress.py`.

- **One review at a time**, held in an in-process dict on a single worker thread. No queue, no
  database: a review is worthless once the browser that asked for it has gone. A restart forgets
  every job, reported as `404 job_not_found` rather than left polling. `reserve`/`start` are split
  so a second caller is refused *before* three documents are parsed. **`--workers 1` is mandatory**;
  a second worker would answer status polls for jobs it has never heard of. **One machine is
  mandatory for the same reason** - `--workers 1` closes this inside a container, nothing closes it
  across containers. Fly's proxy load-balances each request on its own, so a second machine answers
  roughly half the status polls with `404 job_not_found` while the review runs fine on the first.
  Deploy with `fly deploy --ha=false`; see `fly.toml`.
- **`download_available` is `Path(report.output_docx_path).exists()`** and nothing else. Not the
  path passed in (`_ensure_redlined_stem` rewrote it) and not `summary.edits_applied` (which counts
  comments). `apply_findings` writes no file when nothing anchored or there was nothing to change.
- **`partition_findings` sorts every finding by where it ended up**: `in_file`, or `not_placed`
  split by cause, and that split is the point: an unanchored finding needs a human, a
  `template_deviation` dropped for want of a template needs nothing and is the normal case for a
  template-less review. As one list, a good review looks broken. It keys on `issue_type` plus
  what was uploaded — **never** on the outcome's `detail`, which is a log message.
- **Findings pair to outcomes on `(clause_ref, target_text)`, on the server.** `clause_ref` is a
  label and repeats, and `run_review` assembles outcomes out of findings order (template drops,
  grounding drops, refusals, then the redline's own), so neither label nor position is a key. Every
  producer stamps `EditOutcome.target_text` from the finding it holds — `SkipJsonSchema`, so the
  redliner agent is never asked to fill it; `_escalate_to_agent` overwrites whatever the model
  reported. The page renders `in_file` as given and does no pairing of its own: pairing by label in
  the browser once showed a finding that never landed as "in the Word file".
- **`save_docx` rejects a .docx that extracts to no text** (`no_text`). This is the same rule as
  "key on the extracted text, not the path" above, enforced at the HTTP boundary: `run_review`
  silently treats a blank template as absent, so without this a scanned template would be discarded
  and the reviewer told they supplied none.
- `static/` must stay **inside** the package — `uv_build` ships everything under the module root,
  and a repo-root copy would be missing from the wheel while still working under `uv sync`. Resolve
  it with `Path(__file__).parent`, like `prompts/loader.py`.
- CSS trap, already paid for once: several components set `display: flex`, which outranks
  `[hidden]`. `styles.css` has an explicit `[hidden] { display: none !important }` — without it,
  hiding the download card or the skipped-findings disclosure silently does nothing.
- **Tokens are measured, money is estimated, and the split is load-bearing.**
  `pipeline/usage.py::collect_usage` reads a `UsageMetadataCallbackHandler` that `run_review` passes
  to *both* agents, so the escalation tier's spend lands in the same per-model totals.
  `estimate_cost` returns `None` unless both `usd_per_mtok_*` settings are set, and the page then
  omits the cost tile entirely rather than rendering `$0.00` — zero would read as "this run was
  free" instead of "nobody configured a price". Ship no default rate: a guess renders as a measured
  figure beside real counts, the same failure mode as an unfalsifiable `template_deviation`.
  `reasoning_tokens` is a *subset* of `output_tokens`, so anything summing them overstates the run.
- Stage durations and the `escalated` flag are derived in `web/jobs.py` from the arrival times of
  progress events, not threaded through the pipeline. A second `redlining/started` is the only
  signal the web layer gets that the agent tier ran, and the stage keeps its original start time so
  its duration covers the whole of it.
- **The look comes from `clerk-design-02/`** (`DESIGN.md`, `tokens.css`, `background.css`, reference
  screens; `clerk-design/` is the earlier round). Laptop-first: at 1024px and up a paper workspace
  with a progress sidebar and one main pane, with the redline shown as filter tabs, a findings list
  and a detail pane, plus a "How this ran" drawer; below 1024px, one centred card as before. It is
  one DOM switched by `.only-laptop` / `.only-narrow` and a media query, not two pages. Coral
  `#ff7a6b` is a fill only; the one red text is `--clerk-coral-deep` `#c13b2a`, always with an
  outlined "!". Done is a **black** disc, never coral.

  Several places depart from the reference on purpose, each because the design shows something the
  pipeline cannot truthfully back. Do not "fix" them back:
  - no "Finding the clauses" stage, no clause counts, and no live "Weighing clause 27 of 42". The
    pipeline has four stages and never counts clauses, and the analyst is one silent `.invoke()`,
    so the running line rotates through lines true of the whole stage (`thinkingLines`);
  - the stats are ISSUES FOUND / IN THE WORD FILE, not CLAUSES / CHANGES. The second follows the
    design's own "CHANGES = placed" rule;
  - no "Cancel review". The analyst `.invoke()` cannot be interrupted, and a UI-only cancel would
    leave the single slot busy and refuse the next review;
  - no download on "No changes needed", because `apply_findings` writes no file then;
  - "Proposed wording", not "Proposed change", because `proposed_text` is the literal replacement;
  - "Checklist", not "Deal notes", at the owner's request, matching the API field and `--checklist`;
  - a file is "Added · size" until Start review sends it, and "Uploaded" only after;
  - the finding title is `issue` and "Why it matters" is `rationale` (the Word comment's text). The
    analyst returns no short titles, and inventing one would be a summary nobody checked;
  - Recent entries past the 15-minute retention say "files deleted" rather than offering a reopen.

  Unanchored findings stay in the findings list, marked "Not in the Word file". The note under the
  stats explains the gap between issues found and in the file, as the design's consistency note
  asks. RUN TIME, the sidebar's "Finished in" and the drawer's summary all add up the same stage
  seconds (`stageTotal`), so they cannot disagree.

### Settings

`config.py::get_settings()` (pydantic-settings, `.env`-backed, `@lru_cache`d): `gemini_api_key`
(required), `contract_review_model` (default `gemini-3.6-flash`), `contract_review_author` (default
`Clerk AI`), `web_password` (optional, the web UI's shared password), `web_username` (optional;
checked alongside the password only when set),
`usd_per_mtok_input` / `usd_per_mtok_output` (optional, both required together to price a run).
`Settings.chat_model_id` formats the model as LangChain's `provider:model` spec
(`google_genai:<model>`).

`web_password` is optional so `uvicorn` works on localhost with no setup, which makes the *safe*
default the wrong one in production — so `create_app`'s lifespan logs a loud warning when it is
unset rather than failing. Tests must go through `monkeypatch.setattr(web.app, "get_settings", ...)`
rather than env vars: `Settings` reads `.env`, so a developer's real `WEB_PASSWORD` would otherwise
leak into the suite.

Signing in is `GET/POST /login` (`static/login.html`) plus an HttpOnly, `SameSite=Lax` session
cookie, not HTTP Basic. **Never send `WWW-Authenticate` from the middleware**: that header is what
makes a browser draw its own unstyleable password popup, which this page replaced. Basic is still
*accepted*, for scripts. The API answers `401 signed_out` and `app.js::signIn` sends the page to
`/login?next=...`, the `#job` fragment included, so a lapsed session reopens the review it was
showing. The cookie is signed with a key derived from `gemini_api_key` and `web_password`, so there
is no extra secret to deploy, a stolen cookie can't be brute-forced back to the password, and
changing any of them (the username too) signs everyone out. `_credentials_ok` checks username and
password together, both every time, and the error never says which was wrong. `_safe_next` only
ever returns a path on this site.

`SignInThrottle` (in memory - one machine, one worker) refuses an address after five wrong passwords
in fifteen minutes, **Basic guesses included** - counting only the form would leave the limit one
header away from useless - and while locked out even the right password is refused, or the answer
would tell a guesser when they had hit it. `POST /logout` is open (it only deletes a cookie, and must
work on a lapsed session); the header's Sign out shows only when `/api/session` says a password is
set. The download and report are plain links, so `app.js::follow` asks `/api/session` before
following one: a 401 there goes to sign-in instead of saving the JSON error as the file.

### Tests

No API key or network needed — `test_redline.py` and `test_agents.py` run the deterministic pass and
build real agent graphs (a dummy `GEMINI_API_KEY` is enough to construct one; no model is actually
called) against the real NDA in `data/mock_nda_filled.docx`, because Adeu's engine either anchors a
quote or it doesn't — a mocked engine would test nothing here. `test_review_escalation.py` exercises
the `_escalate_to_agent` reconciliation logic against a stub agent (`build_redliner_agent`
monkeypatched), not a real one. `test_cli.py` drives the Typer app with `CliRunner` — note that
`cli.review` imports `run_review` inside the function body, so patching `contract_review.cli.run_review`
silently does nothing and it must be patched where it is defined.

`_StubAgent` in `test_review.py` records its payloads and exposes `last_task`, which is what lets the
suite assert what `run_review` actually assembles and sends. Before that, the stub discarded the
payload and every change to the analyst task was invisible to the tests — keep it recording.

Two Thai fixtures are deliberate and should not be "tidied" into English: `test_redline.py`'s
`AMBIGUOUS_QUOTE` is a verbatim quote from the real Thai NDA in `data/`, so a translation simply
wouldn't exist in the document; and `test_summary.py`'s wrap tests stand in for every script without
inter-word spaces. Translated, the latter would still pass while testing nothing, because English
words are short and space-separated.

### Measuring output quality

The suite stubs the analyst everywhere, so **nothing in `tests/` says anything about whether a
playbook improves the review.** There is currently no eval harness in the repo; judging a prompt or
playbook change needs real runs against real documents, scored by hand.

## Plan file

`plan.md` documents an investigation into redliner token waste (traced via LangSmith, project
`doc-compare`) and the fix that shaped the architecture above — read it for the reasoning behind the
deterministic-first design and the still-outstanding live verification checklist (§6) before changing
`pipeline/redline.py` or `agents/graph.py`.
