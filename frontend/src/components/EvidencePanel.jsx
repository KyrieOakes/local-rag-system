import Icon from "./Icon";
import { evidenceLocation, splitQuote } from "../clarification";

export default function EvidencePanel({ evidence, candidateLabel }) {
  const [before, quote, after] = splitQuote(evidence.content, candidateLabel || evidence.quote);
  return (
    <details className="evidence-panel">
      <summary title={evidence.source || evidence.file_name}>
        <Icon name="file" size={16}/>
        <span>{candidateLabel ? "候选依据" : "回答依据"} · {evidenceLocation(evidence)}</span>
        <Icon name="down" size={14}/>
      </summary>
      <blockquote>{before}{quote && <mark>{quote}</mark>}{after}</blockquote>
    </details>
  );
}
