import test from "node:test";
import assert from "node:assert/strict";
import { evidenceLocation, feedbackFor, splitQuote, statementGroups } from "../src/clarification.js";

test("feedback contains the server revision and opaque choice, never a group filter", () => {
  const args = feedbackFor({ session_id: "task", revision: 2, options: [{}] }, "2");
  assert.deepEqual(args, { session_id: "task", revision: 2, option_id: "2" });
});

test("turn zero is a valid transcript anchor and pages are one based", () => {
  assert.equal(evidenceLocation({ source: "会议", utterance: 0 }), "会议 · 发言 0");
  assert.equal(evidenceLocation({ source: "vcsum-224/transcript.md", utterance: 9 }),
    "会议 224 · 发言 9");
  assert.equal(evidenceLocation({ file_name: "项目", page: 0 }), "项目 · 第 1 页");
});

test("only highlight a literal span without adding generated text", () => {
  assert.deepEqual(splitQuote("甲乙丙", "乙"), ["甲", "乙", "丙"]);
  assert.deepEqual(splitQuote("甲乙丙", "丁"), ["甲乙丙", "", ""]);
});

test("每条结论按编号关联原文，保留同一条结论的多个来源", () => {
  const a = { evidence_id: "a", claim_index: 0 };
  const b = { evidence_id: "b", claim_index: 1 };
  const c = { evidence_id: "c", claim_index: 0 };
  assert.deepEqual(statementGroups("方案。\n\n时间。", [b, a, c]), [
    { text: "方案。", sources: [a, c] },
    { text: "时间。", sources: [b] },
  ]);
});

test("旧会话及缺失或越界的编号仍然显示完整引用列表", () => {
  for (const claim_index of [null, undefined, 0, -1, 2, "1"]) {
    assert.equal(statementGroups("甲\n\n乙", [{ evidence_id: "a", claim_index }]), null);
  }
});
