const SUPPORTED_EXTENSIONS = new Set([
  ".pdf",
  ".txt",
  ".md",
  ".markdown",
  ".docx",
]);

const SYSTEM_FILENAMES = new Set([".ds_store", "thumbs.db", "desktop.ini"]);

function normalizeClientRelativePath(path, fallbackName = "") {
  const normalized = String(path || fallbackName)
    .normalize("NFC")
    .replaceAll("\\", "/");
  const segments = normalized.split("/");
  if (
    !normalized || /\p{Cc}/u.test(normalized) || /^[a-z]:/i.test(normalized) ||
    Array.from(normalized).length > 1024 || segments.length > 64 ||
    segments.some(part => Array.from(part).length > 255) ||
    normalized.startsWith("/") ||
    segments.some((segment) => !segment || segment === "." || segment === "..")
  ) {
    return null;
  }
  return segments.join("/");
}

function extensionOf(path) {
  const basename = path.slice(path.lastIndexOf("/") + 1);
  const dotIndex = basename.lastIndexOf(".");
  return dotIndex >= 0 ? basename.slice(dotIndex).toLowerCase() : "";
}

export function prepareUploadEntries(entries, existingEntries = [], { keepCollisions = false } = {}) {
  const accepted = [];
  const skipped = [];
  const knownPaths = new Set(
    existingEntries.map((entry) => entry.relativePath.normalize("NFC")),
  );

  for (const entry of entries) {
    const relativePath = normalizeClientRelativePath(
      entry.relativePath,
      entry.file?.name,
    );
    const displayPath = relativePath || entry.relativePath || entry.file?.name || "未知文件";
    if (!entry.file || !relativePath) {
      skipped.push({ relativePath: displayPath, reason: entry.reason || "路径不安全或过长" });
      continue;
    }

    const basename = relativePath.slice(relativePath.lastIndexOf("/") + 1);
    if (SYSTEM_FILENAMES.has(basename.toLowerCase())) {
      skipped.push({ relativePath, reason: "系统文件" });
      continue;
    }

    const extension = extensionOf(relativePath);
    if (!SUPPORTED_EXTENSIONS.has(extension)) {
      skipped.push({
        relativePath,
        reason: extension ? `不支持的格式 ${extension}` : "缺少文件扩展名",
      });
      continue;
    }

    if (!keepCollisions && knownPaths.has(relativePath)) {
      skipped.push({ relativePath, reason: "相对路径重复" });
      continue;
    }

    knownPaths.add(relativePath);
    accepted.push({ file: entry.file, relativePath });
  }

  return { accepted, skipped };
}

export function collectInputEntries(fileList) {
  return Array.from(fileList || []).map((file) => ({
    file,
    relativePath: file.webkitRelativePath || file.name,
  }));
}

async function walkFileSystemHandle(handle, parentPath, entries) {
  const relativePath = parentPath ? `${parentPath}/${handle.name}` : handle.name;
  if (handle.kind === "file") {
    entries.push({ file: await handle.getFile(), relativePath });
    return;
  }

  for await (const childHandle of handle.values()) {
    await walkFileSystemHandle(childHandle, relativePath, entries);
  }
}

function fileFromEntry(entry) {
  return new Promise((resolve, reject) => entry.file(resolve, reject));
}

function readEntryBatch(reader) {
  return new Promise((resolve, reject) => reader.readEntries(resolve, reject));
}

async function readAllDirectoryEntries(directoryEntry) {
  const reader = directoryEntry.createReader();
  const entries = [];
  while (true) {
    const batch = await readEntryBatch(reader);
    if (batch.length === 0) break;
    entries.push(...batch);
  }
  return entries;
}

async function walkWebkitEntry(entry, parentPath, entries) {
  const relativePath = parentPath ? `${parentPath}/${entry.name}` : entry.name;
  if (entry.isFile) {
    entries.push({ file: await fileFromEntry(entry), relativePath });
    return;
  }
  if (!entry.isDirectory) return;

  const children = await readAllDirectoryEntries(entry);
  for (const child of children) {
    await walkWebkitEntry(child, relativePath, entries);
  }
}

function snapshot(item, fallback) {
  // All accessors must run during the drop event. The browser revokes access
  // to the transfer once we yield, even while reading the first directory.
  const capture = fn => {
    try { return fn(); } catch { return null; }
  };
  return {
    handle: Promise.resolve(capture(() => item.getAsFileSystemHandle?.())).catch(() => null),
    entry: capture(() => item.webkitGetAsEntry?.()),
    file: capture(() => item.getAsFile?.()) || fallback,
  };
}

async function readDroppedItem({ handle, entry, file }) {
  const modern = await handle;
  for (const [root, walk] of [[modern, walkFileSystemHandle], [entry, walkWebkitEntry]]) {
    if (!root) continue;
    const files = [];
    try {
      await walk(root, "", files);
      return files.length ? files : [{ relativePath: root.name, reason: "空文件夹" }];
    } catch {
      // Discard the incomplete walk before trying a different API.
    }
  }
  if (file && !entry?.isDirectory && modern?.kind !== "directory") return collectInputEntries([file]);
  return [{ relativePath: modern?.name || entry?.name || file?.name, reason: "无法读取，请重新选择" }];
}

export async function collectDroppedEntries(dataTransfer) {
  const files = Array.from(dataTransfer?.files || []);
  const items = Array.from(dataTransfer?.items || []).filter(item => item.kind === "file");
  if (!items.length) return collectInputEntries(files);
  const snapshots = items.map((item, i) => snapshot(item, files[i]));
  const entries = [];
  for (const item of snapshots) {
    for (const entry of await readDroppedItem(item)) entries.push(entry);
  }
  return entries.sort((a, b) => (a.relativePath || "").localeCompare(b.relativePath || ""));
}
