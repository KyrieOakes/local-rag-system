import test from "node:test";
import assert from "node:assert/strict";
import { asMarkdown, changed, detectMode, draftKey, matchTopic, weekLabel } from "../src/workspace/brief.js";

test("聊天仅在明确提到工作任务时推荐，名称重叠需自己选择", () => {
  assert.equal(detectMode("明天要开会，帮我准备一下"), "meeting");
  assert.equal(detectMode("帮我准备项目交接"), "handover");
  assert.equal(detectMode("青禾收银本周进展怎么样"), "weekly");
  assert.equal(detectMode("不用写周报"), null);
  assert.equal(detectMode("上一场到底说过什么"), null);
  const groups = [{ name: "青禾", topics: ["银行接口"] }, { name: "远帆", topics: ["银行接口"] }];
  assert.equal(matchTopic(groups, "青禾下周的会前材料"), groups[0]);
  assert.equal(matchTopic(groups, "银行接口交接"), null);
  assert.equal(matchTopic(groups, "青禾和远帆交接"), null);
});

test("周报覆盖完整七天，按日历日期处理年界", () => {
  assert.equal(weekLabel("2026-01-03"), "2025-12-28 至 2026-01-03");
  assert.equal(weekLabel("2024-03-02"), "2024-02-25 至 2024-03-02");
  assert.equal(weekLabel(""), "");
});

test("草稿与时间线、核对选择和用途一起隔离", () => {
  const key = draftKey({ revision: "v1" }, { key: "a" }, "meeting");
  assert.notEqual(key, draftKey({ revision: "v1" }, { key: "b" }, "meeting"));
  assert.notEqual(key, draftKey({ revision: "v2" }, { key: "a" }, "meeting"));
  assert.notEqual(key, draftKey({ revision: "v1" }, { key: "a" }, "weekly"));
  assert.equal(changed({ edits: {}, note: " ", done: [] }), false);
  assert.equal(changed({ edits: {}, note: "", done: ["a"] }), true);
});

test("导出保留原文与个人编辑的区别，禁止把核对提示改成确证", () => {
  const report = { events: [
    { id: "a", source: "甲.md", date: "2026-05-01", quote: "待补材料。" },
    { id: "b", source: "乙.md", date: null, quote: "[链接](https://example.invalid)" },
  ] };
  const draft = { edits: { a: "已经联系李老师", "a.b": "伪造定论" }, note: "个人想法\n<img>", done: ["a"],
    result: { title: "周报", sections: [{ title: "待办", items: [
      { kind: "task", text: "待补材料", refs: ["a"] },
      { kind: "review", origin: "review", text: "仍需核对", refs: ["a", "b"] },
    ] }] } };
  const out = asMarkdown("青禾", report, draft);
  assert.ok(out.includes("[x] （个人编辑）已经联系李老师 [1]"));
  assert.ok(out.includes("仍需核对 [1] [2]"));
  assert.ok(out.includes("甲.md · 2026-05-01") && out.includes("「待补材料。」"));
  assert.ok(!out.includes("伪造定论") && !out.includes("<img>") && !out.includes("[链接]("));
});
