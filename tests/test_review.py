"""Tests for the pipeline orchestration in `pipeline/review.py`.

No API key needed: the analyst is stubbed, and the redliner agent is replaced
with a sentinel that fails the test if it is built at all. Engine behavior is
covered separately in `test_redline.py` — here `apply_findings` is stubbed where
the point is the wiring around it, not Adeu.
"""

import logging
from pathlib import Path

import pytest

from contract_review.config import Settings
from contract_review.pipeline import review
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
CHECKLIST = DATA / "nda_review_checklist.docx"
CONTRACT = DATA / "mock_nda_filled.docx"

UNIQUE_QUOTE = "Non-Disclosure Agreement"

# A document that numbers nothing, so the numbering tests below exercise the
# "anchor had no number" rule without tripping the separate collision rule.
NO_NUMBERED_CLAUSES = "A contract with no numbered clauses at all."


def _finding(clause_ref: str = "Title", target_text: str = UNIQUE_QUOTE, **overrides) -> ClauseFinding:
    base = {
        "clause_ref": clause_ref,
        "target_text": target_text,
        "issue": "an issue",
        "issue_type": IssueType.TEMPLATE_DEVIATION,
        "severity": Severity.LOW,
        "proposed_text": None,
        "rationale": "a rationale",
    }
    base.update(overrides)
    return ClauseFinding(**base)


class _StubAgent:
    def __init__(self, response):
        self._response = response
        self.calls = 0
        self.payloads: list[dict] = []
        self.configs: list[dict | None] = []

    def invoke(self, payload, config=None):
        self.calls += 1
        self.payloads.append(payload)
        self.configs.append(config)
        return {"structured_response": self._response}

    @property
    def last_task(self) -> str:
        """The prompt text run_review actually assembled and sent."""
        return self.payloads[-1]["messages"][0]["content"]

    @property
    def last_config(self) -> dict | None:
        """The runnable config run_review passed - where the usage callback rides."""
        return self.configs[-1]


@pytest.fixture
def wire(monkeypatch):
    """Wire run_review with a stub analyst and a redliner that must not be built."""

    def _wire(findings, redliner=None):
        analyst = _StubAgent(ClauseFindings(findings=findings))
        monkeypatch.setattr(review, "build_analyst_agent", lambda model, contract_type: analyst)
        monkeypatch.setattr(review, "get_settings", lambda: Settings(gemini_api_key="test-key"))

        if redliner is None:

            def _forbidden(model):
                raise AssertionError("redliner agent must not be built when nothing is unresolved")

            monkeypatch.setattr(review, "build_redliner_agent", _forbidden)
        else:
            monkeypatch.setattr(review, "build_redliner_agent", lambda model: redliner)
        return analyst

    return _wire


def _spy_on_escalation(monkeypatch) -> dict:
    """Record the arguments run_review hands the agent tier, still calling through."""
    seen: dict = {}
    real_escalate = review._escalate_to_agent

    def _spy(**kwargs):
        seen.update(kwargs)
        return real_escalate(**kwargs)

    monkeypatch.setattr(review, "_escalate_to_agent", _spy)
    return seen


def run(
    out: Path,
    *,
    contract_type: str = "nda",
    template_path: Path | None = TEMPLATE,
    checklist_path: Path | None = CHECKLIST,
):
    return review.run_review(
        contract_type=contract_type,
        template_path=template_path,
        contract_path=CONTRACT,
        output_path=out,
        checklist_path=checklist_path,
    )


# --- _ensure_redlined_stem ------------------------------------------------


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("reviewed.docx", "reviewed_redlined.docx"),
        ("reviewed_redlined.docx", "reviewed_redlined.docx"),
        ("reviewed_processed.docx", "reviewed_processed.docx"),
        ("already_redlined_v2.docx", "already_redlined_v2_redlined.docx"),
    ],
)
def test_ensure_redlined_stem(given, expected):
    """Adeu refuses to overwrite a file in place unless its stem already ends in
    _redlined/_processed, so the fallback tier can only re-target its own output
    when the suffix is there."""
    assert review._ensure_redlined_stem(Path("/out") / given).name == expected


def test_ensure_redlined_stem_preserves_directory():
    result = review._ensure_redlined_stem(Path("/some/nested/dir/contract.docx"))
    assert result == Path("/some/nested/dir/contract_redlined.docx")


# --- _ground_findings -----------------------------------------------------


def test_ground_findings_keeps_verbatim_quotes():
    findings = [_finding("A", "hello world")]
    grounded, skipped = review._ground_findings(findings, "say hello world to everyone")
    assert grounded == findings
    assert skipped == []


