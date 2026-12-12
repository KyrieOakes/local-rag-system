// A historic reference without a version can only open an explicitly labelled
// current copy with one unambiguous identity. Never guess a file from its title.
export function readingTarget(source, documents) {
  if (source.document_id && source.version_id && source.source) return source;
  const matched = documents.filter(d => source.document_id ? d.document_id === source.document_id
    : source.source && d.source === source.source);
  return matched.length === 1 && matched[0].document_id ? matched[0] : null;
}

const variants = "⻔⻋⻅⻓⻝⻥⻰";
const simplified = "门车见长食鱼龙";
export const plain = text => text.replace(/[\s*~#\x60|>_]+/gu, "")
  .replace(/[\u2f00-\u2fd5⻔⻋⻅⻓⻝⻥⻰]/gu, ch => simplified[variants.indexOf(ch)] || ch.normalize("NFKC"));

export function selectedPassage(root) {
  const sel = window.getSelection();
  if (!sel?.rangeCount || sel.isCollapsed) return null;
  const range = sel.getRangeAt(0);
  if (!root?.contains(range.commonAncestorContainer)) return null;
  const text = sel.toString().trim();
  const key = plain(text);
  if (Array.from(key).length < 2) return null;
  if (Array.from(text).length > 1600) return { error: "最多选择 1,600 个字，请缩小选区。" };
  const before = range.cloneRange();
  before.selectNodeContents(root);
  before.setEnd(range.startContainer, range.startOffset);
  const occurrence = plain(before.toString()).split(key).length - 1;
  return { text, occurrence };
}

export function buildReadingRequest(doc, version, intent, question, passage, turns, remote) {
  const input = { document_id: doc.document_id, version_id: version, intent, allow_remote: !!remote };
  if (passage?.text) {
    input.selection = passage.text;
    input.occurrence = passage.occurrence;
  }
  if (intent === "question") {
    input.question = question.trim();
    const last = turns.at(-1)?.input;
    if (last?.question && last.selection === input.selection && last.occurrence === input.occurrence) {
      input.previous = last.question;
    }
  }
  return input;
}

export function promptForChat(title, question, passage) {
  const topic = passage?.text?.slice(0, 260);
  const task = question?.trim() || (topic ? "其他资料里提到了哪些相关内容？" : "还有哪些相关的资料？");
  return "关于《" + title + "》" + (topic ? "里提到的「" + topic + "」" : "") + "，" + task;
}
