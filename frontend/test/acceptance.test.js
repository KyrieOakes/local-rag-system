import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { steps, byArea, comparison, median, formatMs } from "../src/evaluation/acceptanceMetrics.js";

const report = JSON.parse(readFileSync(new URL("../src/evaluation/workspace.json", import.meta.url)));

test("验收快照的场景数、环节和检查项一致，失败项也在分母内", () => {
  for (const type of ["total", "boundary", "task"]) {
    const areas = byArea(report.cases, type);
    assert.deepEqual(report.summary[type], [areas.reduce((n, a) => n + a.passed, 0),
      areas.reduce((n, a) => n + a.count, 0)]);
  }
  assert.deepEqual(Object.keys(report.summary.areas), Object.keys(steps));
  assert.equal(new Set(report.cases.map(c => c.id)).size, report.cases.length);
  for (const c of report.cases) {
    assert.equal(c.passed, !!c.checks.length && c.checks.every(t => t.ok));
    assert.ok(c.milliseconds >= 0 && steps[c.area]);
  }
});

test("计时明确区分未测、取整到零和真实耗时", () => {
  assert.equal(median([3, 10, 1]), 3);
  assert.equal(median([5, 6]), 5.5);
  assert.equal(formatMs(median([])), "暂无");
  assert.equal(formatMs(0), "< 1 ms");
  assert.equal(formatMs(1500), "1.5 秒");
});

test("首位和线索选择共享相同分母，缺失时计为未命中", () => {
  const pairs = [{ target: "甲", first: "甲", picked: "甲" },
    { target: "乙", first: "甲", picked: "乙" }, { target: "丙", first: null, picked: null }];
  assert.deepEqual(comparison(pairs).map(col => col.hits), [1, 2]);
  assert.equal(report.pairs.length, 2);
  for (const col of comparison(report.pairs)) {
    assert.equal(col.hits, report.pairs.filter(p => p.target === p[col.key]).length);
  }
});
