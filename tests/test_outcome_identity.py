"""Every EditOutcome names the finding it is about.

`clause_ref` cannot do that on its own: it is a human label, nothing makes it
unique, and `run_review` assembles outcomes out of findings order (template
drops, then grounding drops, then refusals, then the redline's own). Anything
pairing outcomes back to findings - the web layer's "in the Word file" list is
the first - needs a key that survives both. `target_text` is that key, stamped
by every producer from the finding it holds. One test per producer, because a
producer that forgets silently degrades the pairing back to guessing.
"""

import json
from pathlib import Path

from contract_review.pipeline import review
from contract_review.pipeline.redline import apply_findings
from contract_review.schemas import (
    ClauseFinding,
    EditOutcome,
    IssueType,
    RedlineOutcomes,
    Severity,
)

CONTRACT = Path(__file__).resolve().parents[1] / "data" / "mock_nda_filled.docx"
LANDS = "Non-Disclosure Agreement"  # occurs once in the fixture, so it anchors


def _finding(target_text="a quote", clause_ref="Term", **overrides) -> ClauseFinding:
    base = {
        "clause_ref": clause_ref,
        "target_text": target_text,
        "issue": "an issue",
        "issue_type": IssueType.UNFAVORABLE_TERM,
        "severity": Severity.MEDIUM,
        "proposed_text": None,
        "rationale": "a rationale",
    }
    base.update(overrides)
    return ClauseFinding(**base)


def test_the_agent_never_sees_the_field():
    """EditOutcome doubles as the redliner agent's structured output. The model
    must not be asked to fill a field only this code can fill truthfully."""
    assert "target_text" not in json.dumps(RedlineOutcomes.model_json_schema())


def test_template_drop_names_its_finding():
    finding = _finding("deviating words", issue_type=IssueType.TEMPLATE_DEVIATION)
    _, dropped = review._drop_unsupported_template_deviations([finding], template_supplied=False)
    assert dropped[0].target_text == "deviating words"


def test_grounding_drop_names_its_finding():
    _, skipped = review._ground_findings([_finding("not in the contract")], "The contract text.")
    assert skipped[0].target_text == "not in the contract"


def test_renumber_only_drop_names_its_finding():
    finding = _finding("The term is one year.", proposed_text="4.1 The term is one year.")
    _, dropped = review._repair_clause_numbering([finding], "Recitals. The term is one year.")
    assert dropped and dropped[0].target_text == "The term is one year."


def test_redline_outcomes_name_their_findings_landed_or_not(tmp_path):
    landed = _finding(LANDS, clause_ref="Title", proposed_text="Non-Disclosure Agreement (Thai text)")
    missed = _finding("this sentence is not in the contract", clause_ref="Title")

    result = apply_findings(
        [landed, missed], contract_path=CONTRACT, output_path=tmp_path / "c_redlined.docx", author="t"
    )

    by_quote = {o.target_text: o.applied for o in result.outcomes}
    assert by_quote == {LANDS: True, "this sentence is not in the contract": False}


def _escalate(monkeypatch, invoke, unresolved):
    class _Stub:
        def invoke(self, payload, config=None):
            return invoke(payload)

    monkeypatch.setattr(review, "build_redliner_agent", lambda model: _Stub())
    return review._escalate_to_agent(
        model="google_genai:test",
        unresolved=unresolved,
        reasons=[EditOutcome(clause_ref=f.clause_ref, applied=False, detail="ambiguous") for f in unresolved],
        source_path=Path("/tmp/c_redlined.docx"),
        output_path=Path("/tmp/c_redlined.docx"),
        author="t",
        partially_applied=True,
    )


def test_agent_outcomes_are_stamped_from_the_finding_asked_about(monkeypatch):
    """The model reports by clause_ref only. Whatever it put - or failed to put -
    is overwritten with the quote of the finding this outcome answers."""
    asked = [_finding("first quote", clause_ref="Same"), _finding("second quote", clause_ref="Same")]

    def invoke(_payload):
        return {
            "structured_response": RedlineOutcomes(
                outcomes=[EditOutcome(clause_ref="Same", applied=True, detail="placed")]
            )
        }

    outcomes = _escalate(monkeypatch, invoke, asked)
    assert [(o.target_text, o.applied) for o in outcomes] == [("first quote", True), ("second quote", False)]


def test_agent_failure_outcomes_name_their_findings(monkeypatch):
    def invoke(_payload):
        raise RuntimeError("model down")

    outcomes = _escalate(monkeypatch, invoke, [_finding("only quote")])
    assert outcomes[0].target_text == "only quote"
