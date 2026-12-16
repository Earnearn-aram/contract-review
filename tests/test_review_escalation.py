"""Tests for `_escalate_to_agent` — the reconciliation between what the
redliner agent was asked for and what it actually reported back.

No API key needed: `build_redliner_agent` is monkeypatched with a stub whose
`.invoke()` we control directly, so these exercise the reconciliation logic in
isolation from any real model call.
"""

from pathlib import Path

from contract_review.pipeline import review
from contract_review.schemas import (
    ClauseFinding,
    EditOutcome,
    IssueType,
    RedlineOutcomes,
    Severity,
)


def _finding(clause_ref: str) -> ClauseFinding:
    return ClauseFinding(
        clause_ref=clause_ref,
        target_text="some quote",
        issue="an issue",
        issue_type=IssueType.TEMPLATE_DEVIATION,
        severity=Severity.LOW,
        proposed_text=None,
        rationale="a rationale",
    )


class _StubAgent:
    def __init__(self, invoke):
        self._invoke = invoke

    def invoke(self, payload, config=None):
        return self._invoke(payload)


def _escalate(monkeypatch, invoke, unresolved):
    monkeypatch.setattr(review, "build_redliner_agent", lambda model: _StubAgent(invoke))
    return review._escalate_to_agent(
        model="google_genai:gemini-2.5-flash",
        unresolved=unresolved,
        reasons=[
            EditOutcome(clause_ref=f.clause_ref, applied=False, detail="not applied: ambiguous")
            for f in unresolved
        ],
        source_path=Path("/tmp/contract_redlined.docx"),
        output_path=Path("/tmp/contract_redlined.docx"),
        author="Clerk AI",
        partially_applied=True,
    )


def test_agent_outcomes_pass_through_when_every_finding_is_reported(monkeypatch):
    findings = [_finding("A"), _finding("B")]

    def invoke(_payload):
        return {
            "structured_response": RedlineOutcomes(
                outcomes=[
                    EditOutcome(clause_ref="A", applied=True, detail="re-anchored and applied"),
                    EditOutcome(clause_ref="B", applied=False, detail="skipped: not present"),
                ]
            )
        }

    outcomes = _escalate(monkeypatch, invoke, findings)
    assert [o.clause_ref for o in outcomes] == ["A", "B"]
    assert outcomes[0].applied is True
    assert outcomes[1].applied is False


def test_missing_clause_ref_is_synthesized_instead_of_vanishing(monkeypatch):
    """A model that reports on only one of two findings must not make the
    other one disappear from the review report entirely."""
    findings = [_finding("A"), _finding("B")]

    def invoke(_payload):
        reported = RedlineOutcomes(outcomes=[EditOutcome(clause_ref="A", applied=True, detail="applied")])
        return {"structured_response": reported}

    outcomes = _escalate(monkeypatch, invoke, findings)
    assert [o.clause_ref for o in outcomes] == ["A", "B"]
    assert outcomes[1].applied is False
    assert "did not report" in outcomes[1].detail


def test_agent_exception_degrades_to_unresolved_outcomes_without_raising(monkeypatch):
    """A deterministic pass may have already written real edits to disk; losing
    that from the report because the agent tier blew up would be worse than
    reporting these findings unresolved."""
    findings = [_finding("A")]

    def invoke(_payload):
        raise RuntimeError("network exploded")

    outcomes = _escalate(monkeypatch, invoke, findings)
    assert len(outcomes) == 1
    assert outcomes[0].clause_ref == "A"
    assert outcomes[0].applied is False
    assert "raised an error" in outcomes[0].detail


def test_duplicate_clause_refs_pair_up_positionally(monkeypatch):
    findings = [_finding("Same"), _finding("Same")]

    def invoke(_payload):
        return {
            "structured_response": RedlineOutcomes(
                outcomes=[
                    EditOutcome(clause_ref="Same", applied=True, detail="first"),
                    EditOutcome(clause_ref="Same", applied=False, detail="second"),
                ]
            )
        }

    outcomes = _escalate(monkeypatch, invoke, findings)
    assert [o.detail for o in outcomes] == ["first", "second"]


def test_malformed_structured_response_is_treated_as_a_failure(monkeypatch):
    """A response missing `structured_response` (e.g. the model never produced
    valid structured output) must degrade gracefully too, not raise a KeyError
    out of run_review."""
    findings = [_finding("A")]

    def invoke(_payload):
        return {"messages": []}

    outcomes = _escalate(monkeypatch, invoke, findings)
    assert outcomes[0].applied is False
    assert "raised an error" in outcomes[0].detail
