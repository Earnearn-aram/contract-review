"""Tests for token accounting and the cost estimate in `pipeline/usage.py`.

No model is called. The agent stub writes into the very handler `run_review`
handed it, which is what lets the end-to-end tests below prove the whole chain -
handler created, passed to the agent, collected, priced, carried in the report -
without a provider ever being involved.
"""

from pathlib import Path

import pytest
from langchain_core.callbacks import UsageMetadataCallbackHandler

from contract_review.config import Settings
from contract_review.pipeline import review
from contract_review.pipeline.redline import RedlineResult
from contract_review.pipeline.usage import collect_usage, estimate_cost
from contract_review.schemas import (
    ClauseFinding,
    ClauseFindings,
    EditOutcome,
    IssueType,
    ModelUsage,
    RedlineOutcomes,
    Severity,
)

DATA = Path(__file__).resolve().parents[1] / "data"
CONTRACT = DATA / "mock_nda_filled.docx"
MODEL = "gemini-2.5-flash"


def _handler(**usage) -> UsageMetadataCallbackHandler:
    handler = UsageMetadataCallbackHandler()
    handler.usage_metadata = dict(usage)
    return handler


def _priced(**overrides) -> Settings:
    base = {
        "gemini_api_key": "test-key",
        "usd_per_mtok_input": 0.30,
        "usd_per_mtok_output": 2.50,
    }
    base.update(overrides)
    return Settings(**base)


# --- collect_usage --------------------------------------------------------


def test_collects_per_model_totals():
    handler = _handler(**{MODEL: {"input_tokens": 12_000, "output_tokens": 3_400, "total_tokens": 15_400}})

    assert collect_usage(handler) == {
        MODEL: ModelUsage(input_tokens=12_000, output_tokens=3_400, total_tokens=15_400)
    }


def test_reasoning_tokens_are_read_from_output_details():
    """Thinking is billed as output, so it is reported as a subset rather than
    added on top - a reader who summed them would overstate the spend."""
    handler = _handler(
        **{
            MODEL: {
                "input_tokens": 100,
                "output_tokens": 900,
                "total_tokens": 1_000,
                "output_token_details": {"reasoning": 700},
            }
        }
    )

    usage = collect_usage(handler)[MODEL]
    assert usage.reasoning_tokens == 700
    assert usage.output_tokens == 900


def test_a_run_that_called_no_model_collects_nothing():
    assert collect_usage(UsageMetadataCallbackHandler()) == {}


# --- estimate_cost --------------------------------------------------------


def test_prices_a_run_from_the_configured_rates():
    usage = {MODEL: ModelUsage(input_tokens=1_000_000, output_tokens=100_000)}

    # 1.00 Mtok in at $0.30 + 0.10 Mtok out at $2.50
    assert estimate_cost(usage, _priced()) == pytest.approx(0.30 + 0.25)


def test_sums_across_models():
    usage = {
        MODEL: ModelUsage(input_tokens=1_000_000, output_tokens=0),
        "gemini-2.5-pro": ModelUsage(input_tokens=1_000_000, output_tokens=0),
    }

    assert estimate_cost(usage, _priced()) == pytest.approx(0.60)


@pytest.mark.parametrize(
    "missing",
    [{"usd_per_mtok_input": None}, {"usd_per_mtok_output": None}],
)
def test_one_missing_rate_means_no_price_at_all(missing):
    """Pricing input alone would quietly undercount. A figure that is wrong in a
    direction nobody can see is worse than no figure."""
    usage = {MODEL: ModelUsage(input_tokens=1_000_000, output_tokens=1_000_000)}

    assert estimate_cost(usage, _priced(**missing)) is None


def test_unpriced_by_default():
    usage = {MODEL: ModelUsage(input_tokens=1_000_000, output_tokens=1_000_000)}

    assert estimate_cost(usage, Settings(gemini_api_key="test-key")) is None


def test_no_usage_is_unpriced_rather_than_zero():
    """Zero would read as 'this run was free' instead of 'nothing was measured'."""
    assert estimate_cost({}, _priced()) is None


# --- end to end through run_review ---------------------------------------


