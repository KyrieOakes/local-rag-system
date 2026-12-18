"""云端与本机模型查询规划和逐行生成。上层核验授权、语义和原件后才能展示结果。"""

import hashlib
import json
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit

import httpx

from . import context_window, judge, splash
from .config import ROOT
from .models import (
    DEEPSEEK_URL,
    SPLASH_MODEL,
    SPLASH_URL,
    _MeterRequired,
    _retry_after,
    _settings,
    load_model_registry,
)
from .usage import Meter

_DIR = ROOT / "backend/prompts"
_PLAN = (_DIR / "plan.md").read_text(encoding="utf-8")
_ANSWER = (_DIR / "answer.md").read_text(encoding="utf-8")
PROMPT_VERSION = "m4v1-" + hashlib.sha256((_PLAN + "\0" + _ANSWER).encode()).hexdigest()[:12]
_OPERATIONS = ["overview", "topic", "catalog", "compare"]
_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "knowledge_plan",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "operation": {"type": "string", "enum": _OPERATIONS},
                "terms": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["operation", "terms"],
            "additionalProperties": False,
        },
    },
}


class ChatError(Exception):
    def __init__(
        self, code: str, message: str = "回答模型暂不可用。", retryable=False, retry_after=None
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.retry_after = retry_after


_REQUEST_ERRORS = (
    _MeterRequired,
    httpx.HTTPError,
    KeyError,
    ValueError,
    TypeError,
    RecursionError,
    OverflowError,
)


def _safe_error(exc, local=False):
    """先让计量器看到真实错误类型，再用无请求、响应及异常链的错误通知上层。"""
    service = "本机 Qwen4" if local else "云端模型"
    if isinstance(exc, _MeterRequired):
        return ChatError("meter_required", "模型请求缺少计量，已阻止发送。")
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status == 429:
            return ChatError(
                "chat_rate_limit", f"{service}服务限流。", True, _retry_after(exc.response)
            )
        if status in (401, 403):
            return ChatError("chat_auth", f"{service}鉴权失败，请核对密钥和模型授权。")
        if status in (408, 500, 502, 503, 504):
            return ChatError(
                "chat_unavailable", f"{service}服务暂不可用。", True, _retry_after(exc.response)
            )
        return ChatError("chat_rejected", f"{service}拒绝了模型请求，请核对配置。")
    if isinstance(exc, httpx.TimeoutException):
        return ChatError("chat_timeout", "回答模型请求超时。", True)
    if isinstance(exc, httpx.TransportError):
        if local:
            return ChatError(
                "chat_unavailable", "无法连接本机 Qwen4，请启动 Splash 或手动切换模型。", True
            )
        return ChatError("chat_unavailable", "无法连接云端模型服务。", True)
    return ChatError("chat_response", "模型结果不完整或格式不正确。")


def _check_cancel(cancelled):
    if cancelled():
        raise ChatError("cancelled", "已取消模型请求。")


def _body(model, question, *, operation=None, evidence=None, decision=None):
    if not isinstance(question, str):
        raise ChatError("chat_input", "问题必须是文本。")
    data = decision if decision is not None else {"question": question}
    stream = operation is not None and decision is None
    if stream:
        data.update(operation=operation, evidence=evidence)
    content = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if (
        not question.strip()
        or "\0" in question
        or len(question.encode()) > 16384
        or len(content.encode()) > judge.MAX_INPUT_BYTES
    ):
        raise ChatError("chat_input", "问题为空或输入超出单次处理范围。")
    body = {
        "model": model,
        "enable_thinking": False,
        "stream": stream,
        "temperature": 0.1,
        "max_tokens": 3072 if stream else 384,
        "messages": [
            {"role": "system", "content": _ANSWER if stream else _PLAN},
            {"role": "user", "content": content},
        ],
    }
    if decision is not None:
        body["messages"][0]["content"] = judge.prompt(operation, local=model == SPLASH_MODEL)
        body["temperature"] = 0
        body["max_tokens"] = 128 if operation in (judge.INTENT, judge.FOLLOWUP) else 768
        if operation == judge.WRITE:
            body["max_tokens"] = 4096
        body["response_format"] = (
            judge.output_format(operation)
            if model.startswith("qwen3.7-plus")
            else {"type": "json_object"}
        )
    elif stream:
        body["stream_options"] = {"include_usage": True}
    else:
        body["response_format"] = (
            _FORMAT if model.startswith("qwen3.7-plus") else {"type": "json_object"}
        )
    return body


def _object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def _read_json(response, usage, *, local=False):
    """规划或非流式错误响应有严格上界，先提取用量再校验内容。"""
    raw = bytearray()
    for chunk in response.iter_bytes():
        if len(raw) + len(chunk) > 65536:
            raise ValueError
        raw.extend(chunk)
    data = json.loads(raw, object_pairs_hook=_object)
    if not isinstance(data, dict):
        raise TypeError
    if local:
        usage.observe_messages(data)
    else:
        usage.observe(data)
    return data


def _choice(frame, model):
    choices = frame.get("choices")
    if frame.get("model") != model or frame.get("error") or not isinstance(choices, list):
        raise ValueError
    if not choices and isinstance(frame.get("usage"), dict):
        return None
    if len(choices) != 1 or not isinstance(choices[0], dict) or choices[0].get("index", 0) != 0:
        raise ValueError
    return choices[0]


def _content(choice, key):
    message = choice[key]
    if not isinstance(message, dict) or message.get("tool_calls") or message.get("refusal"):
        raise ValueError
    value = message.get("content")
    if value is None:
        return ""
    if not isinstance(value, str) or "\ufffd" in value:
        raise ValueError
    return value


def _events(response: httpx.Response, cancelled, *, local=False):
    """按 SSE 事件解码，单独处理连接心跳、分包、累计用量帧与显式结束标记。"""
    _check_cancel(cancelled)
    data = []
    deadline = time.monotonic() + 90
    for line in response.iter_lines():
        _check_cancel(cancelled)
        if time.monotonic() > deadline:
            raise httpx.ReadTimeout("模型响应超过时限。")
        if response.num_bytes_downloaded > 1024 * 1024:
            raise ValueError
        if line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
        elif not line and data:
            value = "\n".join(data)
            data.clear()
            if not local and value.strip() == "[DONE]":
                return
            frame = json.loads(value, object_pairs_hook=_object)
            if not isinstance(frame, dict):
                raise ValueError
            yield frame
            _check_cancel(cancelled)
            if local and frame.get("type") == "message_stop":
                return
    # 断流不能伪装成已完成的回答。
    raise ValueError


def _claim(line, allowed):
    obj = json.loads(line, object_pairs_hook=_object)
    if obj == {}:
        return None
    if not isinstance(obj, dict) or set(obj) != {"text", "source_ids"}:
        raise ValueError
    text, ids = obj["text"], obj["source_ids"]
    if not isinstance(text, str) or not text.strip() or len(text) > 1200 or not text.isprintable():
        raise ValueError
    if not isinstance(ids, list) or not ids or len(ids) != len(set(ids)) or not set(ids) <= allowed:
        raise ValueError
    return obj


def _completion(response, usage, model, cancelled, *, require_role=True):
    local = model == SPLASH_MODEL
    data = _read_json(response, usage, local=local)
    _check_cancel(cancelled)
    if local:
        return splash.content(data)
    choice = _choice(data, model)
    if choice is None or choice.get("finish_reason") != "stop":
        raise ValueError
    content = _content(choice, "message")
    if require_role and choice["message"].get("role") != "assistant":
        raise ValueError
    return content


def _claims(response, usage, model, allowed, cancelled):
    pending = ""
    stopped = empty = invalid = False
    count = 0
    native = splash.Stream() if model == SPLASH_MODEL else None
    for frame in _events(response, cancelled, local=native is not None):
        if native:
            usage.observe_messages(frame)
        else:
            usage.observe(frame)
        if invalid:
            # 模型输出不合格后只接收最后的累计用量，避免把失败请求误计成免费。
            continue
        try:
            if native:
                piece = native.push(frame)
                if piece is None:
                    continue
                text, stopped = piece
                pending += text
            else:
                choice = _choice(frame, model)
                if choice is None:
                    continue
                if stopped or choice.get("finish_reason") not in (None, "stop"):
                    raise ValueError
                stopped = choice.get("finish_reason") == "stop"
                pending += _content(choice, "delta")
            if stopped:
                pending += "\n"
            *lines, pending = pending.split("\n")
            if len(pending) > 16384:
                raise ValueError
            for line in lines:
                if not line.strip():
                    continue
                if len(line) > 16384 or count >= 256:
                    raise ValueError
                _check_cancel(cancelled)
                claim = _claim(line, allowed)
                if empty or (claim is None and count):
                    raise ValueError
                if claim is None:
                    empty = True
                else:
                    count += 1
                    yield claim
        except (KeyError, ValueError, TypeError, RecursionError):
            invalid = True
    if invalid or not stopped or not (count or empty):
        raise ValueError


class ChatClient:
    """启动时固定服务端注册表。每次计划或回答最多一次外发，重试交给上层。"""

    def __init__(self, values, transport):
        env = _settings(values)
        self.registry = load_model_registry(env)
        self._transport = transport
        self._models = {}
        self.windows = {}
        self.registry["windows"] = {}
        secrets = [v for k, v in env.items() if k.endswith("_API_KEY") and v]
        for item in self.registry["models"]:
            number = item["id"]
            prefix = f"LLM_{number}_"
            if not item["configured"]:
                continue
            try:
                window = context_window.Limits.read(env, prefix)
            except ValueError:
                item["configured"] = False
                continue
            model, url, key = (
                env.get(prefix + name, "") for name in ("MODEL", "BASE_URL", "API_KEY")
            )
            if (
                not re.fullmatch(r"[A-Za-z0-9_./:+-]{1,128}", model)
                or model.lower().startswith("sk-")
                or any(value in model for value in secrets)
            ):
                item["configured"] = False
                continue
            self._models[number] = model, url.removesuffix("/"), key
            self.windows[number] = window
            self.registry["windows"][number] = {"limit": window.limit, "target": window.target}
        self.registry["default_configured"] = self.registry["default_id"] in self._models

    def _get(self, model_id):
        if not isinstance(model_id, str) or model_id not in self._models:
            raise ChatError("chat_config", "所选回答模型未配置或不可用。")
        return self._models[model_id]

    def model_name(self, model_id: str) -> str:
        """仅公开通过启动检查的模型名。地址与密钥只在本类使用。"""
        return self._get(model_id)[0]

    def market(self, model_id: str) -> str:
        url = self._get(model_id)[1]
        if url == SPLASH_URL:
            return "local"
        if url == DEEPSEEK_URL:
            return "cn"
        host = urlsplit(url).hostname
        if host == "dashscope.aliyuncs.com" or host.endswith(".cn-beijing.maas.aliyuncs.com"):
            return "cn-beijing"
        return "unknown"

    def profile(self, model_id: str, operation: str) -> str:
        model, url, _ = self._get(model_id)
        fingerprint = hashlib.sha256(
            f"{model_id}|{url}|{model}|{operation}|window-v1|{self.windows[model_id]}".encode()
        ).hexdigest()[:16]
        version = (
            judge.profile(operation, local=model == SPLASH_MODEL)
            if operation in judge.PROMPTS
            else PROMPT_VERSION
        )
        return f"{version}-{fingerprint}"

    def fits(self, model_id, operation, payload, *, stage=True):
        limits = self.windows[model_id]
        try:
            body = _body(
                self.model_name(model_id),
                payload["question"],
                operation=operation,
                decision=payload,
            )
        except ChatError:
            return False
        task = payload.get("operation")
        limit = limits.stage(operation, task) if stage else limits.capacity(task)
        return context_window.cost(body, limits)["reserved"] <= limit

    @contextmanager
    def _observe(self, meter, operation, budget, **labels):
        with meter.track(operation=operation, **labels) as usage:
            if not callable(getattr(usage, "observe", None)):
                raise _MeterRequired
            try:
                yield usage
            finally:
                if (stats := getattr(meter, "window_stats", None)) is not None:
                    context_window.record(stats, operation, budget, usage)

    @contextmanager
    def _request(
        self,
        model_id,
        question,
        meter,
        cancelled,
        *,
        operation=None,
        evidence=None,
        decision=None,
        count=1,
    ):
        model, url, key = self._get(model_id)
        _check_cancel(cancelled)
        if not callable(getattr(meter, "track", None)):
            raise _MeterRequired
        body = _body(model, question, operation=operation, evidence=evidence, decision=decision)
        limits = self.windows[model_id]
        budget = context_window.cost(body, limits)
        task = decision.get("operation") if decision else operation
        budget["stage_target"] = limits.stage(operation, task)
        if budget["reserved"] > limits.capacity(task):
            raise ChatError("context_limit", "本次请求超出模型上下文上限，已阻止提交。")
        local = url == SPLASH_URL
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        if local:
            body = splash.request_body(body)
            headers["anthropic-version"] = "2023-06-01"
        elif url == DEEPSEEK_URL:
            del body["enable_thinking"]
            body["thinking"] = {"type": "disabled"}
        label = {None: "query.plan", "summary": "reading.summary"}.get(operation, "query.answer")
        mime = "text/event-stream" if body["stream"] else "application/json"
        with (
            self._observe(
                meter,
                budget=budget,
                provider="splash" if local else "deepseek" if url == DEEPSEEK_URL else "bailian",
                model=model,
                operation=operation if decision is not None else label,
                item_count=len(evidence) if evidence else count,
            ) as usage,
            httpx.Client(
                timeout=httpx.Timeout(
                    90
                    if local
                    else 60
                    if operation == judge.WRITE
                    else 35
                    if body["stream"]
                    else 20,
                    connect=5,
                ),
                transport=self._transport,
                trust_env=False,
                follow_redirects=False,
            ) as client,
        ):
            # 持久化计量事件期间也可能收到取消。再次核验后才允许离开本机。
            _check_cancel(cancelled)
            with client.stream(
                "POST",
                url + ("/v1/messages" if local else "/chat/completions"),
                json=body,
                headers={
                    **headers,
                    "Accept": mime,
                    "Accept-Encoding": "identity",
                },
            ) as response:
                kind = response.headers.get("content-type", "").split(";")[0].lower().strip()
                if not response.is_success or (body["stream"] and kind != mime):
                    try:
                        _read_json(response, usage, local=local)
                    finally:
                        response.raise_for_status()
                    raise ValueError
                yield model, response, usage

    def judge(
        self, operation, payload, *, model_id: str, meter: Meter, cancelled: Callable[[], bool]
    ):
        """一次结构化判读。校验失败计入失败请求并保留上游报告的用量。"""
        if operation not in judge.PROMPTS or not isinstance(payload, dict):
            raise ChatError("chat_input", "不支持的判读操作。")
        try:
            count = (
                1
                if operation in (judge.INTENT, judge.FOLLOWUP)
                else sum(len(doc["lines"]) for doc in payload["documents"])
            )
            if not 1 <= count <= 128:
                raise ChatError("chat_input", "判读候选数量超出限制。")
            with self._request(
                model_id,
                payload["question"],
                meter,
                cancelled,
                operation=operation,
                decision=payload,
                count=count,
            ) as (model, response, usage):
                content = _completion(response, usage, model, cancelled)
                obj = json.loads(content, object_pairs_hook=_object)
                if operation == judge.FOLLOWUP:
                    count = len(payload["options"])
                return judge.parse_decision(obj, operation, count)
        except _REQUEST_ERRORS as exc:
            error = _safe_error(exc, self.market(model_id) == "local")
        raise error

    def plan(
        self, question: str, *, model_id: str, meter: Meter, cancelled: Callable[[], bool]
    ) -> dict:
        try:
            with self._request(model_id, question, meter, cancelled) as (model, response, usage):
                content = _completion(response, usage, model, cancelled, require_role=False)
                plan = json.loads(content, object_pairs_hook=_object)
                if not isinstance(plan, dict) or set(plan) != {"operation", "terms"}:
                    raise ValueError
                terms = plan["terms"]
                if (
                    plan["operation"] not in _OPERATIONS
                    or not isinstance(terms, list)
                    or len(terms) > 6
                    or any(
                        not isinstance(term, str)
                        or not term.strip()
                        or not re.fullmatch(r"[\w.#+ -]{1,40}", term)
                        for term in terms
                    )
                ):
                    raise ValueError
                return plan
        except _REQUEST_ERRORS as exc:
            error = _safe_error(exc, self.market(model_id) == "local")
        raise error

    def generation_batches(self, model_id, question, operation, evidence):
        """流式总结也按完整证据和同一模型窗口拆分，每批单独计量。"""
        limits = self.windows[model_id]
        start = 0
        while start < len(evidence):
            low, high = start, min(start + 256, len(evidence))
            end = high
            while low < high:
                try:
                    body = _body(
                        self.model_name(model_id),
                        question,
                        operation=operation,
                        evidence=evidence[start:end],
                    )
                    fits = context_window.cost(body, limits)["reserved"] <= limits.capacity(
                        operation
                    )
                except ChatError:
                    fits = False
                if fits:
                    low = end
                else:
                    high = end - 1
                end = (low + high + 1) // 2
            if low == start:
                raise ChatError("context_limit", "一条完整证据无法放入本次总结。")
            yield evidence[start:low]
            start = low

    def generate(
        self,
        question: str,
        evidence: list[dict],
        *,
        model_id: str,
        operation: str,
        meter: Meter,
        cancelled: Callable[[], bool],
    ) -> Iterator[dict]:
        if (
            operation not in ("overview", "topic", "compare", "summary")
            or not isinstance(evidence, list)
            or not 1 <= len(evidence) <= 256
        ):
            raise ChatError("chat_input", "任务类型或证据数量不符合要求。")
        allowed = set()
        for item in evidence:
            if (
                not isinstance(item, dict)
                or set(item) != {"id", "quote"}
                or not isinstance(item["id"], str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", item["id"])
                or item["id"] in allowed
                or not isinstance(item["quote"], str)
                or not item["quote"].strip()
                or "\0" in item["quote"]
            ):
                raise ChatError("chat_input", "证据为空或临时编号无效。")
            allowed.add(item["id"])
        try:
            with self._request(
                model_id, question, meter, cancelled, operation=operation, evidence=evidence
            ) as (model, response, usage):
                yield from _claims(response, usage, model, allowed, cancelled)
                return
        except _REQUEST_ERRORS as exc:
            error = _safe_error(exc, self.market(model_id) == "local")
        raise error


def load_chat(values: dict[str, str] | None = None, *, transport=None) -> ChatClient:
    return ChatClient(values, transport)
