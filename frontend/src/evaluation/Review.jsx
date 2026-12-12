import { useEffect, useState } from "react";
import { evaluationReplay } from "../api";
import { documentTitle } from "../presentation";
import Icon from "../components/Icon";
import { actions, failures, kinds, matchingReplay, previous, selectCases, sources, strategies } from "./report";

function Evidence({ item }) {
  const marked = item.matches.length > 0;
  const fact = item.matches[0];
  const index = marked ? item.quote.indexOf(fact) : -1;
  return (
    <div className="ev-evidence" data-matched={marked}>
      <div>
        <span>{documentTitle(item.source, { compact: true })}
          {item.utterance != null && " · 发言 " + item.utterance}
          {item.claim_index != null && " · 第 " + (item.claim_index + 1) + " 段"}
        </span>
        <b>{marked ? "匹配标注" : "未匹配标注"}</b>
      </div>
      <blockquote>{index < 0 ? item.quote : <>
        {item.quote.slice(0, index)}<mark>{fact}</mark>{item.quote.slice(index + fact.length)}
      </>}</blockquote>
    </div>
  );
}

function Trial({ item, arm }) {
  const result = item.trials[arm];
  const answered = result.actions.at(-1) === "ANSWER";
  return (
    <article className="ev-card ev-trial" aria-label={arm + " " + strategies[arm][0]}>
      <div className="ev-line">
        <h3><span>{arm}</span>{strategies[arm][0]}</h3>
        <b className="ev-state" data-pass={result.success}>{result.success ? "通过" : "未通过"}</b>
      </div>
      <p className="ev-path">
        {result.actions.map(key => actions[key] || key).join(" → ")} · {result.seconds} 秒
        {result.reason === "quote_fallback" && " · 回退到原文"}
        {result.reason === "grounded_answer" && " · 生成短答"}
      </p>
      <div className="ev-reading">
        <div>
          {result.turns.map(({ labels, reply }, i) =>
            <div className="ev-turn" key={i}>
              <p>追问选项 <span>模拟回复 · <strong>{reply || "没有唯一匹配"}</strong></span></p>
              <ol>{labels.map((s, index) =>
                <li key={index} data-chosen={reply && reply === ["第一个", "第二个", "第三个"][index]}>
                  {index + 1}. {s}
                </li>)}</ol>
            </div>)}
          <div className="ev-answer">
            <span>当时的回答</span>
            <p>{result.answer || "这一轮没有生成回答。"}</p>
          </div>
          {!result.success && <p className="ev-reason">{failures[result.failure] || "未满足评分条件。"}</p>}
          {item.kind !== "absent" && <div className="ev-checks">
            {[[result.hit, "候选命中"], [result.correct, "事实说全"], [result.evidence, "证据合格"],
              [result.linked, "段落对应"]].map(([ok, label]) =>
              <span key={label} data-ok={ok}>
                <Icon name={ok ? "check" : "close"} size={14}/>{label}
                <span className="ev-sr">{ok ? "通过" : "未通过"}</span>
              </span>)}
          </div>}
        </div>
        <div>
          {result.refs.map((ref, i) => <Evidence key={i} item={ref}/>)}
          {!result.refs.length && <p className="ev-no-ref">{answered ? "回答未附引用" : "本轮没有引用原文"}</p>}
        </div>
      </div>
    </article>
  );
}