def test_ground_findings_drops_quotes_not_in_the_contract():
    """A hallucinated or paraphrased anchor can never be applied, so it is
    dropped here rather than burning a redline attempt on Adeu's rejection."""
    findings = [_finding("Ghost", "a quote that is not there")]
    grounded, skipped = review._ground_findings(findings, "unrelated contract text")
    assert grounded == []
    assert len(skipped) == 1
    assert skipped[0].clause_ref == "Ghost"
    assert skipped[0].applied is False
    assert "not found verbatim" in skipped[0].detail


def test_ground_findings_preserves_order_and_partitions_correctly():
    findings = [_finding("A", "alpha"), _finding("B", "nope"), _finding("C", "gamma")]
    grounded, skipped = review._ground_findings(findings, "alpha beta gamma")
    assert [f.clause_ref for f in grounded] == ["A", "C"]
    assert [o.clause_ref for o in skipped] == ["B"]


def test_ground_findings_on_empty_input():
    assert review._ground_findings([], "any text") == ([], [])


# --- run_review orchestration ---------------------------------------------


def test_clean_pass_never_builds_the_redliner_agent(wire, tmp_path):
    """The central promise of the deterministic redline: on a pass where every
    finding anchors, no LLM is involved in redlining at all. The `wire` fixture
    fails the test if `build_redliner_agent` is even called."""
    wire([_finding()])
    out = tmp_path / "reviewed.docx"

    report = run(out)

    assert [o.applied for o in report.outcomes] == [True]
    assert Path(report.output_docx_path).exists()


def test_report_records_the_suffixed_output_path(wire, tmp_path):
    wire([_finding()])
    out = tmp_path / "reviewed.docx"

    report = run(out)

    assert report.output_docx_path == str(tmp_path / "reviewed_redlined.docx")
    assert report.contract_path == str(CONTRACT)
    assert report.contract_type == "nda"


def test_no_findings_skips_redlining_entirely(wire, tmp_path):
    """Nothing to apply means no engine run and no output file — and, again, no
    redliner agent."""
    wire([])
    out = tmp_path / "reviewed.docx"

    report = run(out)

    assert report.findings == []
    assert report.outcomes == []
    assert not (tmp_path / "reviewed_redlined.docx").exists()


def test_ungrounded_findings_never_reach_the_redline_step(wire, tmp_path):
    """A finding dropped by grounding is reported as skipped, and since nothing
    is left to apply the agent is never built."""
    wire([_finding("Ghost", "this quote is definitely not in the contract")])
    out = tmp_path / "reviewed.docx"

    report = run(out)

    assert len(report.findings) == 1  # the report still shows what the analyst found
    assert [o.applied for o in report.outcomes] == [False]
    assert "not found verbatim" in report.outcomes[0].detail


def test_unresolved_findings_escalate_and_supersede_the_deterministic_failure(monkeypatch, wire, tmp_path):
    """When the deterministic pass can't anchor something, the agent tier runs and
    its outcome replaces the deterministic rejection — the finding must not be
    reported twice."""
    applied_finding = _finding("Applied")
    stuck_finding = _finding("Stuck")
    redliner = _StubAgent(
        RedlineOutcomes(
            outcomes=[EditOutcome(clause_ref="Stuck", applied=True, detail="re-anchored and applied")]
        )
    )
    wire([applied_finding, stuck_finding], redliner=redliner)

    def _fake_apply(findings, contract_path, output_path, author):
        return RedlineResult(
            outcomes=[
                EditOutcome(clause_ref="Applied", applied=True, detail="applied as tracked change"),
                EditOutcome(clause_ref="Stuck", applied=False, detail="not applied: ambiguous"),
            ],
            unresolved=[stuck_finding],
            output_written=True,
        )

    monkeypatch.setattr(review, "apply_findings", _fake_apply)
    report = run(tmp_path / "reviewed.docx")

    assert redliner.calls == 1
    assert [(o.clause_ref, o.applied) for o in report.outcomes] == [
        ("Applied", True),
        ("Stuck", True),
    ]


def test_rejection_path_escalates_against_the_original_contract(monkeypatch, wire, tmp_path):
    """With nothing written, the agent has to start from the source document —
    not from an output file this run never produced."""
    stuck = _finding("Stuck")
    redliner = _StubAgent(
        RedlineOutcomes(outcomes=[EditOutcome(clause_ref="Stuck", applied=False, detail="skipped")])
    )
    wire([stuck], redliner=redliner)

    monkeypatch.setattr(
        review,
        "apply_findings",
        lambda findings, contract_path, output_path, author: RedlineResult(
            outcomes=[EditOutcome(clause_ref="Stuck", applied=False, detail="not applied: no match")],
            unresolved=[stuck],
            output_written=False,
        ),
    )

    seen = _spy_on_escalation(monkeypatch)
    run(tmp_path / "reviewed.docx")

    assert seen["source_path"] == CONTRACT
    assert seen["partially_applied"] is False


