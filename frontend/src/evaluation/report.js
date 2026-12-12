export const strategies = {
  A: ["向量检索", "按语义找候选，再用统一的证据规则作答。需要追问时，A、B、C 都会停下。"],
  B: ["混合检索", "在语义检索上加入 BM25 关键词检索，用 RRF 合并排名。仍然不能追问。"],
  C: ["加入重排", "对混合召回的候选重新打分。遇到需要澄清的情况，返回证据不足。"],
  D: ["允许追问", "脚本按线索选一项，系统用原候选回答。"],
  E: ["限定范围重查", "获得反馈后，只在确认的项目或会议内重新检索，再核对证据。"],
  "E+": ["允许补检", "在 E 的基础上，证据不足时最多再查一次。它最接近当前的在线策略。"],
};

export const kinds = {
  explicit: "明确提问", unique: "线索唯一", ambiguous: "线索有歧义",
  wrong: "记错月份", joint: "跨文档", absent: "无答案",
};

export const sources = { meeting: "真实会议", project: "模拟项目" };
export const actions = {
  ROUTING_MISS: "未进入回忆流程", ANSWER: "回答", CLARIFY: "追问",
  RETRIEVE_MORE: "补检", INSUFFICIENT: "证据不足",
};

export const failures = {
  routing: "没有进入模糊回忆流程，保留在分母中。",
  retrieval: "首轮检索没有找到目标项目或会议。",
  aggregation: "检索到了目标，但聚合后没有进入前三组。",
  no_clarification: "这个策略不能追问，没能确认用户指的是哪一个。",
  invalid_clarification: "追问后仍未锁定正确的目标。",
  invalid_response: "模型输出未通过格式检查。",
  invalid_citation: "模型给出的引文未通过原文校验。",
  unmapped_question: "预设线索无法唯一选中一个选项，脚本停止作答。",
  feedback_parse: "系统未能解析反馈。",
  unsupported_claim: "至少一条引文没对上标注。即使回答里有正确关键词，也不能整题通过。",
  misbound_claim: "对应段落引用了不支持该事实的材料。",
  answer_mismatch: "引用正确，但回答没有肯定地说全标注事实。",
  context_limit: "上下文超出预算。", budget: "追问或补检超出限制。",
  cross_group: "引文混入了其他项目或会议。", generation: "最终回答或证据没有满足完整判定条件。",
};

export const pct = value => value?.percent == null ? "—" : value.percent + "%";
export const count = ({ n, d }) => d ? n + "/" + d : "—";
export const points = ({ gained, lost, success }) => success.d
  ? +(100 * (gained - lost) / success.d).toFixed(1) : null;
export const previous = key => Object.keys(strategies)[Object.keys(strategies).indexOf(key) - 1];

export function selectCases(cases, filter, arm) {
  if (filter === "changed") {
    const before = previous(arm);
    return cases.filter(c => before && c.kind !== "absent" &&
      c.trials[arm].success !== c.trials[before].success);
  }
  if (filter === "failed") return cases.filter(c => !c.trials[arm].success);
  if (filter === "fallback") return cases.filter(c => c.trials[arm].reason === "quote_fallback");
  if (filter === "all") return cases;
  return cases.filter(c => c.kind === filter || c.source === filter);
}

export function matchingReplay(data, snapshot, split) {
  const group = snapshot.splits[split];
  if (data?.run !== snapshot.run || data.split !== split || !Array.isArray(data.cases)
    || data.cases.length !== group.count || new Set(data.cases.map(c => c.id)).size !== group.count) return false;
  const answerable = data.cases.filter(c => c.kind !== "absent");
  const absent = data.cases.filter(c => c.kind === "absent");
  return group.arms.every(({ key, success, refusal }) =>
    answerable.length === success.d && absent.length === refusal.d &&
    data.cases.every(c => typeof c.trials?.[key]?.success === "boolean") &&
    answerable.filter(c => c.trials[key].success).length === success.n &&
    absent.filter(c => c.trials[key].success).length === refusal.n);
}
