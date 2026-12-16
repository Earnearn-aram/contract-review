from enum import StrEnum

from pydantic import BaseModel, Field, model_validator
from pydantic.json_schema import SkipJsonSchema


class Severity(StrEnum):
    """Risk level of a finding, in ascending order of concern.

    Ordered lowest-first so `max()` over a set of findings yields the overall
    contract risk (see `ReviewSummary.overall_risk`).
    """

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


# Ascending risk, for max()/sorting. StrEnum compares alphabetically, which
# would rank "critical" below "low", so ordering is expressed explicitly.
SEVERITY_ORDER: dict[Severity, int] = {
    Severity.LOW: 0,
    Severity.MEDIUM: 1,
    Severity.HIGH: 2,
    Severity.CRITICAL: 3,
}


class IssueType(StrEnum):
    """What kind of defect a finding is, independent of how risky it is.

    Severity answers "how much should we worry"; this answers "what is it", which
    is what lets the legal team route work - typos to a proofreader, compliance
    risk to a specialist - and skim a contract by failure mode.
    """

    TYPO = "typo"
    """Spelling, grammar, or number formatting with no legal effect."""

    MISSING_FIELD = "missing_field"
    """A blank or placeholder never filled in: dates, party names, addresses, amounts."""

    MISSING_CLAUSE = "missing_clause"
    """A provision the template or checklist requires is absent entirely."""

    INCONSISTENCY = "inconsistency"
    """Two places in the contract contradict each other.
    Requires `conflicts_with` naming the other location."""

    TEMPLATE_DEVIATION = "template_deviation"
    """The clause exists but its wording departs from the approved template."""

    UNFAVORABLE_TERM = "unfavorable_term"
    """Enforceable, but commercially one-sided against us."""

    AMBIGUOUS_LANGUAGE = "ambiguous_language"
    """Vague or undefined wording that invites a dispute over meaning, including a
    capitalized defined term that is used but never defined."""

    COMPLIANCE_RISK = "compliance_risk"
    """Conflicts with law or regulation, or is likely unenforceable (e.g. PDPA
    handling of personal data, an unlimited perpetual confidentiality term)."""


class ReviewEffort(StrEnum):
    """How much human review the contract needs, in ascending order."""

    LIGHT = "light"
    MODERATE = "moderate"
    SUBSTANTIAL = "substantial"
    EXTENSIVE = "extensive"


class ClauseFinding(BaseModel):
    """One issue the analyst subagent found, grounded to an exact document quote."""

    clause_ref: str = Field(description="Short human label for the clause/section, e.g. 'Term (Section 4)'.")
    target_text: str = Field(
        min_length=1,
        description="Exact quote from the contract this finding anchors to. Must appear verbatim in the doc.",
    )
    issue: str = Field(min_length=1, description="What is wrong, in one or two sentences.")
    issue_type: IssueType = Field(description="What kind of defect this is.")
    severity: Severity = Field(description="How much risk this carries.")
    conflicts_with: str | None = Field(
        default=None,
        description=(
            "For issue_type='inconsistency' ONLY, and required there: an exact verbatim quote of the "
            "OTHER place in the contract that this text contradicts, so the reviewer can see both "
            "sides of the conflict."
        ),
    )
    proposed_text: str | None = Field(
        default=None,
        description=(
            "Replacement text if a redline edit is proposed. None means comment-only, no text change."
        ),
    )
    rationale: str = Field(
        min_length=1, description="Why this change is recommended, for the review comment."
    )

    @model_validator(mode="after")
    def _proposed_differs_from_target(self) -> "ClauseFinding":
        if self.proposed_text is not None and self.proposed_text == self.target_text:
            raise ValueError(
                "proposed_text must differ from target_text, or be omitted for a comment-only finding"
            )
        return self

    @model_validator(mode="after")
    def _inconsistency_cites_the_other_location(self) -> "ClauseFinding":
        """An inconsistency finding that doesn't say what it conflicts with sends the
        reviewer hunting through the document for the other half."""
        if self.issue_type is IssueType.INCONSISTENCY and not (self.conflicts_with or "").strip():
            raise ValueError(
                "conflicts_with is required for issue_type='inconsistency': quote the other passage "
                "in the contract that this text contradicts"
            )
        return self


class SigningRecommendation(StrEnum):
    """The analyst's bottom line, in ascending order of concern.

    An enum rather than prose because it is the one part of the assessment the
    legal team acts on directly and may want to filter or aggregate across
    contracts - and because it can then be checked against the findings.
    """

    ACCEPTABLE = "acceptable"
    SIGN_WITH_MINOR_FIXES = "sign_with_minor_fixes"
    NEGOTIATE_FIRST = "negotiate_first"
    DO_NOT_SIGN = "do_not_sign"


RECOMMENDATION_ORDER: dict[SigningRecommendation, int] = {
    SigningRecommendation.ACCEPTABLE: 0,
    SigningRecommendation.SIGN_WITH_MINOR_FIXES: 1,
    SigningRecommendation.NEGOTIATE_FIRST: 2,
    SigningRecommendation.DO_NOT_SIGN: 3,
}


