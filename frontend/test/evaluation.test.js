import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { count, matchingReplay, pct, points, previous, selectCases, strategies } from "../src/evaluation/report.js";

const snapshot = JSON.parse(readFileSync(new URL("../src/evaluation/snapshot.json", import.meta.url)));
const cases = [
  { id: 1, kind: "ambiguous", source: "project", trials: { C: { success: false }, D: { success: true } } },
  { id: 2, kind: "unique", source: "meeting", trials: { C: { success: true }, D: { success: false, reason: "quote_fallback" } } },
  { id: 3, kind: "absent", source: "project", trials: { C: { success: true }, D: { success: false } } },
];

test("没有分母时不显示虚假的零分，百分点取自配对净变化", () => {
  assert.equal(count({ n: 0, d: 0 }), "—");
  assert.equal(pct({ percent: null }), "—");
  assert.equal(pct({ percent: 0 }), "0%");
  assert.equal(points({ gained: 1, lost: 2, success: { d: 3 } }), -33.3);
  assert.equal(points({ gained: 0, lost: 0, success: { d: 0 } }), null);
});

test("变化题包含进步和退步，排除无答案题", () => {
  assert.deepEqual(selectCases(cases, "changed", "D"), cases.slice(0, 2));
  assert.deepEqual(selectCases(cases, "changed", "A"), []);
  assert.equal(previous("E+"), "E");
  assert.equal(previous("A"), undefined);
});

test("复盘可按题型、来源、回退和未通过筛选", () => {
  assert.deepEqual(selectCases(cases, "meeting"), [cases[1]]);
  assert.deepEqual(selectCases(cases, "absent"), [cases[2]]);
  assert.deepEqual(selectCases(cases, "failed", "D"), cases.slice(1));
  assert.deepEqual(selectCases(cases, "fallback", "D"), [cases[1]]);
  assert.deepEqual(selectCases(cases, "all"), cases);
});

test("逐题记录必须与批次、分组、样本量和两种通过数匹配", () => {
  const spec = { run: "v", splits: { test: { count: 3, arms: [
    { key: "C", success: { n: 1, d: 2 }, refusal: { n: 1, d: 1 } },
    { key: "D", success: { n: 1, d: 2 }, refusal: { n: 0, d: 1 } },
  ] } } };
  const valid = { run: "v", split: "test", cases };
  assert.ok(matchingReplay(valid, spec, "test"));
  for (const invalid of [
    { run: "other" }, { split: "dev" }, { cases: cases.slice(1) },
    { cases: [cases[0], cases[0], cases[2]] },
    { cases: [...cases.slice(0, 2), { ...cases[2], trials: cases[1].trials, kind: "unique" }] },
    { cases: [cases[0], { ...cases[1], trials: {} }, cases[2]] },
  ]) assert.equal(matchingReplay({ ...valid, ...invalid }, spec, "test"), false);
});

test("公开快照仅含汇总，六组分母与题型、来源和相邻策略净变化一致", () => {
  assert.equal(snapshot.metric, "answer-v2");
  assert.deepEqual(Object.keys(snapshot.splits).sort(), ["dev", "test"]);
  assert.doesNotMatch(JSON.stringify(snapshot), /"(?:question|answer|quote|refs|cases|case_id|api_key|labels|trials)":/);
  for (const group of Object.values(snapshot.splits)) {
    assert.match(group.replayKey, /^[a-f0-9]{64}$/);
    assert.deepEqual(group.arms.map(a => a.key), Object.keys(strategies));
    const sum = (dict, fn) => Object.values(dict).reduce((v, item) => v + fn(item), 0);
    assert.equal(sum(group.kinds, x => x.d), group.count);
    assert.equal(sum(group.sources, x => x.count), group.count);
    const final = group.arms.at(-1);
    assert.equal(sum(group.sources, x => x.success.n), final.success.n);
    assert.equal(sum(group.kinds, x => x.n), final.success.n + final.refusal.n);
    for (const [index, entry] of group.arms.entries()) {
      assert.equal(entry.success.d + entry.refusal.d, group.count);
      assert.equal(entry.refusal.d, group.kinds.absent.d);
      if (index) {
        assert.equal(entry.gained - entry.lost, entry.success.n - group.arms[index - 1].success.n);
        assert.ok(entry.projectAmbiguousGains <= entry.gained);
      }
    }
  }
});