def test_partial_write_escalates_against_the_partially_redlined_output(monkeypatch, wire, tmp_path):
    stuck = _finding("Stuck")
    redliner = _StubAgent(
        RedlineOutcomes(outcomes=[EditOutcome(clause_ref="Stuck", applied=True, detail="ok")])
    )
    wire([_finding("Applied"), stuck], redliner=redliner)

    monkeypatch.setattr(
        review,
        "apply_findings",
        lambda findings, contract_path, output_path, author: RedlineResult(
            outcomes=[
                EditOutcome(clause_ref="Applied", applied=True, detail="applied"),
                EditOutcome(clause_ref="Stuck", applied=False, detail="not applied: ambiguous"),
            ],
            unresolved=[stuck],
            output_written=True,
        ),
    )

    seen = _spy_on_escalation(monkeypatch)
    run(tmp_path / "reviewed.docx")

    assert seen["source_path"] == tmp_path / "reviewed_redlined.docx"
    assert seen["partially_applied"] is True


# --- what the analyst is actually sent -------------------------------------
#
# Nothing used to assert this: the stub discarded its payload, so any change to
# how run_review assembles the task was invisible to the suite. These pin the
# shape so later changes to it show up as asserted behaviour rather than drift.


def test_analyst_task_carries_the_three_documents(tmp_path, wire):
    analyst = wire([_finding()])
    run(tmp_path / "reviewed.docx")

    task = analyst.last_task
    assert "## TEMPLATE" in task
    assert "## CHECKLIST" in task
    assert "## CONTRACT" in task


def test_analyst_task_orders_the_contract_last(tmp_path, wire):
    """The contract is the document being reviewed, and the one the analyst must
    quote verbatim from; the reference material precedes it."""
    analyst = wire([_finding()])
    run(tmp_path / "reviewed.docx")

    task = analyst.last_task
    assert task.index("## TEMPLATE") < task.index("## CHECKLIST") < task.index("## CONTRACT")


def test_analyst_task_carries_the_extracted_contract_text(tmp_path, wire):
    analyst = wire([_finding()])
    run(tmp_path / "reviewed.docx")

    assert UNIQUE_QUOTE in analyst.last_task.split("## CONTRACT", 1)[1]


def test_analyst_is_invoked_exactly_once(tmp_path, wire):
    analyst = wire([_finding()])
    run(tmp_path / "reviewed.docx")

    assert analyst.calls == 1


# --- the playbook -----------------------------------------------------------


def test_build_checklist_section_stacks_playbook_before_checklist():
    section = review._build_checklist_section("PLAYBOOK_BODY", "CHECKLIST_BODY")
    assert section.index("PLAYBOOK_BODY") < section.index("CHECKLIST_BODY")
    assert "### Playbook" in section
    assert "### Reviewer checklist" in section


def test_build_checklist_section_omits_the_half_that_is_missing():
    only_playbook = review._build_checklist_section("PLAYBOOK_BODY", None)
    assert "PLAYBOOK_BODY" in only_playbook
    assert "### Reviewer checklist" not in only_playbook

    only_checklist = review._build_checklist_section(None, "CHECKLIST_BODY")
    assert "CHECKLIST_BODY" in only_checklist
    assert "### Playbook" not in only_checklist


def test_build_checklist_section_says_so_when_it_has_neither():
    assert review._build_checklist_section(None, None) == "(no playbook or checklist provided)"


def test_playbook_is_injected_into_the_checklist_section(tmp_path, wire):
    """The shipped nda playbook must land between CHECKLIST and CONTRACT - being
    present somewhere in the task is not enough, it has to be in the slot the
    prompt describes as reviewer guidance."""
    analyst = wire([_finding()])
    run(tmp_path / "reviewed.docx", contract_type="nda")

    task = analyst.last_task
    marker = "Playbook — Non-disclosure agreement"
    assert task.index("## CHECKLIST") < task.index(marker) < task.index("## CONTRACT")


def test_playbook_precedes_the_user_checklist(tmp_path, wire):
    analyst = wire([_finding()])
    run(tmp_path / "reviewed.docx", contract_type="nda")

    task = analyst.last_task
    assert task.index("### Playbook") < task.index("### Reviewer checklist")


def test_report_records_the_playbook_that_was_applied(tmp_path, wire):
    wire([_finding()])
    report = run(tmp_path / "reviewed.docx", contract_type="nda")
    assert report.playbook == "nda"


