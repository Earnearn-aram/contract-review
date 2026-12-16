"""Connectivity check: confirms GEMINI_API_KEY + CONTRACT_REVIEW_MODEL from .env
actually reach the configured Gemini model.

Usage: uv run python scripts/check_gemini.py
"""

from langchain.chat_models import init_chat_model

from contract_review.config import get_settings


def main() -> None:
    settings = get_settings()
    print(f"Model: {settings.chat_model_id}")

    model = init_chat_model(settings.chat_model_id)
    response = model.invoke("Reply with exactly one word: OK")
    print(f"Response: {response.content!r}")


if __name__ == "__main__":
    main()