class ContractAssessment(BaseModel):
    """The narrative on the contract as a whole, structured as a legal memo.

    A lawyer reading "this contract is skewed toward the disclosing party" asks
    "based on which clauses?" immediately - so the narrative is split along the
    reasoning chain a legal reader already thinks in (conclusion, basis,
    consequence, action) rather than left as one paragraph. Each part is still
    prose, written in the contract's own language.

    Every field is optional: the findings are the deliverable, and a validation
    bounce over the narrative would cost the entire analysis. Whatever the
    analyst provides is rendered; whatever it omits is skipped.
    """

    position: str = Field(
        default="",
        description=(
            "CONCLUSION. Whether the contract is balanced or skewed, and if skewed, toward which "
            "party. One or two sentences."
        ),
    )
    basis: str = Field(
        default="",
        description=(
            "EVIDENCE. The pattern across clauses that supports `position`, citing the specific "
            "clause references it rests on so a reviewer can verify it. This is the part the "
            "finding counts cannot show. Do not re-list every finding."
        ),
    )
    impact: str = Field(
        default="",
        description="CONSEQUENCE. What we are exposed to if this is signed as drafted.",
    )
    recommendation: SigningRecommendation | None = Field(
        default=None, description="ACTION. The bottom line on signing."
    )


class ClauseFindings(BaseModel):
    """Structured output contract for the analyst subagent."""

    findings: list[ClauseFinding] = Field(default_factory=list)
    assessment: ContractAssessment | None = Field(
        default=None, description="Narrative assessment of the contract as a whole."
    )


class EditOutcome(BaseModel):
    clause_ref: str
    applied: bool
    detail: str
    # Which finding this outcome is about. `clause_ref` alone cannot say: it is
    # a human label, nothing makes it unique, and the outcomes list is not in
    # findings order (template drops, then grounding drops, then refusals, then
    # the redline's own). Every producer sets it from the finding it holds, so
    # a reader pairing outcomes to findings can key on (clause_ref, target_text)
    # instead of guessing by position.
    #
    # Hidden from the JSON schema: EditOutcome is also the redliner agent's
    # structured-output shape, and the model should neither see nor fill this -
    # `_escalate_to_agent` stamps it from the finding it asked about.
    target_text: SkipJsonSchema[str | None] = None


class RedlineOutcomes(BaseModel):
    """Structured output contract for the redliner subagent."""

    outcomes: list[EditOutcome] = Field(default_factory=list)


class ReviewSummary(BaseModel):
    """Contract-level picture for the legal team: how worried to be, and how much
    work the review will take. Computed deterministically from the findings - it is
    arithmetic over data the analyst already produced, so it costs no tokens.
    """

    assessment: ContractAssessment | None = Field(
        default=None, description="The analyst's narrative, or None when it provided none."
    )
    coherence_note: str = Field(
        default="",
        description=(
            "Set when the analyst's signing recommendation is softer than its own findings justify "
            "- e.g. 'acceptable' alongside open critical findings. A contradiction a legal reader "
            "must see rather than have silently resolved for them."
        ),
    )
    overall_risk: Severity | None = Field(
        default=None, description="Highest severity present. None when there are no findings."
    )
    review_effort: ReviewEffort
    total_findings: int
    clauses_flagged: int
    by_severity: dict[Severity, int] = Field(default_factory=dict)
    by_issue_type: dict[IssueType, int] = Field(default_factory=dict)
    edits_proposed: int = Field(description="Findings carrying concrete replacement wording.")
    comments_only: int = Field(description="Findings raised for human judgement, with no edit.")
    edits_applied: int = Field(description="Findings that landed in the output document.")
    needs_manual_attention: int = Field(
        description="Findings that could not be applied automatically and need a human."
    )
    top_concerns: list[str] = Field(
        default_factory=list,
        description="Critical and high findings, worst first, as '[SEVERITY] clause_ref - issue_type'.",
    )


class ModelUsage(BaseModel):
    """Tokens one model was billed for across a run."""

    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    reasoning_tokens: int | None = Field(
        default=None,
        description=(
            "Thinking tokens, when the provider reports them. A subset of `output_tokens` "
            "rather than an addition to it - Gemini bills thinking as output."
        ),
    )


class ReviewReport(BaseModel):
    contract_type: str
    playbook: str | None = Field(
        default=None,
        description=(
            "Contract type whose playbook was applied, or None when none shipped. "
            "A review run without one is a thinner review, and the report should say so."
        ),
    )
    contract_path: str
    output_docx_path: str
    summary: ReviewSummary
    findings: list[ClauseFinding]
    outcomes: list[EditOutcome]
    usage: dict[str, ModelUsage] = Field(
        default_factory=dict,
        description="Tokens per model. Empty when the run made no model call, e.g. an all-stubbed test.",
    )
    cost_usd: float | None = Field(
        default=None,
        description=(
            "Estimated spend, or None when no per-token rates are configured. None means "
            "'not priced', never 'free' - a guessed figure reads to a reader as a measured one."
        ),
    )
