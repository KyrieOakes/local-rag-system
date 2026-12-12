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
