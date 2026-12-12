// Compare logical paths only. Browser names must never become server paths.
export function folderOf(path) {
  return path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
}

export function basename(path) {
  return path.slice(path.lastIndexOf("/") + 1);
}

function numbered(path, number) {
  const base = basename(path);
  const prefix = path.slice(0, -base.length);
  const end = base.slice(base.lastIndexOf("."));
  const tail = ` (${number})${end}`;
  const room = Math.min(255, 1024 - Array.from(prefix).length) - tail.length;
  if (room < 1) return "";
  return prefix + Array.from(base.slice(0, -end.length)).slice(0, room).join("") + tail;
}

export function planUploads(entries, documents) {
  const known = new Map();
  for (const doc of documents) {
    const path = doc.source.normalize("NFC");
    // More than one registry entry means a name alone is ambiguous.
    known.set(path, known.has(path) ? null : doc);
  }
  const reserved = new Set([...known.keys(), ...entries.map(e => e.relativePath)]);
  const seen = new Set();
  const nextNumber = new Map();
  return entries.map(entry => {
    const path = entry.relativePath;
    const repeated = seen.has(path);
    const existing = known.get(path);
    const conflict = repeated || known.has(path);
    const canReplace = !repeated && existing?.origin === "upload" && Boolean(existing.version_id);
    const action = !conflict ? "new" : entry.choice === "skip" ? "skip"
      : canReplace && entry.choice === "replace" ? "replace" : "copy";
    const plan = {
      ...entry, originalPath: path, action, repeated, canReplace, conflict,
      expectedVersion: action === "replace" ? existing.version_id : "new",
    };
    if (action === "skip") return plan;
    seen.add(path);
    if (action === "copy") {
      let n = nextNumber.get(path) || 2;
      let target;
      do { target = numbered(path, n++); } while (target && reserved.has(target));
      if (!target) return { ...plan, action: "skip", issue: "路径过长，无法添加编号" };
      nextNumber.set(path, n);
      reserved.add(target);
      plan.relativePath = target;
      if (canReplace) plan.copyFrom = path;
    }
    return plan;
  });
}

export function uploadForm(batch, id, offset, total) {
  const form = new FormData();
  form.append("batch_id", id);
  form.append("offset", offset);
  form.append("total", total);
  for (const entry of batch) {
    form.append("files", entry.file, basename(entry.relativePath));
    form.append("relative_paths", entry.relativePath);
    form.append("expected_versions", entry.expectedVersion || "new");
    form.append("copy_sources", entry.copyFrom || "-");
  }
  return form;
}

export function versionKey(doc) {
  return doc.document_id && doc.version_id ? doc.document_id + "/" + doc.version_id : "";
}

export function groupByFolder(documents) {
  const groups = new Map();
  for (const doc of documents) {
    const folder = folderOf(doc.source);
    if (!groups.has(folder)) groups.set(folder, []);
    groups.get(folder).push(doc);
  }
  return Array.from(groups).sort(([a], [b]) => a.localeCompare(b, "zh-CN"));
}

export function toggleSelection(keys, docs) {
  const next = new Set(keys);
  const ids = docs.map(versionKey).filter(Boolean);
  const remove = ids.every(key => next.has(key));
  for (const key of ids) {
    if (remove) next.delete(key);
    else next.add(key);
  }
  return next;
}

export function uploadError(result) {
  const reason = result?.error || "";
  if (/[\u4e00-\u9fff]/.test(reason) && !reason.startsWith("Unsupported")) return reason;
  if (reason.includes("size limit")) return "文件过大，请拆分后再试";
  if (reason.includes("UTF-8")) return "请另存为 UTF-8 文本";
  if (reason.includes("Invalid PDF") || reason.includes("Invalid DOCX")) return "文件损坏或与扩展名不符";
  if (reason.includes("Duplicate")) return "路径重复，请重新选择处理方式";
  return "索引失败，请检查文件和向量服务";
}
