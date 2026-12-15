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
// A conversational transition alone does not refer back to a file.
const standalone = /^那(?:么)?(?:请问)?(?:什么是(?!这|那|文中|原文)|\d+(?:\.\d+)?[+＋*/×÷减加乘除-]\d)/;

// Keep disclosure available when reopening an older conversation whose
// continuation went to ordinary retrieval. Never reuse its generic sources.
export function previousUpload(messages) {
  for (let i = messages.length - 1; i >= 0 && i >= messages.length - 5; i -= 2) {
    const reply = messages[i];
    if (reply?.role !== "assistant" || reply.failed || reply.streaming) break;
    if (reply.routing === "upload_end" || reply.routing === "upload_form_end") break;
    if (reply.routing?.startsWith("upload")) return reply;
    const prompt = compact(messages[i - 1]?.content || "");
    if (reply.routing !== "rag" || prompt.length > 100 || !(
      confirmSet.test(prompt) || onlyCount.test(prompt) || topic.test(prompt)
    )) break;
  }
  return null;
}

// This hint only controls the cloud notice. The API resolves document scope
// against the local upload registry before it is allowed to read any text.
function documentRequest(input, datedLog) {
  if (/帮我(?:新建|生成|写)|写几篇|写几份|怎么写|如何写|如何开发|日志(?:系统|平台|分析|采集|监控|服务|打印|输出|级别|框架|检索)|什么是|帮忙写|昨天|前天|上周|上个月|去年/.test(input)) return false;
  const kind = /日志|开发记录|研发记录|开发日记|dev[-_]?logs?|changelog|纪要|会议记录|会议摘要|笔记|notes|周报|周总结|周工作总结|weekly|日报|daily|月报|monthly|报告|report|简报|复盘|需求文档|需求说明|prd|文件(?!夹)|文档|材料|资料|文章/i;
  const recall = /最近|刚才|刚刚|最新|之前|先前|上次|前几|近几|好像|以前|前面|我[的写记有做开]|[这那][些批几份篇个]|几[个份篇本]|[一两二三四五六七八九十\d][份篇本]|逐[份篇个]|分别|各自|都写/;
  return kind.test(input) && (datedLog || recall.test(input));
}

export function choiceContext(task, feedback, remote) {
  if (task?.kind !== "documents" || !feedback || task.session_id !== feedback.session_id ||
      task.revision !== feedback.revision) return undefined;
  const read = task.options.some(option => option.option_id === feedback.option_id) ||
    (feedback.option_id === "all" && task.allow_all);
  if (task.private_read) return { allowRemote: false, privateRead: Boolean(read && !task.local_only) };
  return { allowRemote: Boolean(read && remote && !task.local_only) };
}

export function uploadSubject(source) {
  const name = (source || "").split("/").at(-1).replace(/\.[^.]+$/, "");
  return name.replace(/^(?:dev[\s_-]*log|开发日志)?[\s_-]*\d{4}[-.年]\d{1,2}[-.月]\d{1,2}日?[\s_-]*/i, "").trim() || name;
}

