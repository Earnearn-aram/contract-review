import logging
import re
from collections import defaultdict, deque
from pathlib import Path
from typing import Literal

from langchain_core.callbacks import UsageMetadataCallbackHandler

from contract_review.agents.graph import build_analyst_agent, build_redliner_agent
from contract_review.config import get_settings
from contract_review.pipeline.progress import ProgressEvent, ProgressFn, Stage
from contract_review.pipeline.redline import apply_findings
from contract_review.pipeline.summary import build_summary
from contract_review.pipeline.usage import collect_usage, estimate_cost
from contract_review.prompts.loader import load_playbook
from contract_review.schemas import (
    ClauseFinding,
    ClauseFindings,
    EditOutcome,
    IssueType,
    RedlineOutcomes,
    ReviewReport,
)
from contract_review.tools.docx_context import extract_clean_text

logger = logging.getLogger(__name__)


def _ground_cross_reference(finding: ClauseFinding, contract_text: str) -> ClauseFinding:
    """Drop a `conflicts_with` quote that isn't verbatim in the contract.

    The finding itself survives - an inconsistency is still worth raising even if
    the model misquoted the other half. What must not survive is the misquote: it
    goes into the Word comment as an exact quotation, and a reviewer who cannot
    find it in the document has no way to tell a paraphrase from a fabrication.
    The same reasoning as `_ground_findings`, applied to prose rather than to an
    edit anchor.
    """
    if not finding.conflicts_with or finding.conflicts_with in contract_text:
        return finding
    logger.warning("dropping non-verbatim conflicts_with on %r; finding kept without it", finding.clause_ref)
    return finding.model_copy(update={"conflicts_with": None})


def _ground_findings(
    findings: list[ClauseFinding], contract_text: str
) -> tuple[list[ClauseFinding], list[EditOutcome]]:
    """Drop findings whose target_text doesn't actually occur in the contract.

    Pure-Python, no LLM call: cheaper and more reliable than letting a bad
    anchor reach the redliner and burn a tool-call round trip on Adeu's own
    ambiguous/not-found rejection.
    """
    grounded: list[ClauseFinding] = []
    skipped: list[EditOutcome] = []
    for finding in findings:
        if finding.target_text in contract_text:
            grounded.append(_ground_cross_reference(finding, contract_text))
        else:
            skipped.append(
                EditOutcome(
                    clause_ref=finding.clause_ref,
                    applied=False,
                    detail="target_text not found verbatim in the contract; dropped before redlining",
                    target_text=finding.target_text,
                )
            )
    return grounded, skipped


def _drop_unsupported_template_deviations(
    findings: list[ClauseFinding], *, template_supplied: bool
) -> tuple[list[ClauseFinding], list[EditOutcome]]:
    """Keep `template_deviation` findings out of the redline when no template was given.

    Same shape and same reasoning as `_ground_findings`, applied to the claim
    rather than the anchor. Grounding checks that a quote exists in the
    document; nothing checks `rationale`, which is the text that actually
    reaches a lawyer in the Word comment. So with no approved standard form in
    the run, "this departs from the standard form" is unfalsifiable and
    indistinguishable from a fabrication - exactly the situation
    `_ground_cross_reference` exists to prevent for quotations.

    Dropped rather than reclassified: relabelling would leave the fabricated
    prose intact under a tidier `issue_type`, and the label was never the
    problem. Nothing is lost from the report either - `ReviewReport.findings`
    carries the analyst's output unfiltered, so the finding is still visible in
    the JSON. Only the document a lawyer reads is kept free of claims the run
    had no basis to make.
    """
    if template_supplied:
        return findings, []

    supported: list[ClauseFinding] = []
    dropped: list[EditOutcome] = []
    for finding in findings:
        if finding.issue_type is IssueType.TEMPLATE_DEVIATION:
            dropped.append(
                EditOutcome(
                    clause_ref=finding.clause_ref,
                    applied=False,
                    detail=(
                        "template_deviation reported with no template supplied; dropped before redlining"
                    ),
                    target_text=finding.target_text,
                )
            )
        else:
            supported.append(finding)
    return supported, dropped


# Clause numbers as they appear at the start of a line in the extracted
# Markdown, allowing for heading and bold markers: "## 9.2 Term", "**4.1** Fee".
_CLAUSE_NUMBER_IN_DOCUMENT = re.compile(
    r"^[#*\s]*((?:Clause|Article|Section)\s+)?(\d+(?:\.\d+)*)[.)]?\**\s+\S",
    re.IGNORECASE | re.MULTILINE,
)

