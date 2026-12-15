"""Only accept logical document identities. Never expose registered local paths."""
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.api.model import select_model
from app.llm.providers import Provider
from app.services.workspace.briefs import generate
from app.services.workspace.ideas import suggest
from app.services.workspace.library import MAX_SOURCES, catalogue, read_sources, validate
from app.services.workspace.reading import assist
from app.services.workspace.timeline import timeline


def private_response(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/workspace", tags=["Workspace"])
Key = Annotated[str, Field(pattern="^[a-f0-9]{24}$")]


class IdeasRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Provider | None = None
    revision: Key
    groups: list[Key] = Field(min_length=1, max_length=3)


@router.get("")
def overview(response: Response):
    private_response(response)
    return catalogue()


@router.post("/ideas")
def ideas(request: IdeasRequest, response: Response):
    private_response(response)
    with select_model(request.provider):
        return suggest(request.revision, request.groups)


class DocumentRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_id: UUID
    version_id: str = Field(min_length=1, max_length=128)


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    documents: list[DocumentRef] = Field(min_length=1, max_length=MAX_SOURCES)

    @field_validator("documents")
    @classmethod
    def distinct(cls, docs):
        if len({d.document_id for d in docs}) != len(docs):
            raise ValueError("请勿重复选择同一文档。")
        return docs

    @property
    def versions(self):
        return {str(doc.document_id): doc.version_id for doc in self.documents}


@router.post("/timeline")
def inspect_records(request: Selection, response: Response):
    private_response(response)
    result = timeline(read_sources(request.versions))
    validate(request.versions)
    return result


class ReadRequest(DocumentRef):
    provider: Provider | None = None
    intent: Literal["question", "explain", "summary"]
    question: str = Field(default="", max_length=420)
    selection: str = Field(default="", max_length=1600)
    occurrence: int = Field(default=0, ge=0, le=10000)
    previous: str = Field(default="", max_length=420)
    allow_remote: bool = Field(default=False, strict=True)


@router.post("/read")
def read_selection(request: ReadRequest, response: Response):
    private_response(response)
    with select_model(request.provider):
        return assist(str(request.document_id), request.version_id,
                      **request.model_dump(exclude={"document_id", "version_id", "provider"}))


class BriefRequest(Selection):
    provider: Provider | None = None
    revision: Key
    mode: Literal["meeting", "handover", "weekly"]
    choices: dict[Key, Key] = Field(default_factory=dict, max_length=120)
    focus: str = Field(default="", max_length=180)
    week_ending: date | None = Field(default=None, ge=date(1, 1, 7))
    use_ai: bool = Field(default=True, strict=True)
    allow_remote: bool = Field(default=False, strict=True)


@router.post("/brief")
def prepare_brief(request: BriefRequest, response: Response):
    private_response(response)
    with select_model(request.provider if request.use_ai else None):
        return generate(read_sources(request.versions), **request.model_dump(exclude={"documents", "provider"}))
