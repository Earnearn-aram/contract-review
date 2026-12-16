"""Tests for the deterministic redline pass — no API key, no LLM, no network.

They run against the real NDA in `data/`, because the whole point of the
deterministic path is that Adeu's engine either anchors the quote or it doesn't;
a mocked engine would test nothing.
"""

from io import BytesIO
from pathlib import Path

import pytest
from adeu.ingest import extract_text_from_stream
from adeu.redline.engine import BatchValidationError

from contract_review.pipeline.redline import _run_batch, _to_modify, apply_findings
from contract_review.schemas import ClauseFinding, IssueType, Severity

CONTRACT = Path(__file__).resolve().parents[1] / "data" / "mock_nda_filled.docx"

# Occurs exactly once in the contract.
UNIQUE_QUOTE = "Non-Disclosure Agreement"
# "Receiving Party" — occurs 13 times, so a strict match is ambiguous and only
# the match_mode="first" escalation can land it.
AMBIGUOUS_QUOTE = "ผู้รับข้อมูล"

AUTHOR = "Clerk AI Test"


def _finding(**overrides) -> ClauseFinding:
    base = {
        "clause_ref": "Title",
        "target_text": UNIQUE_QUOTE,
        "issue": "The English gloss should name the governing language.",
        "issue_type": IssueType.TEMPLATE_DEVIATION,
        "severity": Severity.LOW,
        "proposed_text": "Non-Disclosure Agreement (Thai governing text)",
        "rationale": "Clarify which language version controls in a dispute.",
    }
    base.update(overrides)
    return ClauseFinding(**base)


def _markup(path: Path) -> str:
    with path.open("rb") as f:
        return extract_text_from_stream(BytesIO(f.read()), filename=path.name, clean_view=False)


def test_proposed_text_becomes_new_text():
    edit = _to_modify(_finding())
    assert edit.type == "modify"
    assert edit.new_text == "Non-Disclosure Agreement (Thai governing text)"
    assert edit.comment.endswith("Clarify which language version controls in a dispute.")
    assert edit.match_mode == "strict"


def test_comment_only_finding_keeps_the_target_text():
    """`new_text` is required; equality with the target is Adeu's own encoding of
    a pure comment. An empty string would track a deletion instead."""
    edit = _to_modify(_finding(proposed_text=None))
    assert edit.new_text == edit.target_text == UNIQUE_QUOTE
    assert edit.comment.endswith("Clarify which language version controls in a dispute.")


def test_match_mode_override_is_passed_through():
    assert _to_modify(_finding(), match_mode="first").match_mode == "first"


def test_no_findings_writes_nothing(tmp_path):
    out = tmp_path / "contract_redlined.docx"
    result = apply_findings([], contract_path=CONTRACT, output_path=out, author=AUTHOR)
    assert result == ([], [], False)
    assert not out.exists()


def test_unique_anchor_is_applied_as_a_tracked_change(tmp_path):
    out = tmp_path / "contract_redlined.docx"
    result = apply_findings([_finding()], contract_path=CONTRACT, output_path=out, author=AUTHOR)

    assert result.unresolved == []
    assert result.output_written is True
    assert [o.applied for o in result.outcomes] == [True]
    assert out.exists()

    markup = _markup(out)
    assert "{++" in markup  # insertion
    assert "Clarify which language version controls in a dispute." in markup  # comment


def test_comment_only_finding_adds_a_comment_without_changing_words(tmp_path):
    out = tmp_path / "contract_redlined.docx"
    result = apply_findings(
        [_finding(proposed_text=None)], contract_path=CONTRACT, output_path=out, author=AUTHOR
    )

    assert [o.applied for o in result.outcomes] == [True]
    assert result.outcomes[0].detail == "applied as comment only"

    clean = extract_text_from_stream(BytesIO(out.read_bytes()), filename=out.name, clean_view=True)
    original = extract_text_from_stream(
        BytesIO(CONTRACT.read_bytes()), filename=CONTRACT.name, clean_view=True
    )
    assert clean == original
    assert "Clarify which language version controls in a dispute." in _markup(out)


def test_ambiguous_anchor_is_rescued_by_the_first_match_retry(tmp_path):
    """Step 3: an ambiguous anchor needs no model — the finding is grounded, so
    the text is there, it just occurs more than once."""
    out = tmp_path / "contract_redlined.docx"
    finding = _finding(
        clause_ref="Receiving Party",
        target_text=AMBIGUOUS_QUOTE,
        proposed_text=None,
        rationale="Define the receiving party's obligations on first use.",
    )

    result = apply_findings([finding], contract_path=CONTRACT, output_path=out, author=AUTHOR)

    assert result.unresolved == []
    assert [o.applied for o in result.outcomes] == [True]
    assert out.exists()


