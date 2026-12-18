"""本机 Splash 的 Anthropic Messages 协议。只接受指定模型的完整文本回答。"""

import re

from .models import SPLASH_MODEL

_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*)\r?\n```", re.IGNORECASE | re.DOTALL)


def request_body(body):
    system, user = body["messages"]
    return {
        "model": SPLASH_MODEL,
        "system": system["content"],
        "messages": [user],
        "stream": body["stream"],
        "temperature": body["temperature"],
        "max_tokens": body["max_tokens"],
        "thinking": {"type": "disabled"},
    }


def _check(message):
    if (
        not isinstance(message, dict)
        or message.get("role") != "assistant"
        or message.get("model") != SPLASH_MODEL
        or message.get("error")
    ):
        raise ValueError


def _text(block, kind):
    if not isinstance(block, dict) or block.get("type") != kind:
        raise ValueError
    text = block["text"]
    if not isinstance(text, str) or "\ufffd" in text:
        raise ValueError
    return text


def content(message):
    _check(message)
    if (
        message.get("type") != "message"
        or message.get("stop_reason") != "end_turn"
        or not isinstance(message.get("content"), list)
    ):
        raise ValueError
    text = "".join(_text(block, "text") for block in message["content"]).strip()
    # 本机模型偶尔给完整 JSON 加代码围栏。只移除这一层，仍须通过共用判读和引用校验。
    fence = _FENCE.fullmatch(text)
    return fence[1] if fence else text


class Stream:
    """只把文本增量交给共用的逐行原句校验。结束原因和结束事件缺一不可。"""

    def __init__(self):
        self.state = "initial"
        self.index = 0

    def push(self, frame):
        kind = frame.get("type")
        if kind == "ping":
            return None
        if kind == "message_start" and self.state == "initial":
            _check(frame.get("message"))
            self.state = "between"
            return None
        if kind in ("content_block_start", "content_block_delta", "content_block_stop"):
            if frame.get("index") != self.index:
                raise ValueError
            if kind == "content_block_start" and self.state == "between":
                self.state = "text"
                return _text(frame["content_block"], "text"), False
            if kind == "content_block_delta" and self.state == "text":
                return _text(frame["delta"], "text_delta"), False
            if kind == "content_block_stop" and self.state == "text":
                self.state = "between"
                self.index += 1
                return None
        if kind == "message_delta" and self.state == "between":
            delta = frame["delta"]
            if not isinstance(delta, dict) or delta.get("stop_reason") not in (None, "end_turn"):
                raise ValueError
            if delta.get("stop_reason") == "end_turn":
                self.state = "finished"
            return None
        if kind == "message_stop" and self.state == "finished":
            return "", True
        raise ValueError
