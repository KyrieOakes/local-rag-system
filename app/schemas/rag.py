"""
RAG 查询的请求/响应 Pydantic 模型。

数据模型：
- Message — 单条对话消息（role + content）
- QueryRequest — 用户查询请求（question, conversation_id, history, force_rag）
- SourceChunk — 检索到的文档块信息（内容、来源、文件名、路径、页码、评分）
- QueryResponse — RAG 查询完整响应（问题、答案、文档块列表、conversation_id、路由决策）
"""

from pydantic import BaseModel, Field

from app.llm.providers import Provider
from app.schemas.clarification import RecoveryResult, Clarification, DocumentClarification, Feedback


class Message(BaseModel):
    """单条对话消息，用于传递多轮对话历史。"""
    role: str = Field(..., pattern="^(user|assistant)$", description="消息角色")
    content: str = Field(..., max_length=100_000, description="消息文本内容")
    # Persisted messages carry this internal grouping key. Browser history may
    # omit it; the context manager then falls back to adjacent role pairs.
    turn_id: str | None = Field(default=None, max_length=128, description="完整问答轮次 ID")


class QueryRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=20_000, description="User question")
    provider: Provider | None = Field(None, description="Chat provider for this turn, defaults to LLM_PROVIDER")
    conversation_id: str | None = Field(
        None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9_-]+$",
        description="Conversation ID (null = new conversation)",
    )
    history: list[Message] = Field(
        default_factory=list,
        max_length=100,
        description="Recent conversation messages used only for reconciliation",
    )
    upload_batch_id: str | None = Field(
        default=None, pattern=r"^(?:[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}|legacy-[a-f0-9]{32})$",
        description="Optional server receipt for a user-selected upload batch",
    )
    allow_remote_upload: bool = Field(default=False, strict=True, description="Allow sending upload excerpts for this turn")
    allow_remote_fields: bool = Field(default=False, strict=True, description="Explicit per-turn opt-in for form and resume reading")
    feedback: Feedback | None = None
    force_rag: bool = Field(False, description="Force RAG retrieval regardless of routing decision")


class SourceChunk(BaseModel):
    # One copy on the first source, so a compact list or a count can restore a subset.
    upload_scope: list[int] | None = Field(default=None, exclude_if=lambda value: value is None)
    upload_has_more: bool | None = Field(default=None, exclude_if=lambda value: value is None)
    upload_batch_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    upload_unchanged: bool | None = Field(default=None, exclude_if=lambda value: value is None)
    upload_position: int | None = Field(default=None, ge=1, exclude_if=lambda value: value is None)
    document_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    version_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    claim_index: int | None = Field(default=None, ge=0, exclude_if=lambda value: value is None)
    utterance: int | None = Field(default=None, exclude_if=lambda value: value is None)
    group_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    evidence_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    quote: str | None = Field(default=None, exclude_if=lambda value: value is None)
    content: str
    source: str | None = None
    file_name: str | None = None
    file_path: str | None = None
    chunk_index: int | None = None
    page: int | None = None
    score: float | None = None


class QueryResponse(BaseModel):
    question: str
    answer: str
    sources: list[SourceChunk]
    conversation_id: str
    routing: str  # rag, direct, greeting, uploads, upload_count/summary/question/clarify/end, upload_form_*
    conversation_persisted: bool = True
    clarification: Clarification | DocumentClarification | None = Field(default=None, exclude_if=lambda value: value is None)
    action: str | None = Field(default=None, exclude_if=lambda value: value is None)
    recovery: RecoveryResult | None = Field(default=None, exclude_if=lambda value: value is None)
