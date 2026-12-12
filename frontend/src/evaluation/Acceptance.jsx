import { useState } from "react";
import Icon from "../components/Icon";
import CopyButton from "../components/CopyButton";
import { modelLabel } from "../presentation";
import { byArea, formatMs, median, steps } from "./acceptanceMetrics.js";
import results from "./workspace.json";
import "./acceptance.css";

const filters = {
  total: ["全部场景", "六个环节"],
  task: ["完成任务", "检查实际结果"],
  boundary: ["边界情况", "检查何时应停下"],
};
const model = modelLabel(results);
const command = "python -m evaluation.run_workspace_eval --index" + (results.provider === "cloud" ? " --allow-cloud" : "");
const first = results.cases.find(c => !c.passed)?.area || "recover";

function Checks({ area }) {
  return <div className="ac-list" aria-live="polite">
    <h2>{steps[area.name][0]}</h2>
    <p>{steps[area.name][2]}</p>
    {area.rows.map(row => <details key={row.id} open={!row.passed || area.rows[0] === row} data-pass={row.passed}>
      <summary>
        <span className="ac-tick" aria-label={row.passed ? "通过" : "未通过"}><Icon name={row.passed ? "check" : "info"} size={14}/></span>
        <strong>{row.title}</strong><small>{formatMs(row.milliseconds)}</small><Icon name="down" size={14}/>
      </summary>
      <ul>
        {row.checks.map(check => <li key={check.label} data-pass={check.ok}>
          <Icon name={check.ok ? "check" : "close"} size={15}/>
          <span>{!check.ok && "未通过 · "}{check.label}</span>
        </li>)}
      </ul>
    </details>)}
  </div>;
}

export default function Acceptance({ onBack }) {
  const [filter, setFilter] = useState("total");
  const [selected, setSelected] = useState(first);
  const areas = byArea(results.cases, filter);
  const current = areas.find(a => a.name === selected) || areas[0];
  return <>
    <div className="ev-heading">
      <div>
        <h1>工作台场景验收</h1>
        <p>实测快照<span>·</span>{model}<span>·</span>{results.date.replaceAll("-", ".")}</p>
      </div>
      <div className="ac-dataset"><Icon name="folder" size={17}/>{results.projects} 个虚构项目 · {results.documents} 份资料</div>
    </div>
    <div className="ev-stack">
      <section className="ev-card ev-score ac-scores" aria-label="V2 验收汇总">
        {Object.entries(filters).map(([key, labels]) => {
          const [passed, count] = results.summary[key];
          return <button key={key} aria-pressed={key === filter} onClick={() => setFilter(key)}>
            <span>{labels[0]}<Icon name="right" size={14}/></span>
            <strong>{passed} <small>/ {count}</small></strong>
            <small>{count === passed ? labels[1] : count - passed + " 项未通过"}</small>
          </button>;
        })}
        <div><span>换线索耗时</span>
          <strong>{formatMs(median(results.swapMs))}</strong>
          <small>{results.swapMs.length} 次请求的中位数</small>
        </div>
      </section>
      <section className="ev-card ac-body">
        <div className="ac-side" role="group" aria-label="选择验收环节">
          {areas.map(area => <button key={area.name} aria-pressed={area.name === current.name}
            onClick={() => setSelected(area.name)}>
            <Icon name={steps[area.name][1]} size={17}/><span>{steps[area.name][0]}</span>
            <small data-pass={area.passed === area.count}>{area.passed} / {area.count}</small>
          </button>)}
        </div>
        <Checks key={filter + current.name} area={current}/>
      </section>
      <div className="ev-card ac-method">
        <div className="ev-line">
          <div><h3>结果怎么读？</h3>
            <p>一个场景里的检查全部满足才算通过。脚本用预设线索模拟点击，三次回忆任务使用同一道起始问题。
              这组结果用于检查流程，小样本不能代表真实员工的找回率。</p></div>
          <button className="ev-link" onClick={onBack}>看历史问答实验<Icon name="right" size={15}/></button>
        </div>
        <details>
          <summary>复跑方式与限制<Icon name="down" size={14}/></summary>
          <p>在项目根目录激活 localrag 环境，使用当前模型配置和独立测试索引。运行会产生模型请求。
            {results.provider === "cloud" && "当前命令允许将虚构示例发送给已配置的云端模型。"}</p>
          <div className="ac-command"><code>{command}</code><CopyButton label="复制验收命令" text={command}/></div>
          <p>计时使用进程内测试客户端，包含模型和检索等待，排除建库、人工思考和浏览器绘制。
            换线索只读取已核验的备用选项，计时不含首轮检索或最后作答。</p>
          <p>应用版本 {results.appTree} · 样本指纹 {results.fixture.slice(0, 12)} · 混合检索</p>
        </details>
      </div>
    </div>
  </>;
}
