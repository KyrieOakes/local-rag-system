"""办公问答对账。按题核实云端判读与本机向量的调用顺序，不读取金标。"""

from collections import Counter
from decimal import Decimal, InvalidOperation
from threading import Lock

ROUTES = {("deepseek-flash", "cn"): "deepseek", ("qwen3.7-plus", "cn-beijing"): "bailian"}
PROVIDER_NAMES = {"deepseek": "DeepSeek 官网", "bailian": "百炼"}
RUN_ID = "M6.1-evaluation"
RUN_IDS = {
    "M6.1": RUN_ID,
    "M7": "M7-evaluation",
    "M7.5": "M7.5-evaluation",
    "M7.6": "M7.6-evaluation",
}
CLOUD_MODE = "cloud_llm"
DEFAULT_LIMIT = "10"


def uses_cloud(stage, suite):
    return stage in RUN_IDS and suite in ("dev", "main", "all")


def config_for(chat, *, stage="M6.1"):
    from backend.app.judge import EVIDENCE, INTENT

    if stage not in RUN_IDS:
        raise ValueError("当前阶段不支持云端办公问答")
    model_id = chat.registry["default_id"]
    if not chat.registry["default_configured"]:
        raise ValueError("默认问答模型尚未配置")
    model, market = chat.model_name(model_id), chat.market(model_id)
    provider = ROUTES.get((model, market))
    if not provider:
        raise ValueError("办公问答支持 DeepSeek 官网 deepseek-flash 或百炼北京 qwen3.7-plus")
    return {
        "allow_cloud": True,
        "provider": provider,
        "market": market,
        "model_id": model_id,
        "model": model,
        "planner_mode": "semantic",
        "rerank_mode": "off",
        **(
            {"review_mode": "basic", "stream": False, "feedback": False}
            if stage in ("M7", "M7.5", "M7.6")
            else {}
        ),
        **({"stage": stage} if stage in ("M7.5", "M7.6") else {}),
        "profiles": {op: chat.profile(model_id, op) for op in (INTENT, EVIDENCE)},
    }


def _valid_answer(answer):
    concurrency = answer.get("concurrency", 1)
    return (
        type(concurrency) is int
        and 1 <= concurrency <= 12
        and answer.get("provider") in PROVIDER_NAMES
        and ROUTES.get((answer.get("model"), answer.get("market"))) == answer["provider"]
        and answer.get("allow_cloud") is True
        and answer.get("planner_mode") == "semantic"
        and answer.get("rerank_mode") == "off"
        and answer.get("review_mode", "basic") == "basic"
        and not answer.get("stream")
        and not answer.get("feedback")
    )


def cloud_run(env):
    answer = env.get("answer", {})
    if not isinstance(answer, dict) or not isinstance(env.get("retrieval"), dict):
        return False
    if env.get("stage") in ("M7", "M7.5", "M7.6"):
        if answer.get("stage", "M7") != env["stage"]:
            return False
        if (
            answer.get("review_mode") != "basic"
            or "concurrency" not in answer
            or answer.get("stream") is not False
            or answer.get("feedback") is not False
            or not isinstance(answer.get("profiles"), dict)
            or answer["profiles"].keys() != {"judge_intent", "judge_evidence"}
        ):
            return False
    elif "review_mode" in answer:
        return False
    return (
        env.get("mode") == CLOUD_MODE
        and uses_cloud(env.get("stage"), env.get("suite"))
        and _valid_answer(answer)
        and env.get("retrieval", {}).get("allow_cloud") is False
        and env["retrieval"].get("allow_rerank") is False
    )


def run_label(config):
    # M6.1 记录没有复核模式。cloud_run 会在评分前核对里程碑与模式。
    return RUN_IDS[config.get("stage", "M7")] if config.get("review_mode") == "basic" else RUN_ID


def answer_run_id(detail, config):
    concurrency = config.get("concurrency", 1)
    worker = detail.get("worker", 1 if concurrency == 1 else None)
    if (
        type(concurrency) is not int
        or not 1 <= concurrency <= 12
        or type(worker) is not int
        or not 1 <= worker <= concurrency
    ):
        raise ValueError("问答并发配置或采集通道编号异常")
    label = run_label(config)
    return label if concurrency == 1 else f"{label}-w{worker}"


def totals(events):
    amounts = [Decimal(str(e["estimated_cny"])) for e in events if e["estimated_cny"] is not None]
    return {
        "calls": len(events),
        "failures": sum(e["status"] != "success" for e in events),
        "missing_tokens": sum(e["total_tokens"] is None for e in events),
        "known_input": sum(e["input_tokens"] or 0 for e in events),
        "known_output": sum(e["output_tokens"] or 0 for e in events),
        "unpriced": len(events) - len(amounts),
        "known_cny": float(sum(amounts, Decimal(0))),
        "charged_cny": None,
    }


