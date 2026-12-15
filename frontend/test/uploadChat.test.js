import assert from "node:assert/strict";
import test from "node:test";
import { choiceContext, uploadSubject, uploadFiles, uploadContext, visibleUploadText, previousUpload, uploadParagraphs } from "../src/uploadChat.js";
import { readingPages } from "../src/clarification.js";
import { phaseLabel } from "../src/streamPresentation.js";

const previous = { role: "assistant", routing: "uploads" };
const ref = { upload_batch_id: "a", upload_position: 1, document_id: "id", version_id: "v", content: "" };

test("a receipt displays its file once, never as an invented excerpt", () => {
  const refs = [ref, { ...ref, content: "原文" }, { content: "" }];
  assert.deepEqual(uploadFiles(refs), [ref]);
  assert.deepEqual(readingPages(refs).map(s => s.content), ["原文"]);
  assert.equal(uploadFiles([{ ...ref, version_id: "" }]).length, 0);
});

test("upload list needs no remote excerpts, combined question discloses cloud use", () => {
  assert.equal(uploadContext("我刚上传了什么文件", null, undefined, true).allowRemote, false);
  const question = "哎，对了，我刚才上传啥来着？你能不能给我总结一下？";
  const options = uploadContext(question, "old", previous, true);
  assert.equal(options.batchId, undefined);
  assert.equal(options.allowRemote, true);
  assert.equal(uploadContext(question, null, undefined, false).allowRemote, false);
  assert.equal(uploadContext("刚上传了什么？不用总结", null, undefined, true).allowRemote, false);
});

test("immediate follow-up may use the fresh receipt, saved dialogue is resolved by server", () => {
  assert.deepEqual(uploadContext("帮我总结一下", "new", null, true), { batchId: "new", allowRemote: true });
  assert.deepEqual(uploadContext("那总结第二份吧", null, previous, true), { batchId: undefined, allowRemote: true });
  assert.deepEqual(uploadContext("你好", "new", previous, true), {});
  assert.deepEqual(uploadContext("帮我总结一下", null, null, true), {});
});

test("dated log recall is not pinned to an unrelated fresh upload", () => {
  const recall = "我记得我12月12号好像搞了很多开发，大概都干了些啥呀？";
  assert.equal(uploadContext(recall, "new", null, false).batchId, undefined);
  for (const text of ["十二月十二号的开发日志写了什么", "总结2026-12-12的DevLog"]) {
    assert.deepEqual(uploadContext(text, "new", null, true), { batchId: undefined, allowRemote: true });
    assert.equal(uploadContext(text, null, null, true).allowRemote, true);
    assert.equal(uploadContext("只在本地" + text, null, null, true).allowRemote, false);
  }
  assert.equal(uploadContext("这批12月的开发日志写了啥", "new", null, false).batchId, "new");
  assert.equal(uploadContext("我12月份上传了几个日志？", "new", null, true).allowRemote, false);
  assert.deepEqual(uploadContext("我12月12号做了什么？", null, null, true), {});
});

test("receipt phases are labelled in Chinese", () => {
  assert.equal(phaseLabel("uploads"), "核对上传记录");
  assert.equal(phaseLabel("reading"), "阅读上传文档");
});

test("the interactive list replaces only exact filename lines, retaining warnings and the copyable answer", () => {
  const sources = [{ ...ref, source: "甲/纪要.md" },
    { ...ref, upload_position: 3, document_id: "id3", source: "乙/纪要.md", upload_unchanged: true }];
  const content = "共两份。\n1. 甲/纪要.md\n3. 乙/纪要.md（已复用）\n（1 份未上传成功）";
  const msg = { sources, routing: "uploads", content };
  assert.equal(visibleUploadText(msg), "共两份。\n（1 份未上传成功）");
  assert.equal(visibleUploadText({ ...msg, streaming: true }), content);
  assert.equal(visibleUploadText({ ...msg, routing: "upload_summary" }), content);
  assert.equal(msg.content, content);
});