class _BillingAgent:
    """Stub that bills tokens against whichever handler it was handed."""

    def __init__(self, response, *, input_tokens=0, output_tokens=0):
        self._response = response
        self._usage = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        }
        self.configs: list[dict | None] = []

    def invoke(self, _payload, config=None):
        self.configs.append(config)
        for handler in (config or {}).get("callbacks", []):
            if isinstance(handler, UsageMetadataCallbackHandler):
                billed = handler.usage_metadata.setdefault(
                    MODEL, {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
                )
                for key, value in self._usage.items():
                    billed[key] += value
        return {"structured_response": self._response}


def _finding() -> ClauseFinding:
    return ClauseFinding(
        clause_ref="Title",
        target_text="Non-Disclosure Agreement",
        issue="an issue",
        issue_type=IssueType.UNFAVORABLE_TERM,
        severity=Severity.LOW,
        proposed_text=None,
        rationale="a rationale",
    )


def _run(monkeypatch, tmp_path, analyst, *, settings, redline=None):
    monkeypatch.setattr(review, "build_analyst_agent", lambda model, contract_type: analyst)
    monkeypatch.setattr(review, "get_settings", lambda: settings)
    monkeypatch.setattr(
        review,
        "apply_findings",
        lambda findings, **kwargs: (
            redline
            or RedlineResult(
                outcomes=[EditOutcome(clause_ref="Title", applied=True, detail="applied")],
                unresolved=[],
                output_written=True,
            )
        ),
    )
    monkeypatch.setattr(
        review,
        "build_redliner_agent",
        lambda model: (_ for _ in ()).throw(AssertionError("redliner must not run")),
    )
    return review.run_review(
        contract_type="nda",
        contract_path=CONTRACT,
        output_path=tmp_path / "out.docx",
    )


def test_the_report_carries_tokens_the_agents_actually_billed(tmp_path, monkeypatch):
    analyst = _BillingAgent(ClauseFindings(findings=[_finding()]), input_tokens=8_000, output_tokens=2_000)

    report = _run(monkeypatch, tmp_path, analyst, settings=_priced())

    assert report.usage[MODEL].input_tokens == 8_000
    assert report.usage[MODEL].output_tokens == 2_000
    # 0.008 Mtok in at $0.30 + 0.002 Mtok out at $2.50
    assert report.cost_usd == pytest.approx(0.0024 + 0.005)


def test_tokens_are_still_reported_when_no_rates_are_configured(tmp_path, monkeypatch):
    """The point of the split: measurement always, pricing only when asked for."""
    analyst = _BillingAgent(ClauseFindings(findings=[_finding()]), input_tokens=8_000, output_tokens=2_000)

    report = _run(monkeypatch, tmp_path, analyst, settings=Settings(gemini_api_key="test-key"))

    assert report.usage[MODEL].total_tokens == 10_000
    assert report.cost_usd is None


def test_the_usage_handler_reaches_the_analyst(tmp_path, monkeypatch):
    analyst = _BillingAgent(ClauseFindings(findings=[_finding()]))

    _run(monkeypatch, tmp_path, analyst, settings=_priced())

    callbacks = (analyst.configs[-1] or {}).get("callbacks", [])
    assert any(isinstance(c, UsageMetadataCallbackHandler) for c in callbacks)


def test_the_escalation_tier_bills_into_the_same_totals(tmp_path, monkeypatch):
    """The redliner only runs on a bad pass, and its spend is exactly the spend
    someone asking 'why did this review cost that much' needs to see."""
    finding = _finding()
    analyst = _BillingAgent(ClauseFindings(findings=[finding]), input_tokens=8_000, output_tokens=2_000)
    redliner = _BillingAgent(
        RedlineOutcomes(outcomes=[EditOutcome(clause_ref="Title", applied=True, detail="agent placed it")]),
        input_tokens=5_000,
        output_tokens=1_000,
    )
    monkeypatch.setattr(review, "build_analyst_agent", lambda model, contract_type: analyst)
    monkeypatch.setattr(review, "get_settings", lambda: _priced())
    monkeypatch.setattr(review, "build_redliner_agent", lambda model: redliner)
    monkeypatch.setattr(
        review,
        "apply_findings",
        lambda findings, **kwargs: RedlineResult(
            outcomes=[EditOutcome(clause_ref="Title", applied=False, detail="ambiguous")],
            unresolved=[finding],
            output_written=False,
        ),
    )

    report = review.run_review(contract_type="nda", contract_path=CONTRACT, output_path=tmp_path / "out.docx")

    assert report.usage[MODEL].input_tokens == 13_000
    assert report.usage[MODEL].output_tokens == 3_000
