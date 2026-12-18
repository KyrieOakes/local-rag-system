"""发布及回退时从原件核对完整构建。要求调用者先核对并锁定授权和文档。"""

import re
from array import array
from bisect import bisect_right
from hashlib import sha256

from .ingestion.formats import SIGNATURES
from .ingestion.projection import fingerprint, origin, projected_text


class InvalidBuild(Exception):
    pass


def original_bytes(settings, row):
    try:
        with (settings.files / row["storage_key"].hex).open("rb") as f:
            raw = f.read(row["size_bytes"] + 1)
    except OSError:
        raise InvalidBuild("原件暂时不可读。") from None
    if len(raw) != row["size_bytes"] or sha256(raw).hexdigest() != row["content_hash"]:
        raise InvalidBuild("原件摘要不符。")
    return raw


def checked_projection(row, build_id, *, review=False):
    payload = row["payload"]
    if not payload or fingerprint(build_id, row["content_hash"], payload) != row["digest"]:
        raise InvalidBuild("解析结果已变更。")
    if not review and (payload["quality"] != "ok" or payload["review"]):
        raise InvalidBuild("原件尚未通过复核。")
    return payload


def verified_source(settings, row, build_id):
    raw = original_bytes(settings, row)
    if row["media_type"] in SIGNATURES:
        payload = checked_projection(row, build_id)
        return projected_text(payload), payload["blocks"]
    try:
        return raw.decode("utf-8-sig"), []
    except UnicodeError:
        raise InvalidBuild("原件编码无效。") from None


def location(blocks, start, end, ordinal=None):
    if not blocks:
        return {}
    index = bisect_right(blocks, start, key=lambda item: item["start_char"]) - 1
    if (
        index < 0
        or end > blocks[index]["end_char"]
        or (ordinal is not None and ordinal != index + 1)
    ):
        raise InvalidBuild("片段超出原件范围。")
    return origin(blocks[index])


def verify_build(conn, settings, build_id, *, staging=False):
    b = conn.execute(
        """
        SELECT b.*, v.storage_key,v.size_bytes,v.content_hash,v.index_profile,v.media_type,p.payload,p.digest
        FROM index_builds b JOIN document_versions v
          ON (v.id,v.document_id)=(b.version_id,b.document_id)
        LEFT JOIN parsed_documents p ON p.build_id=b.id WHERE b.id=%s
    """,
        (build_id,),
    ).fetchone()
    if not b or b["index_profile"] != b["profile"]:
        raise InvalidBuild("版本或索引配置不一致。")
    text, anchors = verified_source(settings, b, build_id)
    boundaries = None
    if not anchors and settings.text_overlap_pct:
        # 仅实验库允许重叠。用原件重建全部区间，不能只把顺序校验改成允许重叠。
        from .search_scope import extract_metadata, make_scoped_chunks
        from .text_index import parse_text

        if settings.schema == "app" or b["chunk_profile"] != settings.text_profile:
            raise InvalidBuild("切块配置与构建不一致。")
        doc = conn.execute(
            "SELECT title,relative_path FROM documents WHERE id=%s", (b["document_id"],)
        ).fetchone()
        blocks = parse_text(doc["title"], text.encode("utf-8"))
        chunks = make_scoped_chunks(
            blocks,
            extract_metadata(blocks, doc["relative_path"]),
            target=settings.text_target,
            overlap=settings.text_overlap_pct / 100,
        )
        boundaries = [(c.start_char, c.end_char) for c in chunks]
        if len(boundaries) != b["chunk_count"]:
            raise InvalidBuild("切块数量与配置不一致。")
    if anchors and len(anchors) != b["block_count"]:
        raise InvalidBuild("解析块数量不一致。")
    cloud = (
        b["processing_mode"] == "cloud"
        and b["profile"].startswith("cloud-text-v1:")
        and (b["model"] is not None or b["dimensions"] is not None)
    )
    if cloud and not (b["model"] and b["revision"] and b["dimensions"]):
        raise InvalidBuild("向量配置不完整。")
    starts = array("I", [0])
    starts.extend(m.end() for m in re.finditer(r"\r\n?|\n", text))
    for table, expected in (("blocks", b["block_count"]), ("chunks", b["chunk_count"])):
        extras = (
            ",block_ordinal,vector_dims(embedding) AS dims, vector_norm(embedding) AS norm"
            if table == "chunks"
            else ""
        )
        rows = conn.execute(
            f"""
            SELECT ordinal,body,start_char,end_char,start_line,end_line {extras}
            FROM {table} WHERE build_id=%s ORDER BY ordinal
        """,
            (build_id,),
        )
        last = 0
        count = 0
        for count, row in enumerate(rows, 1):
            start, end = row["start_char"], row["end_char"]
            if not (
                count <= expected
                and row["ordinal"] == count
                and 0 <= start < end <= len(text)
                and (
                    (start, end) == boundaries[count - 1]
                    if table == "chunks" and boundaries is not None
                    else start >= last
                )
                and not text[last:start].strip()
                and text[start:end] == row["body"]
                and bisect_right(starts, start) == row["start_line"]
                and bisect_right(starts, end - 1) == row["end_line"]
            ):
                raise InvalidBuild("文本覆盖、顺序或原文定位异常。")
            if anchors:
                if table == "blocks":
                    block = anchors[count - 1]
                    if block["text"] != row["body"] or block["start_char"] != start:
                        raise InvalidBuild("发布正文与解析结果不符。")
                else:
                    location(anchors, start, end, row["block_ordinal"] or -1)
            if (
                table == "chunks"
                and not (staging and cloud and row["dims"] is None)
                and (row["dims"] != b["dimensions"] or (cloud and not row["norm"]))
            ):
                raise InvalidBuild("向量维度异常或片段未完成。")
            last = end
        if not count or count != expected or text[last:].strip():
            raise InvalidBuild("正文有缺漏，暂不发布。")
