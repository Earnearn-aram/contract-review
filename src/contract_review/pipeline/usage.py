"""Token accounting for a review, and the cost estimate derived from it.

Tokens are measured; cost is estimated. The distinction is the whole design
here: `collect_usage` reports what the provider actually billed tokens for,
while `estimate_cost` returns `None` unless someone has configured real rates.
A made-up dollar figure shown to a legal team reads as fact, the same way an
unfalsifiable `template_deviation` rationale does - so the honest answer to "we
do not know the price" is to show the token counts and no money at all.
"""

from langchain_core.callbacks import UsageMetadataCallbackHandler

from contract_review.config import Settings
from contract_review.schemas import ModelUsage

PER_MILLION = 1_000_000


def collect_usage(handler: UsageMetadataCallbackHandler) -> dict[str, ModelUsage]:
    """Per-model token totals gathered across every call in a run.

    The handler accumulates `AIMessage.usage_metadata` keyed by model, so one
    handler passed to both agents covers the analyst and any escalation to the
    redliner without either having to know it is being counted.
    """
    usage: dict[str, ModelUsage] = {}
    for model, totals in handler.usage_metadata.items():
        details = totals.get("output_token_details") or {}
        usage[model] = ModelUsage(
            input_tokens=totals.get("input_tokens", 0),
            output_tokens=totals.get("output_tokens", 0),
            total_tokens=totals.get("total_tokens", 0),
            # Gemini bills thinking as output, so this is a subset of
            # output_tokens rather than something to add on top.
            reasoning_tokens=details.get("reasoning"),
        )
    return usage


def estimate_cost(usage: dict[str, ModelUsage], settings: Settings) -> float | None:
    """USD for a run, or None when no rates are configured.

    Both rates are required: pricing input alone would silently undercount, and
    a number that is quietly wrong is worse here than no number. The configured
    pair is applied to every model in `usage`, which holds because the pipeline
    runs one model - `contract_review_model` - for both agents.
    """
    rate_in = settings.usd_per_mtok_input
    rate_out = settings.usd_per_mtok_output
    if rate_in is None or rate_out is None or not usage:
        return None
    return sum(
        (totals.input_tokens * rate_in + totals.output_tokens * rate_out) / PER_MILLION
        for totals in usage.values()
    )
