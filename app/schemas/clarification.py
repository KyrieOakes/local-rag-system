"""Phase 2: grounded query clues and pre-generation candidates."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Quote = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=100)]
Quotes = Annotated[list[Quote], Field(max_length=8)]


class RecoveryQuery(BaseModel):
    """Clues are literal spans from this turn, never confirmed group IDs."""

    model_config = ConfigDict(extra="forbid")
    original_query: str
    target: Quote
    known_clues: Quotes
    uncertain_clues: Quotes
    exclusions: Quotes


class CandidateEvidence(BaseModel):
    evidence_id: str
    rank: int
    source: str
    document_id: str | None = None
    version_id: str | None = None
    chunk_index: int | None = None
    utterance: int | None = None
    page: int | None = None
    content: str


class CandidateGroup(BaseModel):
    group_id: str
    group_type: Literal["meeting", "project", "document"]
    group_name: str
    rank_score: float
    evidence: list[CandidateEvidence] = Field(min_length=1, max_length=3)
    matched_clues: list[str]
    partial_clues: list[str]
    conflicts: list[str]


class RecoveryResult(BaseModel):
    query: RecoveryQuery
    rank_constant: int
    ranked_chunks: int
    candidates: list[CandidateGroup] = Field(max_length=3)


class Choice(BaseModel):
    option_id: str
    group_id: str
    label: str
    evidence: CandidateEvidence


class Clarification(BaseModel):
    session_id: str
    revision: int
    question: str
    options: list[Choice] = Field(min_length=2, max_length=3)
    remaining_clarifications: int = Field(ge=0, le=1)
    has_alternative: bool = False
    cue: str | None = None


class DocumentOption(BaseModel):
    """A display number is not a receipt position or a trusted document key."""

    option_id: str
    label: str
    position: int = Field(ge=1)
    source: str


class DocumentClarification(BaseModel):
    kind: Literal["documents"] = "documents"
    session_id: str
    revision: int
    question: str
    options: list[DocumentOption] = Field(min_length=1, max_length=24)
    allow_all: bool = False
    local_only: bool = False
    private_read: bool = Field(default=False, exclude_if=lambda v: not v)


class DocumentRef(BaseModel):
    """A trusted registry snapshot. Never populated from chat history or model output."""

    document_id: str
    version_id: str
    source: str


class DocumentPlan(BaseModel):
    """Keep the user's original objective independent from the current operation."""

    kind: Literal["resume", "document"]
    topic: str = Field(max_length=100)
    objective: Literal["application", "fields", "reading"]
    operation: Literal["extract", "question", "summary", "locate"]
    detail: bool = True
    local_only: bool = False
    last_question: str = Field(max_length=600)
    documents: list[DocumentRef] = Field(default_factory=list, max_length=24)
    # Only labels, never an extracted value or a model-generated document ID.
    columns: list[str] = Field(default_factory=list, max_length=128, exclude_if=lambda v: not v)
    last_group: str = Field(default="", max_length=32, exclude_if=lambda v: not v)
    # Detect a repeated answer when the user explicitly asks for more detail.
    # Never put the previous response back into a model prompt.
    last_answer_digest: str = Field(default="", max_length=24, exclude_if=lambda v: not v)


class DocumentSelection(BaseModel):
    """Server-only snapshot. Never accept these fields in user feedback."""

    batch: str
    intent: Literal["summary", "question"]
    fingerprint: str
    label: str


class Feedback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(min_length=1, max_length=64)
    revision: int = Field(gt=0)
    option_id: str = Field(min_length=1, max_length=64)


class RecoveryTask(BaseModel):
    session_id: str
    collection: str
    revision: int = 0
    query: RecoveryQuery
    excluded_groups: list[str] = Field(default_factory=list)
    selected_group: str | None = None
    proposed_option: str | None = None  # A hint is unconfirmed until the next turn.
    clarification_count: int = Field(default=0, ge=0, le=2)
    extra_searches: int = Field(default=0, ge=0, le=1)
    pending: Clarification | DocumentClarification | None = None
    document_selection: DocumentSelection | None = None
    document_plan: DocumentPlan | None = Field(default=None, exclude_if=lambda v: v is None)
    # Server-only, persisted atomically with the pending turn. Never a user filter.
    alternative: Clarification | None = None
    status: Literal["SEARCHING", "REFINING", "WAITING_FOR_USER", "COMPLETED",
                    "PARTIAL", "INSUFFICIENT", "CANCELLED"] = "SEARCHING"
