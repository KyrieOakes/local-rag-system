import Icon from "./Icon";
import { feedbackFor } from "../clarification";
import EvidencePanel from "./EvidencePanel";

function actions(task) {
  const unsure = task.has_alternative ? "记不清了，换个线索" : task.cue ? "还是记不清" : "记不清了";
  return [["unsure", unsure], ["none", "都不是"], ["cancel", "结束"]];
}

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
        {actions(task).map(([id, label]) => (
          <button key={id} type="button" className={id === "unsure" && task.has_alternative ? "swap-cue" : ""}
            disabled={disabled}
            onClick={() => choose(id, label)}>
            {id === "unsure" && task.has_alternative && <Icon name="restart" size={15}/>}{label}
          </button>
        ))}
      </div>
      <p>{task.cue ? "换了一组原文，顺序不变。选不出来也可以先停在这里。" :
          "也可以在下方补充线索，比如“好像提到过缓存”。"}</p>
    </section>
  );
}
