"""Tests for the `on_progress` reporting in `pipeline/review.py`.

No API key or network: the analyst is stubbed and `apply_findings` is stubbed
where the point is which events fire, not what Adeu does with an anchor.
"""

import logging
from pathlib import Path

import pytest

from contract_review.config import Settings
from contract_review.pipeline import review
from contract_review.pipeline.progress import ProgressEvent
from contract_review.pipeline.redline import RedlineResult
from contract_review.schemas import (
    ClauseFinding,
    ClauseFindings,
    EditOutcome,
    IssueType,
    RedlineOutcomes,
    Severity,
)

DATA = Path(__file__).resolve().parents[1] / "data"
TEMPLATE = DATA / "thai_nda_template.docx"
CONTRACT = DATA / "mock_nda_filled.docx"

UNIQUE_QUOTE = "Non-Disclosure Agreement"
ABSENT_QUOTE = "this sentence does not appear anywhere in the contract"


def _finding(clause_ref: str = "Title", target_text: str = UNIQUE_QUOTE, **overrides) -> ClauseFinding:
    base = {
        "clause_ref": clause_ref,
        "target_text": target_text,
        "issue": "an issue",
        "issue_type": IssueType.UNFAVORABLE_TERM,
        "severity": Severity.LOW,
        "proposed_text": None,
        "rationale": "a rationale",
    }
    base.update(overrides)
    return ClauseFinding(**base)


class _StubAgent:
    def __init__(self, response):
        self._response = response

    def invoke(self, _payload, config=None):
        return {"structured_response": self._response}


def _wire(monkeypatch, findings, *, redline: RedlineResult | None = None, redliner=None) -> None:
    """Stub out everything that would need a model or a real redline engine."""
    monkeypatch.setattr(
        review,
        "build_analyst_agent",
        lambda model, contract_type: _StubAgent(ClauseFindings(findings=findings)),
    )
    monkeypatch.setattr(review, "get_settings", lambda: Settings(gemini_api_key="test-key"))
    if redline is not None:
        monkeypatch.setattr(review, "apply_findings", lambda findings, **kwargs: redline)
    if redliner is None:

        def _forbidden(model):
            raise AssertionError("redliner agent must not be built when nothing is unresolved")

        monkeypatch.setattr(review, "build_redliner_agent", _forbidden)
    else:
        monkeypatch.setattr(review, "build_redliner_agent", lambda model: redliner)


def _run(out: Path, *, template_path: Path | None = TEMPLATE, on_progress=None, contract_type="nda"):
    return review.run_review(
        contract_type=contract_type,
        template_path=template_path,
        contract_path=CONTRACT,
        output_path=out,
        on_progress=on_progress,
    )


def _applied_once() -> RedlineResult:
    return RedlineResult(
        outcomes=[EditOutcome(clause_ref="Title", applied=True, detail="applied")],
        unresolved=[],
        output_written=True,
    )


@pytest.fixture
def events() -> list[ProgressEvent]:
    return []


# --- ordering -------------------------------------------------------------


def test_stages_fire_in_pipeline_order(tmp_path, monkeypatch, events):
    _wire(monkeypatch, [_finding()], redline=_applied_once())

    _run(tmp_path / "out.docx", on_progress=events.append)

    assert [(event.stage, event.state) for event in events] == [
        ("reading", "started"),
        ("reading", "done"),
        ("analyzing", "started"),
        ("analyzing", "done"),
        ("redlining", "started"),
        ("redlining", "done"),
        ("finalizing", "started"),
        ("finalizing", "done"),
    ]


def test_reading_done_names_the_playbook_when_one_applies(tmp_path, monkeypatch, events):
    _wire(monkeypatch, [_finding()], redline=_applied_once())

    _run(tmp_path / "out.docx", on_progress=events.append)

    reading_done = next(e for e in events if (e.stage, e.state) == ("reading", "done"))
    assert reading_done.detail == "nda playbook applied"


def test_reading_done_says_so_when_no_playbook_ships(tmp_path, monkeypatch, events):
    """A thinner review has to be visible to whoever is watching it run."""
    _wire(monkeypatch, [_finding()], redline=_applied_once())
    monkeypatch.setattr(review, "load_playbook", lambda contract_type: None)

    _run(tmp_path / "out.docx", on_progress=events.append)

    reading_done = next(e for e in events if (e.stage, e.state) == ("reading", "done"))
    assert reading_done.detail == "no playbook for this type"


