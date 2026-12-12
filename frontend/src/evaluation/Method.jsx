import Icon from "../components/Icon";
import { count, kinds, sources } from "./report";

const steps = [
  ["标注问题", "目标、事实、原文位置"],
  ["同题对照", "共用路由，跑六种策略"],
  ["模拟反馈", "线索唯一才回序号"],
  ["逐条核验", "回答、引文、对应关系"],
  ["分开计分", "可答题与无答案题"],
];

export default function Method({ snapshot, group, inspect }) {
  const final = group.arms.at(-1);
  const { details, sources: samples } = group;
  const { settings } = snapshot;
  return (
    <div className="ev-stack">
      <section className="ev-card ev-method">
        <h2>一道题是怎么测的？</h2>
        <ol className="ev-flow">
          {steps.map(([title, note], i) =>
            <li key={title}>
              <b>{i + 1}</b><div><strong>{title}</strong><p>{note}</p></div>
            </li>)}
        </ol>
        <div className="ev-fine">
          <strong>最有解释力的是 C → D</strong>
          <p>给两组相同的问题、首轮候选和证据判断。C 遇到需要追问的情况会停下。D 可以追问，脚本只在预设线索唯一匹配时回复“第几个”，再用原候选回答。只有 E 和 E+ 会在确认范围后重查。</p>
        </div>
      </section>
      <div className="ev-columns">
        <section className="ev-card ev-method">
          <h2>这些题从哪里来？</h2>
          <div className="ev-origins">
            {Object.entries(samples).map(([key, data]) =>
              <button key={key} onClick={() => inspect(key)}>
                <span>{sources[key]}<Icon name="right" size={13}/></span>
                <b>{data.count} 题</b><small>可答题通过 {count(data.success)}</small>
              </button>)}
          </div>
          <p>VCSum 中文会议转写提供真实表述。模拟项目用于控制干扰项、记错月份和缺失信息。下表按 E+ 统计，点题型可看记录。</p>
          <div className="ev-kind-list">
            {Object.entries(group.kinds).map(([key, value]) =>
              <button key={key} onClick={() => inspect(key)}>
                <span>{kinds[key]}</span><span>{key === "absent" ? "正确拒答" : "通过"} {count(value)}</span>
                <Icon name="right" size={14}/>
              </button>)}
          </div>
        </section>
        <section className="ev-card ev-method">
          <h2>什么算通过？</h2>
          <dl className="ev-rules">
            <dt>可答题 · {count(final.success)}</dt>
            <dd>最终要回答，肯定地说全标注事实。每条引文都要对上目标组、文件、发言和事实位置。每段话要由对应引文支持。跨文档题至少引用两份文件。</dd>
            <dt>无答案题 · {count(final.refusal)}</dt>
            <dd>明确表示证据不足，不附任何引用。只接受确实没有事实、仅有提议或没有候选等原因。超时、格式或引用出错不算正确拒答。</dd>
            <dt>追问与补检</dt>
            <dd>每题最多追问 2 次，另允许 1 次主动补检。E+ 本次最多追问 {details.max_asks} 次、补检 {details.max_extra} 次。确认范围后的重查另算。</dd>
            <dt>耗时怎么读</dt>
            <dd>将全部 {group.count} 题的完成耗时从小到大排序，第 {Math.ceil(group.count * 0.95)} 个是 P95。计入路由及模型调用，同题复用的调用仍按实测耗时计入，不含用户思考和页面渲染时间。</dd>
          </dl>
        </section>
      </div>
      <section className="ev-card ev-method">
        <h2>这组数字能说明什么？</h2>
        <p>这是一次小样本、同题配对实验。开发集和保留集按项目或会议分开，保留集已用于回归检查。模拟项目有重复模板，歧义题使用脚本反馈，不能推算真实用户的通过率。</p>
        <p>规则核对字面事实、部分否定表达和标注位置，不能判断所有同义表达，也不评价行文是否自然。本组有 {details.paraphrased} 次生成短答、{details.fallback} 次回退到引文。直接引用按一个回答单元检查。即使召回正确，回答或引用仍可能失分。</p>
        <details className="ev-record">
          <summary>系统会不会多问？<Icon name="down" size={16}/></summary>
          <dl>
            <dt>首步动作正确</dt><dd>{count(details.action)} 题。按标注判断第一次应回答、追问、补检还是拒答。</dd>
            <dt>不必要的追问</dt><dd>{count(details.unnecessary)} 题。分母只包括明确、线索唯一和跨文档题。</dd>
            <dt>追问后选对目标</dt><dd>{count(details.clarification)} 题。只看首步发起追问的歧义题，不能代替全部歧义题通过率。</dd>
          </dl>
        </details>
        <details className="ev-record">
          <summary>工程测试和模型评测有什么区别？<Icon name="down" size={16}/></summary>
          <dl>
            <dt>后端测试</dt><dd>替换外部服务，检查追问次数、过期选项、引用错位、拒答、原件读写和异常处理。</dd>
            <dt>前端测试</dt><dd>检查选项与来源展示、流式状态、分母计算、逐题筛选和报告一致性。另用浏览器走实际操作。</dd>
            <dt>这份实测</dt><dd>在本机调用向量模型、Qdrant、重排模型和大模型，按题计分。工程用例通过数不加入本页分母。</dd>
          </dl>
        </details>
        <details className="ev-record">
          <summary>查看运行记录与配置<Icon name="down" size={16}/></summary>
          <dl>
            <dt>运行批次</dt><dd>{snapshot.run} · {snapshot.date}</dd>
            <dt>打分版本</dt><dd>{snapshot.metric}</dd>
            <dt>推理模型</dt><dd>{settings.llm_model} · 输出预算 {settings.evidence_output_tokens} tokens</dd>
            <dt>向量模型</dt><dd>{settings.embedding_model}</dd>
            <dt>召回与重排</dt><dd>{settings.hybrid_fusion.toUpperCase()} · 每路预取 {settings.hybrid_prefetch_top_n} · {settings.reranker_model} · 候选 {settings.reranker_candidate_top_n}</dd>
            <dt>评测代码</dt><dd>{snapshot.code}</dd>
            <dt>数据指纹</dt><dd>{group.dataset}</dd>
          </dl>
        </details>
      </section>
    </div>
  );
}
