# Plan: Fix redliner token waste

Status: **steps 1–4 implemented.** §4 verification is still outstanding — it
needs a live run against the API, which has not been done here. See §6.

## 1. What we found

Tracing (LangSmith project `doc-compare`) surfaced two separate inefficiencies in
the redliner stage. Both are invisible from the CLI output — the redlined `.docx`
came out **correct** both times. The cost is entirely hidden.

Evidence: trace `01a03ee3-8ffc-7cc0-be82-75732de6e482`, **158 spans**, wall clock
~48s, to apply **2 findings** to one NDA.

### Issue A — 5 wasted `adeu_apply_changes` calls with empty payloads

Six `adeu_apply_changes` calls in that one trace:

| # | time | `changes` sent | result |
|---|------|----------------|--------|
| 1 | 16:25:02 | `[{}]` | rejected |
| 2 | 16:25:05 | `[{}, {}]` | rejected |
| 3 | 16:25:06 | `[{}]` | rejected |
| 4 | 16:25:09 | `[{}]` | rejected |
| 5 | 16:25:11 | `[{}]` | rejected |
| 6 | 16:25:39 | 2 real changes | **applied** |

Each rejection returned a perfectly clear error:

```
Unable to extract tag using discriminator 'type'
[type=union_tag_not_found, input_value={}, input_type=dict]
```

**Root cause.** `AdeuApplyChangesInput.changes` is typed `list[dict[str, Any]]`
*on purpose* — Adeu's own comment says discriminated-union schemas "don't
round-trip cleanly through every chat model's tool-calling JSON Schema". The
consequence is that the JSON Schema Gemini receives for each array item is a bare
object with **no properties at all**. Every field (`type`, `target_text`,
`new_text`, `comment`) exists only as English prose in the tool description. The
model has no structural slot to fill, so it probes with `{}` and learns the shape
from error messages.

This is a schema-shape problem, not a prompt problem — which is why the
worked-example prompt edit only partly helped (see §2).

### Issue B — a phantom "general-purpose" subagent we never configured

After the 5 failures the model gave up and called a `task` tool — twice
(16:25:14, 16:25:29) — spawning a subagent named `general-purpose`.

We never defined that subagent. `create_deep_agent()` **auto-registers** it plus
the `task` tool unless explicitly disabled. Its system prompt is generic
boilerplate:

> "In order to complete the objective that the user asks of you, you have access
> to a number of standard tools."

None of our `generate_redline.md` instructions. No `contract_path`. No worked
example. So it rediscovered the filesystem from scratch:

- **1st spawn:** `glob` → `glob` → `ls` → `glob`, gave up (first `glob` returned
  *"No files found"* — it was guessing at paths it had already been given)
- **2nd spawn:** `glob` → `glob` → `adeu_read_docx` → `adeu_apply_changes` ✅

Note the top-level agent had **already** called `adeu_read_docx` at 16:24:58 — so
the document was read, thrown away with the subagent's context, and read again.

## 2. Correction to an earlier claim

After the last prompt tweak I reported the empty-`changes` retries as fixed. **That
was wrong.** I verified with a paginated query over the last 100 *session* runs —
but a single trace here is 158 spans, so that query never reached back far enough
to see the retries. It showed 1 clean call and I read that as success.

The retries were still happening. Any verification below queries by `trace_id`,
never by session page.

## 3. Fix

Ordered cheapest-and-safest first. Steps 1 and 2 are independent — either can land
alone.

### Step 1 — Disable the auto-added general-purpose subagent

`src/contract_review/agents/graph.py`, once at module import:

```python
from deepagents import (
    GeneralPurposeSubagentProfile,
    HarnessProfile,
    register_harness_profile,
)

register_harness_profile(
    "google_genai",
    HarnessProfile(
        general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False)
    ),
)
```

Per deepagents' docs: with the default disabled **and** no synchronous subagents
passed (we pass none), the `task` tool is not exposed at all. That removes both
the detour and the `task` schema from every request's token budget.

Applies to the **analyst** agent too — it has no tools of its own, so `task` there
is pure overhead.

Caveats to keep in mind:
- `deepagents.profiles` is marked **beta**; API may shift on upgrade.
- Registration is process-global and additive, keyed by provider. Use
  `"google_genai"` (provider-wide) unless we want it narrowed to
  `"google_genai:gemini-3.7-flash"`.

### Step 2 — Apply findings deterministically; drop the LLM from the happy path

The core realization: **by the time findings reach the redliner, nothing is left
to reason about.** They're already Pydantic-validated *and* grounded (we verify
`target_text` occurs verbatim in the contract). Turning a `ClauseFinding` into a
`ModifyText` is mechanical mapping. We are paying an LLM to do a dict transform —
and it's getting it wrong 5 times first.

New `src/contract_review/pipeline/redline.py`:

```python
def apply_findings(
    findings: list[ClauseFinding],
    contract_path: Path,
    output_path: Path,
    author: str,
) -> tuple[list[EditOutcome], list[ClauseFinding]]:
    """Returns (outcomes, findings_that_failed). No LLM, no tokens."""
```