# How much of the anchor a replacement must keep before it stops looking like a
# rewrite and starts looking like one sentence surviving out of several. Paired
# with a drop in sentence count, because either signal alone is wrong: shorter
# is what replacing an unfair clause with a fair one looks like, and merging two
# sentences into one is a legitimate rewrite.
_KEPT_LENGTH_RATIO = 0.6

# Sentence-ish chunk, long enough not to fire on "No. 5." or "cl. 3.".
_SENTENCE = re.compile(r"[^.!?]{25,}?[.!?](?=\s|$)")


def _clause_numbers_in(contract_text: str) -> set[str]:
    """Clause numbers the document already uses, for collision checks."""
    return {m.group(2) for m in _CLAUSE_NUMBER_IN_DOCUMENT.finditer(contract_text)}


def _note(finding: ClauseFinding, note: str) -> ClauseFinding:
    """Append a note to `rationale`, which is what reaches the Word comment.

    A repair the reviewer cannot see is a repair they cannot check, and several
    of these guards leave real work behind - a clause still needing a number, an
    edit downgraded to a comment. `format_comment` renders `rationale`, so this
    is the one field that surfaces.
    """
    return finding.model_copy(update={"rationale": f"{finding.rationale}\n\n{note}"})


def _preserve_insertion_anchor(findings: list[ClauseFinding]) -> list[ClauseFinding]:
    """Stop an inserted clause from deleting the clause it was anchored to.

    Adeu has no insert operation - `ModifyText` is the only text edit there is
    (see `adeu.models`). So "add the missing Unexpected Finds clause" can only be
    expressed as *replace some anchor with something larger*, and the replacement
    must therefore contain the whole of the anchor. When the analyst writes only
    the new clause into `proposed_text`, the anchor is silently destroyed:
    observed in a real run, where inserting a clause overwrote an unrelated Site
    Access clause entirely.

    Only additive findings are treated this way. A `missing_clause` finding says
    something absent should be added, so by construction it must not remove
    anything; every other `issue_type` is changing wording that is already there,
    where dropping some of the anchor is the whole point.

    Repaired by putting the anchor back in front, never by dropping the finding.
    The two failure modes are not symmetric: a deleted clause is invisible in the
    output and catastrophic when accepted, while the worst case here - the
    analyst having rewritten the anchor as well as adding to it - duplicates some
    text, which is visible in tracked changes and trivially fixed.
    """
    repaired: list[ClauseFinding] = []
    for finding in findings:
        proposed = finding.proposed_text
        if (
            proposed is None
            or finding.issue_type is not IssueType.MISSING_CLAUSE
            or finding.target_text.strip() in proposed
        ):
            repaired.append(finding)
            continue

        logger.warning(
            "insertion for %r would have replaced its anchor instead of adding to it; restoring the anchor",
            finding.clause_ref,
        )
        repaired.append(
            _note(
                finding.model_copy(update={"proposed_text": f"{finding.target_text}\n\n{proposed}"}),
                "Added after the existing text rather than replacing it. Check the new "
                "material sits where it should.",
            )
        )
    return repaired


def _refuse_content_dropping_edits(findings: list[ClauseFinding]) -> list[ClauseFinding]:
    """Downgrade an edit that keeps part of its anchor verbatim and loses the rest.

    The signature of a too-wide anchor: the analyst quotes a whole multi-sentence
    clause, rewrites the sentence it cares about, and drops the others. Observed
    in a real run on a termination clause, where fixing the payment-on-
    termination wording deleted the sentence establishing who may terminate and
    on what notice.

    Two weak signals together, because each alone is wrong. A replacement with
    fewer sentences than its anchor may simply have merged them; a much shorter
    replacement may be a fair clause displacing an unfair one. Both at once - a
    sentence gone *and* most of the text gone - is the shape of a clause that
    lost a provision nobody was reviewing. Verbatim survival was tried first and
    does not work: in the run that prompted this, the sentence the analyst cared
    about was itself rewritten, so nothing survived word for word.

    Downgraded to comment-only rather than dropped: the wording change may well
    be right, and the reviewer still gets the advisory in the right place with
    the proposal spelled out in the rationale. What they do not get is a tracked
    change that silently removes an obligation nobody was reviewing.
    """
    repaired: list[ClauseFinding] = []
    for finding in findings:
        proposed = finding.proposed_text
        if proposed is None:
            repaired.append(finding)
            continue

        anchor_sentences = _SENTENCE.findall(finding.target_text)
        proposed_sentences = _SENTENCE.findall(proposed)
        if len(anchor_sentences) < 2 or len(proposed_sentences) >= len(anchor_sentences):
            repaired.append(finding)
            continue
        if len(proposed.strip()) >= _KEPT_LENGTH_RATIO * len(finding.target_text.strip()):
            repaired.append(finding)
            continue

        logger.warning(
            "edit for %r replaces %d sentence(s) with %d and keeps %.0f%% of the text; "
            "downgrading to a comment",
            finding.clause_ref,
            len(anchor_sentences),
            len(proposed_sentences),
            100 * len(proposed.strip()) / max(len(finding.target_text.strip()), 1),
        )
        repaired.append(
            _note(
                finding.model_copy(update={"proposed_text": None}),
                "Left as a comment rather than an edit: the proposed replacement would "
                "have removed other wording in this clause that is not the subject of "
                "this finding. Suggested change: " + " ".join(proposed.split()),
            )
        )
    return repaired


