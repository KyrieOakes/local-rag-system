"""Only accept logical document identities. Never expose registered local paths."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.services.workspace.ideas import suggest
from app.services.workspace.library import MAX_SOURCES, catalogue, read_sources, validate
from app.services.workspace.timeline import timeline


def private_response(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/workspace", tags=["Workspace"])
Key = Annotated[str, Field(pattern="^[a-f0-9]{24}$")]


class IdeasRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: Key
    groups: list[Key] = Field(min_length=1, max_length=3)


@router.get("")
def overview(response: Response):
    private_response(response)
    return catalogue()


@router.post("/ideas")
def ideas(request: IdeasRequest, response: Response):
    private_response(response)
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