- Build one `ModifyText` per finding:
  - `proposed_text` set → `new_text=proposed_text`, `comment=rationale`
  - `proposed_text is None` (comment-only) → **`new_text=target_text`**,
    `comment=rationale`. `ModifyText.new_text` is a required field; setting it
    equal to the target is exactly how Adeu represents comment-only (its own
    `_normalize_comment_only_modify_in_place` does this).
- `RedlineEngine(stream, author=author)` → `process_batch(edits, partial=True)`
  → `save_to_stream()` → write.
- **Mirror `langchain_adeu/apply_changes.py:218-238` rather than reinventing**:
  catch `BatchValidationError`; treat `edits_applied + actions_applied == 0` with
  a non-empty `failed` list as a rejection and write **no** file; only write on
  the success path.
- Map `stats["failed"]` / `skipped_details` → `EditOutcome`.

### Step 3 — Deterministic escalation before any LLM

For failures whose reason is ambiguity (`target_text` matched >1 place), retry
that edit once with `match_mode="first"`. Still zero tokens. Adeu's error text
explicitly recommends this path.

### Step 4 — Keep the agent, but only as a last-resort tier

Retain `build_redliner_agent`, invoked **only** with findings still unresolved
after steps 2–3 — genuinely ambiguous anchors or text that has drifted, where
re-reading the document and re-anchoring is real work worth an LLM. Expected to
run rarely, and never on a clean pass.

This preserves the self-correcting behavior that motivated the agent design
originally, while removing it from the common path.

## 4. How we verify (properly, this time)

1. Run the same 3 NDA files.
2. Capture the run's `trace_id`, then `POST /api/v1/runs/query` with
   `{"trace": "<id>"}` — **never** a paginated session query.
3. Assert, on the trace:
   - `task` spans: **0**
   - `general-purpose` chain spans: **0**
   - `adeu_apply_changes` tool spans: **0** on a clean pass (deterministic path
     calls `RedlineEngine` directly — it is not a tool call at all)
   - total spans: expect a large drop from 158
4. Sum `usage_metadata.total_tokens` across all `llm` spans, before vs. after.
   Record both numbers in this file.
5. Confirm output is unchanged in quality:
   - `uv run adeu diff data/mock_nda_filled.docx data/…_redlined.docx`
   - `uv run adeu extract` → confirm `{++…++}` insertion + `{>>…<<}` comments,
     both authored "Clerk AI"
   - Open in Word: Review pane shows changes, Accept/Reject All works
6. `uv run ruff check .` and `uv run pytest`.

## 5. Open decisions

1. **Keep the redliner agent as a fallback tier (step 4), or remove it entirely?**
   Recommend keeping — the fallback is cheap when unused, and ambiguous-anchor
   recovery is the one part that genuinely benefits from a model.
2. **Harness profile key:** provider-wide `"google_genai"` vs. model-pinned
   `"google_genai:gemini-3.7-flash"`. Recommend provider-wide; we have no
   per-model reason to differ.
3. **Is Issue A model-specific?** Worth one test against a different model to see
   whether empty-`{}` probing is a `gemini-3.7-flash` trait or general to the
   loose schema. Doesn't block the fix — step 2 sidesteps it either way — but it
   informs how much we trust tool-calling elsewhere in the system.
4. **Scope:** this makes the redline step deterministic. The **analyst** step
   stays fully LLM-driven, which is correct — that's where the actual judgment
   is. Worth confirming that matches your intent for how "agentic" this pipeline
   should feel.

## 6. What landed

| Step | Where |
|------|-------|
| 1 — kill the general-purpose subagent | `agents/graph.py` (module-level `register_harness_profile`) |
| 2 — deterministic apply | `pipeline/redline.py::apply_findings` |
| 3 — `match_mode="first"` escalation | `pipeline/redline.py::apply_findings`, retry pass |
| 4 — agent as last-resort tier | `pipeline/review.py::_escalate_to_agent` |

Decisions taken, per the recommendations in §5: the agent is **kept** as a
fallback tier, and the harness profile is registered **provider-wide** under
`"google_genai"`.

`apply_findings` returns a `RedlineResult` NamedTuple rather than the bare
2-tuple sketched in §3 — it is still `(outcomes, unresolved, ...)`, plus one
extra field, `output_written`. The escalation tier needs that bit: on the
rejection path no file is written, so the agent has to start from the original
contract rather than from an output that does not exist (or, worse, a stale one
left by an earlier run).

Covered by tests that need no API key (`tests/test_redline.py`,
`tests/test_agents.py`), run against the real NDA in `data/`: comment-only
mapping, unique-anchor apply, the ambiguous-anchor retry, the write-nothing
rejection path, partial batches, and the absence of the `task` tool on both
agents.

### Still outstanding

The §4 measurement. It needs a live run with a key, and the before/after
`usage_metadata.total_tokens` figures belong in this file once it happens:

- [ ] Run the 3 NDA files, capture `trace_id`, query by `{"trace": "<id>"}`.
- [ ] Assert 0 `task` spans, 0 `general-purpose` chain spans, 0
      `adeu_apply_changes` tool spans on a clean pass, total spans well under 158.
- [ ] Record total LLM tokens before vs. after here.
- [ ] `uv run adeu diff` / `uv run adeu extract` on the output, and open it in Word.