# A clause number at the very start of a replacement: "4.1 ", "4.1. ", "12 ",
# "Clause 4.1 ", "Article 7 ". Deliberately narrow. The extracted Markdown also
# carries Thai "**ข้อ 4.**" headings and bare "1." sub-list items inside clause
# bodies, and a greedy pattern would strip those too - so this requires either a
# decimal form or an explicit English keyword, and never matches a bare integer
# followed by a word, which is how monetary and date-leading prose begins.
_LEADING_CLAUSE_NUMBER = re.compile(
    r"^\s*(?:(?:Clause|Article|Section)\s+)?\d+(?:\.\d+)+\.?\s+"
    r"|^\s*(?:Clause|Article|Section)\s+\d+\.?\s+",
    re.IGNORECASE,
)


def _repair_clause_numbering(
    findings: list[ClauseFinding], contract_text: str
) -> tuple[list[ClauseFinding], list[EditOutcome]]:
    """Strip a clause number a replacement carries but its anchor never had.

    The failure this exists for: the analyst copies a clause out of the TEMPLATE
    wholesale, its number included, to replace a differently-numbered clause in
    the CONTRACT. Accepting the tracked change then leaves two clauses sharing a
    number and contradicting each other - observed in a real run, where a
    replacement for 4.2 arrived numbered 4.1 while the original 4.1 survived.

    Asymmetric on purpose. "Both sides start with a number and they differ" is
    the intuitive rule and it is nearly useless here: `## Anchoring` tells the
    analyst to prefer short, unique anchors, so `target_text` is usually bare
    body text with no number at all. The real signature is a number appearing on
    the replacement that the anchor never had.

    Repaired rather than dropped, following `_ground_cross_reference`: the
    finding is sound and only one field is wrong, and discarding a
    `compliance_risk` over a formatting artefact would be worse than the bug.
    The exception is a replacement whose *only* change was the renumber - once
    the number goes it is identical to the anchor, so there is no edit left to
    make. That one is dropped, because `model_copy` does not re-run validators
    and would otherwise slip past `_proposed_differs_from_target` and emit a
    silent comment-only edit.

    The second case is a collision. An inserted clause needs a number, but the
    analyst picks one by counting and the document has already used it: a real
    run produced three duplicate pairs in one document (9.2, 10.2 and 18.2 each
    appearing twice). Renumbering everything that follows would be the complete
    fix, and is not attempted here - it needs a parsed clause tree, the numbering
    schemes seen across real documents vary far too much to parse reliably, and
    it would emit a tracked change on every subsequent clause for a reviewer to
    read past. Not creating the contradiction is the part that can be done
    safely: the number comes off and the comment says the clause needs one and
    that the clauses after it must shift.

    This still cannot prove clause numbers are unique across the document - no
    per-finding guard can. It closes the two mechanisms that produced the bug.
    """
    existing = _clause_numbers_in(contract_text)
    repaired: list[ClauseFinding] = []
    dropped: list[EditOutcome] = []
    for finding in findings:
        proposed = finding.proposed_text
        if proposed is None:
            repaired.append(finding)
            continue
        match = _LEADING_CLAUSE_NUMBER.match(proposed)
        if not match:
            repaired.append(finding)
            continue

        anchor_number = _LEADING_CLAUSE_NUMBER.match(finding.target_text)
        if anchor_number:
            # The anchor carries a number too. Keeping it is right when the
            # replacement keeps the same one - an ordinary edit in place - and a
            # collision only when the replacement moves to a number the document
            # has already given to some other clause.
            proposed_number = re.search(r"\d+(?:\.\d+)*", match.group())
            anchor_same = match.group().strip() == anchor_number.group().strip()
            collides = bool(proposed_number) and proposed_number.group() in existing
            if anchor_same or not collides:
                repaired.append(finding)
                continue
            logger.warning(
                "replacement for %r is numbered %r, which the document already uses; "
                "stripping it rather than creating a duplicate",
                finding.clause_ref,
                match.group().strip(),
            )
            repaired.append(
                _note(
                    finding.model_copy(update={"proposed_text": proposed[match.end() :]}),
                    "This clause still needs a number: the one proposed is already in use. "
                    "The clauses following it will need renumbering.",
                )
            )
            continue

        stripped = proposed[match.end() :]
        logger.warning(
            "replacement for %r carried clause number %r that its anchor lacks; stripping it",
            finding.clause_ref,
            match.group().strip(),
        )
        if not stripped.strip() or stripped == finding.target_text:
            dropped.append(
                EditOutcome(
                    clause_ref=finding.clause_ref,
                    applied=False,
                    detail=("proposed_text only renumbered the clause; dropped before redlining"),
                    target_text=finding.target_text,
                )
            )
        else:
            repaired.append(finding.model_copy(update={"proposed_text": stripped}))
    return repaired, dropped


