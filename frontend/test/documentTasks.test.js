import test from "node:test";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";
import { choiceContext, fieldSections, previousUpload, uploadContext } from "../src/uploadChat.js";
import { recentHistory } from "../src/presentation.js";

const prior = { role: "assistant", routing: "upload_form_fields" };
const ref = { source: "虚拟同学.pdf", document_id: "doc1", version_id: "v2" };
const sources = [
  { ...ref, evidence_id: "b", claim_index: 2, quote: "项目名称：手绘地图", content: "项目名称：手绘地图" },
  { ...ref, evidence_id: "a", claim_index: 1, quote: "专业：绘画", content: "专业：绘画" },
];
const message = {
  ...prior, content: "已经整理好。\n\n教育经历\n专业：绘画\n\n项目经历\n项目名称：手绘地图\n给沿途的路口做了标记。",
  sources, progressSteps: [], id: "m1",
};

test("“之前”独立查历史，“这份”固定刚上传的新批次，默认不授权云端读原文", () => {
  const before = uploadContext("之前上传了简历，要填校招，帮我把信息列出来。", "batch2", null, true);
  assert.deepEqual(before, { batchId: undefined, allowRemote: false, privateRead: true });
  const fresh = uploadContext("这份简历也按字段整理一下", "batch2", prior, true);
  assert.deepEqual(fresh, { batchId: "batch2", allowRemote: false, privateRead: true });
  const continued = uploadContext("只列实习经历", null, prior, true);
  assert.deepEqual(continued, before);
  for (const input of ["不能发到云端，整理简历", "请用本地模型读取", "不要外发，整理网申材料"]) {
    assert.equal(uploadContext(input, null, prior, true).privateRead, false);
  }
  assert.equal(previousUpload([prior, {}, { ...prior, routing: "upload_form_end" }]), null);
});

test("换成常识或计算题时不提示读取原件，指向栏目或上传文档时保留本轮选项", () => {
  for (const routing of ["upload_form_fields", "upload_summary"]) {
    for (const text of ["那么请问，什么是混合检索？", "那 2+3 等于多少？"]) {
      assert.deepEqual(uploadContext(text, null, { ...prior, routing }, true), {});
    }
  }
  assert.equal(uploadContext("那职责呢？", null, prior, true).privateRead, true);
  assert.equal(uploadContext("那什么是文中提到的项目？", null, prior, true).privateRead, true);
  const expanded = uploadContext("详细展开", null, { ...prior, routing: "upload_summary" }, true);
  assert.equal(expanded.allowRemote, true);
  assert.equal(expanded.privateRead, undefined);
});

test("候选必须属于本轮，点击、取消、只在本地均不会沿用云端读取开关", () => {
  const selection = { session_id: "one", revision: 2, option_id: "2" };
  const card = { ...selection, kind: "documents", options: [{ option_id: "2" }], private_read: true };
  assert.deepEqual(choiceContext(card, selection, true), { allowRemote: false, privateRead: true });
  assert.equal(choiceContext(card, { ...selection, revision: 1 }, true), undefined);
  assert.equal(choiceContext(card, { ...selection, option_id: "cancel" }, true).privateRead, false);
  assert.equal(choiceContext({ ...card, local_only: true }, selection, true).privateRead, false);
});

test("引用乱序也按栏目定位，缺证据和生成中保留文本", () => {
  const result = fieldSections(message, sources);
  assert.deepEqual(result.sections.map(s => [s.heading, s.page]), [["教育经历", 1], ["项目经历", 0]]);
  assert.deepEqual(result.sections[0].rows[0], { field: "专业", value: "绘画" });
  assert.deepEqual(result.sections[1].rows[1], { value: "给沿途的路口做了标记。" });
  assert.equal(fieldSections(message, sources.slice(1)), null);
  assert.equal(fieldSections({ ...message, streaming: true }, sources), null);
  assert.equal(fieldSections({ ...message, routing: "upload_summary" }, sources), null);
});

test("上传与表单的用户问题和答复不进入后续通用历史", () => {
  for (const routing of ["uploads", "upload_form_fields", "upload_form_partial", "upload_question", "upload_summary"]) {
    const history = recentHistory([
      { role: "user", content: "问候" }, { role: "assistant", content: "你好" },
      { role: "user", content: "私密文字" }, { ...message, routing },
    ]);
    assert.deepEqual(history, [{ role: "user", content: "问候" }, { role: "assistant", content: "你好" }]);
  }
});

test("真实对话组件支持复制单项和整栏、核对原文，未提取到的文件只提供原件", async t => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    envFile: false, appType: "custom", optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, watch: null, hmr: false, ws: false },
  });
  t.after(() => vite.close());
  const { default: Thread } = await vite.ssrLoadModule("/src/components/Thread.jsx");
  const show = data => renderToStaticMarkup(createElement(Thread, { messages: [data], onSummary() {} }));
  const html = show(message);
  assert.match(html, /aria-label="只复制专业"/);
  assert.match(html, /aria-label="复制教育经历"/);
  assert.match(html, /aria-label="核对项目经历原文"/);
  assert.doesNotMatch(html, /[•●]|总结这份文件/);
  const unavailable = show({ ...message, routing: "upload_form_empty", content: "请核对原件。", sources: [ref] });
  assert.match(unavailable, /aria-label="打开原件 虚拟同学.pdf"/);
  assert.doesNotMatch(unavailable, /总结这份文件|field-row/);
});
