from typing import Any

from deepagents import (
    GeneralPurposeSubagentProfile,
    HarnessProfile,
    create_deep_agent,
    register_harness_profile,
)
from langchain_adeu import AdeuApplyChanges, AdeuReadDocx

from contract_review.prompts.loader import load_analyst_prompt, load_prompt
from contract_review.schemas import ClauseFindings, RedlineOutcomes

# `create_deep_agent` auto-registers a `general-purpose` subagent (plus the
# `task` tool that spawns it) unless told not to. We never configured that
# subagent, so it carries generic boilerplate instead of our prompts: when the
# redliner hit a tool error it delegated to it, and the subagent rediscovered
# the filesystem from scratch (glob -> glob -> ls -> glob) and re-read a
# document the parent had already read. Disabling it removes both the detour
# and the `task` schema from every request's token budget - with the default
# off and no synchronous subagents passed (we pass none), `task` is not exposed
# at all. The analyst benefits too: it has no tools, so `task` there is pure
# overhead.
#
# Registration is process-global, additive, and keyed by provider, so it is
# done once at import. Note `deepagents.profiles` is marked beta - this API may
# shift on upgrade.
register_harness_profile(
    "google_genai",
    HarnessProfile(general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False)),
)


def build_analyst_agent(model: str, contract_type: str) -> Any:
    """Read-only subagent: no docx-mutating tools, structured `ClauseFindings` output."""
    system_prompt = load_analyst_prompt(contract_type)
    return create_deep_agent(
        model=model,
        system_prompt=system_prompt,
        response_format=ClauseFindings,
    )


def build_redliner_agent(model: str) -> Any:
    """Last-resort redlining tier: only ever sees findings the deterministic pass
    could not anchor (see `pipeline.redline.apply_findings`), where re-reading the
    document and re-anchoring the quote is genuine work worth a model.
    """
    system_prompt = load_prompt("generate_redline")
    return create_deep_agent(
        model=model,
        tools=[AdeuReadDocx(), AdeuApplyChanges()],
        system_prompt=system_prompt,
        response_format=RedlineOutcomes,
    )
