"""Create OpenAI-compatible chat clients for local or cloud inference."""

from langchain_openai import ChatOpenAI

from app.core.config import settings
from app.llm.providers import current_model


def get_llm(max_tokens: int | None = None) -> ChatOpenAI:
    """Return a configured chat model.

    ``max_tokens`` lets routing and summary calls reserve a smaller output
    budget than final answer generation while sharing the same provider.
    """
    output_tokens = max_tokens or settings.llm_reserved_output_tokens
    model = current_model()
    return ChatOpenAI(
        model=model.model,
        base_url=model.base_url,
        api_key=model.api_key,
        temperature=0.2,
        timeout=30,
        max_retries=1,
        max_tokens=output_tokens,
    )
