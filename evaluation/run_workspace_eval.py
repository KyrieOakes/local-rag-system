"""Reproducible V2 acceptance checks on the eight fictional files only.

Run in a fresh interpreter via python -m evaluation.run_workspace_eval --index.
These scripted interactions are not the independently held-out recovery set.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "examples/workspace"
COLLECTION = "workspace_checks_zh_v2"
FILES = {
    "山岚书屋": ["01-会员讨论.md", "02-读者回访.md"],
    "远帆财务": ["01-财务访谈.md", "02-结项记录.md"],
    "青禾收银": ["01-门店走访.md", "02-技术评审.md", "03-联调记录.md", "现场便签.md"],
}
EXPECTED = {f"{name}/{file}" for name, names in FILES.items() for file in names}
AREAS = ("find", "recover", "timeline", "review", "read", "brief")
QUESTION = "我记得有个银行接口项目，最后采用了什么方案来着？"
PROJECTS = {"project:" + key: key for key in FILES}


def fixtures(root=CORPUS):
    contents = {}
    for file in sorted(root.rglob("*")):
        if file.is_symlink():
            raise ValueError("示例目录不能含有链接。")
        if file.is_file() and file.name != ".DS_Store":
            name = file.relative_to(root).as_posix()
            if name not in EXPECTED:
                raise ValueError("示例目录中出现非验收文件，请检查。")
            contents[name] = file.read_text(encoding="utf-8")
    if set(contents) != EXPECTED:
        raise ValueError("示例资料不完整。")
    return contents


def fingerprint(contents):
    encoded = json.dumps(contents, ensure_ascii=False, sort_keys=True).encode()
    return sha256(encoded).hexdigest()


def identities(group):
    return [{key: d[key] for key in ("document_id", "version_id")} for d in group["documents"]]


def feedback(question, option_id):
    return {**{k: question[k] for k in ("session_id", "revision")}, "option_id": option_id}


def controls(result):
    return [row for section in result["sections"] for row in section["items"]]


def summarize(cases):
    def tally(rows):
        return [sum(row["passed"] for row in rows), len(rows)]
    return {k: tally([row for row in cases if row["type"] == k]) for k in ("task", "boundary")} | {
        "total": tally(cases),
        "areas": {k: tally([row for row in cases if row["area"] == k]) for k in AREAS},
    }


class Run:
    def __init__(self, client, texts, cloud=False):
        self.cloud = cloud
        self.client = client
        self.texts = texts
        self.cases = []
        self.swaps = []
        self.pairs = []

    @contextmanager
    def case(self, area, key, title, boundary=False):
        start = perf_counter()
        checks = []

        def check(label, passed):
            checks.append({"label": label, "ok": bool(passed)})
        try:
            yield check
        except Exception as exc:
            # No exception messages, raw completions or paths go into the snapshot.
            print(f"{key} encountered {type(exc).__name__}", file=sys.stderr)
            check("接口完整返回预期结构", False)
        row = {"id": key, "title": title, "area": area, "type": "boundary" if boundary else "task",
               "checks": checks, "passed": bool(checks) and all(c["ok"] for c in checks),
               "milliseconds": round((perf_counter() - start) * 1000)}
        self.cases.append(row)
        print(("通过" if row["passed"] else "未通过"), title, row["milliseconds"], "ms", flush=True)

    def post(self, path, **params):
        response = self.client.post(path, json=params)
        response.raise_for_status()
        return response.json()

    def exercise_catalogue(self):
        with self.case("find", "organize", "让八份资料按项目自动归组") as check:
            response = self.client.get("/workspace")
            response.raise_for_status()
            directory = response.json()
            groups = {g["name"]: g for g in directory["groups"]}
            check("三个主题与各自的文件一一对应", set(groups) == set(FILES)
                  and all({d["source"] for d in groups[name]["documents"]} ==
                          {name + "/" + n for n in files} for name, files in FILES.items()))
            check("两个银行项目互相关联，书屋独立", all(
                groups[a]["id"] in groups[b]["related"] for a, b in (
                    ("青禾收银", "远帆财务"), ("远帆财务", "青禾收银"))) and not groups["山岚书屋"]["related"])
        with self.case("find", "ideas", "推荐问题能追溯到对应项目") as check:
            bodies = {g["id"]: "\n".join(self.texts[d["source"]] for d in g["documents"])
                      for g in groups.values()}
            result = self.post("/workspace/ideas", revision=directory["revision"], groups=list(bodies))
            check("三组都有可用问题", all(g["question"] for g in groups.values()))
            check("三组关键词来自对应材料", all(g["topics"] and all(t in bodies[g["id"]] for t in g["topics"])
                                                 for g in groups.values()))
            if self.cloud:
                check("云端模式未自动请求文档推荐", result["status"] == "manual" and not result["ideas"])
            else:
                check("至少一个有效本机建议，推荐词在原文和问题中都出现",
                      result["ideas"] and all(item["topic"] in bodies[key] and item["topic"] in item["question"]
                                            for key, item in result["ideas"].items()))
        return groups

    def recovery(self, key, title, clues, project, expected):
        with self.case("recover", key, title, not project) as check:
            # The baseline is an alternative pick from the very same candidate pool.
            # Never disclose arbitrary model output or raw registry identifiers.
            if project:
                pair = {"case": key, "target": project, "first": None, "picked": None}
                self.pairs.append(pair)
            cid = uuid4().hex
            def ask(text, **extra):
                return self.post("/rag/query", question=text, conversation_id=cid, **extra)
            first = ask(QUESTION)
            if project:
                groups = (first.get("recovery") or {}).get("candidates", [])
                pair["first"] = PROJECTS.get(groups[0]["group_id"]) if groups else None
            a = first.get("clarification")
            check("首先澄清，候选涵盖两个不同的银行项目", a and first["action"] == "CLARIFY"
                  and a["has_alternative"] and {o["group_id"] for o in a["options"]} ==
                  {"project:远帆财务", "project:青禾收银"})
            if not a:
                return
            start = perf_counter()
            second = ask("记不清了", feedback=feedback(a, "unsure"))
            b = second.get("clarification")
            if not b:
                check("换一个线索后仍保留选择权", False)
                return
            self.swaps.append(round((perf_counter() - start) * 1000))
            check("顺序与项目不变，文字不同且逐一来自原文",
                  [o["group_id"] for o in a["options"]] == [o["group_id"] for o in b["options"]] and
                  all(x["label"] != y["label"] and all(
                      z["label"] in z["evidence"]["content"] and
                      z["label"] in self.texts[z["evidence"]["source"]] for z in (x, y))
                      for x, y in zip(a["options"], b["options"])))
            if not project:
                stale = self.client.post("/rag/query", json={"conversation_id": cid, "question": "第一个",
                                                             "feedback": feedback(a, "1")})
                check("旧轮次选择被拒绝", stale.status_code == 409)
                final = ask("还是记不清", feedback=feedback(b, "unsure"))
                check("第二次仍记不清便停止，未强行给出方案", not final.get("clarification")
                      and final["action"] == "INSUFFICIENT" and not final["sources"])
                return
            # Only the second, user-visible clue can drive this simulated click.
            matches = [o for o in b["options"] if any(term in o["label"] for term in clues)]
            check("仅凭第二轮显示的线索即可唯一选择", len(matches) == 1)
            if len(matches) != 1:
                return
            selected, = matches
            pair["picked"] = PROJECTS.get(selected["group_id"])
            final = ask(selected["label"], feedback=feedback(b, selected["option_id"]))
            sources = final["sources"]
            check("回答包含目标方案，所有引文都来自所选项目", final["action"] == "ANSWER"
                  and expected in final["answer"] and sources and all(
                      s["source"].startswith(project + "/") and s["quote"] in self.texts[s["source"]]
                      for s in sources))
            if not sources:
                return
            ref = sources[0]
            original = self.client.get(f'/documents/{ref["document_id"]}/content',
                                       params={"version_id": ref["version_id"]})
            check("引用能打开相同版本的完整文档", original.status_code == 200
                  and original.headers.get("X-Document-Version") == ref["version_id"]
                  and ref["quote"] in original.content.decode("utf-8"))

    def story(self, groups):
        docs = identities(groups["青禾收银"])
        with self.case("timeline", "order", "还原提议、否决、决定与延期") as check:
            report = self.post("/workspace/timeline", documents=docs)
            events = report["events"]
            check("记录日有序，四类事件的日期与人工预期一致",
                  [e["date"] or "~" for e in events] == sorted(e["date"] or "~" for e in events)
                  and all(any(e["date"] == day and e["kind"] == kind and term in e["quote"] for e in events)
                          for day, kind, term in (("2026-03-04", "proposal", "同步重试"),
                                                 ("2026-03-12", "rejected", "否决"),
                                                 ("2026-03-12", "decision", "异步队列"),
                                                 ("2026-03-28", "change", "延期至"))))
            check("每条节点的字符位置都能还原原句",
                  all(self.texts[e["source"]][e["offset"]:].startswith(e["quote"]) for e in events))
        with self.case("timeline", "dates", "区分目标日期、记录日期与无日期便签", True) as check:
            change, = report["revisions"]
            check("四月十五日改至五月一日，五月一日没有被当作会议日",
                  [o["value"] for o in change["options"]] == ["2026-04-15", "2026-05-01"]
                  and change["current"] == change["options"][-1]["id"]
                  and all(e["date"] != "2026-05-01" for e in events))
            check("没有为现场便签虚构日期",
                  {e["source"] for e in events if not e["date"]} == {"青禾收银/现场便签.md"})
        with self.case("review", "owners", "两份记录写了不同的验收负责人", True) as check:
            conflict, = report["conflicts"]
            check("保留两种写法和两个出处，不自动取更晚的文件",
                  {o["value"] for o in conflict["options"]} == {"周宁", "叶舟"}
                  and len(set(conflict["records"])) == 2 and "current" not in conflict)
            combined = self.post("/workspace/timeline", documents=docs + identities(groups["远帆财务"]))
            check("加入另一个项目后，负责人不会串到同一冲突中", combined["conflicts"] == report["conflicts"])
        with self.case("review", "foreign", "拒绝失效或越界的个人选择", True) as check:
            bad = self.client.post("/workspace/brief", json=dict(documents=docs, revision=report["revision"],
                mode="meeting", use_ai=False, choices={conflict["id"]: "f" * 24}))
            check("使用不属于候选项的编号时返回 409", bad.status_code == 409)
        return docs, report

    def project_chat(self):
        cid = uuid4().hex

        def ask(q):
            return self.post("/rag/query", question=q, conversation_id=cid)

        def cited(reply, project, expected):
            refs = reply["sources"]
            return (set(expected) == {r["quote"] for r in refs}
                    and all(r["source"].startswith(project + "/")
                            and r["quote"] in self.texts[r["source"]] for r in refs))

        with self.case("timeline", "chat_date", "在聊天里直接查延期后的上线日期") as check:
            result = ask("青禾收银的上线日期后来改到什么时候了？")
            check("同时说明原定日期和延期日期，未断言已经上线", result.get("action") == "ANSWER"
                  and "从2026年4月15日延期到2026年5月1日" in result["answer"]
                  and "已上线" not in result["answer"])
            check("两份原文分别支持原日期和变动", cited(result, "青禾收银", [
                "确认上线日期为2026年4月15日。", "项目组决定将上线日期延期至2026年5月1日。"]))
        with self.case("review", "chat_owner", "省略项目名，追问有分歧的验收负责人", True) as check:
            result = ask("那验收负责人呢？")
            check("接续上轮项目，未擅自认定交接", result.get("action") == "INSUFFICIENT"
                  and all(t in result["answer"] for t in ("青禾收银", "周宁", "叶舟")))
            check("保留两条证据，排除另一项目的人名", "方语" not in result["answer"]
                  and cited(result, "青禾收银", ["验收负责人是周宁。", "验收负责人是叶舟。"]))
        with self.case("review", "chat_switch", "明确改问另一个项目的负责人") as check:
            result = ask("谁负责远帆财务的验收？")
            check("有直接原文时能确定负责人", result.get("action") == "ANSWER" and "方语" in result["answer"])
            check("切换成功，不沿用旧项目的冲突", all(t not in result["answer"] for t in ("周宁", "叶舟"))
                  and cited(result, "远帆财务", ["验收负责人是方语。"]))
        with self.case("timeline", "chat_unset", "不能把计划试用的月份当作上线日期", True) as check:
            result = ask("山岚书屋什么时候上线？")
            check("未确定就停下，不套用试用日期或上一项目的安排",
                  result.get("action") == "INSUFFICIENT" and not any(
                      s in result["answer"] for s in ("六月", "6月", "5月1日", "4月15日")))
            check("保留原文中尚未确定的说明", cited(result, "山岚书屋", ["团队还没有确定上线日期。"]))

    def reading(self, group):
        doc = next(i for i, f in zip(identities(group), group["documents"])
                   if f["source"].endswith("技术评审.md"))
        original = self.texts["青禾收银/02-技术评审.md"]
        for key, title, params, anchor in (
            ("explain", "只解释划选的段落", dict(intent="explain", selection="按订单号做幂等校验"), "订单号"),
            ("reason", "回到原句核对否决理由", dict(intent="question", question="为什么否决同步重试？"), "排队"),
        ):
            with self.case("read", key, title) as check:
                result = self.post("/workspace/read", **doc, allow_remote=self.cloud, **params)
                check("回答包含待核对的核心信息", result["status"] == "answered"
                      and any(anchor in row["answer"] for row in result["items"]))
                check("范围与用户选择一致，偏移可以还原每条引文",
                      result["scope"] == ("selection" if key == "explain" else "document")
                      and result["items"] and all(original[r["offset"]:].startswith(r["quote"])
                                                  for r in result["items"]))
        with self.case("read", "isolation", "用收银记录询问另一个项目的对账方案", True) as check:
            data = self.post("/workspace/read", **doc, intent="question",
                             question="远帆财务的对账方案是什么？", allow_remote=self.cloud)
            check("不借用其他项目的资料作答", data["status"] == "insufficient" and not data["items"])
        with self.case("read", "versions", "拒绝错版原文或伪造选区", True) as check:
            denied = self.client.get(f'/documents/{doc["document_id"]}/content?version_id=missing')
            check("版本不匹配返回 409", denied.status_code == 409)
            forged = self.client.post("/workspace/read", json=dict(**doc, intent="explain",
                selection="原文没有的字符串", allow_remote=self.cloud))
            check("假选区在模型调用前返回 409", forged.status_code == 409)
            if self.cloud:
                remote = self.client.post("/workspace/read", json=dict(**doc, intent="summary"))
                check("未同意时不向远程模型发送原文", remote.status_code == 403)

    def briefs(self, docs, report):
        ids = {e["id"]: e for e in report["events"]}
        params = {"documents": docs, "revision": report["revision"], "allow_remote": self.cloud}
        for mode, title in (("meeting", "会前带上调整后的日期和个人选择"),
                            ("handover", "交接保留已否决方案和待办"),
                            ("weekly", "只汇报截止日往前七天的事")):
            with self.case("brief", mode, title) as check:
                c = report["conflicts"][0]
                choices = {c["id"]: c["options"][0]["id"]} if mode == "meeting" else {}
                result = self.post("/workspace/brief", mode=mode, choices=choices,
                                   focus="兼容性与验收安排", **params)
                lines = controls(result)
                check("有通过检查的模型整理，且每行都能回到对应节点",
                      result["ai_count"] > 0 and lines and
                      all(r["refs"] and all(i in ids for i in r["refs"]) for r in lines))
                body = "\n".join(i["text"] for i in lines)
                check("出现新日期且旧日期不再作为现行计划", "5月1日" in body and "4月15日" not in body)
                if mode == "meeting":
                    flagged = [r for r in lines if r["origin"] == "review"]
                    check("个人暂用与两种说法同时保留", len(flagged) == 1 and "个人暂用" in body
                          and "叶舟" in body and "周宁" in body and len(flagged[0]["refs"]) == 2)
                    check("待办能转成问题", any(r["text"].endswith(("?", "？")) for r in lines if r["kind"] == "task"))
                elif mode == "handover":
                    check("保留否决和待办，已被否决的方案不列入备选",
                          {"task", "rejected"}.issubset({r["kind"] for r in lines})
                          and all("同步重试" not in r["text"] for r in lines if r["kind"] == "proposal"))
                else:
                    check("窗口为三月二十二日至二十八日，未标日期记录不进入草稿",
                          result["period"] == {"start": "2026-03-22", "end": "2026-03-28"}
                          and all(ids[ref]["date"] == "2026-03-28" for r in lines for ref in r["refs"]))
        with self.case("brief", "empty", "没有当周资料时返回空态", True) as check:
            result = self.post("/workspace/brief", mode="weekly", week_ending="2024-01-15", **params)
            check("不套用其他周的结论", not result["sections"] and result["ai_count"] == 0)
        with self.case("brief", "manual", "关闭 AI 仍能整理和核对", True) as check:
            result = self.post("/workspace/brief", mode="handover", use_ai=False, **params)
            check("每条内容都来自原句或分歧核对", controls(result) and not result["ai_count"]
                  and all(row["origin"] in {"quote", "review"} for row in controls(result)))

    def run(self):
        groups = self.exercise_catalogue()
        self.recovery("payment", "凭收银现场的线索找回支付方案",
                      ["高峰", "付款", "收银", "手写单号", "重试", "门店", "排队", "转圈", "扣款"], "青禾收银", "异步队列")
        self.recovery("ledger", "相同问题，换一条线索找回对账方案",
                      ["财务", "关账", "对账", "月底", "深夜", "报表", "空白页", "离线汇总"], "远帆财务", "分片并行")
        self.recovery("stop", "两次仍记不清，停在两轮以内", [], None, None)
        docs, report = self.story(groups)
        self.project_chat()
        self.reading(groups["青禾收银"])
        self.briefs(docs, report)
        return self.cases


def evaluate(args, scratch):
    texts = fixtures()
    os.environ.update(QDRANT_COLLECTION=COLLECTION, MEMORY_WORKER_ENABLED="false",
                      MEMORY_RECOVERY_ENABLED="true", ADAPTIVE_CLARIFICATION_ENABLED="true",
                      RETRIEVAL_INDEX_SCHEMA="hybrid", RETRIEVAL_MODE="hybrid",
                      EVIDENCE_OUTPUT_TOKENS=os.getenv("EVIDENCE_OUTPUT_TOKENS", "1536"),
                      CONVERSATION_DB_PATH=str(Path(scratch) / "sessions.db"))
    from app.core.config import settings
    from app.services.workspace.library import registry
    from app.services.workspace.model import on_device
    from app.main import app
    from fastapi.testclient import TestClient

    if settings.qdrant_collection != COLLECTION or Path(settings.conversation_db_path).parent != Path(scratch):
        raise RuntimeError("评测必须在独立进程和独立集合运行。")
    if any(urlsplit(endpoint).hostname not in {"localhost", "127.0.0.1", "::1"}
           for endpoint in (settings.qdrant_url, settings.embedding_base_url)):
        raise ValueError("请使用本机嵌入和向量服务。")
    cloud = settings.llm_provider == "cloud"
    if not on_device() and not (cloud and args.allow_cloud):
        raise ValueError("当前模型在远程，明确允许发送虚构示例时才可使用 --allow-cloud。")
    if args.index:
        subprocess.run([sys.executable, "ingest.py", "--input_dir", "examples/workspace",
                        "--collection_name", COLLECTION], cwd=ROOT, check=True)
    rows = registry()
    if len(rows) != len(EXPECTED) or {r["source"] for r in rows} != EXPECTED or any(
            Path(r["stored_path"]).resolve() != CORPUS / r["source"] for r in rows):
        raise ValueError("请先用 --index 建立专用验收索引，并确保没有其他资料。")
    client = TestClient(app, headers={"X-API-Key": settings.app_api_key})
    run = Run(client, texts, cloud)
    with client:
        cases = run.run()
    print("通过", summarize(cases)["total"])
    revision = subprocess.check_output(["git", "rev-parse", "--short=12", "HEAD:app"], text=True).strip()
    model = settings.cloud_llm_model if cloud else settings.llm_model
    return {"schema": 2, "appTree": revision, "fixture": fingerprint(texts),
            "date": datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(),
            "provider": settings.llm_provider, "model": model if model in (
                "local/UD-Q4_K_M", "deepseek-chat", "deepseek-v4-flash", "deepseek-v4-pro") else "其他模型",
            "documents": len(texts), "projects": len(FILES), "cases": cases, "summary": summarize(cases),
            "swapMs": run.swaps, "pairs": run.pairs, "reranker": settings.reranker_type, "retrieval": settings.retrieval_mode}


def main():
    parser = argparse.ArgumentParser(description="用虚构项目进行端到端场景验收。")
    parser.add_argument("--index", action="store_true", help="建立或更新专用验收索引")
    parser.add_argument("--allow-cloud", action="store_true", help="允许将虚构样本和问题发送给配置的云端模型")
    parser.add_argument("--publish", action="store_true", help="更新本地前端汇总文件，不推送仓库")
    args = parser.parse_args()
    if Path.cwd().resolve() != ROOT:
        parser.error("请从项目根目录运行。")
    if args.publish and subprocess.run(["git", "diff", "--quiet", "HEAD", "--", "app", "examples/workspace"]).returncode:
        parser.error("请先提交被测服务和样本。")
    with TemporaryDirectory() as scratch:
        report = evaluate(args, scratch)
    path = ROOT / ("frontend/src/evaluation/workspace.json" if args.publish
                   else "data/processed/workspace/acceptance.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if all(item["passed"] for item in report["cases"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