test("the three uploaded-log turns disclose only actual reads", () => {
  const summary = { ...previous, routing: "upload_summary" };
  const count = { ...previous, routing: "upload_count" };
  assert.equal(uploadContext("我刚才上传了什么？帮我总结一下。", null, null, true).allowRemote, true);
  assert.equal(uploadContext("就这几个呢", null, summary, true).allowRemote, false);
  assert.equal(uploadContext("就这几个呢", null, previous, true).allowRemote, true);
  for (const prompt of ["只有这几份吗？", "还有其他文件吗？", "一共几份", "总共6份吗", "只有五个吗"]) {
    assert.equal(uploadContext(prompt, null, summary, true).allowRemote, false);
  }
  for (const prompt of ["所以我主要提升了什么", "主要做了哪些改进", "我刚上传的内容有什么亮点",
    "这几份有什么共同点", "总结第2到5份", "继续"]) {
    assert.equal(uploadContext(prompt, null, count, true).allowRemote, true);
    assert.equal(uploadContext(prompt, null, count, false).allowRemote, false);
  }
  assert.equal(uploadContext("只在本地总结这些文件", null, summary, true).allowRemote, false);
  assert.deepEqual(uploadContext("所以我主要提升了什么", null, null, true), {});
});

test("prior upload context tolerates only bounded saved follow-ups", () => {
  const ask = content => ({ role: "user", content });
  const rag = { role: "assistant", routing: "rag" };
  const past = [ask("刚传了什么"), previous, ask("就这几个呢"), rag, ask("所以我主要提升了什么"), rag];
  assert.equal(previousUpload(past), previous);
  assert.equal(previousUpload([...past, ask("所以我主要提升了什么"), rag]), null);
  assert.equal(previousUpload([previous, ask("换个话题"), rag]), null);
  assert.equal(previousUpload([previous, ask("还剩啥"), { ...rag, routing: "direct" }]), null);
});

test("batch overview keeps source links tied to positions after reordering", () => {
  const second = { ...ref, source: "二.md", content: "乙原文", claim_index: 1, document_id: "two", upload_position: 2 };
  const first = { ...ref, source: "一.md", content: "甲原文", claim_index: 2 };
  const sources = [second, first];
  const lead = "两份资料。\n\n〔2〕乙的要点。\n\n〔1〕甲的要点。";
  const content = lead + "\n\n本次文件\n1. 一.md\n2. 二.md";
  const msg = { routing: "upload_summary", sources, content };
  assert.deepEqual(uploadFiles(sources), [first, second]);
  assert.equal(visibleUploadText(msg), lead);
  const notes = uploadParagraphs(msg, readingPages(sources));
  assert.deepEqual(notes[1], { text: "乙的要点。", page: 0, position: 2, source: "二.md" });
  assert.equal(notes[2].position, 1);
  assert.equal(msg.content, content);
  assert.equal(visibleUploadText({ ...msg, sources: [second] }), content);
  assert.equal(uploadParagraphs({ ...msg, streaming: true }, sources), null);
});

test("elliptical questions can be resolved after disclosure, but not on a new topic", () => {
  const prior = { ...previous, routing: "upload_summary" };
  for (const q of ["重名会怎么样？", "我这一天都忙活啥了", "那个向量最后是三还是四来着", "怎么跟面试官讲"]) {
    assert.equal(uploadContext(q, null, prior, true).allowRemote, true);
    assert.deepEqual(uploadContext(q, null, null, true), {});
  }
  for (const q of ["你好", "今天的天气", "换个话题，怎么学习", "我刚才问了什么", "搜索整个知识库"]) {
    assert.deepEqual(uploadContext(q, "id", prior, true), {});
  }
});

