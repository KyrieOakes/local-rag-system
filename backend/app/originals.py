"""原件接收与版本控制。浏览器路径只用于逻辑目录，磁盘键由服务端生成。"""

import logging
import os
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path, PurePosixPath
from uuid import UUID, uuid4

import psycopg

from .config import MAX_ITEM
from .database import connect
from .ingestion.formats import CHUNKER, SIGNATURES, media_type, parse_profile

PROFILE = "local-text-v1"


@dataclass(frozen=True)
class Result:
    status: str
    code: str | None = None
    message: str | None = None
    retryable: bool = False
    document_id: UUID | None = None
    version_id: UUID | None = None
    new_path: str | None = None


def _current(conn, space, path):
    # 尚无文档行时也要互斥，确保不同批次同时首次上传不会产生两个原件。
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || '/' || %s, 0))",
        (space + "/" + path,),
    )
    return conn.execute(
        """
        SELECT d.id, v.id AS version_id, v.content_hash, v.index_profile, v.storage_key
        FROM documents d JOIN document_versions v ON v.id=d.latest_received_version_id
        WHERE d.space_id=%s AND d.relative_path=%s FOR UPDATE OF d
    """,
        (space, path),
    ).fetchone()


def _copy_path(conn, space, item):
    source = PurePosixPath(item["relative_path"])
    # 清单中的原名优先，避免先完成的副本占用另一项尚未到达的路径。
    reserved = {
        row["relative_path"]
        for row in conn.execute(
            "SELECT relative_path FROM upload_items WHERE batch_id=%s", (item["batch_id"],)
        )
    }
    stem = source.stem
    for n in range(2, 1002):
        while stem:
            name = f"{stem} ({n}){source.suffix}"
            candidate = str(source.with_name(name))
            if len(name.encode()) <= 255 and len(candidate) <= 512:
                break
            stem = stem[:-1]
        else:
            return None
        if candidate not in reserved and not _current(conn, space, candidate):
            return candidate
    return None


def _write(path: Path, data: bytes):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
        try:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        except OSError:
            path.unlink(missing_ok=True)
            raise


@contextmanager
def staged_original(settings, batch_id, position):
    """包含数据库提交的外层保护。提交回包丢失时不能直接删除原件。"""
    written = None

    def save(key, data):
        nonlocal written
        _write(settings.files / key.hex, data)
        written = key

    try:
        yield save
    except Exception:
        if written is not None:
            try:
                # 等待原事务释放该位置的锁，以另一条连接确认版本是否已提交。
                with connect(settings) as db:
                    db.execute(
                        "SELECT 1 FROM upload_items WHERE batch_id=%s AND position=%s FOR SHARE",
                        (batch_id, position),
                    )
                    linked = db.execute(
                        "SELECT 1 FROM document_versions WHERE storage_key=%s", (written,)
                    ).fetchone()
                    if not linked:
                        (settings.files / written.hex).unlink(missing_ok=True)
            except (psycopg.Error, OSError):
                logging.getLogger(__name__).warning("存储键 %s 需在数据库恢复后核对", written.hex)
        raise


def receive(conn, settings, item, user, space, upload, now, save, *, mode, embedding):
    try:
        data = upload.read(MAX_ITEM + 1)
    except OSError:
        return Result("failed", "read_failure", "传输失败，请重试。", True)
    if len(data) != item["size_bytes"]:
        return Result("failed", "size_mismatch", "收到的文件大小与清单不符，请重试。", True)
    path = item["relative_path"]
    media = media_type(path)
    if media in SIGNATURES:
        if not data.startswith(SIGNATURES[media]):
            return Result("failed", "format_mismatch", "文件内容与扩展名不符，请检查原件格式。")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return Result("failed", "invalid_encoding", "请将文件另存为 UTF-8 后重新上传。")
        if "\x00" in text:
            return Result("failed", "invalid_text", "文件包含无效字符。")
        if not text.strip():
            return Result("failed", "empty_file", "文件没有有效文本。")

    digest = sha256(data).hexdigest()
    current = _current(conn, space, path)
    policy = item["conflict_policy"]
    if policy == "replace" and (
        not current or current["version_id"] != item["expected_version_id"]
    ):
        return Result("failed", "version_conflict", "原版本已变化，请刷新后再选择。")
    if current and policy == "copy":
        path = _copy_path(conn, space, item)
        if not path:
            return Result("failed", "name_conflict", "同名副本过多，请重命名后上传。")
        current = None
    # 资料授权与向量空间解耦。旧的离线适配器仅用于复现早期里程碑。
    profile = PROFILE
    if mode == "cloud":
        profile = "authorized-text-v1" if embedding.local else "cloud-text-v1:" + embedding.profile
    if current and current["content_hash"] == digest and current["index_profile"] == profile:
        try:
            with (settings.files / current["storage_key"].hex).open("rb") as source:
                intact = source.read(len(data) + 1) == data
        except OSError:
            intact = False
        if intact:
            return Result("reused", document_id=current["id"], version_id=current["version_id"])
        # 目录指向的文件已损坏，不能假装原件复用成功。仅显式替换可以修复。
        if policy != "replace":
            return Result("failed", "original_unavailable", "原件缺失或损坏，请确认后选择替换。")
    if current and policy == "skip":
        return Result("skipped", "path_conflict", "此路径的内容或处理范围不同，已跳过。")

    doc_id = current["id"] if current else uuid4()
    version_id, storage_key = uuid4(), uuid4()
    name = PurePosixPath(path)
    chunk_profile = CHUNKER if media in SIGNATURES else settings.text_profile
    try:
        # 外层持有批次项和路径锁。保存点确保写盘失败只留下失败项，不产生半份目录。
        with conn.transaction():
            if current:
                conn.execute(
                    """
                    UPDATE index_builds SET status='superseded',lease_id=NULL,lease_until=NULL
                    WHERE version_id=%s AND status NOT IN ('ready','rolled_back','superseded')
                """,
                    (current["version_id"],),
                )
                conn.execute(
                    "UPDATE documents SET latest_received_version_id=%s WHERE id=%s",
                    (version_id, doc_id),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO documents(id, space_id, owner_id, relative_path, title,
                                          latest_received_version_id) VALUES (%s,%s,%s,%s,%s,%s)
                """,
                    (doc_id, space, user, path, name.name, version_id),
                )
            conn.execute(
                """
                INSERT INTO document_versions(id, document_id, storage_key, media_type, size_bytes,
                                              content_hash, index_profile, uploaded_by, uploaded_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """,
                (version_id, doc_id, storage_key, media, len(data), digest, profile, user, now),
            )
            conn.execute(
                """
                INSERT INTO index_builds(document_id,version_id,processing_mode,profile,
                                         parser_profile,chunk_profile)
                VALUES (%s,%s,%s,%s,%s,%s)
            """,
                (doc_id, version_id, mode, profile, parse_profile(media), chunk_profile),
            )
            save(storage_key, data)
    except OSError:
        return Result("failed", "storage_failure", "原件保存失败，请检查存储后重试。", True)
    return Result("received", document_id=doc_id, version_id=version_id, new_path=path)
