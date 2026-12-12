export const kinds = { meeting: "会议", project: "项目", document: "文档" };
export const icons = { meeting: "chat", project: "folder", document: "file" };

export function matchingGroups(groups, kind, search) {
  const key = search.trim().normalize("NFKC").toLowerCase();
  return groups.filter(group => (!kind || group.kind === kind) && (!key ||
    [group.name, group.excerpt, ...group.topics, ...group.documents.map(d => d.source)]
      .some(s => s.normalize("NFKC").toLowerCase().includes(key))));
}

export function suggestions(groups, page, ideas = {}) {
  const options = groups.filter(g => g.question);
  if (!options.length) return [];
  const start = (page * 3) % options.length;
  const shared = new Set();
  const seen = new Set();
  return [...options.slice(start), ...options.slice(0, start)].slice(0, 3).map(group => {
    const preserve = group.recall && !shared.has(group.question);
    if (preserve) shared.add(group.question);
    const idea = !preserve && ideas[group.id];
    const specific = !preserve && group.project_question;
    let question = idea?.question || specific || group.question;
    let topic = idea?.topic || (specific && group.name) || group.topics[0] || group.name;
    if (seen.has(question)) {
      question = specific || "帮我梳理一下" + group.name.slice(0, 32) + "的主要内容。";
      topic = group.name;
    }
    seen.add(question);
    return { id: group.id, topic, question };
  });
}

export function openGroup(id = "") {
  window.location.hash = "/workspace" + (id ? "/" + id : "");
}

// Offer a project handoff only if *all* references still have an active,
// unambiguous home. A matching filename alone is not an identity.
export function projectForSources(groups, sources) {
  if (!groups?.length || !sources?.length || sources.some(s => !s.document_id || !s.version_id)) return null;
  const matches = groups.filter(g => g.kind === "project" && sources.every(s =>
    (!s.group_id || s.group_id === "project:" + g.name) && g.documents.some(d =>
      d.document_id === s.document_id && d.version_id === s.version_id && !d.problem)));
  return matches.length === 1 ? matches[0] : null;
}