def test_contract_type_without_a_playbook_still_reviews(tmp_path, wire, monkeypatch, caplog):
    """A type is reviewable on its template and checklist alone - just less
    sharply - so a missing playbook warns rather than failing.

    Patched rather than driven off a real playbook-less prompt file: every
    shipped type has a playbook, and writing one into the source tree to test
    this would both dirty the checkout and land in `load_prompt`'s lru_cache.
    """
    wire([_finding()])
    monkeypatch.setattr(review, "load_playbook", lambda contract_type: None)

    with caplog.at_level(logging.WARNING):
        report = run(tmp_path / "reviewed.docx")

    assert report.playbook is None
    assert "no playbook" in caplog.text


def test_checklist_section_falls_back_when_neither_ships(tmp_path, wire, monkeypatch):
    """Closes the no-checklist branch, which nothing exercised before."""
    analyst = wire([_finding()])
    monkeypatch.setattr(review, "load_playbook", lambda contract_type: None)

    run(tmp_path / "reviewed.docx", checklist_path=None)

    assert "(no playbook or checklist provided)" in analyst.last_task


# --- an optional template ---------------------------------------------------


def test_build_template_section_passes_a_template_through():
    assert review._build_template_section("TEMPLATE_BODY") == "TEMPLATE_BODY"


def test_build_template_section_forbids_template_deviation_when_absent():
    """The sentinel carries an instruction, not just a marker: with no standard
    form to measure against, `template_deviation` is unfalsifiable."""
    section = review._build_template_section(None)
    assert "(none provided)" in section
    assert "MUST NOT use `issue_type: template_deviation`" in section


def test_missing_template_is_never_extracted(tmp_path, wire, monkeypatch):
    """A None template must not reach extract_clean_text, which would raise."""
    wire([_finding()])
    extracted: list = []
    real_extract = review.extract_clean_text
    monkeypatch.setattr(
        review,
        "extract_clean_text",
        lambda path: extracted.append(path) or real_extract(path),
    )

    run(tmp_path / "reviewed.docx", template_path=None)

    assert None not in extracted
    assert TEMPLATE not in extracted


def test_review_runs_on_the_contract_alone(tmp_path, wire, monkeypatch):
    """Only the contract is required; everything else sharpens the review."""
    analyst = wire([_finding()])
    monkeypatch.setattr(review, "load_playbook", lambda contract_type: None)

    report = run(tmp_path / "reviewed.docx", template_path=None, checklist_path=None)

    assert report.findings
    assert "(none provided)" in analyst.last_task
    assert "(no playbook or checklist provided)" in analyst.last_task


def test_run_review_rejects_positional_paths():
    """template_path and contract_path are both Path; transposing them would
    review the wrong document and look entirely plausible doing it."""
    with pytest.raises(TypeError):
        review.run_review("nda", TEMPLATE, CONTRACT, Path("out.docx"))


# --- template_deviation with no template ------------------------------------


def test_template_deviation_is_dropped_when_no_template_was_supplied(tmp_path, wire, monkeypatch):
    """The anchor here IS in the contract, so grounding cannot be what removed
    it - this pins the new guard specifically."""
    wire([_finding(clause_ref="Title", issue_type=IssueType.TEMPLATE_DEVIATION)])
    monkeypatch.setattr(review, "load_playbook", lambda contract_type: None)

    report = run(tmp_path / "reviewed.docx", template_path=None)

    assert [o.applied for o in report.outcomes] == [False]
    assert "no template supplied" in report.outcomes[0].detail


def test_dropped_template_deviation_still_appears_in_the_report(tmp_path, wire, monkeypatch):
    """Suppressed from the document a lawyer reads, not from the JSON: the
    consumer still sees everything the analyst said."""
    wire([_finding(issue_type=IssueType.TEMPLATE_DEVIATION)])
    monkeypatch.setattr(review, "load_playbook", lambda contract_type: None)

    report = run(tmp_path / "reviewed.docx", template_path=None)

    assert [f.issue_type for f in report.findings] == [IssueType.TEMPLATE_DEVIATION]


def test_template_deviation_survives_when_a_template_is_supplied(tmp_path, wire):
    """The guard must be conditional. _finding() defaults to TEMPLATE_DEVIATION,
    so an unconditional drop would quietly empty out every other test in this
    file while leaving them green."""
    wire([_finding(issue_type=IssueType.TEMPLATE_DEVIATION)])

    report = run(tmp_path / "reviewed.docx", template_path=TEMPLATE)

    assert [o.applied for o in report.outcomes] == [True]


def test_other_issue_types_are_untouched_without_a_template(tmp_path, wire, monkeypatch):
    wire([_finding(issue_type=IssueType.UNFAVORABLE_TERM)])
    monkeypatch.setattr(review, "load_playbook", lambda contract_type: None)

    report = run(tmp_path / "reviewed.docx", template_path=None)

    assert [o.applied for o in report.outcomes] == [True]


