-- 只有复核通过的版本才写入 blocks 和 chunks。保留未通过版本的原件与本机预览。
CREATE TABLE parsed_documents (
    build_id uuid PRIMARY KEY REFERENCES index_builds ON DELETE CASCADE,
    payload jsonb NOT NULL,
    digest text NOT NULL CHECK (length(digest)=64)
);

-- 仅保存尚未完整发布的 PDF 已成功页，重试按原件、构建、分流版本和页号逐一核对。
CREATE TABLE parsed_pages (
    build_id uuid NOT NULL REFERENCES index_builds ON DELETE CASCADE,
    page int NOT NULL CHECK (page>0),
    payload jsonb NOT NULL,
    digest text NOT NULL CHECK (length(digest)=64),
    PRIMARY KEY (build_id,page)
);

ALTER TABLE chunks ADD COLUMN block_ordinal int;
ALTER TABLE chunks ADD FOREIGN KEY (build_id,block_ordinal) REFERENCES blocks(build_id,ordinal);

CREATE OR REPLACE VIEW published_chunks AS
 SELECT d.space_id,d.id AS document_id,b.version_id,b.processing_mode,b.profile,c.*
 FROM documents d JOIN index_builds b ON b.id=d.active_build_id
 AND b.version_id=d.active_version_id AND b.document_id=d.id AND b.status='ready'
 JOIN chunks c ON c.build_id=b.id;
