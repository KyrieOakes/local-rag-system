import Icon from "../components/Icon";
import { count, pct, points, strategies } from "./report";

function Scoreboard({ result, inspect }) {
  const { success, ambiguous, refusal, latency } = result;
  return (
    <section className="ev-card ev-score" aria-label="E+ 最终策略结果">
      <div className="ev-lead">
        <svg viewBox="0 0 56 56" aria-hidden="true">
          <circle cx="28" cy="28" r="24"/>
          <circle cx="28" cy="28" r="24" pathLength="100" strokeDasharray={`${success.percent ?? 0} 100`}/>
        </svg>
        <div><span>可答题通过率 · E+</span>
          <div className="ev-figure">{pct(success)}<small>{count(success)} 题</small></div>
        </div>
      </div>
      <button onClick={() => inspect("ambiguous")}>
        <span>歧义题通过 <Icon name="right" size={13}/></span>
        <strong>{count(ambiguous)}</strong><small>脚本模拟反馈</small>
      </button>
      <button onClick={() => inspect("absent")}>
        <span>正确拒答 <Icon name="right" size={13}/></span>
        <strong>{count(refusal)}</strong><small>无答案题单独计分</small>
      </button>
      <div>
        <span>完成耗时 P95</span>
        <strong>{latency[1]} <small>秒</small></strong><small>中位数 {latency[0]} 秒</small>
      </div>
    </section>
  );
}

function Comparison({ group, arm, setArm, inspect }) {
  const index = group.arms.findIndex(item => item.key === arm);
  const current = group.arms[index];
  const { gained, lost, success, projectAmbiguousGains } = current;
  const base = group.arms[index - 1];
  const diff = base && points(current);
  const changes = (gained || 0) + (lost || 0);
  return (
    <section className="ev-card ev-experiment">
      <div className="ev-chart">
        <h2>哪一步提升了通过率？</h2>
        <p>点选策略，对比同一批题的前后结果。</p>
        <div role="group" aria-label="选择实验策略" className="ev-bars">
          {group.arms.map(({ key, success }) =>
            <button key={key} aria-pressed={key === arm} data-base={key === base?.key}
              onClick={() => setArm(key)}>
              <b>{key}</b><span>{strategies[key][0]}</span>
              <span className="ev-track"><i style={{ width: pct(success) }}/></span>
              <span>{count(success)}</span><strong>{pct(success)}</strong>
            </button>)}
        </div>
      </div>
      <div className="ev-insight" aria-live="polite">
        <span className="ev-comparison-label">{base ? base.key + " → " + arm : "A · 起点"}<i/>{strategies[arm][0]}</span>
        <h3>{base ? <>{pct(base.success)} <span>→</span> {pct(success)}</> : pct(success)}</h3>
        {base && <div className="ev-diff">
          <strong>{diff === 0 ? "通过率持平" : (diff > 0 ? "+" : "") + diff + " 个百分点"}</strong>
          <span>新增通过 {gained} 题 · 退步 {lost} 题</span>
        </div>}
        <p>{strategies[arm][1]}{gained > 0 && gained === projectAmbiguousGains &&
          `新增通过的 ${gained} 题均为模拟歧义题。`}</p>
        <small className="ev-cost">完成耗时中位数 {base && <>{base.latency[0]} → </>}{current.latency[0]} 秒</small>
        <button className="ev-action" onClick={() => inspect(changes ? "changed" : "all", arm, !!base)}>
          {changes ? `复盘 ${changes} 道变化题` : "查看逐题结果"}<Icon name="right" size={15}/>
        </button>
      </div>
    </section>
  );
}

export default function Overview({ group, arm, setArm, inspect, onMethod }) {
  const final = group.arms.at(-1);
  const { details, sources } = group;
  const missed = group.count - final.success.n - final.refusal.n;
  const diagnostics = [
    ["候选命中", details.recall, "前三组含目标的题数"],
    ["事实覆盖", details.fact_coverage, "回答提到的标注事实数"],
    ["引文支持", details.citations, "对上标注的引文条数"],
    ["段落与引用匹配", details.statement_binding, "事实与证据一致的回答单元数"],
  ];
  return (
    <div className="ev-stack">
      <Scoreboard result={final} inspect={inspect}/>
      <Comparison group={group} arm={arm} setArm={setArm} inspect={inspect}/>
      <section className="ev-card ev-diagnostics">
        <div className="ev-line">
          <h2>找到原文，回答就对了吗？</h2>
          {missed > 0 ? <button className="ev-link" onClick={() => inspect("failed")}>
            查看 {missed} 道未通过题<Icon name="right" size={15}/>
          </button> : <button className="ev-link" onClick={() => inspect("all")}>
            本组全部通过 · 查看记录<Icon name="right" size={15}/></button>}
        </div>
        <p>按 E+ 分别核对题目、事实、引文和回答单元，整题通过要求同时满足条件。</p>
        <div className="ev-metrics">
          {diagnostics.map(([label, stat, tip]) =>
            <div key={label}><span>{label}</span><b>{count(stat)}</b><small>{tip}</small></div>)}
        </div>
        <div className="ev-explain">
          <p>可答题中，真实会议通过 {count(sources.meeting.success)}，模拟项目通过 {count(sources.project.success)}。
            {details.fallback > 0 && <>有 <button onClick={() => inspect("fallback")}>{details.fallback} 题回退到原文</button>，也按同一标准评分。</>}</p>
          <button className="ev-link" onClick={onMethod}>怎么判分<Icon name="right" size={14}/></button>
        </div>
      </section>
      <p className="ev-footnote">本次共 {group.count} 题，含 {sources.meeting.count} 道真实会议题和 {sources.project.count} 道模拟项目题。反馈由脚本提供，耗时不含等人回复的时间。结果只代表本次样本。</p>
    </div>
  );
}
