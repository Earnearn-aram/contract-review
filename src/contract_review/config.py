from functools import lru_cache

from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict

# Populates os.environ from .env so provider SDKs (e.g. ChatGoogleGenerativeAI,
# which reads GEMINI_API_KEY straight from the process environment) see it too -
# BaseSettings below only parses .env for its own fields, it doesn't export them.
load_dotenv()


class Settings(BaseSettings):
    # env_ignore_empty: `.env.example` ships its optional settings as blank lines
    # (`USD_PER_MTOK_INPUT=`), and the README says to copy it and fill in only the
    # key. Without this, a blank price is an empty string that fails to parse as a
    # float and the app will not start.
    model_config = SettingsConfigDict(env_file=".env", env_prefix="", extra="ignore", env_ignore_empty=True)

    gemini_api_key: str
    contract_review_model: str = "gemini-3.6-flash"
    contract_review_author: str = "Clerk AI"

    usd_per_mtok_input: float | None = None
    usd_per_mtok_output: float | None = None
    """USD per million tokens for `contract_review_model`, from your own billing page.

    Deliberately unset by default. Provider prices change, differ by tier and by
    region, and a hardcoded guess would render as a measured figure next to real
    token counts. With either rate missing, a run reports tokens and no cost at
    all - see `pipeline/usage.py::estimate_cost`.
    """

    web_password: str | None = None
    """Shared password for the web UI: its sign-in page, or HTTP Basic from scripts.

    Optional so `uv run uvicorn ...` works on localhost with no setup. Left
    unset on a deployment, the app is open to anyone with the URL - so it warns
    loudly at startup rather than failing, since the same default is correct
    locally and wrong in production.
    """

    web_username: str | None = None
    """Username the sign-in page (and HTTP Basic) must match, alongside the password.

    Optional, and only checked when set: with it unset the username field still
    shows, for password managers, and any name is accepted.
    """

    @property
    def chat_model_id(self) -> str:
        """Model id in LangChain's `provider:model` spec form."""
        return f"google_genai:{self.contract_review_model}"


@lru_cache
def get_settings() -> Settings:
    return Settings()