export function uploadContext(text, fresh, previous, remote) {
  const input = compact(text);
  if (!input || text.length > 600) return {};
  const explicit = /上传|导入|传给你|刚传|刚才传|传了|最近传|发给你/.test(input);
  const prior = previous?.role === "assistant" && previous.routing?.startsWith("upload");
  // A short reply may rely entirely on the last topic. Show the notice
  // before the server resolves it, even without the words 上传 or 总结.
  if (unrelated.test(input) || standalone.test(input)) return {};
  const follow = (fresh || prior) && input.length <= 120;
  // A calendar clue can refer to an earlier upload, even just after a drop.
  // Leave file selection to the server unless the user pins the new batch.
  const datedLog = /开发|研发|日志|dev[-_]?logs?|changelog/i.test(input) &&
    /[\d一二三四五六七八九十]月|\d{4}[-._/]\d{1,2}[-._/]\d{1,2}/.test(input);
  const pastLog = datedLog && !/这批|刚才|刚刚|刚传|刚上传|新上传|这次上传|最新一批/.test(input);
  const document = documentRequest(input, datedLog);
  const form = /简历|履历|个人档案|求职材料|应聘登记|网申|校招|填.{0,8}(?:表|单|资料|信息|系统)|按字段|(?:提取|抽取).{0,16}(?:资料|信息|字段|合同|发票)|表单|表格|个人信息|完整信息|全部详细信息|(?:^|[^a-z])(?:cv|resume)(?![a-z])/i.test(input);
  const continuing = previous?.routing?.startsWith("upload_form") &&
    !/开发日志|会议纪要|我刚(?:刚|才)?(?:上传|发|传)了(?:什么|啥)|重新找|换一份|其他文件/.test(input);
  if (!explicit && !follow && !document && !form && !continuing) return {};
  const metadata = document && /只(?:列|说|要|看).{0,4}(?:标题|文件名|名字)|多少[份个篇本]|(?:有|一共|上传了|写了)几[篇份个本]|数量/.test(input)
    && !/分别|各自|写了些|概括|归纳|总结|主要内容/.test(input);
  const listing = /(?:上传|导入|传)(?:过|了|的是|的文件是)?(?:个|些|什么)?(?:啥|什么|几个|几份|多少|哪些|哪几|文件名|成功)/.test(input)
    && !summarize.test(input) && !topic.test(input) && !/为什么|怎么|为啥|如何|怎么回事/.test(input);
  const choosing = previous?.clarification?.kind === "documents";
  const count = onlyCount.test(input) || (confirmSet.test(input) && !fresh && prior && !choosing && previous.routing !== "uploads");
  const noRead = /(?:不要|不必|不用|不需要|先别|别|无需)(?:帮我|你|再)?(?:总结|概括|解读|摘要|分析|回答|读)|(?:只在|仅在|仅|用)本(?:机|地)|(?:别发|不要|不能|禁止|不允许|不调用|不发|不传|不上).{0,6}(?:云|外发)|换个话题|全库搜索/.test(input);
  if (form || continuing) {
    // This switch is offered afresh on each turn. Never fall back to the
    // broader upload permission, or turn "之前" into "刚刚".
    const pinned = fresh && !/之前|以前|先前|上次|历史/.test(input) &&
      /这批|刚(?:才|刚)?(?:传|发|上传)|这次上传|这份|这张|这个文件|新上传/.test(input);
    return {
      batchId: pinned ? fresh : undefined, allowRemote: false,
      privateRead: !noRead && !previous?.clarification?.local_only &&
        !/^(?:取消|结束|都不是|都不对|记不清了?)$|只用本地|本机处理|本地处理|不走云端|不发云端|禁止外发/.test(input),
    };
  }
  return {
    batchId: !explicit && !choosing && !pastLog && fresh ? fresh : undefined,
    allowRemote: Boolean(remote && !listing && !count && !noRead && !metadata &&
      !previous?.clarification?.local_only && !/^(?:取消|结束|都不是|都不对|记不清了?)$/.test(input)),
  };
}

// Sections and their citations share paragraph numbers, not display order.
// For older or interrupted replies, render the original text intact.
export function fieldSections({ content, streaming, routing }, pages) {
  if (streaming || !content || !["upload_form_fields", "upload_form_partial"].includes(routing)) return null;
  const [intro, ...parts] = content.split("\n\n");
  if (!intro || !parts.length) return null;
  const sections = [];
  for (const [index, part] of parts.entries()) {
    const page = pages.findIndex(p => p.claim_index === index + 1 && p.quote && p.evidence_id);
    const [heading, ...body] = part.split("\n");
    if (page < 0 || !heading || !body.length) return null;
    const rows = body.map(line => {
      const pair = line.match(/^([^：。！？]{1,14})：(.+)$/u);
      return pair ? { field: pair[1], value: pair[2] } : { value: line };
    });
    sections.push({ heading, page, rows, text: body.join("\n") });
  }
  return { intro, sections };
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