def test_drop_helper_partitions_without_reordering():
    findings = [
        _finding(clause_ref="a", issue_type=IssueType.UNFAVORABLE_TERM),
        _finding(clause_ref="b", issue_type=IssueType.TEMPLATE_DEVIATION),
        _finding(clause_ref="c", issue_type=IssueType.TYPO),
    ]
    supported, dropped = review._drop_unsupported_template_deviations(findings, template_supplied=False)
    assert [f.clause_ref for f in supported] == ["a", "c"]
    assert [o.clause_ref for o in dropped] == ["b"]


def test_drop_helper_is_a_no_op_when_a_template_exists():
    findings = [_finding(issue_type=IssueType.TEMPLATE_DEVIATION)]
    supported, dropped = review._drop_unsupported_template_deviations(findings, template_supplied=True)
    assert supported == findings
    assert dropped == []


# --- a template that extracts to nothing -------------------------------------
#
# Both the sentinel and the template_deviation drop used to key on the *path*
# rather than the content, so a blank template gave the analyst an empty TEMPLATE
# section while still permitting deviation findings against it.


def _blank_template(monkeypatch, blank: str = "   \n\n"):
    """Make extract_clean_text return blank for TEMPLATE only."""
    real = review.extract_clean_text
    monkeypatch.setattr(
        review,
        "extract_clean_text",
        lambda path: blank if path == TEMPLATE else real(path),
    )


def test_blank_template_gets_the_no_template_sentinel(tmp_path, wire, monkeypatch):
    analyst = wire([_finding()])
    _blank_template(monkeypatch)

    run(tmp_path / "reviewed.docx", template_path=TEMPLATE)

    assert "(none provided)" in analyst.last_task


def test_blank_template_drops_template_deviation(tmp_path, wire, monkeypatch):
    """The path exists, so a path-keyed guard would keep the finding."""
    wire([_finding(issue_type=IssueType.TEMPLATE_DEVIATION)])
    _blank_template(monkeypatch)

    report = run(tmp_path / "reviewed.docx", template_path=TEMPLATE)

    assert [o.applied for o in report.outcomes] == [False]
    assert "no template supplied" in report.outcomes[0].detail


def test_blank_template_is_logged(tmp_path, wire, monkeypatch, caplog):
    wire([_finding()])
    _blank_template(monkeypatch)

    with caplog.at_level(logging.WARNING):
        run(tmp_path / "reviewed.docx", template_path=TEMPLATE)

    assert "extracted to nothing" in caplog.text


def test_a_real_template_still_counts_as_supplied(tmp_path, wire):
    """Guards the fix against over-reaching: the real fixture is not blank."""
    analyst = wire([_finding(issue_type=IssueType.TEMPLATE_DEVIATION)])

    report = run(tmp_path / "reviewed.docx", template_path=TEMPLATE)

    assert "(none provided)" not in analyst.last_task
    assert [o.applied for o in report.outcomes] == [True]


# --- failing cheaply and honestly -------------------------------------------


def test_unknown_contract_type_fails_before_any_extraction(tmp_path, monkeypatch, caplog):
    """An unknown type used to cost three .docx extractions before raising, and
    worse, the "no playbook - proceeding on template and checklist alone" warning
    fired first, telling the operator the run was continuing when it was about to
    die. Resolving the type first makes the failure cheap and honest."""
    monkeypatch.setattr(review, "get_settings", lambda: Settings(gemini_api_key="test-key"))
    extracted: list = []
    monkeypatch.setattr(review, "extract_clean_text", lambda path: extracted.append(path) or "")

    with caplog.at_level(logging.WARNING):
        with pytest.raises(FileNotFoundError):
            run(tmp_path / "reviewed.docx", contract_type="no_such_contract_type")

    assert extracted == []
    assert "no playbook" not in caplog.text


def test_every_finding_gets_exactly_one_outcome(tmp_path, wire, monkeypatch):
    """outcomes is assembled from three disjoint sources - dropped deviations,
    grounding skips, and the redline pass. A finding appearing in two of them, or
    in none, would silently skew needs_manual_attention in the summary."""
    wire(
        [
            _finding(clause_ref="grounded", issue_type=IssueType.UNFAVORABLE_TERM),
            _finding(clause_ref="dropped", issue_type=IssueType.TEMPLATE_DEVIATION),
            _finding(
                clause_ref="ungrounded",
                target_text="this phrase is definitely not in the contract",
                issue_type=IssueType.TYPO,
            ),
        ]
    )
    monkeypatch.setattr(review, "load_playbook", lambda contract_type: None)

    report = run(tmp_path / "reviewed.docx", template_path=None)

    assert len(report.outcomes) == len(report.findings) == 3
    assert sorted(o.clause_ref for o in report.outcomes) == ["dropped", "grounded", "ungrounded"]


