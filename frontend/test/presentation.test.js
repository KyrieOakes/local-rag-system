import { test } from "node:test";
import assert from "node:assert/strict";
import { clarificationPrompt, modelLabel, filterByText, documentTitle, recentHistory, historyGroups } from "../src/presentation.js";

test("本地 Splash 使用 Qwen4 别名，云端显示实际名称", () => {
  assert.equal(modelLabel({ provider: "local", model: "local/UD-Q4_K_M" }), "本地-Qwen4");
  assert.equal(modelLabel({ provider: "local", model: "Qwen3" }), "本地-Qwen3");
  assert.equal(modelLabel({ provider: "cloud", model: "deepseek-v4-flash" }), "云端-deepseek-v4-flash");
  assert.equal(modelLabel({ provider: "cloud", model: "local/UD-Q4_K_M" }), "云端-local/UD-Q4_K_M");
  assert.equal(modelLabel(null), "");
  assert.equal(modelLabel({ provider: "local" }), "");
});

test("文档名可读，搜索兼容全角和大小写", () => {
  assert.equal(documentTitle("vcsum-0231/transcript.md"), "会议 0231 · 发言记录");
  assert.equal(documentTitle("个人/计划.md"), "个人/计划.md");
  assert.deepEqual(filterByText(["AI 会议", "通知"], " ａｉ ", item => item), ["AI 会议"]);
});

test("按本地自然日分组，七天含当天", () => {
  const day = date => ({ updated_at: new Date(2026, 11, date, 0).getTime() / 1000 });
  const items = [day(12), day(11), day(6), day(5)];
  assert.deepEqual(historyGroups(items, new Date(2026, 11, 12, 23)), [
    ["今天", [items[0]]], ["近七天", items.slice(1, 3)], ["更早", [items[3]]],
  ]);
});

test("不将失败或中止的问答带入历史，最多保留 20 条", () => {
  const messages = Array.from({ length: 22 }, (_, id) => ({ id, role: id % 2 ? "assistant" : "user", content: String(id) }));
  const history = recentHistory([...messages, { replyId: "failure", role: "user" },
    { id: "failure", role: "assistant", failed: true }]);
  assert.equal(history.length, 20);
  assert.deepEqual(history.at(-1), { role: "assistant", content: "21" });
});

test("候选卡只省略与选项完整匹配的后缀，不修改其他原文", () => {
  const options = [{label:"支付超时"}, {label:"对账缓慢"}];
  const question = "你记得当时讨论的是哪一项？";
  assert.equal(clarificationPrompt(question + "「支付超时」、「对账缓慢」", options), question);
  assert.equal(clarificationPrompt(question + "「另一项」", options), question + "「另一项」");
});
