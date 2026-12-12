import { evidenceLocation, splitQuote } from "../clarification";

export default function EvidencePanel({ evidence, candidateLabel }) {
  const [before, quote, after] = splitQuote(evidence.content, candidateLabel || evidence.quote);
  return (
    <details className="evidence-panel">
      <summary>
        {candidateLabel ? "候选依据" : "回答依据"} · {evidenceLocation(evidence)}
      </summary>
      <blockquote>{before}{quote && <mark>{quote}</mark>}{after}</blockquote>
    </details>
  );
}
