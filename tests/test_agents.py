"""Regression tests for the harness profile — no API key, no LLM, no network.

Building an agent only constructs the graph; nothing is sent to the provider, so
a dummy key is enough.
"""

import pytest

from contract_review.prompts.loader import list_contract_types

MODEL = "google_genai:gemini-2.5-flash"


@pytest.fixture(autouse=True)
def _dummy_api_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-used")
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key-not-used")


def _tool_names(agent) -> list[str]:
    node = agent.nodes.get("tools")
    if node is None:
        return []
    return sorted(node.bound._tools_by_name)


def test_redliner_does_not_expose_the_task_tool():
    """`create_deep_agent` auto-adds a `general-purpose` subagent and the `task`
    tool that spawns it. We never configured that subagent — when the redliner hit
    a tool error it delegated to boilerplate that had none of our instructions and
    re-read a document the parent had already read."""
    from contract_review.agents.graph import build_redliner_agent

    names = _tool_names(build_redliner_agent(MODEL))
    assert "task" not in names
    assert {"adeu_read_docx", "adeu_apply_changes"} <= set(names)


def test_analyst_does_not_expose_the_task_tool():
    """The analyst has no tools of its own, so `task` there is pure token overhead."""
    from contract_review.agents.graph import build_analyst_agent

    assert "task" not in _tool_names(build_analyst_agent(MODEL, "nda"))


@pytest.mark.parametrize("contract_type", list_contract_types())
def test_every_shipped_contract_type_builds_an_analyst(contract_type):
    """A prompt fault - an unescaped brace, a stray placeholder - only surfaces
    when the prompt is actually formatted and handed to create_deep_agent. Pinning
    just "nda" would let a broken new type ship and fail on the first real run.
    """
    from contract_review.agents.graph import build_analyst_agent

    assert build_analyst_agent(MODEL, contract_type) is not None


def test_unknown_contract_type_fails_at_agent_build():
    from contract_review.agents.graph import build_analyst_agent

    with pytest.raises(FileNotFoundError):
        build_analyst_agent(MODEL, "no_such_contract_type")


def test_traversing_contract_type_is_refused_at_agent_build():
    """The CLI's choice list makes this unreachable from the command line, but
    run_review is a library entry point too."""
    from contract_review.agents.graph import build_analyst_agent

    with pytest.raises(ValueError):
        build_analyst_agent(MODEL, "../generate_redline")
