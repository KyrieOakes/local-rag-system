"""
Pydantic models for conversation persistence.

ConversationSummary — lightweight sidebar listing (no messages).
ConversationDetail — full conversation with all messages.
MessageDetail  — single message within a conversation.
"""

from __future__ import annotations

from pydantic import BaseModel, Field
from app.schemas.clarification import Clarification, DocumentClarification


class MessageDetail(BaseModel):
    clarification: Clarification | DocumentClarification | None = Field(default=None, exclude_if=lambda value: value is None)
    role: str  # "user" | "assistant"
    content: str
    sources: list | None = None
    routing: str | None = None
    created_at: float | None = None


class ConversationSummary(BaseModel):
    id: str
    title: str
    created_at: float | None = None
    updated_at: float | None = None
    last_source_group: str | None = Field(default=None, exclude_if=lambda value: value is None)
    awaiting_choice: bool = Field(default=False, exclude_if=lambda value: not value)
    message_count: int = 0


class ConversationDetail(BaseModel):
    id: str
    title: str
    created_at: float | None = None
    updated_at: float | None = None
    messages: list[MessageDetail] = []