def test_unanchorable_finding_is_returned_unresolved_and_writes_no_file(tmp_path):
    """Nothing landed, so the batch is a rejection: no file, and the finding goes
    back to the caller for the agent tier."""
    out = tmp_path / "contract_redlined.docx"
    finding = _finding(clause_ref="Ghost", target_text="this sentence is not in the contract")

    result = apply_findings([finding], contract_path=CONTRACT, output_path=out, author=AUTHOR)

    assert result.unresolved == [finding]
    assert result.output_written is False
    assert not out.exists()
    assert result.outcomes[0].applied is False
    assert result.outcomes[0].detail.startswith("not applied:")


def test_partial_batch_writes_what_landed_and_escalates_the_rest(tmp_path):
    out = tmp_path / "contract_redlined.docx"
    good = _finding()
    bad = _finding(clause_ref="Ghost", target_text="this sentence is not in the contract")

    result = apply_findings([good, bad], contract_path=CONTRACT, output_path=out, author=AUTHOR)

    assert result.output_written is True
    assert out.exists()
    assert [o.applied for o in result.outcomes] == [True, False]
    assert result.unresolved == [bad]
    # unresolved is index-aligned with the non-applied outcomes, so the caller can
    # pair each escalated finding with the reason it failed.
    failed = [o.clause_ref for o in result.outcomes if not o.applied]
    assert failed == [f.clause_ref for f in result.unresolved]


@pytest.mark.parametrize("stem", ["contract_redlined", "nested/deep/contract_redlined"])
def test_output_directory_is_created(tmp_path, stem):
    out = tmp_path / f"{stem}.docx"
    apply_findings([_finding()], contract_path=CONTRACT, output_path=out, author=AUTHOR)
    assert out.exists()


def test_source_and_output_may_be_the_same_file(tmp_path):
    """The fallback tier re-targets its own output in place, so an in-place run
    must not truncate the source before the engine has read it."""
    target = tmp_path / "contract_redlined.docx"
    target.write_bytes(CONTRACT.read_bytes())

    result = apply_findings([_finding()], contract_path=target, output_path=target, author=AUTHOR)

    assert [o.applied for o in result.outcomes] == [True]
    assert "{++" in _markup(target)


def test_anchor_spanning_an_existing_tracked_change_still_applies(tmp_path):
    """A contract that already carries redlines — from a previous pass, or from
    the counterparty — projects differently inside the engine than the clean view
    the analyst quotes from: the engine's raw text reads
    `({++Mutual ++}{>>[Chg:1...]<<}Non-Disclosure...`. Adeu's clean-mapper
    fallback is what bridges that, and the deterministic path depends on it; if an
    upgrade ever drops the fallback, every such finding would silently escalate to
    the LLM tier instead of failing loudly here.
    """
    first = tmp_path / "pass1_redlined.docx"
    apply_findings(
        [_finding(proposed_text="Mutual Non-Disclosure Agreement")],
        contract_path=CONTRACT,
        output_path=first,
        author=AUTHOR,
    )

    second = tmp_path / "pass2_redlined.docx"
    spanning = _finding(
        clause_ref="Spanning",
        target_text="Mutual Non-Disclosure Agreement - NDA",  # only exists in the clean view
        proposed_text="Mutual NDA",
    )
    result = apply_findings([spanning], contract_path=first, output_path=second, author=AUTHOR)

    assert result.unresolved == []
    assert [o.applied for o in result.outcomes] == [True]


class _RejectingEngine:
    """Stands in for a RedlineEngine that rejects the whole batch up front (a
    document-protection or action-pairing refusal), which `process_batch` signals
    by raising rather than reporting per-edit failures."""

    def __init__(self, exc):
        self._exc = exc

    def process_batch(self, edits, original_indices, partial):
        raise self._exc


def test_batch_validation_error_fails_every_edit_in_the_batch():
    """Nothing applied, so no index gets partial credit — and the caller's own
    finding indices come back, not the batch-local ones."""
    exc = BatchValidationError(["document is protected"], failed=[])
    applied, failures, advisories = _run_batch(_RejectingEngine(exc), edits=[1, 2], indices=[3, 7])

    assert applied == 0
    assert set(failures) == {3, 7}
    assert all("document is protected" in reason for reason in failures.values())
    assert advisories == []


def test_batch_validation_error_keeps_per_edit_reasons_when_the_engine_supplies_them():
    exc = BatchValidationError(
        ["- Edit 4 Failed: bad", "- Edit 8 Failed: worse"], failed=[(3, "bad"), (7, "worse")]
    )
    _applied, failures, _advisories = _run_batch(_RejectingEngine(exc), edits=[1, 2], indices=[3, 7])

    assert failures == {3: "bad", 7: "worse"}


def test_batch_validation_error_ignores_indices_outside_this_batch():
    """A reason the engine attributes to an edit this batch never sent is not
    silently adopted as one of ours."""
    exc = BatchValidationError(["boom"], failed=[(99, "not ours"), (3, "ours")])
    _applied, failures, _advisories = _run_batch(_RejectingEngine(exc), edits=[1], indices=[3])

    assert set(failures) == {3}
    assert failures[3] == "ours"