test("local opt-out covers keywords and sources without hiding genuine content questions", () => {
  const prior = { role: "assistant", routing: "upload_question" };
  for (const text of ["刚才导入了哪些文件", "重名怎么办，不要发到云端", "只在本地帮我概括", "别总结", "不要外发"]) {
    assert.equal(uploadContext(text, null, prior, true).allowRemote, false);
  }
  for (const text of ["是不是不用重传？", "为什么刚上传的会重名？", "我上传的记录里说了什么？", "那如果是文件呢"]) {
    assert.equal(uploadContext(text, null, prior, true).allowRemote, true);
  }
});

test("a spoken document set on a fresh page gets a pre-send disclosure without granting unrelated reads", () => {
  for (const q of [
    "我最近这几个开发日志都呈现了，就是我有点忘了我开发日志都大概都写了些什么东西，你列举一下。",
    "列一下最近的 Dev Logs 都讲了啥", "那几篇研发日志分别写了什么",
    "我记得之前写过一篇关于上传的开发日志，主要写了什么来着？", "之前那篇关于性能的笔记讲了什么？",
    "帮我捋一下最近几份周报", "最近这几个文档分别写了啥",
  ]) {
    assert.equal(uploadContext(q, null, null, true).allowRemote, true, q);
    assert.equal(uploadContext(q, null, null, false).allowRemote, false, q);
    assert.equal(uploadContext("只在本地，" + q, null, null, true).allowRemote, false, q);
  }
  for (const text of ["最近我开了什么会", "帮我写几份周报", "如何开发日志系统", "这几个项目的进展呢",
    "我之前的问题是什么", "总结一下我们刚才的对话", "最近几部电影讲了什么"]) {
    assert.deepEqual(uploadContext(text, null, null, true), {}, text);
  }
  for (const text of ["最近上传了多少篇开发日志", "最近这几篇日志只列文件名", "我最近的周报有几份"]) {
    assert.ok(!uploadContext(text, null, null, true).allowRemote, text);
  }
});

test("choosing a document only authorizes a current, explicit reading action", () => {
  const task = { kind: "documents", session_id: "local", revision: 3, allow_all: true, options: [{ option_id: "1" }] };
  const select = { session_id: "local", revision: 3, option_id: "1" };
  assert.equal(choiceContext(task, select, true).allowRemote, true);
  assert.equal(choiceContext(task, select, false).allowRemote, false);
  assert.equal(choiceContext({ ...task, local_only: true }, select, true).allowRemote, false);
  assert.equal(choiceContext(task, { ...select, option_id: "all" }, true).allowRemote, true);
  assert.equal(choiceContext(task, { ...select, revision: 2 }, true), undefined);
  assert.equal(choiceContext({ ...task, kind: "meeting" }, select, true), undefined);
  for (const option_id of ["cancel", "none", "unsure", "9"]) {
    assert.equal(choiceContext(task, { ...select, option_id }, true).allowRemote, false);
  }
});

test("typed responses to a file clarification follow the saved question, not a new upload", () => {
  const pending = { role: "assistant", routing: "upload_clarify", clarification: { kind: "documents" } };
  for (const text of ["第二个", "就这几个呢", "全部都看", "跟付款有关的那个"]) {
    assert.deepEqual(uploadContext(text, "new", pending, true), { batchId: undefined, allowRemote: true });
  }
  assert.equal(uploadContext("都不是", null, pending, true).allowRemote, false);
  pending.clarification.local_only = true;
  assert.equal(uploadContext("第二个", null, pending, true).allowRemote, false);
  assert.equal(previousUpload([pending, { role: "user", content: "结束" },
    { role: "assistant", routing: "upload_end" }]), null);
  assert.equal(phaseLabel("scope"), "确认资料范围");
});

test("per-document headings keep the useful part of each filename", () => {
  assert.equal(uploadSubject("文件夹/DevLog-2026-08-09-收银改进.md"), "收银改进");
  assert.equal(uploadSubject("文件夹/开发日志-2026-08-09-技术评审.md"), "技术评审");
  assert.equal(uploadSubject("店铺/周报.补充版.pdf"), "周报.补充版");
  assert.equal(uploadSubject("某厂/2026-03-20.txt"), "2026-03-20");
});
