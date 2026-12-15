export function filterByText(items, text, getLabel) {
  const key = text.normalize("NFKC").toLowerCase().trim();
  return key ? items.filter(item => getLabel(item).normalize("NFKC").toLowerCase().includes(key)) : items;
}

export function documentTitle(path, { compact = false } = {}) {
  const id = /^vcsum-(\d+)\/transcript\.md$/.exec(path)?.[1];
  if (!id) return path;
  return compact ? `会议 ${id}` : `会议 ${id} · 发言记录`;
}

export function historyContext(chat, now = new Date()) {
  const label = chat.awaiting_choice ? "待选择" : chat.last_source_group?.trim() || "";
  if (!label || !Number.isFinite(chat.updated_at)) return label;
  const date = new Date(chat.updated_at * 1000);
  if (!Number.isFinite(date.getTime())) return label;
  const pad = value => String(value).padStart(2, "0");
  const time = pad(date.getHours()) + ":" + pad(date.getMinutes());
  const day = date.toDateString() === now.toDateString() ? "" :
    (date.getFullYear() === now.getFullYear() ? "" : date.getFullYear() + "/") +
      (date.getMonth() + 1) + "/" + date.getDate() + " ";
  return label + " · " + day + time;
}

export function historyTitle(chat) {
  const title = chat.title || "未命名";
  const context = historyContext(chat);
  return context ? title + "（" + context + "）" : title;
}

export function searchChats(items, input) {
  const keys = input.normalize("NFKC").toLowerCase().trim().split(/\s+/).filter(Boolean);
  if (!keys.length) return items;
  return items.filter(chat => {
    const text = historyTitle(chat).normalize("NFKC").toLowerCase();
    return keys.every(key => text.includes(key));
  });
}

export function historyGroups(conversations, now = new Date()) {
  const today = new Date(now).setHours(0, 0, 0, 0);
  const recent = new Date(today);
  recent.setDate(recent.getDate() - 6);
  const groups = { 今天: [], 近七天: [], 更早: [] };
  for (const item of conversations) {
    const date = item.updated_at * 1000;
    groups[date >= today ? "今天" : date >= recent ? "近七天" : "更早"].push(item);
  }
  return Object.entries(groups).filter(([, group]) => group.length > 0);
}

// The API includes the options in plain text for clients without interactive cards.
export function clarificationPrompt(content, options) {
  const suffix = options.map(option => `「${option.label}」`).join("、");
  return suffix && content.endsWith(suffix) ? content.slice(0, -suffix.length).trimEnd() : content;
}

export function recentHistory(messages) {
  const failed = new Set(messages.filter(m => m.failed).map(m => m.id));
  // Local upload replies can contain the filename or a literal fallback
  // excerpt. Keep both halves in the transcript, out of later model history.
  return messages
    .filter((m, i) => !m.failed && !failed.has(m.replyId) && !m.streaming &&
      !m.routing?.startsWith("upload") &&
      !(m.role === "user" && messages[i + 1]?.routing?.startsWith("upload")))
    .slice(-20)
    .map(({ role, content }) => ({ role, content }));
}

// Splash exposes the configured quantization ID. Only alias this exact local mapping.
export function modelLabel(config) {
  if (!config?.model) return "";
  if (config.provider === "cloud") return "云端-" + config.model;
  if (config.provider !== "local") return "";
  if (config.remote) return "远程-" + config.model;
  return "本地-" + (config.model === "local/UD-Q4_K_M" ? "Qwen4" : config.model);
}

export function modelOption(option) {
  const local = option.provider === "local";
  const detail = !option.remote ? "在本机生成回答" : local
    ? "本地配置指向远程服务，问题和相关资料会外发"
    : "会发送问题、相关历史和检索片段";
  return {
    value: option.provider, icon: option.remote ? "cloud" : "chip",
    title: modelLabel(option) || (local ? "本地" : "云端"),
    detail: option.issue || detail, disabled: !!option.issue,
  };
}
