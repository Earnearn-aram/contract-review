"""Tests for the deterministic contract-level summary."""

import pytest

from contract_review.pipeline.summary import build_summary, render_summary
from contract_review.schemas import (
    ClauseFinding,
    ContractAssessment,
    EditOutcome,
    IssueType,
    ReviewEffort,
    Severity,
    SigningRecommendation,
)


def _finding(severity=Severity.LOW, issue_type=IssueType.TEMPLATE_DEVIATION, clause_ref="C", **kw):
    base = {
        "clause_ref": clause_ref,
        "target_text": "quote",
        "issue": "issue",
        "issue_type": issue_type,
        "severity": severity,
        "proposed_text": None,
        "rationale": "rationale",
    }
    base.update(kw)
    return ClauseFinding(**base)


def _applied(n: int, clause_ref="C") -> list[EditOutcome]:
    return [EditOutcome(clause_ref=clause_ref, applied=True, detail="applied") for _ in range(n)]


# --- overall risk ---------------------------------------------------------


def test_overall_risk_is_the_worst_severity_present():
    """StrEnum compares alphabetically, which would rank 'critical' below 'low' —
    the explicit SEVERITY_ORDER is what stops the headline understating the risk."""
    findings = [_finding(Severity.LOW), _finding(Severity.CRITICAL), _finding(Severity.MEDIUM)]
    assert build_summary(findings, []).overall_risk is Severity.CRITICAL


def test_overall_risk_of_low_only_findings_is_low():
    assert build_summary([_finding(Severity.LOW)], []).overall_risk is Severity.LOW


def test_no_findings_has_no_overall_risk():
    summary = build_summary([], [])
    assert summary.overall_risk is None
    assert summary.total_findings == 0
    assert summary.review_effort is ReviewEffort.LIGHT


# --- effort banding -------------------------------------------------------


@pytest.mark.parametrize(
    ("findings", "expected"),
    [
        ([Severity.LOW], ReviewEffort.LIGHT),  # 0.5
        ([Severity.MEDIUM, Severity.MEDIUM], ReviewEffort.LIGHT),  # 2.0, on the boundary
        ([Severity.HIGH, Severity.MEDIUM], ReviewEffort.MODERATE),  # 3.0
        ([Severity.CRITICAL, Severity.HIGH], ReviewEffort.MODERATE),  # 6.0, on the boundary
        ([Severity.CRITICAL, Severity.CRITICAL], ReviewEffort.SUBSTANTIAL),  # 8.0
        ([Severity.CRITICAL] * 4, ReviewEffort.EXTENSIVE),  # 16.0
    ],
)
def test_effort_is_weighted_by_severity_not_just_count(findings, expected):
    assert build_summary([_finding(s) for s in findings], []).review_effort is expected


def test_many_typos_are_lighter_work_than_fewer_critical_findings():
    """The point of weighting: on raw count these rank the wrong way round."""
    bands = list(ReviewEffort)  # declared lightest-first
    typos = build_summary([_finding(Severity.LOW) for _ in range(6)], [])
    criticals = build_summary([_finding(Severity.CRITICAL) for _ in range(2)], [])

    assert typos.total_findings > criticals.total_findings
    assert bands.index(typos.review_effort) < bands.index(criticals.review_effort)


# --- breakdowns -----------------------------------------------------------


def test_counts_are_ordered_worst_first_and_omit_empty_categories():
    findings = [_finding(Severity.LOW), _finding(Severity.CRITICAL), _finding(Severity.CRITICAL)]
    by_severity = build_summary(findings, []).by_severity
    assert list(by_severity) == [Severity.CRITICAL, Severity.LOW]  # no medium/high keys
    assert by_severity[Severity.CRITICAL] == 2


def test_issue_types_are_counted_in_declaration_order():
    findings = [
        _finding(issue_type=IssueType.COMPLIANCE_RISK),
        _finding(issue_type=IssueType.TYPO),
        _finding(issue_type=IssueType.TYPO),
    ]
    by_type = build_summary(findings, []).by_issue_type
    assert list(by_type) == [IssueType.TYPO, IssueType.COMPLIANCE_RISK]
    assert by_type[IssueType.TYPO] == 2


def test_clauses_flagged_deduplicates_findings_on_the_same_clause():
    findings = [_finding(clause_ref="A"), _finding(clause_ref="A"), _finding(clause_ref="B")]
    summary = build_summary(findings, [])
    assert summary.total_findings == 3
    assert summary.clauses_flagged == 2


