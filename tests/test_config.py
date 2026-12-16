"""Tests for `config.py`.

`chat_model_id` looks trivial, but its provider prefix is a cross-file
invariant: `agents/graph.py` registers its harness profile under the provider
key `"google_genai"`, and deepagents only applies that profile to models whose
spec carries the same provider. If the two ever drift, the profile silently
stops applying and the `task` tool quietly comes back into every request.
"""

import re
from pathlib import Path

from contract_review.config import Settings

GRAPH_SOURCE = Path(__file__).resolve().parents[1] / "src/contract_review/agents/graph.py"


def _settings(**overrides) -> Settings:
    return Settings(gemini_api_key="test-key", **overrides)


def test_chat_model_id_uses_the_langchain_provider_spec_form():
    assert _settings(contract_review_model="gemini-3.6-flash").chat_model_id == (
        "google_genai:gemini-3.6-flash"
    )


def test_chat_model_id_follows_a_custom_model():
    assert _settings(contract_review_model="gemini-3.7-flash").chat_model_id == (
        "google_genai:gemini-3.7-flash"
    )


def test_defaults():
    settings = _settings()
    assert settings.contract_review_model == "gemini-3.6-flash"
    assert settings.contract_review_author == "Clerk AI"


def test_provider_prefix_matches_the_registered_harness_profile_key():
    """The `task`-suppressing profile is keyed by provider; a rename on either
    side without the other is a silent regression, not an error."""
    provider = _settings().chat_model_id.split(":")[0]
    registered = re.search(r'register_harness_profile\(\s*"([^"]+)"', GRAPH_SOURCE.read_text())
    assert registered is not None, "expected a register_harness_profile call in graph.py"
    assert registered.group(1) == provider


def test_blank_optional_settings_in_env_file_are_treated_as_unset(tmp_path, monkeypatch):
    """`.env.example` ships its optional settings blank, and the README says to
    copy it and fill in only the key. A blank line must mean "not set", not an
    empty string that fails to parse as a price and stops the app at startup."""
    for name in (
        "GEMINI_API_KEY",
        "USD_PER_MTOK_INPUT",
        "USD_PER_MTOK_OUTPUT",
        "WEB_PASSWORD",
        "WEB_USERNAME",
    ):
        monkeypatch.delenv(name, raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "GEMINI_API_KEY=dummy\nUSD_PER_MTOK_INPUT=\nUSD_PER_MTOK_OUTPUT=\nWEB_PASSWORD=\nWEB_USERNAME=\n"
    )

    settings = Settings(_env_file=env_file)

    assert settings.usd_per_mtok_input is None
    assert settings.usd_per_mtok_output is None
    assert settings.web_password is None
    assert settings.web_username is None
