import { useRef, useState } from "react";
import Icon from "../components/Icon";
import { modelLabel } from "../presentation";
import snapshot from "./snapshot.json";
import Overview from "./Overview";
import Review from "./Review";
import Method from "./Method";
import "./evaluation.css";
import Acceptance from "./Acceptance.jsx";

const views = { overview: "概览", review: "逐题复盘", method: "评测方法", acceptance: "V2 验收" };
const datasets = { test: "保留集", dev: "开发集" };
const model = modelLabel({ provider: "local", model: snapshot.settings.llm_model });

export default function EvaluationPage({ sideButton, themeButton, onBack }) {
  const [split, setSplit] = useState("test");
  const [view, setView] = useState(import.meta.env.VITE_WORKSPACE_DEMO === "true" ? "acceptance" : "overview");
  const [arm, setArm] = useState("D");
  const [review, setReview] = useState({});
  const scroll = useRef(null);
  const group = snapshot.splits[split];

  function show(name, options = {}) {
    if (name === "review") setReview(options);
    setView(name);
    scroll.current.scrollTop = 0;
  }

  function inspect(filter, key = "E+", compare = false) {
    show("review", { filter, key, compare });
  }

  return (
    <>
      <header className="topbar">
        {sideButton}
        <div role="group" aria-label="评估视图" className="ev-segment ev-nav">
          {Object.entries(views).map(([name, label]) =>
            <button key={name} aria-pressed={name === view} onClick={() => show(name)}>{label}</button>)}
        </div>
        <div className="ev-tools">
          {themeButton}
          <button className="back-chat" aria-label="返回对话" onClick={onBack}>
            <Icon name="left" size={15}/><span>返回对话</span>
          </button>
        </div>
      </header>
      <div className="ev-scroll" ref={scroll}>
        <div className={"ev-content ev-" + view}>
          {view === "acceptance" ? <Acceptance onBack={() => show("overview")}/> : <>
          <div className="ev-heading">
            <div>
              <h1>{view === "overview" ? "模糊回忆评估" : views[view]}</h1>
              <p>历史问答实验<span>·</span>{model}<span>·</span>{snapshot.date.replaceAll("-", ".")}</p>
            </div>
            <div className="ev-segment" role="group" aria-label="评测数据集">
              {Object.entries(datasets).map(([id, name]) =>
                <button key={id} aria-pressed={id === split} onClick={() => {
                  if (id !== split) {
                    setSplit(id);
                    setReview({});
                  }
                }}>{name} <span>{snapshot.splits[id].count} 题</span></button>)}
            </div>
          </div>
          {view === "overview" && <Overview group={group} arm={arm} setArm={setArm}
            inspect={inspect} onMethod={() => show("method")}/>}
          {view === "review" && <Review key={split} snapshot={snapshot} split={split}
            initial={review} onBack={() => show("overview")} />}
          {view === "method" && <Method snapshot={snapshot} group={group} inspect={inspect}/>}
          </>}
        </div>
      </div>
    </>
  );
}
