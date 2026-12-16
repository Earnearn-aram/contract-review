import pytest
from pydantic import ValidationError

from contract_review.schemas import ClauseFinding, IssueType, Severity


def _finding(**overrides):
    base = {
        "clause_ref": "Term (Section 4)",
        "target_text": "This Agreement shall remain in effect for five (5) years.",
        "issue": "Term exceeds the firm's standard 2-year cap.",
        "issue_type": IssueType.TEMPLATE_DEVIATION,
        "severity": Severity.HIGH,
        "proposed_text": "This Agreement shall remain in effect for two (2) years.",
        "rationale": "A five-year confidentiality term is longer than customary for this deal type.",
    }
    base.update(overrides)
    return ClauseFinding(**base)


def test_valid_finding_with_proposed_text():
    finding = _finding()
    assert finding.severity is Severity.HIGH
    assert finding.proposed_text != finding.target_text


def test_comment_only_finding_allows_no_proposed_text():
    finding = _finding(proposed_text=None)
    assert finding.proposed_text is None


def test_proposed_text_equal_to_target_text_is_rejected():
    with pytest.raises(ValidationError):
        _finding(proposed_text="This Agreement shall remain in effect for five (5) years.")


def test_empty_target_text_is_rejected():
    with pytest.raises(ValidationError):
        _finding(target_text="")


def test_empty_rationale_is_rejected():
    with pytest.raises(ValidationError):
        _finding(rationale="")