def _ensure_redlined_stem(path: Path) -> Path:
    """Adeu only allows overwriting an existing file in place when its stem already
    ends in "_processed"/"_redlined" (its own anti-clobber rule). The redliner
    subagent may need to re-target `output_path` in place across retries, so make
    sure that's always legal regardless of what name the caller picked.
    """
    if path.stem.endswith(("_redlined", "_processed")):
        return path
    return path.with_name(f"{path.stem}_redlined{path.suffix}")


def _escalate_to_agent(
    model: str,
    unresolved: list[ClauseFinding],
    reasons: list[EditOutcome],
    source_path: Path,
    output_path: Path,
    author: str,
    partially_applied: bool,
    config: dict | None = None,
) -> list[EditOutcome]:
    """Last-resort tier: hand the findings the deterministic pass couldn't anchor
    to the redliner agent.

    This is the one part of redlining a model genuinely earns its tokens on -
    a quote that is ambiguous even for `match_mode="first"`, or wording that has
    drifted, needs the document re-read and the anchor re-derived. It should not
    run at all on a clean pass.
    """
    redliner = build_redliner_agent(model)
    failures = "\n".join(
        f"- {outcome.clause_ref}: {outcome.detail}" for outcome in reasons if not outcome.applied
    )
    preamble = (
        "A deterministic pass already applied every other finding to this file"
        if partially_applied
        else "A deterministic pass could not apply any finding, so this file is the untouched original"
    )
    redline_task = (
        f"contract_path: {source_path}\n"
        f"output_path: {output_path}\n"
        f"author_name: {author}\n"
        f"findings: {ClauseFindings(findings=unresolved).model_dump_json(indent=2)}\n"
        f"\n{preamble}. It rejected the findings above for these reasons:\n{failures}\n"
    )
    try:
        redliner_result = redliner.invoke(
            {"messages": [{"role": "user", "content": redline_task}]}, config=config
        )
        redline_outcomes: RedlineOutcomes = redliner_result["structured_response"]
    except Exception:
        # A deterministic pass may already have written real edits to
        # output_path (partially_applied=True). Losing that work to an
        # unrelated agent-tier failure - a refusal, a network error, structured
        # output that fails validation - would be strictly worse than reporting
        # these findings as unresolved and leaving the file as it stands.
        logger.exception("redliner agent failed on %d unresolved finding(s)", len(unresolved))
        return [
            EditOutcome(
                clause_ref=finding.clause_ref,
                applied=False,
                detail="not applied: redliner agent tier raised an error, see logs",
                target_text=finding.target_text,
            )
            for finding in unresolved
        ]

    # The model is asked to report one outcome per finding, but structured
    # output is not a guarantee: an omitted clause_ref must not make that
    # finding silently vanish from the report. Reconciled by clause_ref in
    # order, since that's the one field the prompt asks it to copy verbatim -
    # a FIFO queue per label so duplicate clause_refs (unlikely, not
    # forbidden) still pair up positionally rather than all matching the
    # first report.
    by_ref: dict[str, deque[EditOutcome]] = defaultdict(deque)
    for outcome in redline_outcomes.outcomes:
        by_ref[outcome.clause_ref].append(outcome)

    reconciled: list[EditOutcome] = []
    for finding in unresolved:
        queue = by_ref.get(finding.clause_ref)
        if queue:
            # Stamped from the finding asked about, never from the model: the
            # field is hidden from its schema, and this is the one place that
            # knows which finding the reported outcome answers.
            reconciled.append(queue.popleft().model_copy(update={"target_text": finding.target_text}))
        else:
            reconciled.append(
                EditOutcome(
                    clause_ref=finding.clause_ref,
                    applied=False,
                    detail="not applied: redliner agent did not report an outcome for this finding",
                    target_text=finding.target_text,
                )
            )
    return reconciled


