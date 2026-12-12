// Presentation and per-turn disclosure only. The server resolves all document identities.
export function uploadFiles(sources = []) {
  const files = new Map();
  for (const ref of sources) {
    if (!ref.upload_batch_id || !ref.upload_position || !ref.document_id || !ref.version_id) continue;
    const key = ref.document_id + "/" + ref.version_id;
    if (!files.has(key)) files.set(key, ref);
  }
  return [...files.values()];
}

export function uploadContext(text, fresh, previous, remote) {
  const input = text.replace(/\s/g, "");
  if (!input || input.length > 620) return {};
  const explicit = /上传|导入|传给你|刚传|刚才传|传了|最近传|发给你/.test(input);
  const prior = previous?.role === "assistant" && previous.routing?.startsWith("upload");
  const follow = Boolean((fresh || prior) && /总结|归纳|梳理|内容|重点|大意|摘要|简述|概括|概述|提炼|介绍|讲|解读|说说|第|这份|那份|文件|文档|里面|这批|它|谁|负责人|原文|其中|最后一份|这篇|这本|文中|作者|刚才传|解读|写了|上面/.test(input));
  if (!explicit && !follow) return {};
  const listing = /上传.*(?:啥|什么|几份|多少|哪些|文件名|成功)|传了(?:啥|什么)/.test(input)
    && !/总结|归纳|梳理|内容|重点|大意|摘要|简述|概括|概述|提炼|介绍|解读|讲|写|分析|说|读|负责人|时间|结论|谁|安排|进度|待办|风险/.test(input);
  const noRead = /不要|不必|不用|不需要|先别|无需|只在本地|仅本地|别发.{0,4}云|不传.{0,3}云/.test(input);
  return {
    batchId: !explicit && fresh ? fresh : undefined,
    allowRemote: Boolean(remote && !listing && !noRead),
  };
}

// Keep filenames in the persisted text and clipboard. When actionable rows
// are available, display the list just once, preserving every other sentence.
export function visibleUploadText({ content, sources, routing, streaming }) {
  if (routing !== "uploads" || streaming || !content) return content;
  const docs = uploadFiles(sources);
  if (docs.length < 2) return content;
  const lines = new Set(docs.map(doc => doc.upload_position + ". " + doc.source));
  return content.split("\n").filter(line => !lines.has(line) && !lines.has(line.replace(/（已复用）$/, ""))).join("\n");
}
