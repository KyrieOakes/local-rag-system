import { documentTitle } from "./presentation.js";

export function feedbackFor(task, optionId) {
  return { session_id: task.session_id, revision: task.revision, option_id: optionId };
}

export function evidenceLocation(ref) {
  const parts = [documentTitle(ref.source || ref.file_name || "原文", { compact: ref.utterance != null })];
  if (ref.utterance != null) parts.push(`发言 ${ref.utterance}`);
  if (ref.page != null) parts.push(`第 ${ref.page + 1} 页`);
  if (ref.chunk_index != null) parts.push(`片段 ${ref.chunk_index + 1}`);
  return parts.join(" · ");
}

export function splitQuote(content, quote) {
  const index = quote ? content.indexOf(quote) : -1;
  return index < 0 ? [content, "", ""] :
    [content.slice(0, index), quote, content.slice(index + quote.length)];
}