def _build_template_section(template: str | None) -> str:
    """Assemble the analyst's TEMPLATE input, or say plainly that none exists.

    The sentinel carries an instruction rather than just a marker. With no
    approved standard form there is nothing to measure wording against, so
    `template_deviation` becomes an unfalsifiable claim - and it is one that
    reaches a lawyer as an assertion of fact in a Word comment, since grounding
    validates quotes but never rationale prose. `_drop_unsupported_template_deviations`
    is the enforcement; this is the instruction that should stop it arising.
    """
    if template is not None:
        return template
    return (
        "(none provided)\n\n"
        "No approved standard form is available for this review. You therefore have no basis on "
        "which to judge whether wording departs from a standard, so you MUST NOT use "
        "`issue_type: template_deviation` for any finding, and MUST NOT assert in any `issue` or "
        "`rationale` that wording departs from a standard form, our usual position, or market "
        "practice. Where a clause is problematic on its own terms, classify it by what is "
        "actually wrong with it - `unfavorable_term`, `ambiguous_language`, `missing_clause`, "
        "`compliance_risk`."
    )


def _build_checklist_section(playbook: str | None, checklist: str | None) -> str:
    """Assemble the analyst's CHECKLIST input from the standing playbook and the
    checklist supplied for this review.

    Both are reviewer guidance, so they share one section rather than competing
    as peers - which also lets precedence be stated plainly, as "the later, more
    specific one wins". They are emitted in that order so the document's physical
    order agrees with the rule: a model follows position as much as instruction.

    `###` keeps them subordinate to the task's `##` inputs.
    """
    parts: list[str] = []
    if playbook:
        parts.append(f"### Playbook - standing guidance for this contract type\n{playbook}")
    if checklist:
        parts.append(f"### Reviewer checklist - supplied for this review\n{checklist}")
    return "\n\n".join(parts) if parts else "(no playbook or checklist provided)"


