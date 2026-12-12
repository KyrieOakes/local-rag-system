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
    let question = idea?.question || group.question;
    if (seen.has(question)) question = "帮我梳理一下" + group.name.slice(0, 32) + "的主要内容。";
    seen.add(question);
    return { id: group.id, topic: idea?.topic || group.topics[0] || group.name, question };
  });
}

export function openGroup(id = "") {
  window.location.hash = "/workspace" + (id ? "/" + id : "");
}
