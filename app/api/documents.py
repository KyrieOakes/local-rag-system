"""Document upload, listing, and lifecycle API."""

from __future__ import annotations

import asyncio
import logging
from typing import List
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.rag.ingestion.ingest_pipeline import UploadConflict
from app.services.upload_receipts import record_upload

from app.services.document_reader import DocumentReadError, read_document
from app.services.document_service import delete_batch, delete_document, list_documents
from app.services.ingestion_service import ingest_document, ingest_documents
from app.utils.file_utils import (
    UploadTooLargeError,
    normalize_upload_relative_path,
    remove_upload_file,
    save_upload_file,
)

router = APIRouter(prefix="/documents", tags=["Documents"])
logger = logging.getLogger(__name__)


async def _cleanup_failed_upload(file_path: str | None) -> None:
    if not file_path:
        return
    try:
        await asyncio.to_thread(remove_upload_file, file_path)
    except Exception:
        logger.exception("Failed to clean up upload file %s", file_path)


async def _receipt(results, **options):
    # Ingestion may already have committed. A receipt error must never cause
    # cleanup of a valid original or a duplicate retry of the whole batch.
    try:
        return await asyncio.to_thread(record_upload, results, **options)
    except Exception:
        logger.exception("Could not record upload receipt")
        return None


@router.post("/upload")
async def upload_document(file: UploadFile = File(...), expected_version: str = Form("new")):
    try:
        file_path = await save_upload_file(file)
    except UploadTooLargeError as error:
        await _receipt([{"status": "error"}])
        raise HTTPException(status_code=413, detail=str(error))
    except ValueError as error:
        await _receipt([{"status": "error"}])
        raise HTTPException(status_code=400, detail=str(error))
    except Exception:
        await _receipt([{"status": "error"}])
        logger.exception("Failed to save uploaded file %s", file.filename)
        raise HTTPException(status_code=500, detail="Document upload failed")

    try:
        result = await asyncio.to_thread(
            ingest_document,
            file_path=file_path,
            original_filename=file.filename,
            **({"expected_version": expected_version} if expected_version != "new" else {}),
        )
        return {**result, "batch_id": await _receipt([result])}
    except UploadConflict:
        await _cleanup_failed_upload(file_path)
        await _receipt([{"status": "error"}])
        raise HTTPException(status_code=409, detail="文件路径已存在或版本已变更，请重新选择处理方式。")
    except Exception:
        await _receipt([{"status": "error"}])
        logger.exception("Document ingestion failed for %s", file.filename)
        await _cleanup_failed_upload(file_path)
        raise HTTPException(status_code=500, detail="Document ingestion failed")