def test_edits_versus_comment_only_split():
    findings = [_finding(proposed_text="new wording"), _finding(proposed_text=None)]
    summary = build_summary(findings, [])
    assert summary.edits_proposed == 1
    assert summary.comments_only == 1


def test_needs_manual_attention_counts_unapplied_outcomes():
    outcomes = _applied(2) + [EditOutcome(clause_ref="C", applied=False, detail="not applied")]
    summary = build_summary([_finding() for _ in range(3)], outcomes)
    assert summary.edits_applied == 2
    assert summary.needs_manual_attention == 1


# --- top concerns ---------------------------------------------------------


def test_top_concerns_lists_critical_and_high_worst_first():
    findings = [
        _finding(Severity.HIGH, IssueType.MISSING_CLAUSE, clause_ref="Governing Law"),
        _finding(Severity.LOW, IssueType.TYPO, clause_ref="Preamble"),
        _finding(Severity.CRITICAL, IssueType.COMPLIANCE_RISK, clause_ref="Term"),
    ]
    concerns = build_summary(findings, []).top_concerns
    assert concerns == [
        "[CRITICAL] Term - compliance_risk",
        "[HIGH] Governing Law - missing_clause",
    ]


def test_top_concerns_excludes_medium_and_low():
    findings = [_finding(Severity.MEDIUM), _finding(Severity.LOW)]
    assert build_summary(findings, []).top_concerns == []


# --- rendering ------------------------------------------------------------


def test_render_leads_with_the_verdict():
    findings = [_finding(Severity.CRITICAL, IssueType.COMPLIANCE_RISK, clause_ref="Term")]
    text = render_summary(build_summary(findings, _applied(1)), "nda.docx")

    assert "nda.docx" in text
    assert "Overall risk : CRITICAL" in text
    # The verdict must precede the detail — a reviewer skims top-down.
    assert text.index("Overall risk") < text.index("By risk")
    assert "Open these first:" in text
    assert "[CRITICAL] Term - compliance_risk" in text


def test_render_of_a_clean_contract_says_so_plainly():
    text = render_summary(build_summary([], []), "nda.docx")
    assert "No findings" in text
    assert "Overall risk" not in text


# --- the narrative assessment ---------------------------------------------

# Short enough to survive _wrap intact: test_reasoning_sits_between_the_verdict_and_the_numbers
# looks this string up by index in the rendered block.
POSITION = "Materially skewed toward the disclosing party."
BASIS = "Clause 5 and clause 7 set inconsistent periods, and clause 9 leaves our liability uncapped."
IMPACT = "Signed as drafted we could face uncapped liability for an inadvertent disclosure."


def _assessment(**overrides) -> ContractAssessment:
    base = {
        "position": POSITION,
        "basis": BASIS,
        "impact": IMPACT,
        "recommendation": SigningRecommendation.DO_NOT_SIGN,
    }
    base.update(overrides)
    return ContractAssessment(**base)


def test_assessment_is_carried_through_verbatim():
    """It is the analyst's judgement, not something this module computes."""
    summary = build_summary([_finding()], [], _assessment())
    assert summary.assessment.position == POSITION
    assert summary.assessment.basis == BASIS


def test_assessment_defaults_to_none_when_the_analyst_omits_it():
    """The findings are the deliverable; a missing narrative must not cost them."""
    assert build_summary([_finding()], []).assessment is None


def test_reasoning_chain_renders_in_order_conclusion_basis_consequence():
    """A legal reader follows conclusion -> basis -> consequence; presenting the
    evidence before the claim, or the claim without evidence, breaks that."""
    text = render_summary(build_summary([_finding()], [], _assessment()), "nda.docx")
    assert text.index("Assessment:") < text.index("Basis:") < text.index("Impact if signed")


def test_reasoning_sits_between_the_verdict_and_the_numbers():
    text = render_summary(build_summary([_finding()], [], _assessment()), "nda.docx")
    assert text.index("Review effort") < text.index(POSITION) < text.index("By risk")


def test_recommendation_is_shown_beside_the_risk_verdict():
    """The one line the legal team acts on, so it belongs in the header block."""
    text = render_summary(build_summary([_finding()], [], _assessment()), "nda.docx")
    assert "Recommend    : DO NOT SIGN" in text
    assert text.index("Recommend") < text.index("Assessment:")


def test_empty_sections_are_skipped_rather_than_printed_as_bare_headings():
    assessment = _assessment(basis="", impact="")
    text = render_summary(build_summary([_finding()], [], assessment), "nda.docx")
    assert "Assessment:" in text
    assert "Basis:" not in text
    assert "Impact if signed" not in text


