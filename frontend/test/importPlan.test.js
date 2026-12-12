import test from "node:test";
import assert from "node:assert/strict";
import { collectDroppedEntries, prepareUploadEntries } from "../src/folderUpload.js";
import { groupByFolder, planUploads, uploadForm, versionKey, toggleSelection, uploadError } from "../src/importPlan.js";

const entry = relativePath => ({ file: new Blob(["中文"]), relativePath });
const existing = { source: "甲/记录.md", origin: "upload", document_id: "a", version_id: "v1" };

test("all browser item handles are captured before the drop event expires", async () => {
  let active = true;
  const items = ["甲", "乙"].map(name => ({
    kind: "file",
    getAsFileSystemHandle() {
      if (!active) throw new Error("expired");
      return Promise.resolve({
        name, kind: "directory",
        async *values() { yield { name: "记录.md", kind: "file", getFile: async () => ({ name: "记录.md" }) }; },
      });
    },
  }));
  const scan = collectDroppedEntries({ items });
  active = false;
  const docs = await scan;
  assert.deepEqual(new Set(docs.map(d => d.relativePath)), new Set(["甲/记录.md", "乙/记录.md"]));
});

test("a failed directory and empty folder do not swallow another file or partial duplicates", async () => {
  const items = [
    { kind: "file", getAsFileSystemHandle: () => ({ name: "失败", kind: "directory",
      async *values() { yield { name: "一.txt", kind: "file", getFile: () => ({}) }; throw new Error(); },
    }) },
    { kind: "file", getAsFileSystemHandle: () => ({ name: "空", kind: "directory", values: () => [] }) },
    { kind: "file", getAsFileSystemHandle: () => Promise.reject(new Error()), getAsFile: () => ({ name: "二.pdf" }) },
  ];
  const { accepted, skipped } = prepareUploadEntries(await collectDroppedEntries({ items }));
  assert.deepEqual(accepted.map(d => d.relativePath), ["二.pdf"]);
  assert.equal(skipped.length, 2);
});

test("one plan reserves all real names before numbering exact path collisions", () => {
  const files = ["甲/记录.md", "乙/记录.md", "甲/记录.md", "甲/记录 (2).md"].map(entry);
  const { accepted } = prepareUploadEntries(files, [], { keepCollisions: true });
  const plans = planUploads(accepted, [existing]);
  assert.deepEqual(plans.map(p => p.relativePath), ["甲/记录 (3).md", "乙/记录.md", "甲/记录 (4).md", "甲/记录 (2).md"]);
  assert.equal(plans[0].copyFrom, existing.source);
  assert.equal(plans[2].canReplace, false);
  assert.equal(plans[2].copyFrom, undefined);
  assert.equal(plans[1].action, "new");
});

test("replacement is only available for a unique active uploaded version", () => {
  const input = { ...entry(existing.source), choice: "replace" };
  for (const docs of [[{ ...existing, origin: "directory" }], [{ ...existing, version_id: "" }], [existing, existing]]) {
    assert.equal(planUploads([input], docs)[0].action, "copy");
  }
  const [a, b] = planUploads([input, input], [existing]);
  assert.equal(a.expectedVersion, "v1");
  assert.equal(b.expectedVersion, "new");
  assert.equal(b.action, "copy");
  const [skip] = planUploads([{ ...input, choice: "skip" }], [existing]);
  assert.equal(skip.action, "skip");
});

test("multipart basename, version and position correspond exactly to preview", () => {
  const docs = [entry(existing.source), entry("乙/x.pdf")];
  const form = uploadForm(planUploads(docs, [existing]), "batch", 20, 22);
  assert.deepEqual(form.getAll("relative_paths"), ["甲/记录 (2).md", "乙/x.pdf"]);
  assert.deepEqual(form.getAll("files").map(file => file.name), ["记录 (2).md", "x.pdf"]);
  assert.deepEqual(form.getAll("copy_sources"), [existing.source, "-"]);
  assert.deepEqual(form.getAll("expected_versions"), ["new", "new"]);
  assert.equal(form.get("offset"), "20");
  assert.equal(form.get("total"), "22");
});

test("unicode-equivalent paths collide while overlong and unsafe paths are ignored", () => {
  const { accepted, skipped } = prepareUploadEntries(["é.txt", "e\u0301.txt", "../x.pdf", "x\n.txt", "X:/a.md", "x".repeat(252) + ".md"].map(entry), [], { keepCollisions: true });
  const plans = planUploads(accepted, []);
  assert.equal(plans[1].relativePath, "é (2).txt");
  assert.equal(skipped.length, 3);
  assert.equal(planUploads([accepted[2], accepted[2]], [])[1].relativePath.length, 255);
});

test("folder selection never selects an unknown or changed version", () => {
  const docs = [existing, { source: "乙/记录.md", document_id: "b", version_id: "v1" }, { source: "旧.txt" }];
  const selected = toggleSelection(new Set(), docs);
  assert.equal(selected.size, 2);
  assert.equal(selected.has(versionKey({ ...existing, version_id: "v2" })), false);
  const reduced = toggleSelection(selected, [existing]);
  assert.deepEqual([...reduced], ["b/v1"]);
  assert.equal(groupByFolder(docs).length, 3);
});

test("failed uploads have actionable Chinese messages", () => {
  assert.match(uploadError({ error: "Invalid PDF content" }), /损坏/);
  assert.match(uploadError({ error: "Document ingestion failed" }), /索引/);
  assert.match(uploadError({ error: "输入的版本已变化" }), /变化/);
});
