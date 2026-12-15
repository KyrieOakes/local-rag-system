import { test } from "node:test";
import assert from "node:assert/strict";
import { clarificationPrompt, modelLabel, modelOption, filterByText, documentTitle, recentHistory, historyGroups, historyContext, historyTitle, searchChats } from "../src/presentation.js";

test("模型菜单按服务端配置禁用缺少密钥的选项，不把远程地址标成本机", () => {
  const issue = "请设置 CLOUD_LLM_API_KEY";
  const cloud = modelOption({ provider: "cloud", model: "sample", remote: true, issue });
  assert.equal(cloud.disabled, true);
  assert.equal(cloud.detail, issue);
  const local = modelOption({ provider: "local", model: "local/UD-Q4_K_M", remote: false });
  assert.equal(local.title, "本地-Qwen4");
  assert.equal(local.value, "local");
  assert.equal(local.disabled, false);
  const remote = modelOption({ provider: "local", model: "gateway", remote: true });
  assert.match(remote.title, /远程/);
  assert.match(remote.detail, /外发/);
});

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

test("同题对话可以按末轮出处和标题组合搜索，保持更新时间顺序", () => {
  const items = [
    { title: "银行接口 ＡＰＩ", last_source_group: "收银" },
    { title: "银行接口 ＡＰＩ", last_source_group: "财务" },
    { title: "发票", last_source_group: "财务" },
    { title: "电影", last_source_group: "会议 0224" },
  ];
  assert.deepEqual(searchChats(items, " 财务   api "), [items[1]]);
  assert.deepEqual(searchChats(items, "银行 收银"), [items[0]]);
  assert.deepEqual(searchChats(items, "财务"), items.slice(1, 3));
  assert.deepEqual(searchChats(items, "０２２４"), [items[3]]);
  assert.strictEqual(searchChats(items, ""), items);
});

test("等待确认不会显示猜测的项目，旧记录没有信息时仍用原标题", () => {
  const chats = [{ title: "接口", awaiting_choice: true, last_source_group: "支付" }, { title: "接口" }, {}];
  assert.deepEqual(searchChats(chats, "待选择"), [chats[0]]);
  assert.deepEqual(searchChats(chats, "支付"), []);
  assert.equal(historyContext(chats[1]), "");
  assert.equal(historyTitle(chats[1]), "接口");
  assert.equal(historyTitle(chats[2]), "未命名");
  assert.equal(historyTitle(chats[0]), "接口（待选择）");
});

test("有出处的历史显示本地时分，跨日或跨年带上日期", () => {
  const stamp = (year, day) => ({ last_source_group: "工作组", updated_at: new Date(year, 2, day, 8, 4).getTime() / 1000 });
  const today = new Date(2026, 2, 8);
  assert.equal(historyContext(stamp(2026, 8), today), "工作组 · 08:04");
  assert.equal(historyContext(stamp(2026, 7), today), "工作组 · 3/7 08:04");
  assert.equal(historyContext(stamp(2025, 7), today), "工作组 · 2025/3/7 08:04");
  assert.equal(historyContext({ last_source_group: "工作组", updated_at: 1e22 }), "工作组");
});