def test_render_omits_the_narrative_block_when_there_is_none():
    text = render_summary(build_summary([_finding()], []), "nda.docx")
    lines = [line for line in text.splitlines() if line.strip()]
    assert all(line.startswith(("CONTRACT", "=", "Overall", "Review", "By ", "Redline")) for line in lines)


def test_a_clean_contract_still_shows_its_narrative():
    assessment = ContractAssessment(
        position="This agreement is balanced and consistent with the template.",
        recommendation=SigningRecommendation.ACCEPTABLE,
    )
    text = render_summary(build_summary([], [], assessment), "nda.docx")
    assert "No findings" in text
    assert "balanced and consistent" in text


# --- coherence between the verdict and the evidence -----------------------


def test_recommendation_softer_than_the_findings_is_flagged():
    """Narrative and findings come from the same call, so nothing guarantees they
    agree. 'acceptable' above open critical findings is a contradiction the legal
    reader must see rather than have silently resolved."""
    summary = build_summary(
        [_finding(Severity.CRITICAL)],
        [],
        _assessment(recommendation=SigningRecommendation.ACCEPTABLE),
    )
    assert "softer than the critical findings" in summary.coherence_note
    assert "[!]" in render_summary(summary, "nda.docx")


@pytest.mark.parametrize(
    ("risk", "recommendation"),
    [
        (Severity.CRITICAL, SigningRecommendation.SIGN_WITH_MINOR_FIXES),
        (Severity.HIGH, SigningRecommendation.ACCEPTABLE),
        (Severity.MEDIUM, SigningRecommendation.ACCEPTABLE),
    ],
)
def test_understated_recommendations_are_flagged(risk, recommendation):
    summary = build_summary(
        [_finding(risk)], [], _assessment(recommendation=recommendation)
    )
    assert summary.coherence_note


@pytest.mark.parametrize(
    ("risk", "recommendation"),
    [
        (Severity.CRITICAL, SigningRecommendation.DO_NOT_SIGN),
        (Severity.CRITICAL, SigningRecommendation.NEGOTIATE_FIRST),
        (Severity.HIGH, SigningRecommendation.NEGOTIATE_FIRST),
        (Severity.LOW, SigningRecommendation.ACCEPTABLE),
    ],
)
def test_coherent_recommendations_are_not_flagged(risk, recommendation):
    summary = build_summary([_finding(risk)], [], _assessment(recommendation=recommendation))
    assert summary.coherence_note == ""


def test_over_caution_is_never_flagged():
    """Erring toward caution is a safe direction; only understatement is a trap."""
    summary = build_summary(
        [_finding(Severity.LOW)], [], _assessment(recommendation=SigningRecommendation.DO_NOT_SIGN)
    )
    assert summary.coherence_note == ""


def test_no_recommendation_cannot_be_incoherent():
    summary = build_summary([_finding(Severity.CRITICAL)], [], _assessment(recommendation=None))
    assert summary.coherence_note == ""


# --- Thai rendering -------------------------------------------------------


def test_thai_narrative_is_never_broken_mid_run():
    """Thai has no inter-word spaces, so a naive wrap would split an unbroken run
    and separate a vowel or tone mark from its base consonant. Wrapping may only
    happen at spaces the text already contains.

    The Thai here is deliberate and stands in for every script without
    inter-word spaces. Translated to English this test would still pass while
    testing nothing, because English words are short and space-separated - so
    do not "tidy" it away.
    """
    unbroken = "ก" * 200  # one run, far wider than the render width
    text = render_summary(build_summary([_finding()], [], _assessment(position=unbroken)), "nda.docx")
    assert unbroken in text  # survived intact rather than being chopped into rows


def test_narrative_wraps_at_existing_spaces():
    long_phrases = " ".join(["ข้อกำหนดการรักษาความลับ"] * 8)
    text = render_summary(
        build_summary([_finding()], [], _assessment(position=long_phrases)), "nda.docx"
    )
    narrative_lines = [line for line in text.splitlines() if "ข้อกำหนด" in line]
    assert len(narrative_lines) > 1  # it did wrap
    assert all("ข้อกำหนดการรักษาความลับ" in line for line in narrative_lines)  # at phrase bounds


def test_multi_paragraph_narrative_keeps_its_paragraphs():
    assessment = _assessment(basis="First paragraph.\n\nSecond paragraph.")
    text = render_summary(build_summary([_finding()], [], assessment), "nda.docx")
    assert "First paragraph." in text
    assert "Second paragraph." in text