# --- counts ---------------------------------------------------------------


def test_found_is_the_raw_analyst_count_not_a_post_filter_count(tmp_path, monkeypatch, events):
    """`found` is the denominator a reader sees on every later screen, so it must
    survive both filters that run before redlining.

    Three findings go in with no template supplied: one is dropped by
    `_drop_unsupported_template_deviations`, one by `_ground_findings`, one
    survives. Reporting `len(supported)` or `len(grounded)` here would make the
    total shrink from 3 to 2 to 1 as the run progressed.
    """
    findings = [
        _finding("Deviation", issue_type=IssueType.TEMPLATE_DEVIATION),
        _finding("Ungrounded", target_text=ABSENT_QUOTE),
        _finding("Good"),
    ]
    _wire(monkeypatch, findings, redline=_applied_once())

    _run(tmp_path / "out.docx", template_path=None, on_progress=events.append)

    reported = {(e.stage, e.state): e.found for e in events if e.found is not None}
    assert reported == {
        ("analyzing", "done"): 3,
        ("redlining", "started"): 3,
        ("redlining", "done"): 3,
        ("finalizing", "started"): 3,
        ("finalizing", "done"): 3,
    }


def test_placed_counts_only_applied_outcomes(tmp_path, monkeypatch, events):
    findings = [
        _finding("Deviation", issue_type=IssueType.TEMPLATE_DEVIATION),
        _finding("Ungrounded", target_text=ABSENT_QUOTE),
        _finding("Good"),
    ]
    _wire(monkeypatch, findings, redline=_applied_once())

    report = _run(tmp_path / "out.docx", template_path=None, on_progress=events.append)

    redlining_done = next(e for e in events if (e.stage, e.state) == ("redlining", "done"))
    assert redlining_done.placed == 1
    assert redlining_done.placed == sum(outcome.applied for outcome in report.outcomes)


def test_redlining_reports_zero_placed_when_nothing_grounds(tmp_path, monkeypatch, events):
    """`apply_findings` is never called, but the stage still has to open and close
    or a UI waiting on `redlining/done` hangs on a run that finished."""
    _wire(monkeypatch, [_finding("Ungrounded", target_text=ABSENT_QUOTE)])

    _run(tmp_path / "out.docx", on_progress=events.append)

    redlining = [(e.state, e.placed) for e in events if e.stage == "redlining"]
    assert redlining == [("started", None), ("done", 0)]


# --- escalation -----------------------------------------------------------


def test_escalation_opens_redlining_a_second_time(tmp_path, monkeypatch, events):
    """The agent tier is the slow part of a bad run, so it gets its own event
    rather than leaving the UI on a stage that already said it started."""
    finding = _finding()
    _wire(
        monkeypatch,
        [finding],
        redline=RedlineResult(
            outcomes=[EditOutcome(clause_ref="Title", applied=False, detail="ambiguous")],
            unresolved=[finding],
            output_written=False,
        ),
        redliner=_StubAgent(
            RedlineOutcomes(
                outcomes=[EditOutcome(clause_ref="Title", applied=True, detail="agent placed it")]
            )
        ),
    )

    _run(tmp_path / "out.docx", on_progress=events.append)

    started = [e for e in events if (e.stage, e.state) == ("redlining", "started")]
    assert len(started) == 2
    assert started[1].detail == "re-anchoring 1 finding(s)"


# --- the callback is advisory ---------------------------------------------


def test_review_runs_without_a_progress_callback(tmp_path, monkeypatch):
    _wire(monkeypatch, [_finding()], redline=_applied_once())

    report = _run(tmp_path / "out.docx")

    assert report.contract_type == "nda"


def test_a_raising_callback_is_logged_and_does_not_fail_the_review(tmp_path, monkeypatch, caplog):
    """By the time later events fire, real tracked changes may already be on
    disk. Losing them to a broken observer would be absurd."""
    _wire(monkeypatch, [_finding()], redline=_applied_once())

    def _explode(event):
        raise RuntimeError("observer is broken")

    with caplog.at_level(logging.ERROR, logger=review.logger.name):
        report = _run(tmp_path / "out.docx", on_progress=_explode)

    assert report.summary.edits_applied == 1
    assert "on_progress raised" in caplog.text
