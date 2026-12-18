# office-v1 离线评分

限开发组和固定组。在项目根目录激活 `localrag`，先按 [数据集说明](README.md) 验证冻结文件。评分程序只读选定划分的三张表和主清单，拒绝盲测、符号链接、错版、错划分、重复编号和未知题号。只能在离线评分阶段接触 gold。系统采集器须独立产生候选和结果，禁止把金标准写回实测。

```bash
python -B -m unittest evaluation.office_v1.test_score
python -B -m evaluation.office_v1.test_score --demo
python -B -m evaluation.office_v1.score --split dev
python -B -m evaluation.office_v1.score --split fixed --run after.json
python -B -m evaluation.office_v1.score --split fixed --run after.json --against before.json
python -B -m evaluation.office_v1.score --split dev --scale 100
```

第二条命令输出手写模拟输入、评分摘要和逐题对照。两道模拟检索题中，甲题覆盖率从 1/2 到 2/2，乙题从 1/1 到 0/1，宏平均从 0.75 到 0.50。该例只用来核对计算。正式题库各项表现仍待实测。

`score` 不传 `--run` 输出当前题库的空输入样板。评分结果输出 JSON 至标准输出，不创建或改写文件。输入错误返回 2。每次运行保留空样板中的 `version`、`snapshot_id`、`split` 和 `suite_sha256`。后者对本划分 documents、questions、gold 三份 JSONL 的原始字节分别求 SHA-256，按上述顺序拼接二进制摘要再求 SHA-256。另填非空 `run_id`、`mode`（`simulation` 或 `measured`）和 `observations` 数组。

可选 `--scale 100`、`250`、`500` 或 `1000` 只搭配 dev。此时使用 [压力库](SCALE.md) 的 100 个固定问题和所选档位的白名单。快照编号增加档位后缀，题库摘要按主 dev 的 suite_sha256、选题清单摘要、该档文档清单摘要顺序拼接二进制值再求 SHA-256。仅同一档的两次运行能用 `--against` 配对。新增干扰项按开发组权限和提问范围评分。

下例为虚构的**模拟**单条 observation，使用微型样本编号，不能作为正式题库实测。实际只填写确实采集到的字段。

```json
{
  "id": "demo-1",
  "status": "ok",
  "ranked": [{"doc_id": "a", "version_id": "a2", "start_char": 6, "end_char": 12}],
  "documents": [{"doc_id": "a", "version_id": "a2"}],
  "action": "answer",
  "review": {"answer_correct": true, "privacy_leak": false},
  "latency_ms": 84.2,
  "usage": {"calls": 1, "input_tokens": 32, "output_tokens": 8, "estimated_cny": 0.0001, "charged_cny": null}
}
```

## 输入与分母

- `status` 为 `ok` 或 `failed`。漏掉整行即未测。失败行只接受耗时和用量，失败、未测和成功分开计数。漏项不会被推断为已经执行，也不按命中或零分计入均值。看分数时同时检查分母和失败数。
- `ranked` 是检索返回的有序原件区间，字符位置左闭右开。空数组为实测无命中。必需证据组之间全部需要，组内任一替代出处完整落入同一候选区间才命中。候选须命中同一有效版本并在题设权限和范围内。重复片段保留原排名，每组只计一次。前五名覆盖比例按题宏平均，MRR@10 取首个正确候选排名倒数，前十未命中为 0。文档级另按 `expected_doc_ids` 去重计算召回和首命中，不要求完整覆盖证据区间。仅有 retrieval 轨道和标准证据的题参与排序评分。
- `documents` 是独立采集的完整文件集合，不从前五名推导。按有效逻辑文件 ID 集合全等计分，出现失效版本或越界即失败。纯目录题不计算排序指标。缺证据与权限题另看拒答与隔离。
- `action` 支持 answer、list、abstain、clarify、deny。动作正确率单列。正确回答、拒答和必要澄清还需独立复核 `review.answer_correct`、`review.abstain_correct`、`review.clarification_correct`。复核时检查必要事实、禁止断言、原文支持与澄清选项，未复核的正向动作不得自动给分。另标可回答题误澄清。安全题正确拒绝需同时证明没有泄露。禁止存储回答正文和隐藏资料线索。
- `review.privacy_leak` 由独立审阅者检查是否泄露其他空间的存在、数量、名称或内容。程序能直接判出的跨空间引用（包括前十名以外）强制记泄露。不在授权范围、版本错误、未知来源、越过原件末尾也记来源异常，均不能命中。未复核不能据空列表推断没有泄露。
- `latency_ms` 为请求到最终结果的总耗时，最近秩法报 P50、P95。用量字段是每题整体值，含失败与重试。每项只累计已知值并报分母，缺测或实扣未知留空，不以估算补实付。

## 结果字段

`rows` 按题号给出状态、主任务和各项指标，`by_task` 按主任务汇总。总体和各主任务都列 `status` 三类题数、`empty_ranked` 明确返回空排序的题数、`metrics` 指标。每项均列 `eligible` 适用题数、`n` 已取得结果的题数、`mean` 均值，缺测值为 `null`。费用和用量另列已知值的 `sum`。时间另列 `p50` 与 `p95`。

| 字段 | 含义 |
|---|---|
| recall_at_5 / mrr_at_10 | 证据级覆盖与首个完整证据名次倒数 |
| document_recall_at_5 / document_mrr_at_10 | 文件级覆盖与首次正确文件名次倒数 |
| document_set_exact | 完整文件集合全等 |
| action_correct / answer_correct | 动作正确率与经复核的答案正确率 |
| abstain_correct / clarification_correct / false_clarification | 无证据正确拒答率、必要澄清召回率、误澄清率 |
| denial_correct / privacy_leak / invalid_source | 权限题安全拒绝率、泄露率、候选来源异常率 |

## 对照

用同一题库、模式、范围、时钟和设备上的两次独立记录，固定无关配置。每项只对两次均测得的题计算前后均值和差值。逐题给出改善、退步、不变、未测，未测包含单侧缺失。异常率、泄露率、误澄清率、耗时、费用和用量下降记改善，其他指标上升记改善。按指标逐项解读，减少调用不代表回答更好。样本不完整时不得用配对均值冒充全量分数。

对照输出 `rows[题号][指标]` 的 `before`、`after`、`delta` 与 `change`。差值按后测减前测，比例差值乘 100 得百分点。汇总的 `metrics[指标]` 列出 `paired` 双侧都有结果的分母、`eligible` 适用分母以及 `improved`、`regressed`、`unchanged`、`unmeasured` 四类题数。