# --- clause renumbering ------------------------------------------------------
#
# A real run replaced clause 4.2 with template text still numbered "4.1", while
# the original 4.1 survived: two clauses sharing a number and contradicting each
# other once the change was accepted.


def test_replacement_carrying_a_clause_number_is_stripped():
    findings = [
        _finding(
            target_text="Payment is due within thirty (30) days.",
            proposed_text="4.1 Payment is due within 20 business days.",
        )
    ]
    repaired, dropped = review._repair_clause_numbering(findings, NO_NUMBERED_CLAUSES)

    assert dropped == []
    assert repaired[0].proposed_text == "Payment is due within 20 business days."


@pytest.mark.parametrize(
    "prefix",
    ["4.1 ", "4.1. ", "12.3.1 ", "Clause 4.1 ", "Article 7 ", "Section 2.1 "],
)
def test_clause_number_forms_that_are_stripped(prefix):
    """The body differs from the anchor, so these are real edits wearing a stray
    number - not the pure-renumber case, which is dropped instead."""
    repaired, dropped = review._repair_clause_numbering(
        [
            _finding(
                target_text="Payment is due within thirty (30) days.",
                proposed_text=f"{prefix}Payment is due within 20 business days.",
            )
        ],
        NO_NUMBERED_CLAUSES,
    )
    assert dropped == []
    assert repaired[0].proposed_text == "Payment is due within 20 business days."


@pytest.mark.parametrize(
    "proposed",
    [
        "30 days from the payment claim.",  # leading integer, not a clause number
        "2026 is the commencement year.",
        "20 business days after acceptance.",
        "USD 20m of professional indemnity cover.",
    ],
)
def test_leading_numbers_that_are_not_clause_numbers_survive(proposed):
    """The narrow pattern is the point: monetary and duration prose begins with a
    bare integer and must not be mangled."""
    repaired, dropped = review._repair_clause_numbering(
        [_finding(target_text="something else entirely", proposed_text=proposed)], NO_NUMBERED_CLAUSES
    )
    assert dropped == []
    assert repaired[0].proposed_text == proposed


def test_numbered_anchor_keeps_its_replacement_number():
    """Asymmetric by design. When the anchor itself carries a number the analyst
    is quoting a whole numbered clause, and the replacement should keep one."""
    findings = [
        _finding(
            target_text="4.2 Payment is due within thirty (30) days.",
            proposed_text="4.2 Payment is due within 20 business days.",
        )
    ]
    repaired, dropped = review._repair_clause_numbering(findings, NO_NUMBERED_CLAUSES)

    assert dropped == []
    assert repaired[0].proposed_text == "4.2 Payment is due within 20 business days."


def test_a_replacement_that_only_renumbers_is_dropped():
    """Once the number goes there is no edit left. Letting it through would slip
    past _proposed_differs_from_target - model_copy does not re-run validators -
    and emit a silent comment-only edit."""
    findings = [_finding(target_text="Payment is due.", proposed_text="4.1 Payment is due.")]
    repaired, dropped = review._repair_clause_numbering(findings, NO_NUMBERED_CLAUSES)

    assert repaired == []
    assert dropped[0].applied is False
    assert "only renumbered" in dropped[0].detail


def test_comment_only_findings_are_untouched():
    findings = [_finding(proposed_text=None)]
    repaired, dropped = review._repair_clause_numbering(findings, NO_NUMBERED_CLAUSES)
    assert repaired == findings
    assert dropped == []


def test_thai_headings_and_sub_list_items_are_not_mistaken_for_clause_numbers():
    """The real Thai fixture numbers clauses as "**ข้อ 4.**" headings and carries
    bare "1." sub-list items inside clause bodies. A greedy pattern would strip
    both."""
    for proposed in ("**ข้อ 4. การเปิดเผย**", "1. จำกัดการเปิดเผยข้อมูล", "**1. ผู้เปิดเผยข้อมูล**"):
        repaired, dropped = review._repair_clause_numbering(
            [_finding(target_text="ระยะเวลา 3 ปี", proposed_text=proposed)], NO_NUMBERED_CLAUSES
        )
        assert dropped == []
        assert repaired[0].proposed_text == proposed


def test_clause_numbering_guard_is_wired_into_run_review(tmp_path, wire, monkeypatch):
    """The unit tests above call the helper directly, so they pass whether or not
    run_review actually calls it. This one fails if the guard is unwired."""
    numbered = _finding(
        clause_ref="Payment",
        target_text=UNIQUE_QUOTE,
        proposed_text=f"4.1 {UNIQUE_QUOTE} (revised)",
        issue_type=IssueType.UNFAVORABLE_TERM,
    )
    wire([numbered])
    monkeypatch.setattr(review, "load_playbook", lambda contract_type: None)

    seen: list = []
    real_apply = review.apply_findings

    def _spy(findings, **kwargs):
        seen.extend(findings)
        return real_apply(findings, **kwargs)

    monkeypatch.setattr(review, "apply_findings", _spy)
    run(tmp_path / "reviewed.docx", template_path=None)

    assert seen, "nothing reached the redline stage"
    assert seen[0].proposed_text == f"{UNIQUE_QUOTE} (revised)"


