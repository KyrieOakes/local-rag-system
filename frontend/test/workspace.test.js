import test from "node:test";
import assert from "node:assert/strict";
import { matchingGroups, suggestions, projectForSources } from "../src/workspace/catalogue.js";

function make(id, kind = "project", question = id + "项目怎么做？") {
  return { id, kind, name: id, question, topics: ["接口", "回调"], excerpt: "这是原文。",
    documents: [{ source: id + "/Review.md" }] };
}

test("工作台按类型和中英文资料线索筛选", () => {
  const data = [make("甲"), make("乙", "document")];
  assert.deepEqual(matchingGroups(data, "project", "回调"), [data[0]]);
  assert.equal(matchingGroups(data, "", "review").length, 2);
  assert.equal(matchingGroups(data, "", "原文").length, 2);
  assert.equal(matchingGroups(data, "meeting", "").length, 0);
});

test("推荐不重复，按当前资料轮换并过滤空文档", () => {
  const data = [make("a"), make("b"), make("c"), make("d"), make("x", "document", "")];
  assert.deepEqual(suggestions(data, 1).map(s => s.id), ["d", "a", "b"]);
  assert.deepEqual(suggestions([], 0), []);
});

test("相关项目保留一个共同的回忆入口，其他卡片按自己的原文推荐", () => {
  const data = ["a", "b"].map(id => ({ ...make(id, "project", "银行接口？"), recall: true }));
  const ideas = { a: { question: "什么支付方式？" }, b: { question: "怎样对账？" } };
  assert.deepEqual(suggestions(data, 0, ideas).map(s => s.question), ["银行接口？", "怎样对账？"]);
  assert.equal(new Set(suggestions(data, 0).map(s => s.question)).size, 2);
});

import { customGroup, dayGroups, storedChoices, shortDate } from "../src/workspace/events.js";

test("时间线保留每个日期以及未注明日期的条目", () => {
  const rows = [{date:"2026-02-01",kind:"issue"}, {date:"2026-02-01", kind:"decision"},
    {date:null,kind:"context"}];
  assert.equal(dayGroups(rows, false)[0].rows[0].kind, "decision");
  assert.equal(dayGroups(rows, true)[0].rows.length, 2);
  assert.equal(dayGroups(rows, false)[1].rows.length, 1);
  assert.equal(shortDate(null), "日期未注明");
});

test("个人选择必须对应当前冲突和可用记录", () => {
  const report = { conflicts: [{id:"new", options:[{id:"x"}]}] };
  assert.deepEqual(storedChoices(report, {new:"x", old:"y"}), {new:"x"});
  assert.deepEqual(storedChoices(report, {new:"removed"}), {});
});

test("临时组合只引用本次目录中的文档，保留来源范围", () => {
  const group = id => ({ name:id, topics:[], documents:[{document_id:id, version_id:"v1"}] });
  assert.equal(customGroup([group("a")], "set-a.b"), null);
  assert.equal(customGroup([group("a"),group("b")], "set-a.b").documents.length, 2);
});

test("回答涉及同一项目的多个当前版本时可从原文直接进入工作台", () => {
  const ref = id => ({ document_id: id, version_id: "v1", group_id: "project:甲" });
  const project = { ...make("甲"), documents: [ref("one"), ref("two")] };
  assert.equal(projectForSources([project], [ref("two"), ref("one")]), project);
  assert.equal(projectForSources([project], [{...ref("one"), group_id: undefined}]), project);
});

test("跨项目、旧版本、未登记原文和无效资料不提供项目跳转", () => {
  const source = { document_id: "a", version_id: "v1" };
  const project = { ...make("甲"), documents: [source] };
  const other = { ...make("乙"), documents: [{...source, document_id: "b"}] };
  for (const entries of [[], [source, other.documents[0]], [{...source, version_id: "v0"}],
    [{...source, group_id: "project:乙"}], [{source: "甲/a.md"}]]) {
    assert.equal(projectForSources([project, other], entries), null);
  }
  assert.equal(projectForSources([{...project, kind: "meeting"}], [source]), null);
  assert.equal(projectForSources([{...project, documents: [{...source, problem: "不可用"}]}], [source]), null);
});

test("共享主题只留一个模糊入口，项目卡使用具体问题", () => {
  const first = { ...make("北岸"), recall: true, topics: ["结算"] };
  const second = { ...make("西岸"), topics: ["结算"], project_question: "西岸的负责人是谁？" };
  const results = suggestions([first, second], 0);
  assert.equal(results[0].topic, "结算");
  assert.equal(results[1].topic, "西岸");
  assert.equal(results[1].question, "西岸的负责人是谁？");
});
