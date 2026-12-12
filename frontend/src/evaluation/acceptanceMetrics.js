export const steps = {
  find: ["资料整理", "layers", "资料放进来后，能不能看出哪些文件说的是同一件事？"],
  recover: ["模糊找回", "spark", "两个项目都做过银行接口。用户记起不同的细节，能否找回不同项目？"],
  timeline: ["决策时间线", "timeline", "能否分清当时讨论了什么、什么时候记录和什么时候计划上线？"],
  review: ["冲突核对", "info", "两份文件各有说法时，有没有保留不确定性和两份出处？"],
  read: ["文档问答", "book", "只问一份资料时，能否逐条核对，又不借用其他项目的答案？"],
  brief: ["工作简报", "write", "把记录写成工作材料时，过期信息、个人选择和待办有没有被混用？"],
};

export function formatMs(n) {
  if (!Number.isFinite(n)) return "暂无";
  return n < 1 ? "< 1 ms" : n < 1000 ? n + " ms" : (n / 1000).toFixed(1) + " 秒";
}

export function median(ms) {
  if (!ms.length) return null;
  const sorted = [...ms].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle] + sorted[middle - 1]) / 2;
}

export function byArea(cases, focus) {
  return Object.keys(steps).map(name => {
    const rows = cases.filter(c => c.area === name && (focus === "total" || c.type === focus));
    return { name, rows, count: rows.length, passed: rows.filter(c => c.passed).length };
  }).filter(step => step.count);
}

// Both strategies use the same first retrieval for each goal. Missing
// decisions count as misses. Never treat project identification as answer quality.
export function comparison(pairs) {
  return ["first", "picked"].map((key, i) => ({
    key, title: i ? "补充线索" : "只取首位",
    hits: pairs.filter(row => row[key] && row.target === row[key]).length,
  }));
}