# --- inserting a clause without destroying the one it anchors to -------------
#
# Adeu has no insert operation, so an insertion is a ModifyText whose new_text
# must contain the whole anchor. A real run overwrote an unrelated
# clause because the replacement carried only the new material.

INSERT_ANCHOR = "7.1 Access. The Client will provide access to its premises."
NEW_CLAUSE = "7.2 Suspension. The Consultant may suspend the Services on written notice."


def test_insertion_that_would_replace_its_anchor_is_repaired():
    findings = [
        _finding(
            issue_type=IssueType.MISSING_CLAUSE,
            target_text=INSERT_ANCHOR,
            proposed_text=NEW_CLAUSE,
        )
    ]
    (repaired,) = review._preserve_insertion_anchor(findings)

    assert INSERT_ANCHOR in repaired.proposed_text
    assert NEW_CLAUSE in repaired.proposed_text
    assert repaired.proposed_text.index(INSERT_ANCHOR) < repaired.proposed_text.index(NEW_CLAUSE)
    assert "rather than replacing it" in repaired.rationale


def test_insertion_that_already_carries_its_anchor_is_left_alone():
    proposed = f"{INSERT_ANCHOR}\n\n{NEW_CLAUSE}"
    findings = [
        _finding(
            issue_type=IssueType.MISSING_CLAUSE,
            target_text=INSERT_ANCHOR,
            proposed_text=proposed,
        )
    ]
    (repaired,) = review._preserve_insertion_anchor(findings)
    assert repaired.proposed_text == proposed


@pytest.mark.parametrize(
    "issue_type",
    [IssueType.UNFAVORABLE_TERM, IssueType.COMPLIANCE_RISK, IssueType.TEMPLATE_DEVIATION],
)
def test_non_additive_findings_may_replace_their_anchor(issue_type):
    """Only missing_clause is additive. Every other type is changing wording that
    is already there, where dropping part of the anchor is the entire point."""
    findings = [
        _finding(
            issue_type=issue_type,
            target_text="liability is unlimited",
            proposed_text="liability is capped at fees paid",
        )
    ]
    (repaired,) = review._preserve_insertion_anchor(findings)
    assert repaired.proposed_text == "liability is capped at fees paid"


# --- not silently deleting the rest of an edited clause ----------------------

TERMINATION = (
    "Either party may terminate this Agreement on thirty (30) days written notice. "
    "The Client will pay only for deliverables accepted before the termination date."
)


def test_edit_that_keeps_one_sentence_and_drops_another_becomes_a_comment():
    findings = [
        _finding(
            target_text=TERMINATION,
            proposed_text="The Client will pay for all work performed to the date of termination.",
        )
    ]
    (repaired,) = review._refuse_content_dropping_edits(findings)

    assert repaired.proposed_text is None, "must not apply an edit that drops the notice sentence"
    assert "Suggested change:" in repaired.rationale
    assert "all work performed" in repaired.rationale


def test_a_wholesale_rewrite_is_still_applied():
    """Nothing survives verbatim, so this is a rewrite rather than a clause that
    lost a sentence nobody was reviewing."""
    findings = [
        _finding(
            target_text=TERMINATION,
            proposed_text=(
                "Either party may terminate on sixty (60) days notice, and the Client will "
                "pay for all work performed to that date."
            ),
        )
    ]
    (repaired,) = review._refuse_content_dropping_edits(findings)
    assert repaired.proposed_text is not None


def test_a_single_sentence_anchor_is_never_downgraded():
    """Narrow anchors are what the prompt asks for; they cannot lose a sibling
    sentence because they contain none."""
    findings = [
        _finding(
            target_text="The fee is payable within thirty (30) days.",
            proposed_text="The fee is payable within 20 business days.",
        )
    ]
    (repaired,) = review._refuse_content_dropping_edits(findings)
    assert repaired.proposed_text == "The fee is payable within 20 business days."


# --- never creating a duplicate clause number --------------------------------

NUMBERED_DOC = """## 9.1 Data
The Client owns the data.

## 9.2 Telemetry
The Client may access telemetry.

## 10.1 Term
This Agreement runs for three years.
"""


