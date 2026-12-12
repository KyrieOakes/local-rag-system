import { documentTitle } from "./presentation.js";
import { groupSourceTags } from "./streamPresentation.js";

export function feedbackFor(task, optionId) {
  return { session_id: task.session_id, revision: task.revision, option_id: optionId };
}

export function evidenceLocation(ref) {
  const parts = [documentTitle(ref.source || ref.file_name || ref.file_path || "原文", { compact: ref.utterance != null })];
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

// New recall answers put one statement per paragraph. Older transcripts and
// exact quotes keep the original single source list, even with blank lines.
export function statementGroups(answer, sources) {
  if (!sources.length || !answer) return null;
  const groups = answer.split("\n\n").map(text => ({ text, sources: [] }));
  for (const ref of sources) {
    if (!ref.evidence_id || !Number.isInteger(ref.claim_index) || !groups[ref.claim_index]) return null;
    groups[ref.claim_index].sources.push(ref);
  }
  return groups.every(g => g.text && g.sources.length) ? groups : null;
}

// Keep the source order tied to the visible statements, even if the API
// returns their citations out of order. Never fabricate missing excerpts.
export function readingPages(sources, statements) {
  const ordered = statements ? statements.flatMap(part => part.sources) : sources;
  return ordered.filter(ref => typeof ref.content === "string" && ref.content.trim());
}

export function readingInvite(pages) {
  if (!pages.length) return null;
  const meeting = pages.every(page => page.utterance != null);
  const question = meeting ? "想看看当时的原话吗？" : "想看看相关原文吗？";
  if (pages.length === 1) {
    return { question, location: evidenceLocation({ ...pages[0], chunk_index: null }) };
  }
  const tags = groupSourceTags(pages);
  const label = tags.length > 1 ? `${tags.length} 份文档` : documentTitle(tags[0].key, { compact: meeting });
  const location = `${label} · ${pages.length} 处原文`;
  return { question, location };
}