class CloudBudget:
    """按题结算，跨 dev 和 fixed 累计。达到观察线后不再派新题，并非供应商扣款上限。"""

    def __init__(self, amount=DEFAULT_LIMIT):
        try:
            self.limit = Decimal(str(amount))
        except InvalidOperation:
            raise ValueError("OFFICE_CNY_LIMIT 需要正数") from None
        if not self.limit.is_finite() or self.limit <= 0:
            raise ValueError("OFFICE_CNY_LIMIT 需要正数")
        self.spent = Decimal(0)
        self.errors = 0
        self._lock = Lock()

    def observe(self, entries):
        calls = [e for e in entries if e["provider"] in PROVIDER_NAMES]
        if not calls:
            return
        stats = totals(calls)
        with self._lock:
            self.spent += Decimal(str(stats["known_cny"]))
            self.errors = self.errors + 1 if stats["failures"] or stats["unpriced"] else 0
            if self.spent >= self.limit:
                raise RuntimeError("本轮已知标价估算达到观察线，停止后续请求")
            if self.errors >= 3:
                raise RuntimeError("连续三道云端问答失败或费用未知，停止后续请求")


def _check_price(event):
    # 仅按本次已落账的快照复核。后续调价不会改变归档记录。
    value = event["estimated_cny"]
    if value is None:
        return
    n, m, k = event["input_tokens"], event["output_tokens"], event["cached_tokens"] or 0
    if (
        not event["price_version"]
        or n is None
        or m is None
        or k > n
        or event["input_rate"] is None
        or event["output_rate"] is None
        or k
        and event["cache_rate"] is None
    ):
        raise ValueError("缺少用量或计价依据")
    amount = (
        (n - k) * Decimal(str(event["input_rate"]))
        + m * Decimal(str(event["output_rate"]))
        + k * Decimal(str(event["cache_rate"] or 0))
    ) / 1_000_000
    if Decimal(str(value)) != amount:
        raise ValueError("云端用量与入账标价不匹配")


def validate_judged(entries, *, run_id, status, detail, config):
    from backend.app.judge import EVIDENCE, INTENT
    from backend.app.models import LOCAL_MODEL

    profiles = config["profiles"]
    if not _valid_answer(config) or {INTENT, EVIDENCE} != profiles.keys():
        raise ValueError("没有可复核的判读模型配置")
    seen = []
    for event in entries:
        op = event["operation"]
        vector = op == "query_embedding"
        if (
            op not in (INTENT, EVIDENCE, "query_embedding")
            or event["provider"] != ("lmstudio" if vector else config["provider"])
            or event["model"] != (LOCAL_MODEL if vector else config["model"])
            or event["run_id"] != run_id
            or event["scope"] != "evaluation"
            or event["attempt"] != 1
            or event["actual_cny"] is not None
            or event["status"] != "success"
            and status == "ok"
            or vector
            and event["estimated_cny"] != 0
            or not vector
            and event["profile"] != profiles[op]
        ):
            raise ValueError("判读模型、用量或实验标签异常")
        if not vector:
            _check_price(event)
        seen.append(op)
    operation = detail.get("operation")
    action = detail.get("judgment", {}).get("action")
    if (
        seen != [op for op in (INTENT, "query_embedding", EVIDENCE) if op in seen]
        or seen
        and seen[0] != INTENT
        or (detail.get("status") == "forbidden" or operation == "quick")
        and seen
        or status == "ok"
        and (
            operation == "catalog"
            and action == "catalog"
            and seen != [INTENT]
            or action in {"answer", "partial", "clarify", "abstain", "compare"}
            and EVIDENCE not in seen
            or not seen
            and operation != "quick"
            and detail.get("status") not in {"forbidden", "no_evidence", "clarify"}
        )
    ):
        raise ValueError("云端判读与实际分支不一致")


def measure(detail, entries, observed, status, run_id, config):
    from backend.app.judge import EVIDENCE, INTENT

    validate_judged(entries, run_id=run_id, status=status, detail=detail, config=config)
    if any(e["event"] == "judge_review" for e in observed):
        raise ValueError("首次基础判读不得调用选择性复核")
    calls = [e for e in entries if e["operation"] == "query_embedding"]
    decisions = [e for e in observed if e["event"] == "intent_decision"]
    names = [e["event"] for e in observed if e["event"] in (INTENT, EVIDENCE)]
    if names != [e["operation"] for e in entries if e["operation"] in (INTENT, EVIDENCE)] or any(
        e.get("model_id") != config["model_id"] for e in observed
    ):
        raise ValueError("判读调用与模型用量不一致")
    if len(decisions) != sum(
        e["operation"] == INTENT and e["status"] == "success" for e in entries
    ):
        raise ValueError("没有记录对应意图决策")
    if decisions:
        detail["intent"] = {k: decisions[0][k] for k in ("operation", "time", "rerank")}
    return calls


def counts(details):
    return Counter(e["operation"] for row in details.values() for e in row["events"])
