import test from "node:test";
import assert from "node:assert/strict";
import { evidenceLocation, feedbackFor, splitQuote } from "../src/clarification.js";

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
