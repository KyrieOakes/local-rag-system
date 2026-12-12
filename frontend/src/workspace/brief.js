export const modes = {
  meeting: { title: "会前简报", description: "把已定事项、分歧和要追问的问题带去开会。", icon: "chat" },
  handover: { title: "项目交接", description: "给接手的人留下关键取舍和待跟进清单。", icon: "books" },
  weekly: { title: "项目周报", description: "按原文的记录日整理连续七天的进展。", icon: "calendar" },
};

export function detectMode(text) {
  if (!text || text.length > 300 || /不用|不要|不想|不需要/.test(text)) return null;
  if (/周报|本周汇报|本周进展|一周进展/.test(text)) return "weekly";
  if (/交接|移交材料|项目交付清单/.test(text)) return "handover";
  if (/会前|开会.{0,6}准备|准备.{0,6}开会|简报|开会.{0,4}材料/.test(text)) return "meeting";
  return null;
}

export function matchTopic(groups, text) {
  const query = text.trim().toLowerCase();
  const named = groups.filter(g => g.name.length > 1 && query.includes(g.name.toLowerCase()));
  if (named.length === 1) return named[0];
  if (named.length > 1) return null;
  const hits = groups.filter(g => g.topics.some(topic => topic.length >= 3 && query.includes(topic.toLowerCase())));
  return hits.length === 1 ? hits[0] : null;
}

export function openBrief(id, mode) {
  if (Object.hasOwn(modes, mode)) window.location.hash = "/workspace/" + id + "/" + mode;
}

export function draftKey(report, choices, mode) {
  return [report.revision, mode, ...Object.entries(choices).map(pair => pair.join("=")).sort()].join(".");
}

export function weekLabel(last) {
  if (!last) return "";
  const day = new Date(last + "T00:00:00Z");
  if (Number.isNaN(day.getTime())) return "";
  day.setUTCDate(day.getUTCDate() - 6);
  return day.toISOString().slice(0, 10) + " 至 " + last;
}

export const listItems = result => result.sections.flatMap(s => s.items);
export const lineKey = row => row.refs.join(".");
export const editable = row => row.origin !== "review";
export function changed(draft) {
  return !!draft && Boolean(Object.keys(draft.edits).length || draft.done.length || draft.note.trim());
}

// Escape imported text before exporting Markdown. Never create links,
// executable HTML, or extra headings from filenames or verbatim snippets.
const escape = str => str.replace(/\s+/g, " ").trim()
  .replace(/[\\\x60*_[\]<>#~|]/g, ch => "\\" + ch);

export function asMarkdown(name, report, draft) {
  const { result, edits, done, note } = draft;
  const events = new Map(report.events.map(e => [e.id, e]));
  const seen = new Set();
  const refs = [];
  const out = ["# " + escape(name) + " · " + result.title, ""];
  if (result.period) out.push(result.period.start + " 至 " + result.period.end, "");
  out.push("> " + (result.ai_count ? "含 AI 整理" : "按原文整理") + "，请核对出处。勾选仅表示个人已跟进。", "");
  for (const section of result.sections) {
    out.push("## " + section.title, "");
    for (const row of section.items) {
      const id = lineKey(row);
      for (const key of row.refs) {
        if (!seen.has(key)) {
          seen.add(key);
          refs.push(key);
        }
      }
      const links = row.refs.map(key => "[" + (refs.indexOf(key) + 1) + "]").join(" ");
      const check = row.kind === "task" ? (done.includes(id) ? "[x] " : "[ ] ") : "";
      const text = editable(row) && edits[id]?.trim() ? "（个人编辑）" + edits[id] : row.text;
      const date = result.period && row.refs.length === 1 ? events.get(row.refs[0])?.date + " · " : "";
      out.push("- " + check + date + escape(text) + " " + links);
    }
    out.push("");
  }
  if (note.trim()) out.push("## 个人备注", "", escape(note), "");
  out.push("## 原文出处", "");
  refs.forEach((key, i) => {
    const event = events.get(key);
    out.push((i + 1) + ". " + escape(event.source) + " · " + (event.date || "日期未注明")
      + (event.location ? " · " + escape(event.location) : "") + "  \n   「" + escape(event.quote) + "」");
  });
  if (result.omitted > 0) out.push("", "> 时间线存在未展示的候选记录，本稿只依据展示范围。");
  return out.join("\n") + "\n";
}

export function downloadBrief(name, text) {
  const link = document.createElement("a");
  link.download = name.replace(/[\\/:*?"<>|\r\n]/g, "-").slice(0, 110) + ".md";
  link.href = URL.createObjectURL(new Blob([text], { type: "text/markdown;charset=utf-8" }));
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 30000);
}
