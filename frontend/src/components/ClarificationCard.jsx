import { useContext, useRef } from "react";
import { ReadingContext } from "./readingContext";
import Icon from "./Icon";
import { feedbackFor } from "../clarification";
import EvidencePanel from "./EvidencePanel";

function actions(task) {
  const unsure = task.has_alternative ? "记不清了，换个线索" : task.cue ? "还是记不清" : "记不清了";
  return [["unsure", unsure], ["none", "都不是"], ["cancel", "结束"]];
}

function DocumentChoices({ task, choose, disabled }) {
  const { remote, provider } = useContext(ReadingContext);
  const consent = useRef(null);
  return (
    <section className="clarify choose-docs" aria-label="确认文件范围">
      <div className="doc-options">
        {task.options.map(({ option_id: id, label, source }) => (
          <div className="clarify-option" key={id}>
            <button type="button" title={source} disabled={disabled} onClick={() => choose(id, label, consent.current?.checked)}>
              <span aria-hidden="true">{id}</span>{label}<Icon name="right" size={16}/>
            </button>
          </div>
        ))}
      </div>
      <div className="clarify-actions">
        {task.allow_all && <button type="button" className="swap-cue" disabled={disabled}
          onClick={() => choose("all", "这几份都看")}>这几份都看</button>}
        <button type="button" disabled={disabled} onClick={() => choose("none", "都不是")}>都不是</button>
        <button type="button" disabled={disabled} onClick={() => choose("cancel", "结束")}>结束</button>
      </div>
      <p>也可以回复编号，或再说一个你记得的关键词。
        {remote && !task.local_only && !task.private_read && " 确认后，所选文件的原文片段会交给云端模型。"}
      </p>
      {remote && !task.local_only && task.private_read && <label className="field-disclosure">
        <input ref={consent} key={provider + task.revision} type="checkbox" disabled={disabled}/>
        <span>允许本次点选后将所选文件的相关原文交给云端模型</span>
      </label>}
    </section>
  );
}

export default function ClarificationCard({ task, disabled, onSelect }) {
  function choose(id, text, allowFields = false) {
    onSelect(text, feedbackFor(task, id), allowFields);
  }
  if (task.kind === "documents") return <DocumentChoices task={task} choose={choose} disabled={disabled}/>;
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
