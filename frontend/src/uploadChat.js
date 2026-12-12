// Presentation and per-turn disclosure only. The server resolves all document identities.
export function uploadFiles(sources = []) {
  const files = new Map();
  for (const ref of sources) {
    if (!ref.upload_batch_id || !ref.upload_position || !ref.document_id || !ref.version_id) continue;
    const key = ref.document_id + "/" + ref.version_id;
    if (!files.has(key)) files.set(key, ref);
  }
  return [...files.values()].sort((a, b) => a.upload_position - b.upload_position);
}

const summarize = /总结|归纳|梳理|内容|重点|大意|摘要|简述|概括|概述|提炼|介绍|讲|解读|说说|写|分析|读|要点|说了|说的|概览|一句话|最值得|最有代表性/;
const topic = /改进|提升|优化|改动|改了|改造|改的|迭代|更新|变化|改变|进展|实现|做了|干了|成果|亮点|贡献|收获|价值|不足|结论|效果|完成|修复|新增|增加|解决|对比|异同|相同|不同|比较|区别|差异|关系|联系|共同|证据|数据|实验|对照|验证|测试|性能|风险|待办|进度|下一步|行动项|关键|决策|意义|体现|值得|建议|局限|优先级|矛盾|冲突|负责人|时间|日期|金额|名字|哪天|安排|谁/;
const unrelated = /^(?:你好|谢谢|好的|行|没事|知道了|没问题|不用了|再见|hi|hello|ok|收到|好|嗯|早上好|晚上好)[啊呀啦嘛]*$|天气|换个话题|换个问题|另外问|整个知识库|全库|刚才(?:我|你)?(?:说|问)|我们的?对话|怎么上传|如何上传|上传失败|上传报错/i;
const onlyCount = /^(?:那|我|你|所以|就|只有|是|这次|刚才|总共|一共|总计|全部|有|上传了|刚上传的|这批){0,6}(?:这(?:些|几[个份篇]|[一二两三四五六七八九十\d]+[个份篇])(?:文件|文档|资料)?(?:了|而已|是全部)?(?:吗|么|对吗|对吧|是吗)|多少[份个篇]?|几[个份篇]|[零〇一二三四五六七八九十两\d]+[个份篇](?:吗|么|对吗|是吗|对吧)|还有(?:没有)?(?:其他|别的|更多)?)(?:文件|文档|资料|了|吗|呢|啊|呀|么|来着)*$/;
const confirmSet = /^(?:那|嗯|好|好的|对|是|行|可以|就|就是|只看|就看|就选){0,4}[这那](?:几[个份篇本条张]|些|一批|批|[一二两三四五六七八九十\d]+[个份篇本])(?:文件|文档|资料|材料|报告|日志)?(?:就行|好了|吧|呢|啊|啦|呀|了|呗)*$/;
const compact = text => text.replace(/[\s，,。！？!?；;：:「」“”《》]/g, "");

// Keep disclosure available when reopening an older conversation whose
// continuation went to ordinary retrieval. Never reuse its generic sources.
export function previousUpload(messages) {
  for (let i = messages.length - 1; i >= 0 && i >= messages.length - 5; i -= 2) {
    const reply = messages[i];
    if (reply?.role !== "assistant" || reply.failed || reply.streaming) break;
    if (reply.routing?.startsWith("upload")) return reply;
    const prompt = compact(messages[i - 1]?.content || "");
    if (reply.routing !== "rag" || prompt.length > 100 || !(
      confirmSet.test(prompt) || onlyCount.test(prompt) || topic.test(prompt)
    )) break;
  }
  return null;
}

export function uploadContext(text, fresh, previous, remote) {
  const input = compact(text);
  if (!input || input.length > 600) return {};
  const explicit = /上传|导入|传给你|刚传|刚才传|传了|最近传|发给你/.test(input);
  const prior = previous?.role === "assistant" && previous.routing?.startsWith("upload");
  // A short reply may rely entirely on the last topic. Show the notice
  // before the server resolves it, even without the words 上传 or 总结.
  if (unrelated.test(input)) return {};
  const follow = (fresh || prior) && input.length <= 120;
  if (!explicit && !follow) return {};
  const listing = /(?:上传|导入|传)(?:过|了|的是|的文件是)?(?:个|些|什么)?(?:啥|什么|几个|几份|多少|哪些|哪几|文件名|成功)/.test(input)
    && !summarize.test(input) && !topic.test(input) && !/为什么|怎么|为啥|如何|怎么回事/.test(input);
  const count = onlyCount.test(input) || (confirmSet.test(input) && !fresh && prior && previous.routing !== "uploads");
  const noRead = /(?:不要|不必|不用|不需要|先别|别|无需)(?:帮我|你|再)?(?:总结|概括|解读|摘要|分析|回答|读)|只在本地|仅本地|别发.{0,4}云|不要.{0,4}云|不要外发|不传.{0,3}云|不发.{0,4}云|换个话题|全库搜索/.test(input);
  return {
    batchId: !explicit && fresh ? fresh : undefined,
    allowRemote: Boolean(remote && !listing && !count && !noRead),
  };
}

// Keep filenames in persisted text and clipboard. The viewer replaces only
// the exact list associated with this message and its versioned references.
export function visibleUploadText({ content, sources, routing, streaming }) {
  if (streaming || !content) return content;
  const docs = uploadFiles(sources);
  if (routing === "upload_summary" && docs.length) {
    const names = docs.map(doc => doc.upload_position + ". " + doc.source);
    const suffix = "\n\n本次文件\n" + names.join("\n");
    return content.endsWith(suffix) ? content.slice(0, -suffix.length) : content;
  }
  if (routing !== "uploads" || docs.length < 2) return content;
  const lines = new Set(docs.map(doc => doc.upload_position + ". " + doc.source));
  return content.split("\n").filter(line => !lines.has(line) && !lines.has(line.replace(/（已复用）$/, ""))).join("\n");
}

export function uploadParagraphs(message, pages) {
  if (message.streaming || !message.routing?.startsWith("upload_") || !message.content) return null;
  const text = visibleUploadText(message);
  if (!pages.some(p => Number.isInteger(p.claim_index))) return null;
  return text.split("\n\n").map((part, i) => {
    const index = pages.findIndex(p => p.claim_index === i);
    const ref = pages[index];
    const key = ref && "〔" + ref.upload_position + "〕";
    if (!key || !part.startsWith(key)) return { text: part };
    return { text: part.slice(key.length), page: index, position: ref.upload_position, source: ref.source };
  });
}
