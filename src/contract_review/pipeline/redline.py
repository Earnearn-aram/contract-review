"""Deterministic redlining: findings in, tracked changes out, no LLM.

By the time findings reach this stage there is nothing left to reason about.
They are already Pydantic-validated *and* grounded (`_ground_findings` has
confirmed each `target_text` occurs verbatim in the contract), so turning a
`ClauseFinding` into an Adeu `ModifyText` is a mechanical field mapping. Paying
a model to do that dict transform cost five rejected `adeu_apply_changes` probes
per run before the sixth call finally carried real changes.

Failure semantics mirror `langchain_adeu/apply_changes.py` rather than being
reinvented: `BatchValidationError` is caught, and a batch where nothing landed
counts as a rejection that writes **no** file, so a failed salvage run is
indistinguishable from a transactional one.
"""

from __future__ import annotations

import logging
from io import BytesIO
from pathlib import Path
from typing import NamedTuple

from adeu.models import ModifyText
from adeu.redline.engine import BatchValidationError, RedlineEngine
from adeu.utils.docx import strip_bom_from_docx_bytes

from contract_review.schemas import ClauseFinding, EditOutcome

logger = logging.getLogger(__name__)

# Adeu's ambiguity failures read "- Edit N Failed: Ambiguous match. Target text
# appears K times." (adeu/markup.py). Matching on the phrase keeps the
# escalation in step 3 targeted at exactly the failures `match_mode="first"`
# can actually resolve.
_AMBIGUITY_MARKER = "ambiguous match"


class RedlineResult(NamedTuple):
    """Outcome of the deterministic pass.

    Attributes:
        outcomes: One `EditOutcome` per finding, in input order.
        unresolved: The findings that did not land, in input order. Index-aligned
            with the non-applied entries of `outcomes`, so a caller escalating
            them can pair each finding with the reason it failed.
        output_written: Whether `output_path` was written by this pass. False on
            the rejection path, where the caller must escalate against the
            original contract rather than a file this pass never produced.
    """

    outcomes: list[EditOutcome]
    unresolved: list[ClauseFinding]
    output_written: bool


def format_comment(finding: ClauseFinding) -> str:
    """Render the Word comment bubble a reviewer actually reads.

    The classification leads, because in the Review pane a reviewer is triaging
    dozens of bubbles at once: severity and issue type let them decide whether to
    read the rest of this one now or later. An inconsistency also carries the
    other half of the conflict, so nobody has to hunt the document for it.
    """
    header = f"[{finding.severity.value.upper()} | {finding.issue_type.value}] {finding.clause_ref}"
    lines = [header]
    if finding.conflicts_with:
        lines.append(f"Conflicts with: “{finding.conflicts_with}”")
    lines.append(finding.rationale)
    return "\n".join(lines)


def _to_modify(finding: ClauseFinding, *, match_mode: str = "strict") -> ModifyText:
    """Map one finding onto an Adeu `modify` change.

    A comment-only finding (`proposed_text is None`) becomes `new_text ==
    target_text`: `ModifyText.new_text` is required, and equality with the target
    is exactly how Adeu itself represents "annotate, don't change the words" (its
    `_normalize_comment_only_modify_in_place` performs the same substitution).
    Sending an empty string instead would track a deletion.
    """
    return ModifyText(
        target_text=finding.target_text,
        new_text=finding.proposed_text if finding.proposed_text is not None else finding.target_text,
        comment=format_comment(finding),
        match_mode=match_mode,
    )


def _run_batch(
    engine: RedlineEngine, edits: list[ModifyText], indices: list[int]
) -> tuple[int, dict[int, str], list[str]]:
    """Apply one batch, reporting failures keyed by the caller's finding index.

    `original_indices` makes the engine echo our indices back in `stats["failed"]`,
    which is what lets a retry batch containing a subset of the edits still be
    reconciled against the original finding list.
    """
    try:
        stats = engine.process_batch(edits, original_indices=indices, partial=True)
    except BatchValidationError as exc:
        known = set(indices)
        failures = {idx: reason for idx, reason in (exc.failed or []) if idx in known}
        # A pre-flight rejection (document protection, action pairing) reports
        # errors without usable per-edit indices; nothing in the batch applied,
        # so attribute the batch error to every edit in it.
        for idx in indices:
            failures.setdefault(idx, "\n".join(exc.errors))
        return 0, failures, []

    applied = stats.get("edits_applied", 0) + stats.get("actions_applied", 0)
    failures = {
        int(item["index"]): str(item.get("reason") or item) for item in stats.get("failed", []) or []
    }
    return applied, failures, list(stats.get("skipped_details", []) or [])


