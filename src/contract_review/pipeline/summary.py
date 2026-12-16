"""Contract-level summary for the legal team. No LLM, no tokens.

Everything here is arithmetic over findings the analyst already produced and
outcomes the redline pass already reported, so - like grounding and the
deterministic redline - it does not call a model. The question it answers is not
"what is wrong with clause 7" (the findings say that) but "how worried should we
be about this contract, and how much work is this review".
"""

import textwrap
from collections import Counter

from contract_review.schemas import (
    RECOMMENDATION_ORDER,
    SEVERITY_ORDER,
    ClauseFinding,
    ContractAssessment,
    EditOutcome,
    IssueType,
    ReviewEffort,
    ReviewSummary,
    Severity,
    SigningRecommendation,
)

# Weighted finding count -> effort band. A contract's review cost is driven by
# how severe its problems are, not just how many: ten typos is a lighter job
# than two critical carve-out failures. Thresholds are inclusive upper bounds
# and deliberately blunt - they are a triage signal, not an estimate.
SEVERITY_WEIGHT: dict[Severity, float] = {
    Severity.CRITICAL: 4.0,
    Severity.HIGH: 2.0,
    Severity.MEDIUM: 1.0,
    Severity.LOW: 0.5,
}
EFFORT_THRESHOLDS: list[tuple[float, ReviewEffort]] = [
    (2.0, ReviewEffort.LIGHT),
    (6.0, ReviewEffort.MODERATE),
    (15.0, ReviewEffort.SUBSTANTIAL),
]
_HEAVIEST_EFFORT = ReviewEffort.EXTENSIVE

# Severities significant enough to name individually at the top of the summary.
TOP_CONCERN_SEVERITIES = (Severity.CRITICAL, Severity.HIGH)

_SEVERITY_DESCENDING = sorted(SEVERITY_ORDER, key=SEVERITY_ORDER.__getitem__, reverse=True)

_WIDTH = 60

# The weakest signing recommendation that is coherent with a given level of risk.
# Only understatement is flagged: a reviewer being more cautious than the findings
# demand is a safe direction to err in, while "acceptable" printed above two open
# critical findings is a contradiction a legal reader must not have to catch.
RECOMMENDATION_FLOOR: dict[Severity, SigningRecommendation] = {
    Severity.LOW: SigningRecommendation.ACCEPTABLE,
    Severity.MEDIUM: SigningRecommendation.SIGN_WITH_MINOR_FIXES,
    Severity.HIGH: SigningRecommendation.NEGOTIATE_FIRST,
    Severity.CRITICAL: SigningRecommendation.NEGOTIATE_FIRST,
}

# Section labels for the narrative. Structural, so they match the English of the
# surrounding block while the prose inside them is in the contract's language;
# swap this one mapping to localise them.
_ASSESSMENT_LABELS = {
    "position": "Assessment",
    "basis": "Basis",
    "impact": "Impact if signed as drafted",
}


def _wrap(text: str, width: int = _WIDTH) -> str:
    """Wrap the narrative without mangling scripts that have no inter-word spaces.

    Thai, Japanese, Chinese and Khmer do not space between words - Thai uses
    spaces between phrases - so wrapping is allowed to break at existing spaces
    but never inside an unbroken run. Splitting a run mid-word would separate a
    vowel or tone mark from its base consonant and render as mojibake; a long
    run is left to soft-wrap in the terminal instead, which handles combining
    marks correctly.
    """
    return "\n".join(
        textwrap.fill(paragraph, width=width, break_long_words=False, break_on_hyphens=False)
        for paragraph in text.splitlines()
        if paragraph.strip()
    )


def _effort_for(weighted: float) -> ReviewEffort:
    for threshold, effort in EFFORT_THRESHOLDS:
        if weighted <= threshold:
            return effort
    return _HEAVIEST_EFFORT


def _ordered_counts(counter: Counter, order) -> dict:
    """Counts in a stable, meaningful order, omitting categories with none."""
    return {key: counter[key] for key in order if counter[key]}


def check_coherence(
    assessment: ContractAssessment | None, overall_risk: Severity | None
) -> str:
    """Flag a signing recommendation softer than the findings justify.

    The narrative and the findings come from the same model in the same call, so
    nothing guarantees they agree. A legal reader deciding on the strength of
    "acceptable" deserves to know it sits above two open critical findings - and
    the contradiction is arithmetic, so it is caught here rather than trusted to
    the reader's attention.
    """
    if assessment is None or assessment.recommendation is None or overall_risk is None:
        return ""

    floor = RECOMMENDATION_FLOOR[overall_risk]
    if RECOMMENDATION_ORDER[assessment.recommendation] >= RECOMMENDATION_ORDER[floor]:
        return ""

    return (
        f"The assessment recommends '{assessment.recommendation.value}', which is softer than the "
        f"{overall_risk.value} findings below support. Verify the reasoning before relying on it."
    )