# 批量上传
@router.post("/upload-batch")
async def upload_documents_batch(
    files: List[UploadFile] = File(...),
    relative_paths: List[str] | None = Form(default=None),
    expected_versions: List[str] | None = Form(default=None),
    copy_sources: List[str] | None = Form(default=None),
    batch_id: UUID | None = Form(default=None),
    offset: int = Form(0, ge=0, le=1000000),
    total: int | None = Form(default=None, ge=1, le=1000000),
):
    for field in (expected_versions, copy_sources):
        if field is not None and len(field) != len(files):
            raise HTTPException(status_code=400, detail="每个文件需要一条处理策略。")
    if (offset or total is not None) and (
        batch_id is None or total is None or offset + len(files) > total
    ):
        raise HTTPException(status_code=400, detail="批次位置无效，请重新选择文件。")
    if relative_paths is not None and len(relative_paths) != len(files):
        raise HTTPException(
            status_code=400,
            detail="relative_paths must contain one entry for every file",
        )

    results: list[dict | None] = [None] * len(files)
    saved_files: list[dict[str, str | int]] = []
    seen_logical_paths: set[str] = set()
    for index, file in enumerate(files):
        requested_path = (
            relative_paths[index]
            if relative_paths is not None
            else file.filename
        )
        try:
            logical_path = normalize_upload_relative_path(
                requested_path,
                original_filename=file.filename,
            )
            copy_from = None
            expected = expected_versions[index] if expected_versions is not None else "new"
            if copy_sources and copy_sources[index] not in ("", "-"):
                copy_from = normalize_upload_relative_path(copy_sources[index])
                if (expected != "new" or copy_from.rpartition("/")[0] != logical_path.rpartition("/")[0]
                        or copy_from.rsplit(".", 1)[-1].lower() != logical_path.rsplit(".", 1)[-1].lower()):
                    raise ValueError("另存文件只能保留原来的文件夹和格式。")
        except ValueError as error:
            results[index] = {
                "filename": requested_path or file.filename,
                "status": "error",
                "error": str(error),
            }
            continue

        if logical_path in seen_logical_paths:
            results[index] = {
                "filename": logical_path,
                "status": "error",
                "error": "Duplicate relative path in upload batch",
            }
            continue
        seen_logical_paths.add(logical_path)

        try:
            file_path = await save_upload_file(file)
        except UploadTooLargeError as error:
            results[index] = {
                "filename": logical_path,
                "status": "error",
                "error": str(error),
            }
            continue
        except ValueError as error:
            results[index] = {
                "filename": logical_path,
                "status": "error",
                "error": str(error),
            }
            continue
        except Exception:
            logger.exception("Failed to save batch upload %s", file.filename)
            results[index] = {
                "filename": logical_path,
                "status": "error",
                "error": "Document upload failed",
            }
            continue

        saved_files.append(
            {
                "index": index,
                "file_path": file_path,
                "original_filename": file.filename,
                "relative_path": logical_path,
                **({"expected_version": expected} if expected_versions is not None else {}),
                **({"copy_from": copy_from} if copy_from else {}),
            }
        )

    if saved_files:
        try:
            ingestion_results = await asyncio.to_thread(
                ingest_documents,
                saved_files,
            )
        except Exception:
            logger.exception("Batch document ingestion failed")
            ingestion_results = [
                {
                    "filename": item["relative_path"],
                    "status": "error",
                    "error": "Document ingestion failed",
                }
                for item in saved_files
            ]

        for item, result in zip(saved_files, ingestion_results, strict=True):
            index = int(item["index"])
            results[index] = result
            if result.get("status") == "error":
                await _cleanup_failed_upload(str(item["file_path"]))

    completed = [result for result in results if result is not None]
    batch = await _receipt(completed, batch_id=batch_id, offset=offset, total=total)
    return {"batch_id": batch, "results": completed}


class DeleteRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_id: UUID
    version_id: str = Field(min_length=1, max_length=128)


class DeleteSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    documents: list[DeleteRef] = Field(min_length=1, max_length=100)

    @field_validator("documents")
    @classmethod
    def unique(cls, docs):
        if len({doc.document_id for doc in docs}) != len(docs):
            raise ValueError("请勿重复删除同一个文件。")
        return docs


@router.post("/delete-batch")
def remove_documents(selection: DeleteSelection):
    try:
        return {"results": delete_batch([(str(d.document_id), d.version_id) for d in selection.documents])}
    except Exception:
        logger.exception("Failed to start batch deletion")
        raise HTTPException(status_code=500, detail="暂时无法删除，请刷新后重试。")

# 列出 全部上传文件
@router.get("")
def get_documents():
    try:
        return list_documents()
    except Exception:
        logger.exception("Failed to list documents")
        raise HTTPException(status_code=500, detail="Failed to list documents")


@router.get("/{document_id}/content", response_class=Response)
def document_content(document_id: UUID, as_text: bool = False, version_id: str | None = None):
    """Fetch only the currently indexed file, never a client-supplied path."""
    try:
        data, media_type, name, version = read_document(
            str(document_id), as_text=as_text, expected_version=version_id)
    except DocumentReadError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return Response(data, media_type=media_type, headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}",
        "Cache-Control": "private, no-store",
        "X-Document-Version": version,
        "X-Content-Type-Options": "nosniff",
    })


@router.delete("/{source:path}")
def remove_document(source: str):
    """Delete by document_id or an unambiguous legacy source name."""
    try:
        result = delete_document(source)
        if result["status"] == "not_found":
            raise HTTPException(
                status_code=404,
                detail=f"Document not found: {source}",
            )
        if result["status"] == "ambiguous":
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Multiple documents share this source; delete by document_id",
                    "candidates": result.get("candidates", []),
                },
            )
        return result
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to delete document %s", source)
        raise HTTPException(status_code=500, detail="Failed to delete document")
