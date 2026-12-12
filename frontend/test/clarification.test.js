import test from "node:test";
import assert from "node:assert/strict";
import {
  evidenceLocation, feedbackFor, readingInvite, readingPages, splitQuote, statementGroups,
} from "../src/clarification.js";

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

test("会议先提示发言位置，阅读窗保留精确片段编号", () => {
  const ref = { source: "vcsum-224/transcript.md", utterance: 0, chunk_index: 19, content: "原句" };
  assert.deepEqual(readingInvite([ref]), { question: "想看看当时的原话吗？", location: "会议 224 · 发言 0" });
  assert.equal(evidenceLocation(ref), "会议 224 · 发言 0 · 片段 20");
});

test("没有可读内容不邀请，普通文档显示文件和页码", () => {
  const stale = [{ source: "a.md" }, { content: "  " }, { content: null }];
  assert.equal(readingInvite(readingPages(stale)), null);
  const ref = { file_path: "手册.pdf", page: 0, content: "介绍" };
  assert.deepEqual(readingInvite(readingPages([...stale, ref])), {
    question: "想看看相关原文吗？", location: "手册.pdf · 第 1 页",
  });
});

test("阅读顺序与正文一致，同文档多处引文单独保留", () => {
  const a = { source: "会议.md", claim_index: 0, evidence_id: "a", content: "甲" };
  const b = { ...a, claim_index: 1, content: "乙", evidence_id: "b" };
  const c = { ...b, source: "计划.md", evidence_id: "c" };
  const refs = [b, c, a];
  const pages = readingPages(refs, statementGroups("甲\n\n乙", refs));
  assert.deepEqual(pages, [a, b, c]);
  assert.equal(readingInvite(pages).location, "2 份文档 · 3 处原文");
  assert.equal(readingInvite([a, b]).location, "会议.md · 2 处原文");
});