function Browser({ cases, initial }) {
  const [filter, setFilter] = useState(initial.filter || "all");
  const [arm, setArm] = useState(initial.key || "E+");
  const [compare, setCompare] = useState(!!initial.compare);
  const [index, setIndex] = useState(0);
  const pair = initial.filter === "changed" ? initial.key : "D";
  const quick = {
    all: "全部", changed: previous(pair) + " → " + pair + " 变化",
    failed: "E+ 未通过", absent: "无答案",
  };
  const groups = { ...quick, ...sources, ...kinds, fallback: "E+ 回退到原文" };
  const matching = key => selectCases(cases, key, key === "changed" ? pair : "E+");
  const list = matching(filter);
  const item = list[index];
  const before = previous(arm);

  function selectFilter(key) {
    setFilter(key);
    setIndex(0);
    setArm(key === "changed" ? pair : "E+");
    setCompare(key === "changed");
  }

  return (
    <>
      <section className="ev-card ev-picker" aria-label="选择评测问题">
        <div className="ev-filters" role="group" aria-label="筛选题目">
          {Object.entries(quick).map(([key, label]) =>
            <button key={key} aria-pressed={key === filter} onClick={() => selectFilter(key)}>
              {label} <span>{matching(key).length}</span>
            </button>)}
          <label className="ev-select">
            {filter in quick ? "更多筛选" : groups[filter] + " " + list.length}<Icon name="down" size={14}/>
            <select aria-label="按来源或题型筛选" value={filter in quick ? "" : filter}
              onChange={e => selectFilter(e.target.value)}>
              <option value="" disabled>按来源或题型筛选</option>
              {Object.entries(groups).filter(([key]) => !(key in quick)).map(([key, label]) =>
                <option value={key} key={key}>{label} · {matching(key).length} 题</option>)}
            </select>
          </label>
        </div>
        {item ? <>
          <div className="ev-choose">
            <label className="ev-select">{item.id} · {index + 1}/{list.length} <Icon name="down" size={15}/>
              <select aria-label="跳至题目" value={index} onChange={e => setIndex(Number(e.target.value))}>
                {list.map((entry, i) => <option value={i} key={entry.id}>{entry.id} {entry.question}</option>)}
              </select>
            </label>
            <span>{sources[item.source]} · {kinds[item.kind]}</span>
            <div>
              <button disabled={!index} aria-label="上一题" onClick={() => setIndex(index - 1)}><Icon name="left" size={17}/></button>
              <button disabled={index === list.length - 1} aria-label="下一题" onClick={() => setIndex(index + 1)}><Icon name="right" size={17}/></button>
            </div>
          </div>
          <div className="ev-question" aria-live="polite">
            <h2>{item.question}</h2>
            <p>标注事实 <strong>{item.facts.length ? item.facts.join(" · ") : "材料中没有答案，应拒答"}</strong></p>
          </div>
        </> : <div className="ev-empty">
          <p>这组没有符合条件的题目。</p>
          <button className="ev-link" onClick={() => selectFilter("all")}>查看全部题目</button>
        </div>}
      </section>
      {item && <>
        <div className="ev-view-tools">
          <div role="group" aria-label="查看策略" className="ev-segment">
            {Object.keys(strategies).map(key =>
              <button key={key} title={strategies[key][0]} aria-pressed={arm === key}
                onClick={() => setArm(key)}>{key}</button>)}
          </div>
          <label><input type="checkbox" checked={compare && !!before} disabled={!before}
            onChange={e => setCompare(e.target.checked)}/>与前一组对比{before && "（" + before + "）"}</label>
        </div>
        <div className={compare && before ? "ev-columns" : "ev-solo"} aria-live="polite">
          {compare && before && <Trial item={item} arm={before}/>}
          <Trial item={item} arm={arm}/>
        </div>
        <p className="ev-footnote">显示本次运行保存的回答和引文。追问回复按相同脚本还原。匹配标注表示该引文能对上事先标记的原文位置，不能据此判断现实世界中的真伪。</p>
      </>}
    </>
  );
}

export default function Review({ snapshot, split, initial, onBack }) {
  const [data, setData] = useState(null);
  const [message, setMessage] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    evaluationReplay(snapshot.splits[split].replayKey, controller.signal).then(payload => {
      if (!matchingReplay(payload, snapshot, split)) throw new Error("mismatch");
      if (!controller.signal.aborted) setData(payload.cases);
    }).catch(error => {
      if (controller.signal.aborted) return;
      const status = error.response?.status;
      if (status === 401 || status === 403) setMessage("请在本机打开，或检查服务的访问密钥。");
      else if (status === 409 || error.message === "mismatch") setMessage("记录与当前报告不匹配，请重新导出本次评估。");
      else setMessage("本机未加载这次逐题记录。请检查后端服务和本地评测文件。");
    });
    return () => controller.abort();
  }, [snapshot, split, attempt]);
  if (!data) return (
    <section className="ev-card ev-empty" role="status">
      <Icon name="book" size={29}/>
      {message ? <>
        <h2>仍可查看汇总和评测方法</h2>
        <p>{message}</p>
        <div><button className="ev-link" onClick={onBack}>返回概览</button>
          <button className="ev-action" onClick={() => { setMessage(""); setAttempt(attempt + 1); }}>重试</button>
        </div>
      </> : "正在读取本机评测记录…"}
    </section>
  );
  return <div className="ev-stack"><Browser cases={data} initial={initial}/></div>;
}