def run_review(
    *,
    contract_type: str,
    contract_path: Path,
    output_path: Path,
    template_path: Path | None = None,
    checklist_path: Path | None = None,
    on_progress: ProgressFn | None = None,
) -> ReviewReport:
    """Review `contract_path` and write a redlined copy to `output_path`.

    Only the contract is required. A template sharpens the review but is often
    unavailable - a firm has one standard NDA, not a standard everything - and
    the playbook carries the checks that would otherwise be lost.

    Keyword-only on purpose: `template_path` and `contract_path` are both
    `Path`, and transposing them positionally would produce a plausible-looking
    review of the wrong document.

    `on_progress` is for a caller that has to show a person how far along a
    multi-minute run is. It is advisory: the report is the result, and a
    callback that raises is treated as a broken observer rather than a failed
    review.
    """
    settings = get_settings()

    def emit(stage: Stage, state: Literal["started", "done"], **fields: object) -> None:
        # A run reaching this point may already have written real tracked
        # changes to disk. Losing them because a caller's progress handler
        # raised - a closed socket, a full queue - would be absurd, so an
        # observer's failure is logged and the review continues.
        if on_progress is None:
            return
        try:
            on_progress(ProgressEvent(stage=stage, state=state, **fields))
        except Exception:
            logger.exception("on_progress raised for %s/%s; continuing the review", stage, state)

    output_path = _ensure_redlined_stem(output_path)

    # Resolve the contract type before any .docx parsing. It is the only
    # argument that can be invalid rather than merely absent, and building the
    # agent is just graph construction - no model call. Done later, an unknown
    # type costs three full extractions before failing, and worse, the "no
    # playbook, proceeding on template and checklist alone" warning below would
    # already have been logged, telling the operator the run was continuing when
    # it was about to die.
    analyst = build_analyst_agent(settings.chat_model_id, contract_type)

    # One handler across both agents: it accumulates `AIMessage.usage_metadata`
    # keyed by model, so the escalation tier's spend lands in the same totals
    # without either agent knowing it is being counted.
    usage_handler = UsageMetadataCallbackHandler()
    usage_config = {"callbacks": [usage_handler]}

    emit("reading", "started")
    template_text = extract_clean_text(template_path) if template_path else None
    if template_text is not None and not template_text.strip():
        # A template that extracts to nothing is not a template. Keying the
        # suppression below on the *path* would leave the analyst an empty
        # TEMPLATE section while still permitting `template_deviation` - the
        # exact unfalsifiable claim the guard exists to stop, reached by a
        # different route. Same rule `load_playbook` applies to a blank playbook.
        logger.warning("template at %s extracted to nothing; treating it as absent", template_path)
        template_text = None
    checklist_text = extract_clean_text(checklist_path) if checklist_path else None
    contract_text = extract_clean_text(contract_path)

    playbook = load_playbook(contract_type)
    if playbook is None:
        logger.warning(
            "no playbook ships for contract_type=%r; reviewing on template and checklist alone",
            contract_type,
        )
    checklist_section = _build_checklist_section(playbook, checklist_text)
    emit(
        "reading",
        "done",
        detail=f"{contract_type} playbook applied" if playbook else "no playbook for this type",
    )

    emit("analyzing", "started")
    analyst_task = (
        f"## TEMPLATE\n{_build_template_section(template_text)}\n\n"
        f"## CHECKLIST\n{checklist_section}\n\n"
        f"## CONTRACT\n{contract_text}\n"
    )
    analyst_result = analyst.invoke(
        {"messages": [{"role": "user", "content": analyst_task}]}, config=usage_config
    )
    clause_findings: ClauseFindings = analyst_result["structured_response"]

    # The analyst's own count, fixed here and reused for every later event. Two
    # filters run below, so re-deriving it downstream would make the total a
    # reader already saw silently shrink.
    found = len(clause_findings.findings)
    emit("analyzing", "done", found=found)

    supported, unsupported = _drop_unsupported_template_deviations(
        clause_findings.findings, template_supplied=template_text is not None
    )
    grounded, outcomes = _ground_findings(supported, contract_text)
    grounded = _preserve_insertion_anchor(grounded)
    grounded = _refuse_content_dropping_edits(grounded)
    # After grounding: a finding whose anchor is not in the document is
    # already dead, so its proposed_text is not worth repairing.
    grounded, renumbered = _repair_clause_numbering(grounded, contract_text)
    outcomes = unsupported + outcomes + renumbered

    emit("redlining", "started", found=found)
    if grounded:
        redline = apply_findings(
            grounded,
            contract_path=contract_path,
            output_path=output_path,
            author=settings.contract_review_author,
        )
        if redline.unresolved:
            emit(
                "redlining",
                "started",
                found=found,
                detail=f"re-anchoring {len(redline.unresolved)} finding(s)",
            )
            # Whatever the agent tier makes of these findings supersedes the
            # deterministic rejection, so keep only what already landed.
            outcomes.extend(outcome for outcome in redline.outcomes if outcome.applied)
            outcomes.extend(
                _escalate_to_agent(
                    model=settings.chat_model_id,
                    unresolved=redline.unresolved,
                    reasons=redline.outcomes,
                    # On the rejection path no file was written, so the agent has
                    # to start from the original contract.
                    source_path=output_path if redline.output_written else contract_path,
                    output_path=output_path,
                    author=settings.contract_review_author,
                    partially_applied=redline.output_written,
                    config=usage_config,
                )
            )
        else:
            outcomes.extend(redline.outcomes)

    placed = sum(outcome.applied for outcome in outcomes)
    emit("redlining", "done", found=found, placed=placed)

    emit("finalizing", "started", found=found, placed=placed)
    usage = collect_usage(usage_handler)
    report = ReviewReport(
        contract_type=contract_type,
        playbook=contract_type if playbook else None,
        contract_path=str(contract_path),
        output_docx_path=str(output_path),
        summary=build_summary(clause_findings.findings, outcomes, clause_findings.assessment),
        findings=clause_findings.findings,
        outcomes=outcomes,
        usage=usage,
        cost_usd=estimate_cost(usage, settings),
    )
    emit("finalizing", "done", found=found, placed=placed)
    return report