def _detail_for(finding: ClauseFinding, advisories: list[str]) -> str:
    """Success detail, carrying any engine advisory that names this edit.

    Advisories are batch-level strings (e.g. a comment bubble Word refuses to
    attach inside a header), so they are matched back to the edit that produced
    them by the quoted prefix of its comment text.
    """
    detail = "applied as tracked change" if finding.proposed_text is not None else "applied as comment only"
    # Advisories quote the first 60 characters of the comment Adeu was handed,
    # which is the formatted bubble - not the bare rationale.
    probe = format_comment(finding)[:40]
    matched = [a for a in advisories if probe and probe in a]
    if matched:
        detail = f"{detail}; {' '.join(a.lstrip('- ') for a in matched)}"
    return detail


def apply_findings(
    findings: list[ClauseFinding],
    contract_path: Path,
    output_path: Path,
    author: str,
) -> RedlineResult:
    """Apply grounded findings as native tracked changes. No LLM, no tokens.

    Runs the whole batch once, then retries only the ambiguous anchors with
    `match_mode="first"` - the resolution Adeu's own error text recommends, and
    still zero tokens. Findings that survive both passes are returned as
    `unresolved` for the caller to escalate.
    """
    if not findings:
        return RedlineResult(outcomes=[], unresolved=[], output_written=False)

    sanitized = strip_bom_from_docx_bytes(contract_path.read_bytes())
    engine = RedlineEngine(BytesIO(sanitized), author=author)

    edits = [_to_modify(finding) for finding in findings]
    applied, failures, advisories = _run_batch(engine, edits, list(range(len(findings))))

    # Step 3: deterministic escalation. An ambiguous anchor is not a judgement
    # call - the finding is grounded, so the text is there; it just occurs more
    # than once. Retry those edits alone against the state the first pass left.
    ambiguous = [idx for idx, reason in failures.items() if _AMBIGUITY_MARKER in reason.lower()]
    if ambiguous:
        retry_edits = [_to_modify(findings[idx], match_mode="first") for idx in ambiguous]
        retry_applied, retry_failures, retry_advisories = _run_batch(engine, retry_edits, ambiguous)
        applied += retry_applied
        advisories.extend(retry_advisories)
        for idx in ambiguous:
            if idx in retry_failures:
                failures[idx] = retry_failures[idx]
            else:
                del failures[idx]

    if applied == 0 and failures:
        # Nothing landed: report a rejection and write no file, so a failed
        # salvage run is indistinguishable from a transactional one
        # (langchain_adeu/apply_changes.py:218-238).
        logger.warning("deterministic redline rejected: no edit applied out of %d", len(findings))
        return RedlineResult(
            outcomes=[
                EditOutcome(
                    clause_ref=finding.clause_ref,
                    applied=False,
                    detail=f"not applied: {failures.get(idx, 'batch rejected, nothing was written')}",
                    target_text=finding.target_text,
                )
                for idx, finding in enumerate(findings)
            ],
            unresolved=list(findings),
            output_written=False,
        )

    result_stream = engine.save_to_stream()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(result_stream.getvalue())

    for advisory in advisories:
        logger.info("adeu engine advisory: %s", advisory)

    outcomes: list[EditOutcome] = []
    unresolved: list[ClauseFinding] = []
    for idx, finding in enumerate(findings):
        if idx in failures:
            outcomes.append(
                EditOutcome(
                    clause_ref=finding.clause_ref,
                    applied=False,
                    detail=f"not applied: {failures[idx]}",
                    target_text=finding.target_text,
                )
            )
            unresolved.append(finding)
        else:
            outcomes.append(
                EditOutcome(
                    clause_ref=finding.clause_ref,
                    applied=True,
                    detail=_detail_for(finding, advisories),
                    target_text=finding.target_text,
                )
            )

    return RedlineResult(outcomes=outcomes, unresolved=unresolved, output_written=True)
