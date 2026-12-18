# 评估 · 先区分实验口径

以下命令从仓库根目录在 `localrag` 中执行。数据准备、环境变量和完整命令见[评估手册](README.md)。改指标先用 `tests/` 的离线用例，不必为验证计分逻辑重建索引。

## 数据隔离

| 任务 | 专用集合 | 限制 |
| --- | --- | --- |
| VCSum 检索和候选聚合 | `memory_zh_v1` | 仅导入 `data/processed/vcsum/v1/corpus`，保留 hybrid 结构 |
| 多轮回忆 | `memory_eval_zh_dev_v1`、`memory_eval_zh_test_v1` | 分开开发集和保留集，`--projects` 演示只用开发集 |
| V2 工作台 | `workspace_zh_v2` 用于演示，`workspace_checks_zh_v2` 用于验收 | 验收只含 `examples/workspace/` 的八份虚构材料 |

- VCSum 用 `python scripts/prepare_vcsum.py` 准备，`python -m scripts.verify_vcsum` 校验。保留 `vcsum-<id>/transcript.md`、会议分组和从 0 开始的发言编号。不要把原始数据、参考标注、报告或同级目录一起导入。
- 原始样本、会话、逐例得分、引文和模型审阅留在被忽略的本地目录。回忆试验放在 `data/processed/vcsum/recovery/`。禁止将私有回放、提示词或原文打包进前端或版本库。

## 什么结果可比较

- `run_retrieval_eval.py` 使用生产检索器。`retrieval_metrics/` 以证据标签计算 Recall、Precision、MRR 和 NDCG，保留原排名，未匹配的金标仍在分母。上下文质量按块统计。主指标只看前 K 条。
- 比较 `retrieval-eval-v1` 报告时核对 `metric_semantics_version=evidence-label-v2`、数据哈希、Git 状态、索引结构、BM25、融合和预取配置。缺少当前指标版本的历史成绩不可当作当前证据。Notebook 的 DEMO 禁用精排，LIVE 区分尝试、实际执行与回退。可选依赖在 `requirements-eval.txt`，不进后端镜像。
- `run_recovery_eval.py` 成对运行 A–E 和 E+，`--production-only` 仅跑 E+。`python -m evaluation.recovery_metrics` 对完整试验生成 `metrics-v2.json`，分别核对事实覆盖和逐句引用。`review_recovery_answers` 是独立的本地模型审阅。遵守[冻结实验限制](../docs/memory-recovery-evaluation.md)和[正文评估口径](../docs/grounded-answer-evaluation.md)。
- `run_workspace_eval.py` 的 schema 2 保留未选中的案例，区分项目选择、普通问题、追问一致性和边界检查。简报核对正文与引用，不把哈希当作事实。工作台结果与会议实验分开展示。

## 生成和展示汇总

- 会议评估页用 `python -m evaluation.build_showcase --run NAME --date YYYY-MM-DD`。只接受两个非冻结、六组齐全的分集，核对登记表、清单、重算分数及 `metrics-v2.json`。只提交生成的 `frontend/src/evaluation/snapshot.json`。
- 工作台验收用 `python -m evaluation.run_workspace_eval --index` 写专用索引。仅在明确允许外发虚构资料时加 `--allow-cloud`，仅在需要更新受版本控制的 `frontend/src/evaluation/workspace.json` 时加 `--publish`。
- `GET /evaluation/replays/{key}` 仅从本地回忆目录读取，校验大小和摘要。默认限回环访问，配置 `APP_API_KEY` 后须经过中间件鉴权。相关回归见 `tests/test_evaluation_showcase.py`、`tests/test_recovery_metrics.py`、`tests/test_workspace_eval.py` 和 `frontend/test/evaluation.test.js`。
