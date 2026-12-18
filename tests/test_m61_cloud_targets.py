"""云端验收脚本的离线回归。使用虚构注册表和计量，不读取本机模型配置。"""

from types import SimpleNamespace

import pytest

from tests import run_m61_browser as desktop
from tests import run_m61_cloud as cloud


def fake(model, market):
    return SimpleNamespace(
        registry={"default_id": "6"},
        model_name=lambda key: model if key == "6" else None,
        market=lambda key: market if key == "6" else None,
    )


@pytest.mark.parametrize(
    "model, market, provider, label",
    [
        ("deepseek-flash", "cn", "deepseek", "DeepSeek 官网"),
        ("qwen3.7-plus", "cn-beijing", "bailian", "百炼"),
    ],
)
def test_both_checks_verify_actual_model_and_provider(monkeypatch, model, market, provider, label):
    monkeypatch.setattr(cloud, "load_chat", lambda: fake(model, market))
    target = cloud.target_for(cloud.client())
    assert (target.model_id, target.model, target.market) == ("6", model, market)
    assert (target.provider, target.label) == (provider, label)
    assert model in target.title and label in target.title
    event = {"provider": provider, "model": model, "status": "success", "operation": cloud.INTENT}
    assert target.accepts(event)
    assert target.accepts(dict(event, operation=cloud.EVIDENCE))
    assert target.accepts(dict(event, operation="reading.summary"))
    assert not target.accepts(dict(event, provider="other"))
    assert not target.accepts(dict(event, model="other"))
    assert not target.accepts(dict(event, status="failed"))
    assert not target.accepts(dict(event, operation="query_embedding"))
    assert not target.accepts(dict(event, operation="query.answer"))
    assert target.accepts(
        dict(event, provider="lmstudio", model=cloud.LOCAL_MODEL, operation="embedding")
    )
    script = desktop.render_script("/tmp/output", target)
    assert "__TARGET__" not in script and "__OUT__" not in script
    assert model in script and label in script
    assert next(q for name, q, *_ in cloud.CASES if name == "对比且追问裁决") in script
    assert len(desktop.CAPTIONS) == 7


@pytest.mark.parametrize(
    "model,market",
    [("deepseek-flash", "cn-beijing"), ("qwen3.7-plus", "cn"), ("unrecognized", "cn")],
)
def test_invalid_pairs_fail_before_dispatch(monkeypatch, model, market):
    monkeypatch.setattr(cloud, "load_chat", lambda: fake(model, market))
    with pytest.raises(ValueError):
        cloud.client()
