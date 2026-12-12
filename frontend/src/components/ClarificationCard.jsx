import Icon from "./Icon";
import { feedbackFor } from "../clarification";
import EvidencePanel from "./EvidencePanel";

const alternatives = [["none", "都不是"], ["unsure", "记不清了"], ["cancel", "结束"]];

export default function ClarificationCard({ task, disabled, onSelect }) {
  function choose(id, text) {
    onSelect(text, feedbackFor(task, id));
  }
  return (
    <section className="clarify" aria-label="选择要找的内容">
      {task.options.map(({ option_id: id, label, evidence }, index) => (
        <div className="clarify-option" key={id}>
          <button type="button" disabled={disabled} onClick={() => choose(id, label)}>
            <span aria-hidden="true">{index + 1}</span>{label}<Icon name="right" size={17}/>
          </button>
          <EvidencePanel evidence={evidence} candidateLabel={label} />
        </div>
      ))}
      <div className="clarify-actions">
        {alternatives.map(([id, label]) => (
          <button key={id} type="button" disabled={disabled}
            onClick={() => choose(id, label)}>{label}</button>
        ))}
      </div>
      <p>也可以在下方补充线索，比如“好像提到过缓存”。</p>
    </section>
  );
}
