export const stages = {
  issue: "问题", proposal: "提议", rejected: "未采纳", decision: "已决定",
  change: "有调整", progress: "进展", task: "待跟进", context: "记录",
};

export const refsFor = docs => docs.map(({ document_id, version_id }) => ({ document_id, version_id }));

export function shortDate(iso) {
  if (!iso) return "日期未注明";
  const [year, month, day] = iso.split("-");
  return year + " 年 " + Number(month) + " 月 " + Number(day) + " 日";
}

export function dayGroups(events, all) {
  const grouped = new Map();
  for (const event of events) {
    if (!grouped.has(event.date)) grouped.set(event.date, []);
    grouped.get(event.date).push(event);
  }
  return Array.from(grouped, ([date, rows]) => {
    const highlights = rows.filter(e => ["decision", "change", "task", "rejected", "progress"].includes(e.kind));
    let visible = rows;
    if (!all) {
      const first = rows.find(e => e.kind === "proposal") || rows[0];
      const chosen = new Set(highlights);
      if (!chosen.size || first.kind === "proposal") chosen.add(first);
      visible = rows.filter(row => chosen.has(row));
    }
    return { date, rows: visible, hidden: rows.length - visible.length };
  });
}

export function storedChoices(report, raw) {
  const saved = {};
  for (const item of report.conflicts) {
    const answer = raw?.[item.id];
    if (item.options.some(option => option.id === answer)) saved[item.id] = answer;
  }
  return saved;
}

// Hash navigation stores only scoped identities, never document text or answers.
export function customGroup(groups, key) {
  if (!key?.startsWith("set-")) return null;
  const ids = [...new Set(key.slice(4).split("."))];
  if (!ids.length || ids.length > 24) return null;
  const docs = new Map(groups.flatMap(g => g.documents.map(d => [d.document_id, d])));
  const documents = ids.map(k => docs.get(k));
  if (documents.some(d => !d)) return null;
  const names = groups.filter(g => g.documents.some(d => ids.includes(d.document_id)));
  return {
    id: key, name: names.length === 1 ? names[0].name : "组合资料",
    revision: documents.map(d => d.version_id).join("."), kind: "set",
    topics: [...new Set(names.flatMap(g => g.topics))].slice(0, 3),
    documents, related: [], question: "",
  };
}