def test_a_replacement_numbered_for_an_existing_clause_loses_the_number():
    """A real run produced 9.2, 10.2 and 18.2 twice each in one document."""
    findings = [
        _finding(
            target_text="9.1 Data",
            proposed_text="9.2 Data. The Consultant retains a copy of all data.",
        )
    ]
    repaired, dropped = review._repair_clause_numbering(findings, NUMBERED_DOC)

    assert dropped == []
    assert not repaired[0].proposed_text.startswith("9.2")
    assert "still needs a number" in repaired[0].rationale
    assert "renumbering" in repaired[0].rationale


def test_editing_a_clause_in_place_keeps_its_own_number():
    findings = [
        _finding(
            target_text="9.1 Data\nThe Client owns the data.",
            proposed_text="9.1 Data\nThe Consultant retains a copy of all data.",
        )
    ]
    repaired, dropped = review._repair_clause_numbering(findings, NUMBERED_DOC)

    assert dropped == []
    assert repaired[0].proposed_text.startswith("9.1")


def test_an_unused_number_is_left_alone():
    """Only a collision is a problem. A genuinely free number is the right answer."""
    findings = [
        _finding(
            target_text="10.1 Term",
            proposed_text="10.2 Renewal. This Agreement does not renew automatically.",
        )
    ]
    repaired, dropped = review._repair_clause_numbering(findings, NUMBERED_DOC)

    assert dropped == []
    assert repaired[0].proposed_text.startswith("10.2")


def test_clause_numbers_in_reads_headings_and_bold_markers():
    assert _NUMBERS(NUMBERED_DOC) == {"9.1", "9.2", "10.1"}
    assert _NUMBERS("**4.1** Fee\nPayable monthly.") == {"4.1"}
    assert "3" not in _NUMBERS("USD 3,000,000 of cover is required.")


_NUMBERS = review._clause_numbers_in


# --- the new guards are actually wired in ------------------------------------
#
# The unit tests above call the helpers directly, so they pass whether or not
# run_review invokes them. These fail if a guard is unwired - the failure mode
# that slipped through once already.


def _spy_on_redline(monkeypatch) -> list:
    seen: list = []
    real = review.apply_findings

    def _spy(findings, **kwargs):
        seen.extend(findings)
        return real(findings, **kwargs)

    monkeypatch.setattr(review, "apply_findings", _spy)
    return seen


def test_insertion_guard_is_wired_into_run_review(tmp_path, wire, monkeypatch):
    wire(
        [
            _finding(
                clause_ref="Suspension",
                issue_type=IssueType.MISSING_CLAUSE,
                target_text=UNIQUE_QUOTE,
                proposed_text="A wholly new clause with none of the anchor in it.",
            )
        ]
    )
    monkeypatch.setattr(review, "load_playbook", lambda contract_type: None)
    seen = _spy_on_redline(monkeypatch)

    run(tmp_path / "reviewed.docx", template_path=None)

    assert seen, "nothing reached the redline stage"
    assert UNIQUE_QUOTE in seen[0].proposed_text, "the anchor would have been deleted"


# A two-sentence termination clause, quoted exactly so grounding keeps it. The
# Thai NDA cannot serve here: Thai does not use full stops, so there are no
# sentence boundaries to detect. Built per test rather than committed, so the
# whole contract is readable here.
TERMINATION = (
    "The Client may terminate this Agreement at any time on two (2) days notice. "
    "The Client will not pay for work in progress at the date of termination."
)
TRUNCATING_EDIT = "The Client will pay for all work performed to the date of termination."


def _english_contract(path: Path) -> Path:
    from docx import Document

    document = Document()
    document.add_heading("Consultancy Services Agreement", level=1)
    document.add_paragraph("1. Parties")
    document.add_paragraph("This Agreement is made between the Client and the Consultant.")
    document.add_paragraph("12. Termination")
    document.add_paragraph(TERMINATION)
    document.save(path)
    return path


def test_content_dropping_guard_is_wired_into_run_review(tmp_path, wire, monkeypatch):
    """Fixing the payment sentence must not delete the notice sentence with it."""
    wire(
        [
            _finding(
                clause_ref="12",
                issue_type=IssueType.UNFAVORABLE_TERM,
                target_text=TERMINATION,
                proposed_text=TRUNCATING_EDIT,
            )
        ]
    )
    monkeypatch.setattr(review, "load_playbook", lambda contract_type: None)
    seen = _spy_on_redline(monkeypatch)

    review.run_review(
        contract_type="consultancy_agreement",
        contract_path=_english_contract(tmp_path / "contract.docx"),
        output_path=tmp_path / "reviewed.docx",
    )

    assert seen, "the finding never reached the redline stage"
    assert seen[0].proposed_text is None, "a truncating edit must not be applied"
    assert TRUNCATING_EDIT in seen[0].rationale, "the proposal must survive as a comment"
