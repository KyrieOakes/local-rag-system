"""Only accept logical document identities. Never expose registered local paths."""
from typing import Annotated
from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field

from app.services.workspace.ideas import suggest
from app.services.workspace.library import catalogue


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
