import test from "node:test";
import assert from "node:assert/strict";
import { buildReadingRequest, plain, promptForChat, readingTarget } from "../src/components/reader.js";

const doc = { source: "项目/简报.md", document_id: "a" };

test("旧引用只允许明确且唯一的当前文件，新引用保留原版本", () => {
  const source = { source: doc.source };
  assert.equal(readingTarget(source, [doc]), doc);
  assert.equal(readingTarget(source, [doc, { ...doc, document_id: "b" }]), null);
  const archived = { ...doc, version_id: "old" };
  assert.equal(readingTarget(archived, [{ ...doc, version_id: "new" }]), archived);
  assert.equal(readingTarget({ source: "简报.md" }, [doc]), null);
});

test("只在同一选区追问时携带上一问，不传模型回答和路径", () => {
  const selected = { text: "异步队列", occurrence: 2 };
  const make = (pick, history) => buildReadingRequest(doc, "v1", "question", " 后来呢？ ", pick, history, false);
  const input = make(selected, []);
  assert.deepEqual(input, { document_id: "a", version_id: "v1", question: "后来呢？",
    intent: "question", selection: "异步队列", occurrence: 2, allow_remote: false });
  const history = [{ input, result: { raw: "not a source" } }];
  assert.equal(make(selected, history).previous, "后来呢？");
  assert.equal(make({ ...selected, occurrence: 1 }, history).previous, undefined);
  assert.equal(make(null, history).previous, undefined);
  assert.equal(plain("# 异步**队列** \n"), plain("异步队列"));
  assert.equal(plain("⻔店 ⽇期 ⼈数"), "门店日期人数");
});

test("转到全库时只生成有限长度的可编辑草稿", () => {
  const value = promptForChat("评审", "为什么？", { text: "例".repeat(1600) });
  assert.ok(value.length < 300);
  assert.ok(value.endsWith("为什么？"));
});
