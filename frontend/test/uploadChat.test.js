import assert from "node:assert/strict";
import test from "node:test";
import { uploadFiles, uploadContext, visibleUploadText } from "../src/uploadChat.js";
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
