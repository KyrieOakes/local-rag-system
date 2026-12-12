import test from "node:test";
import assert from "node:assert/strict";
import { matchingGroups, suggestions } from "../src/workspace/catalogue.js";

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
