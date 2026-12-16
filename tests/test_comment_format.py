"""Tests for the Word comment bubble a reviewer actually reads, and for the
classification rules behind it.
"""

import pytest
from pydantic import ValidationError

from contract_review.pipeline.redline import format_comment
from contract_review.pipeline.review import _ground_cross_reference
from contract_review.schemas import ClauseFinding, IssueType, Severity


def _finding(**overrides) -> ClauseFinding:
    base = {
        "clause_ref": "Term (clause 5)",
        "target_text": "five (5) years",
        "issue": "Term exceeds the standard cap.",
        "issue_type": IssueType.UNFAVORABLE_TERM,
        "severity": Severity.HIGH,
        "proposed_text": "two (2) years",
        "rationale": "A five-year term is longer than customary for this deal type.",
    }
    base.update(overrides)
    return ClauseFinding(**base)


def test_comment_leads_with_severity_and_type():
    """In the Review pane a reviewer triages dozens of bubbles at once, so the
    classification has to be readable before the prose."""
    comment = format_comment(_finding())
    first_line = comment.splitlines()[0]
    assert first_line == "[HIGH | unfavorable_term] Term (clause 5)"


def test_comment_ends_with_the_rationale():
    comment = format_comment(_finding())
    assert comment.endswith("A five-year term is longer than customary for this deal type.")


def test_inconsistency_comment_carries_the_other_half_of_the_conflict():
    """The reviewer must be able to see both sides of a conflict without
    hunting through the document."""
    comment = format_comment(
        _finding(
            issue_type=IssueType.INCONSISTENCY,
            severity=Severity.CRITICAL,
            conflicts_with="a term of three (3) years",
        )
    )
    assert comment.splitlines()[0].startswith("[CRITICAL | inconsistency]")
    assert "Conflicts with:" in comment
    assert "a term of three (3) years" in comment


def test_non_inconsistency_comment_has_no_conflicts_line():
    assert "Conflicts with" not in format_comment(_finding())


@pytest.mark.parametrize("severity", list(Severity))
@pytest.mark.parametrize("issue_type", list(IssueType))
def test_every_classification_renders(severity, issue_type):
    """No enum member produces a broken bubble."""
    extra = {"conflicts_with": "other clause"} if issue_type is IssueType.INCONSISTENCY else {}
    comment = format_comment(_finding(severity=severity, issue_type=issue_type, **extra))
    assert severity.value.upper() in comment
    assert issue_type.value in comment


# --- the inconsistency validator ------------------------------------------


def test_inconsistency_without_conflicts_with_is_rejected():
    """An inconsistency finding that doesn't say what it conflicts with sends the
    reviewer hunting for the other half."""
    with pytest.raises(ValidationError, match="conflicts_with is required"):
        _finding(issue_type=IssueType.INCONSISTENCY)


def test_inconsistency_with_blank_conflicts_with_is_rejected():
    with pytest.raises(ValidationError, match="conflicts_with is required"):
        _finding(issue_type=IssueType.INCONSISTENCY, conflicts_with="   ")


def test_other_issue_types_do_not_require_conflicts_with():
    for issue_type in IssueType:
        if issue_type is not IssueType.INCONSISTENCY:
            assert _finding(issue_type=issue_type).conflicts_with is None


# --- grounding the cross-reference ----------------------------------------


def test_verbatim_cross_reference_is_kept():
    finding = _finding(issue_type=IssueType.INCONSISTENCY, conflicts_with="a term of three (3) years")
    grounded = _ground_cross_reference(finding, "The Agreement has a term of three (3) years from signing.")
    assert grounded.conflicts_with == "a term of three (3) years"


def test_non_verbatim_cross_reference_is_dropped_but_the_finding_survives():
    """It reaches a lawyer as an exact quotation. A reviewer who cannot find it in
    the document has no way to tell a paraphrase from a fabrication — so the
    misquote goes, not the finding."""
    finding = _finding(issue_type=IssueType.INCONSISTENCY, conflicts_with="a clause not in the doc")
    grounded = _ground_cross_reference(finding, "entirely different contract text")

    assert grounded.conflicts_with is None
    assert grounded.clause_ref == finding.clause_ref
    assert grounded.issue_type is IssueType.INCONSISTENCY
    assert "Conflicts with" not in format_comment(grounded)


def test_grounding_leaves_findings_without_a_cross_reference_untouched():
    finding = _finding()
    assert _ground_cross_reference(finding, "any text") is finding
