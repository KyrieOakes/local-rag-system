import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";
import { groupByFolder, toggleSelection } from "../src/importPlan.js";
import { filterByText } from "../src/presentation.js";

const items = ["z/记录.md", "a/记录.md", "z/备注.md", "记录.md", "vcsum-7/transcript.md"]
  .map((source, i) => ({
    source, document_id: "doc" + i, version_id: "v1", chunks: 1,
    origin: i === 4 ? "directory" : "upload",
  }));

test("我的文档默认按接口顺序展示最近上传，同名文件保留可见目录和完整阅读标签", async t => {
  // Load the actual JSX without starting an HTTP or WebSocket listener.
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    envFile: false, appType: "custom", optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, watch: null, hmr: false, ws: false },
  });
  t.after(() => vite.close());
  const { Library } = await vite.ssrLoadModule("/src/components/Library.jsx");
  const html = renderToStaticMarkup(createElement(Library, { documents: { items } }));
  assert.match(html, /aria-pressed="true">最近上传/);
  assert.match(html, /aria-pressed="false">按文件夹/);
  assert.deepEqual([...html.matchAll(/aria-label="查看原文 ([^"]+)"/g)].map(match => match[1]),
    ["z/记录.md", "a/记录.md", "z/备注.md", "记录.md", "会议 7 · 发言记录"]);
  assert.match(html, /记录.md<small>z · 1 个片段/);
  assert.match(html, /记录.md<small>a · 1 个片段/);
  assert.match(html, /vcsum-7\/transcript.md · 目录索引/);
});

test("切换到文件夹分组后仍可选中整组，不改变原列表和搜索结果的顺序", () => {
  const filtered = filterByText(items, "记录", doc => doc.source);
  assert.deepEqual(filtered.map(d => d.document_id), ["doc0", "doc1", "doc3"]);
  const groups = new Map(groupByFolder(items));
  const selected = toggleSelection(new Set(), groups.get("z"));
  assert.deepEqual([...selected], ["doc0/v1", "doc2/v1"]);
  assert.deepEqual(items.map(d => d.document_id), ["doc0", "doc1", "doc2", "doc3", "doc4"]);
});
