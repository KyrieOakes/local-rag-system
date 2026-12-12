import { useState } from "react";
import Icon from "../components/Icon";
import CopyButton from "../components/CopyButton";
import { modelLabel } from "../presentation";
import { byArea, comparison, formatMs, median, steps } from "./acceptanceMetrics.js";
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

function ComparePicks({ pairs }) {
  if (!pairs?.length) return null;
  const columns = comparison(pairs);
  return <section className="ac-pairs">
    <table aria-label="同一模糊问题下的项目选择对照">
      <thead>
        <tr>
          <th scope="col">想找的项目</th>
          {columns.map(col => <th scope="col" key={col.key}>{col.title}
            <span>{col.hits} / {pairs.length}</span></th>)}
        </tr>
      </thead>
      <tbody>
        {pairs.map(row => <tr key={row.case}>
          <th scope="row">{row.target}</th>
          {columns.map(({ key }) => {
            const hit = row[key] === row.target;
            return <td key={key}><span data-hit={hit} aria-label={hit ? "选对" : "未选对"}>
              <Icon name={hit ? "check" : "close"} size={14}/></span>{row[key] || "未选择"}</td>;
          })}
        </tr>)}
      </tbody>
    </table>
    <small>每行共用一次初始检索，比较首位候选和脚本按线索点选的项目。只统计是否选对项目。</small>
  </section>;
}

function Checks({ area }) {
  return <div className="ac-list" aria-live="polite">
    <h2>{steps[area.name][0]}</h2>
    <p>{steps[area.name][2]}</p>
    {area.name === "recover" && area.rows.some(row => row.type === "task")
      && <ComparePicks pairs={results.pairs}/>}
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
        <p>实测快照<span>·</span><span className="ac-model">{model}</span><span>·</span>{results.date.replaceAll("-", ".")}</p>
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
            <p>一个场景中的所有检查都符合预期才算通过。三次回忆使用相同提问，其中两次按备用线索模拟点击，另一次继续表示记不清。
              有些检查只读本地原文，不需要模型。小样本不能代表真实员工的找回率。</p></div>
          <button className="ev-link" onClick={onBack}>看历史问答实验<Icon name="right" size={15}/></button>
        </div>
        <details>
          <summary>复跑方式与限制<Icon name="down" size={14}/></summary>
          <p>在项目根目录激活 localrag 环境，使用当前模型配置和独立测试索引。运行会产生模型请求。
            {results.provider === "cloud" && "当前命令允许将虚构示例发送给已配置的云端模型。"}</p>
          <div className="ac-command"><code>{command}</code><CopyButton label="复制验收命令" text={command}/></div>
          <p>项目选择对照沿用每个任务第一次检索的候选顺序。脚本只用第二次展示的文字和预设关键词做选择。
            两列采用相同的排序结果，第一列直接取首位。两次任务的目标各不相同，未选定计作未命中。没有单独请求模型生成基线答案。</p>
          <p>计时使用进程内测试客户端，包含模型和检索等待，排除建库、人工思考和浏览器绘制。
            换线索只读取已核验的备用选项，计时不含首轮检索或最后作答。</p>
          <p>应用版本 {results.appTree} · 样本指纹 {results.fixture.slice(0, 12)} · 混合检索</p>
        </details>
      </div>
    </div>
  </>;
}
