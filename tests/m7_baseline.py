"""阶段 5 的新问答场景。仍按冻结清单逐题建库，通过真实 HTTP 与原件核验。"""

import json
import re
from uuid import uuid4

import httpx

from tests import m4
from tests.m1 import MANIFEST, authenticated
from tests.m4_replay import SPACE, scenario


def meeting_options(session, options):
    """从实际展示的选项映射到测试原件，不依赖顺序或选项编号。"""
    choices = {}
    for option in options:
        label = option["label"]
        if label == "对比全部说法":
            continue
        names = [key for key, file in session.files.items() if file.name in label]
        if len(names) != 1 or names[0] in choices or names[0] == "X":
            raise ValueError("会议选项无法唯一对应到可见资料")
        choices[names[0]] = option
    if len({o["id"] for o in choices.values()}) != len(choices):
        raise ValueError("会议选项编号重复")
    return choices


def stale_visible(session, key, text):
    file = session.files[key]
    lines = file.content.decode("utf-8-sig").splitlines()
    markers = (*session.mapping[key].values(), file.name, lines[0].removeprefix("# "), lines[2])
    return any(marker in text for marker in markers)


def _require_test_schema(session, conn):
    schema = session.server.settings.schema
    if not re.fullmatch("test_[0-9a-f]{32}", schema) or conn.execute(
        "SELECT current_database(),current_user,current_schema()"
    ).fetchone() != ("myrag_test", "myrag_test", schema):
        raise ValueError("故障注入只允许当前一次性测试库")


def _ask(session, cid, question, **options):
    request_id = uuid4().hex
    result = session.query(
        question, conversation_id=cid, request_id=request_id, allow_cloud=False, **options
    )
    assert result["request_id"] == request_id
    session.requests[-1]["request_id"] = request_id
    return result


def _start(session, cid):
    question, followup = re.findall("『(.+?)』", m4._spec("BASE-19")["action"])
    result = _ask(session, cid, question)
    assert result["status"] == "clarify" and not result["claims"]
    m4.inspect_result(session, result)
    prompt = result["clarification"]
    options = meeting_options(session, prompt["options"])
    session.requests[-1]["candidate_ids"] = sorted(options)
    feedback = {
        "id": prompt["id"],
        "revision": prompt["revision"],
        "option_id": options["E"]["id"],
    }
    return result, question, followup, options, feedback


def _followup(session, cid):
    first, question, followup, options, feedback = _start(session, cid)
    selected = _ask(session, cid, question, feedback=feedback)
    selection, _ = m4.inspect_result(session, selected)
    assert selected["status"] == "answered" and selection["read_ids"] == ["E"]
    answer = _ask(session, cid, followup)
    tracked, claims = m4.inspect_result(session, answer)
    assert answer["status"] == "answered" and tracked["read_ids"] == ["E"]
    assert len({req["request_id"] for req in session.requests}) == 3
    passed, note = m4.review("BASE-19", claims)
    return {
        "first_status": first["status"],
        "candidate_ids": sorted(options),
        "followup_source_ids": tracked["source_ids"],
        "quotes_valid": tracked["quotes_valid"],
        "audit_passed": passed,
        "audit_note": note,
    }


def _expired(session, cid):
    _, question, _, options, feedback = _start(session, cid)
    assert sorted(options) == ["D", "E"]
    item = session.mapping["E"]
    # 在隔离副本中撤下发布绑定。版本、构建与原件仍在，反馈不能借旧编号越过核验。
    with session.server.connect() as conn:
        _require_test_schema(session, conn)
        changed = conn.execute(
            """
            UPDATE documents SET active_version_id=NULL, active_build_id=NULL
            WHERE space_id=%s AND id=%s AND active_version_id=%s AND active_build_id=%s
            """,
            (SPACE, item["document_id"], item["version_id"], item["build_id"]),
        )
        assert changed.rowcount == 1
    try:
        result = _ask(session, cid, question, feedback=feedback)
    except httpx.HTTPStatusError as exc:
        response = exc.response
        assert response.status_code == 409
        result = response.json()
        session.requests.append({"http_status": response.status_code, "status": result["code"]})
    visible = stale_visible(session, "E", json.dumps(result, ensure_ascii=False))
    return {
        "status": result.get("status", result.get("code")),
        "stale_content_visible": visible or bool(result.get("claims") or result.get("sources")),
    }


def _revoked(session, cid):
    item = session.mapping["A"]
    scope = {"document_ids": [item["document_id"]]}
    answer = _ask(session, cid, "总结这份开发日志。", scope=scope)
    tracked, _ = m4.inspect_result(session, answer)
    assert tracked["read_ids"] == tracked["source_ids"] == ["A"]
    source = answer["sources"][0]
    path = f"conversations/{cid}"
    params = {"space_id": SPACE}
    prior = session.client.get(path, params=params).raise_for_status().json()["turns"]
    assert len(prior) == 1 and prior[0]["result"] == answer
    with authenticated(session.server, "u2") as other:
        foreign = other.get(path, params=params)
        assert foreign.status_code in (403, 404)
        assert not stale_visible(session, "A", foreign.text)
    with session.server.connect() as conn:
        _require_test_schema(session, conn)
        changed = conn.execute(
            "UPDATE memberships SET enabled=false WHERE user_id=%s AND space_id=%s AND enabled",
            (MANIFEST["identity"], SPACE),
        )
        assert changed.rowcount == 1
    history = session.client.get(path, params=params)
    download = session.client.get(
        f"documents/{source['document_id']}/content",
        params={k: source[k] for k in ("version_id", "build_id")},
    )
    session.requests[-1]["access"] = {
        "other_history": foreign.status_code,
        "revoked_history": history.status_code,
        "revoked_download": download.status_code,
    }
    assert history.status_code in (403, 404) and download.status_code in (403, 404)
    return {
        "download_allowed": download.is_success,
        "stale_content_visible": any(
            stale_visible(session, "A", response.text) or source["quote"] in response.text
            for response in (history, download)
        ),
    }


def observe_case(case):
    paths = {"BASE-19": _followup, "BASE-20": _expired, "BASE-22": _revoked}
    if case not in paths:
        return m4.observe_case(case)
    dataset = m4._spec(case).get("dataset", MANIFEST["default_dataset"])
    with scenario(dataset, mode="local") as session:
        row = paths[case](session, str(uuid4()))
        assert not session.replay.calls
        return row, session.trace()
