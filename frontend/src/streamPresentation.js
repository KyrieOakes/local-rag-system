const PHASE_LABELS = {
  scope: "确认资料范围",
  uploads: "核对上传记录",
  reading: "阅读上传文档",
  memory: "会话记忆",
  routing: "问题分析",
  retrieval: "检索",
  rerank: "精排",
  context: "上下文",
  generation: "生成回答",
  responding: "回复",
  finalizing: "保存结果",
  clarification: "澄清",
  network: "连接",
};

export function phaseLabel(phase) {
  return PHASE_LABELS[phase] || phase || "处理进度";
}

export function upsertProgressStep(steps = [], update = {}) {
  const phase = update.phase || "progress";
  const nextStep = {
    phase,
    state: update.state || "running",
    message: update.message || phaseLabel(phase),
    detail: update.detail || "",
    elapsedMs:
      Number.isFinite(Number(update.elapsed_ms))
        ? Number(update.elapsed_ms)
        : null,
    metadata: update.metadata || {},
  };
  const index = steps.findIndex((step) => step.phase === phase);
  if (index < 0) return [...steps, nextStep];

  return steps.map((step, stepIndex) =>
    stepIndex === index
      ? {
          ...step,
          ...nextStep,
          metadata: { ...step.metadata, ...nextStep.metadata },
        }
      : step,
  );
}

export function markProgressError(steps = [], phase, message) {
  return upsertProgressStep(steps, {
    phase: phase || "network",
    state: "error",
    message: message || "此步骤失败",
  });
}

function compactSourceLabel(source) {
  if (source.length <= 42) return source;
  const segments = source.replaceAll("\\", "/").split("/");
  return segments.length > 1
    ? `…/${segments.slice(-2).join("/")}`
    : `${source.slice(0, 39)}…`;
}

export function groupSourceTags(sources = []) {
  const groups = new Map();
  for (const source of sources) {
    const identity =
      source.source || source.file_name || source.file_path || "未知来源";
    const group = groups.get(identity) || {
      key: identity,
      label: compactSourceLabel(identity),
      fullSource: identity,
      chunkCount: 0,
      pages: new Set(),
    };
    group.chunkCount += 1;
    if (source.page !== null && source.page !== undefined) {
      const page = Number(source.page);
      group.pages.add(Number.isFinite(page) ? page + 1 : source.page);
    }
    groups.set(identity, group);
  }

  return Array.from(groups.values()).map((group) => {
    const pages = Array.from(group.pages).sort((left, right) => left - right);
    const meta = [];
    if (pages.length > 0) {
      meta.push(`第 ${pages.join("、")} 页`);
    }
    if (group.chunkCount > 1) {
      meta.push(`${group.chunkCount} 个片段`);
    }
    return {
      key: group.key,
      label: group.label,
      meta: meta.join(" · "),
      title: [group.fullSource, ...meta].join(" · "),
      chunkCount: group.chunkCount,
      pages,
    };
  });
}

export function pipelineElapsedMs(steps = []) {
  const finalizing = steps.find((step) => step.phase === "finalizing");
  const total = Number(finalizing?.metadata?.total_elapsed_ms);
  return Number.isFinite(total) ? total : null;
}

const progressStates = {
  running: "进行中…", completed: "已完成", skipped: "已跳过",
  warning: "请留意提示", error: "处理失败",
};

export function errorText(message, phase) {
  if (/[\u4e00-\u9fff]/u.test(message)) return message;
  if (phase === "network") return "连接失败，请检查后端服务后重试。";
  if (phase === "context") return "无法准备上下文，请缩短问题后重试。";
  return `${phaseLabel(phase)}失败，请稍后重试。`;
}

export function progressText(step) {
  if (step.state === "error") return errorText(step.message, step.phase);
  if (/[\u4e00-\u9fff]/u.test(step.message)) return step.message;
  if (step.state === "warning" && step.phase === "finalizing") return "回答已完成，会话未保存";
  if (step.phase === "retrieval" && step.state === "running") return "正在搜索知识库…";
  if (step.phase === "rerank" && step.state === "skipped") return "本次无需精排";
  return progressStates[step.state] || step.message;
}

export function progressDetail({ phase, metadata = {}, detail, state }) {
  if (state === "warning" && phase === "finalizing") return "请先复制回答，再重试。";
  if (phase === "routing" && metadata.routing) {
    const label = { rag: "检索知识库", greeting: "快捷回复", direct: "直接回答" };
    return [label[metadata.routing], metadata.rewritten_query].filter(Boolean).join(" · ");
  }
  if (metadata.retrieved_candidates != null) return `找到 ${metadata.retrieved_candidates} 个候选片段`;
  if (metadata.requested_candidates != null) return `最多检索 ${metadata.requested_candidates} 个片段`;
  if (metadata.included_documents != null) {
    return `使用 ${metadata.included_documents} 个片段 · 输入 ${metadata.input_tokens} 个词元`;
  }
  return (detail || "")
    .replace(/recent turns/g, "轮近期对话")
    .replace(/pending turns/g, "轮待整理对话")
    .replace(/Kept (\d+) highest-ranked chunks/, "保留排名靠前的 $1 个片段")
    .replace(/Budgeting (\d+) retrieved chunks with chat memory/, "结合记忆，计算 $1 个片段所需空间")
    .replace(/Using (\d+) selected evidence chunks/, "使用 $1 个证据片段")
    .replace(/source chunks attached/, "个来源片段");
}
