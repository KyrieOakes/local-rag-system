"""Bind one validated chat configuration for the full lifetime of a request."""
from contextlib import contextmanager

from fastapi import HTTPException

from app.llm.providers import Provider, configured_model, request_model


@contextmanager
def select_model(provider: Provider | None):
    if provider is None:
        yield
        return
    model = configured_model(provider)
    if model.issue:
        raise HTTPException(status_code=422, detail=model.issue)
    token = request_model.set(model)
    try:
        yield
    finally:
        request_model.reset(token)
