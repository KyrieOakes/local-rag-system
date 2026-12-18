"""云端问答的受限判读协议。不给模型传递本地标识、凭据、工具或写入权限。"""

import json
from datetime import datetime
from hashlib import sha256
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt

from .config import ROOT

MAX_INPUT_BYTES = 131072
INTENT = "judge_intent"
EVIDENCE = "judge_evidence"
FOLLOWUP = "judge_followup"
REVIEW = "judge_review"
WRITE = "judge_write"
VERIFY = "judge_verify"
PROMPTS = {
    op: (ROOT / "backend/prompts" / f"{op}.md").read_text().strip()
    for op in (INTENT, EVIDENCE, FOLLOWUP, REVIEW, WRITE, VERIFY)
}


class Intent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    operation: Literal["topic", "overview", "catalog", "compare"]
    time: Literal["selected", "business_date", "uploaded_at", "content"]
    rerank: StrictBool


class Followup(Intent):
    relation: Literal["continue", "later", "new", "choose"]
    option: StrictInt


class Judgment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    action: Literal["answer", "partial", "abstain", "clarify"]
    ids: list[StrictInt]

    def validate_selection(self, count):
        if (
            (self.action == "abstain") != (not self.ids)
            or self.action == "clarify"
            and len(self.ids) < 2
            or len(set(self.ids)) != len(self.ids)
            or any(not 1 <= n <= count for n in self.ids)
        ):
            raise ValueError("判读引用不匹配")


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    text: str
    ids: list[StrictInt]


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    claims: list[Claim]


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    approved: StrictBool


def output_format(operation):
    schema = {INTENT: Intent, FOLLOWUP: Followup, WRITE: Draft, VERIFY: Verdict}.get(
        operation, Judgment
    ).model_json_schema()
    return {
        "type": "json_schema",
        "json_schema": {"name": operation, "strict": True, "schema": schema},
    }


_LOCAL_VERDICT = (ROOT / "backend/prompts/splash_verdict.md").read_text().strip()


def prompt(operation, *, local=False):
    # 本机 Messages 无 JSON 响应格式参数，末尾重申判定格式，解析仍按严格协议。
    if local and operation == VERIFY:
        return PROMPTS[operation] + "\n" + _LOCAL_VERDICT
    return PROMPTS[operation]


def profile(operation, *, local=False):
    data = [prompt(operation, local=local), output_format(operation)]
    digest = sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]
    return f"{operation}-v2-{digest}"


def intent_payload(body):
    scope = body.scope
    settings = {
        "time": scope.date_field if scope.date_from or scope.date_to else None,
        "by_me": scope.uploaded_by_me,
        "kind": scope.kind,
        "specified": bool(scope.document_ids or scope.batch_id),
    }
    return {"question": body.question, "filters": settings}


def verified_dates(scope):
    if scope is None:
        return {}
    dates = {}
    for field, lo, hi in (
        (scope.date_field, scope.date_from, scope.date_to),
        ("uploaded_at", scope.upload_from, scope.upload_to),
    ):
        if lo or hi:
            dates[field] = [lo.isoformat() if lo else None, hi.isoformat() if hi else None]
    return dates


def evidence_payload(question, operation, rows, *, scope=None):
    documents = {}
    # 多日记录按已核验的条目日期分组。同一原件只提供请求内的匿名序号。
    source_numbers = {}
    for i, row in enumerate(rows, 1):
        source = (row["document_id"], row.get("version_id"))
        doc = documents.setdefault(
            (source, row.get("business_date")),
            {
                "title": row["title"][:100],
                "context": {},
                "lines": [],
                "source": f"F{source_numbers.setdefault(source, len(source_numbers) + 1)}",
            },
        )
        if "business_date" in row:
            doc["business_date"] = row["business_date"]
        if row.get("uploaded_at"):
            doc["upload_date"] = (
                datetime.fromisoformat(row["uploaded_at"])
                .astimezone(ZoneInfo("Asia/Shanghai"))
                .date()
                .isoformat()
            )
        header = " / ".join(row.get("heading_path", [])[-2:])
        columns = row.get("locator", {}).get("columns") or []
        if columns:
            header = header + " | " + " | ".join(columns)
        if header:
            doc["context"][str(i)] = header[:96]
        doc["lines"].append([i, row["quote"]])
    payload = {"question": question, "operation": operation}
    # 只标明题面已有且目录精确匹配的项目，避免误要求每条原话重复项目名称。
    if scope and scope.project and scope.project in question:
        payload["verified_project"] = scope.project
    if dates := verified_dates(scope):
        payload["verified_dates"] = dates
    payload["documents"] = list(documents.values())
    return payload


def fit_evidence(question, operation, rows, *, scope=None, max_bytes=MAX_INPUT_BYTES, fits=None):
    """按实际序列化字节选择可传送的最长完整前缀。原句、表头和来源不能被截断。"""
    lo, hi = 0, len(rows)
    best = None
    size = hi
    while lo < hi:
        payload = evidence_payload(question, operation, rows[:size], scope=scope)
        if len(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        ) <= max_bytes and (fits is None or fits(payload, size)):
            best, lo = payload, size
        else:
            hi = size - 1
        size = (lo + hi + 1) // 2
    return best, lo


def parse_decision(obj, operation, count):
    if operation == VERIFY:
        return Verdict.model_validate(obj)
    if operation == WRITE:
        draft = Draft.model_validate(obj)
        if not 1 <= len(draft.claims) <= 40:
            raise ValueError("回答段落数不合规")
        for claim in draft.claims:
            if not claim.text.strip() or len(claim.text) > 1000 or "\x00" in claim.text:
                raise ValueError("回答段落不合规")
            Judgment(action="answer", ids=claim.ids).validate_selection(count)
        return draft
    if operation == INTENT:
        return Intent.model_validate(obj)
    if operation == FOLLOWUP:
        relation = Followup.model_validate(obj)
        if not 0 <= relation.option <= count or (relation.relation == "choose") != (
            relation.option > 0
        ):
            raise ValueError("选项与关系不符")
        return relation
    decision = Judgment.model_validate(obj)
    decision.validate_selection(count)
    return decision