def build_summary(
    findings: list[ClauseFinding],
    outcomes: list[EditOutcome],
    assessment: ContractAssessment | None = None,
) -> ReviewSummary:
    """Roll findings and redline outcomes up into a contract-level view.

    `assessment` is the one part not computed here: characterising a contract as
    skewed, or as attempting something across several clauses, is a judgement
    across the whole document, so it comes from the analyst - which already holds
    the contract, template and checklist in context and is already making that
    judgement. Passing it through costs no extra model call.
    """
    by_severity = Counter(f.severity for f in findings)
    by_issue_type = Counter(f.issue_type for f in findings)
    weighted = sum(SEVERITY_WEIGHT[f.severity] for f in findings)

    top = sorted(
        (f for f in findings if f.severity in TOP_CONCERN_SEVERITIES),
        key=lambda f: SEVERITY_ORDER[f.severity],
        reverse=True,
    )

    applied = sum(1 for o in outcomes if o.applied)

    overall_risk = max((f.severity for f in findings), key=SEVERITY_ORDER.__getitem__, default=None)

    return ReviewSummary(
        assessment=assessment,
        coherence_note=check_coherence(assessment, overall_risk),
        overall_risk=overall_risk,
        review_effort=_effort_for(weighted),
        total_findings=len(findings),
        clauses_flagged=len({f.clause_ref for f in findings}),
        by_severity=_ordered_counts(by_severity, _SEVERITY_DESCENDING),
        by_issue_type=_ordered_counts(by_issue_type, list(IssueType)),
        edits_proposed=sum(1 for f in findings if f.proposed_text is not None),
        comments_only=sum(1 for f in findings if f.proposed_text is None),
        edits_applied=applied,
        needs_manual_attention=len(outcomes) - applied,
        top_concerns=[f"[{f.severity.value.upper()}] {f.clause_ref} - {f.issue_type.value}" for f in top],
    )


def _render_assessment(summary: ReviewSummary) -> list[str]:
    """The narrative block: each part of the reasoning chain under its own label,
    so a legal reader can follow conclusion -> basis -> consequence rather than
    parse one paragraph for all three. Sections the analyst left empty are
    skipped rather than printed as headings with nothing under them.
    """
    lines: list[str] = []
    if summary.coherence_note:
        lines += ["", _wrap(f"[!] {summary.coherence_note}")]

    if summary.assessment is None:
        return lines

    for field, label in _ASSESSMENT_LABELS.items():
        text = getattr(summary.assessment, field, "")
        if text.strip():
            lines += ["", f"{label}:", textwrap.indent(_wrap(text, _WIDTH - 2), "  ")]
    return lines


def render_summary(summary: ReviewSummary, contract_name: str) -> str:
    """Plain-text block for the terminal, written to be skimmed top-down: the
    verdict first, then the shape of the work, then what to open first.
    """
    if summary.total_findings == 0:
        clean = [
            f"CONTRACT REVIEW SUMMARY - {contract_name}",
            "=" * _WIDTH,
            "No findings. Nothing in the contract was flagged against the guidance provided.",
        ]
        return "\n".join(clean + _render_assessment(summary)) + "\n"

    risk = summary.overall_risk.value.upper() if summary.overall_risk else "NONE"
    lines = [
        f"CONTRACT REVIEW SUMMARY - {contract_name}",
        "=" * _WIDTH,
        f"Overall risk : {risk}",
        f"Review effort: {summary.review_effort.value.upper()} "
        f"({summary.total_findings} findings across {summary.clauses_flagged} clauses)",
    ]
    recommendation = summary.assessment.recommendation if summary.assessment else None
    if recommendation:
        lines.append(f"Recommend    : {recommendation.value.replace('_', ' ').upper()}")

    # The reasoning sits between the verdict and the numbers: it is what explains
    # the lines above, and a legal reader wants the basis before any breakdown.
    lines += _render_assessment(summary)

    lines += [
        "",
        "By risk : " + "  ".join(f"{s.value} {n}" for s, n in summary.by_severity.items()),
        "By type : " + "  ".join(f"{t.value} {n}" for t, n in summary.by_issue_type.items()),
    ]

    if summary.top_concerns:
        lines += ["", "Open these first:"]
        lines += [f"  {concern}" for concern in summary.top_concerns]

    lines += [
        "",
        f"Redline: {summary.edits_applied} of {summary.total_findings} applied "
        f"({summary.edits_proposed} edits, {summary.comments_only} comment-only)",
    ]
    if summary.needs_manual_attention:
        lines.append(f"         {summary.needs_manual_attention} need manual attention - see outcomes")

    return "\n".join(lines) + "\n"
