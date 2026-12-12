# RAG 检索层评估

这个目录用于评估 RAG 的 Retrieval 层：重点回答一个问题，系统到底有没有把正确、少噪声、少重复的上下文找出来。

当前实现对齐企业里常见的检索评估方式：先建立稳定的 golden dataset，再对每次 chunking / embedding / retriever 策略生成标准化报告。它不是临时拼指标，而是一个可持续比较实验结果的 retrieval evaluation harness。

## 评估范围

本阶段只评估检索层，不评估 LLM 最终答案。

检索层关注：

- 正确参考文档是否被召回。
- 正确文档是否排在前面。
- Top K 上下文里有多少真正有用。
- 是否混入无关、重复、噪声文档。

后续如果要评估答案质量，可以在这个基础上增加 generation 层指标，例如 faithfulness、answer relevance、citation correctness。

## 指标体系

核心检索指标：

- `Recall@K`：正确参考文档是否出现在 top-k 里，衡量“有没有找回来”。
- `Precision@K`：top-k 里有多少是有用内容，衡量“上下文有多干净”。
- `MRR`：第一个正确文档的倒数排名，衡量“正确内容排得靠不靠前”。
- `NDCG@K`：考虑排序位置和分级相关性的检索质量，适合给关键证据更高权重。

上下文质量指标：

- `context_redundancy@K`：top-k 中无关或重复上下文的综合比例。
- `irrelevant_rate@K`：top-k 中未命中标注相关证据的比例。
- `duplicate_rate@K`：top-k 中重复上下文的比例。

这些指标会在报告中分成两组：

```json
{
  "aggregate": {
    "core_metrics": {
      "recall@5": 0.8,
      "precision@5": 0.36,
      "mrr": 0.74,
      "ndcg@5": 0.69
    },
    "context_quality": {
      "context_redundancy@5": 0.44,
      "irrelevant_rate@5": 0.4,
      "duplicate_rate@5": 0.04
    }
  }
}
```

## 目录结构

```text
evaluation/
├── README.md
├── run_retrieval_eval.py
├── results/
│   └── <experiment-name>.json
└── retrieval_metrics/
    ├── evaluator.py
    ├── matching.py
    └── metrics.py
```

## Golden Dataset

本机中文评估集由 `python scripts/prepare_vcsum.py` 生成，需要已下载的 VCSum 原始数据。下面的格式示例使用虚构内容。

检索评估的关键不是写公式，而是建立可复用的标注集。数据集使用 JSONL，每行一个问题：

```json
{"id":"q1","question":"试点项目如何处理超时？","relevant_sources":[{"file_path":"示例/纪要.md","text":"引入排队机制","relevance":2}]}
```

字段说明：

- `id`：评估样本 ID，建议稳定且可读。
- `question`：检索问题。
- `relevant_sources`：人工标注的相关证据列表。
- `file_path`：相关证据所在文件路径，推荐填写。
- `source` / `file_name`：可选，用于匹配上传文件名或展示名。
- `text`：可选的相关文本片段。切换 chunking 策略时，片段匹配比固定 `chunk_index` 更稳定。
- `relevance`：可选的分级相关性分数，默认 `1.0`。用于 `NDCG@K`。

为什么不用固定 `chunk_index` 做唯一标准：chunking 策略变化后，chunk 数量、边界和 index 都会变化。企业评估更常用稳定证据标注，例如 source/document/span/snippet，再映射到当前策略生成的 chunk。

## 运行方式

建议在项目指定的 conda 环境里运行。以后如果需要安装 LangChain/LlamaIndex/Haystack 相关评估包，也应该安装到 `localrag` 环境，而不是全局 Python：

```bash
conda activate localrag
```

运行检索评估：

```bash
python evaluation/run_retrieval_eval.py \
  --dataset data/processed/vcsum/v1/references/retrieval_dev.jsonl --output-dir data/processed/vcsum/results \
  --top-k 5 \
  --retrieval-mode dense \
  --experiment-name recursive-800-120
```

Hybrid collection 建成后，应在同一索引和 golden dataset 上分别运行 dense、BM25 和融合检索：

```bash
python evaluation/run_retrieval_eval.py \
  --dataset data/processed/vcsum/v1/references/retrieval_dev.jsonl --output-dir data/processed/vcsum/results \
  --top-k 5 \
  --retrieval-mode bm25 \
  --experiment-name bm25-only

python evaluation/run_retrieval_eval.py \
  --dataset data/processed/vcsum/v1/references/retrieval_dev.jsonl --output-dir data/processed/vcsum/results \
  --top-k 5 \
  --retrieval-mode hybrid \
  --hybrid-fusion rrf \
  --hybrid-prefetch-top-n 40 \
  --experiment-name dense-bm25-rrf
```

`--retrieval-mode bm25|hybrid` 要求 `.env` 使用 `RETRIEVAL_INDEX_SCHEMA=hybrid` 并指向已经全量重建的 Hybrid collection。报告会记录索引 schema、检索模式、BM25 model/tokenizer/language、fusion 和每路 prefetch 数量，防止把不同策略误当成同一实验。

如果要把 query rewriting 也纳入检索评估：

```bash
python evaluation/run_retrieval_eval.py \
  --dataset data/processed/vcsum/v1/references/retrieval_dev.jsonl --output-dir data/processed/vcsum/results \
  --top-k 5 \
  --experiment-name recursive-800-120-query-processor \
  --use-query-processor
```

报告会写入：

```text
data/processed/vcsum/results/<experiment-name>.json
```

## 如何评估 chunking 策略

每次比较 chunking 策略时，保持变量清晰：

1. 固定同一批原始文档。
2. 固定同一份 golden dataset。
3. 修改 chunking 策略，例如 `chunk_size`、`chunk_overlap`、Markdown header splitter。
4. 清理并重新摄入文档，让 Qdrant collection 只包含当前策略生成的 chunk。
5. 跑 `run_retrieval_eval.py`，保存带策略名的实验报告。
6. 对比不同报告里的 `aggregate.core_metrics` 和 `aggregate.context_quality`。

示例实验命名：

```text
recursive-800-120
recursive-1000-150
markdown-header-recursive-800-120
```

推荐判断方式：

- `Recall@K` 高但 `Precision@K` 低：能找回来，但上下文噪声偏多。
- `Precision@K` 高但 `Recall@K` 低：上下文干净，但漏召回风险大。
- `MRR` 低：正确证据排得靠后，容易被 LLM 忽略。
- `context_redundancy@K` 高：top-k 里无关或重复内容太多，可能浪费上下文窗口。
- `NDCG@K` 高：高价值证据排得靠前，排序质量更好。

## 和常用企业工具的关系

业界常见选择包括：

- LangChain Evaluators
- LlamaIndex Evals
- Haystack Eval

这些工具适合接入更大的评估平台、trace 系统或完整 RAG pipeline。当前项目先保留轻量但标准化的本地评估 harness，原因是：

- 不强制引入额外依赖，当前代码可以直接在本项目测试。
- 输出 JSON 报告结构稳定，后续可以接 CI、dashboard 或实验追踪。
- golden dataset schema 与主流框架理念一致，后续迁移到 LangChain/LlamaIndex/Haystack 时，不需要推倒重来。

如果后续决定引入第三方 eval 包，请安装到 conda `localrag` 环境，例如：

```bash
conda activate localrag
pip install <eval-package>
```

BM25 使用 Qdrant 自带的 `qdrant/bm25` 文本推理和 sparse IDF modifier，没有新增 Python 下载依赖。摄取和查询都使用 `app/rag/bm25.py` 中的同一份 multilingual 配置。

## 当前边界

这个模块负责离线检索评估，不负责自动切换 chunking 策略，也不负责自动重建或切换 Qdrant collection。旧 dense collection 到 Hybrid collection 的迁移仍由运维配置和现有 ingestion 流程负责。

## VCSum

[上游数据与引用](https://github.com/hahahawu/VCSum) · [开发计划](../docs/memory-recovery-mvp.md)。将上游仓库的 ZIP 或解压内容放到 data/raw/vcsum/，保留 LICENSE。转换器支持直接包含 vcsum_data 子目录，也支持 VCSum-main/vcsum_data。不要把原始目录作为摄入根目录。以下命令从仓库根目录执行。

```bash
conda activate localrag
export QDRANT_URL=http://127.0.0.1:6333 QDRANT_COLLECTION=memory_zh_v1
export EMBEDDING_BASE_URL=http://127.0.0.1:1234/v1
export EMBEDDING_MODEL=text-embedding-qwen3-embedding-4b
export RETRIEVAL_INDEX_SCHEMA=hybrid RETRIEVAL_MODE=dense
export CHUNK_SIZE=256 CHUNK_OVERLAP=50
export BM25_TOKENIZER=multilingual BM25_LANGUAGE=none
export NO_PROXY=127.0.0.1,localhost
python scripts/prepare_vcsum.py --smoke
python -m scripts.verify_vcsum --root data/processed/vcsum/smoke
python scripts/prepare_vcsum.py
python -m scripts.verify_vcsum
```

前两次校验无需模型。审核 v1/audit.json 的警告与样本数量。每场以原始发言顺序渲染一份转写，发言编号从 0 开始，manifest.jsonl 中的 start/end 为 Unicode 字符半开区间。分组 ID 取 vcsum:加上游会议 ID。参考标签由人工在原始发言中选取位置，按原文哈希锁定。近重复检查按长句集合重合度筛查，不能排除语义近似。转换发布前在临时目录构建，已存在的版本只能复核，改动后另选 --output 和独立集合。脚本从仓库根目录运行，输出目录需位于仓库内。

确认完整发布目录可用、目标集合没有其他资料，且本机模型和 Qdrant 正常后再执行。仅使用原文，禁止扫描同级 references 或 results。CLI 对同一目录的缺失文件做删除对账。

```bash
python ingest.py --input_dir data/processed/vcsum/v1/corpus --collection_name memory_zh_v1 --batch_size 32
python -m scripts.verify_vcsum --live
for mode in dense bm25 hybrid; do
  python evaluation/run_retrieval_eval.py \
    --dataset data/processed/vcsum/v1/references/retrieval_dev.jsonl --output-dir data/processed/vcsum/results \
    --retrieval-mode "$mode" --hybrid-fusion rrf --hybrid-prefetch-top-n 40 \
    --top-k 5 \
    --experiment-name "zh-v1-$mode-dev"
done
```

实时检查会逐条比较索引块、所属会议、发言序号和已激活版本，另用两场会议检查三种检索的分组限定。只在专用集合上运行。逐题报告含原文预览，保持本地存放。评估命令未启用改写和精排，服务配置可以独立开启这两项。

### 2026-12-12 中文开发基线

开发集 22 场，2,857 块，Qwen3 Embedding 4B，2,560 维。每个问题标注一条最小证据，10 题涉及 9 场会议。每个正确片段最多计一次，因此 Precision@5 的上限为 0.2。指标是单轮证据检索表现，不能推算多轮成功率。

| 方法 | Top 5 命中 | Recall@5 | Precision@5 | MRR | NDCG@5 |
|---|---:|---:|---:|---:|---:|
| Dense | 9/10 | 0.90 | 0.18 | 0.7533 | 0.7887 |
| BM25 | 10/10 | 1.00 | 0.20 | 0.8250 | 0.8693 |
| Hybrid RRF | 9/10 | 0.90 | 0.18 | 0.8333 | 0.8500 |

zh06 的正确证据为会议 69 第 1 号块。Dense 前五均来自正确会议，Hybrid 首位也来自该会议，但都没覆盖这条证据。BM25 在第 4 位找回。阶段 2 应分别统计候选会议和证据片段的召回。10 题不足以确定线上最优检索器，保留测试集 26 场未进入该索引。

## Phase 2

使用同一组 VCSum 开发集事实的 10 个模糊问法，先运行本机路由，再分别评估检索、精排和聚合。入口为 evaluation/run_candidate_eval.py。原始标注只参与事后比对。运行前检查 memory_zh_v1、Splash、LM Studio 和离线精排权重。仅在自有本地模型环境运行。以下命令在仓库根目录执行，输出含调试线索，保持本地存放。

```bash
conda activate localrag
export QDRANT_COLLECTION=memory_zh_v1 RETRIEVAL_INDEX_SCHEMA=hybrid RETRIEVAL_MODE=hybrid
export MEMORY_RECOVERY_ENABLED=true LLM_PROVIDER=local RERANKER_TYPE=cross_encoder
export RERANKER_CANDIDATE_TOP_N=20 RERANKER_FINAL_TOP_K=5
export HF_HUB_OFFLINE=1 NO_PROXY=127.0.0.1,localhost
out=data/processed/vcsum/results
python -m evaluation.run_candidate_eval --output "$out/new-live.json"
python -m evaluation.run_candidate_eval --replay "$out/new-live.json" --output "$out/new-replay.json"
```

回放固定的是路由和改写，仍会运行真实检索与精排。输入问题、标注哈希或经重新验证的改写不一致会拒绝回放。所有计数的分母均为 total，路由回退不从分母移除。回退题不会执行候选评估，不能据此判定旧问答链路会答错。

| 字段 | 含义 |
|---|---|
| recovery / reranked | 进入记忆找回的题数 / 确实执行了精排的题数 |
| raw_group_rank / raw_evidence_rank | 逐题字段是第一阶段会议和标注原文的首次名次，汇总为命中题数 |
| before_group_hit | 精排前按多证据聚合进入前三的题数 |
| best_top1 / aggregate_top1 | 精排后仅取最佳证据或使用多条独立证据时，正确组排第一的题数 |
| best_hit / group_hit | 相同策略的前三命中数 |
| candidate_evidence_hit | 正确组的最多三条引用同时命中标注发言与原文的题数 |
| evidence_hit | 精排后送入上下文预算前的前 K 块含标注原文的题数 |

group_loss 与 evidence_loss 分开记录。routing 表示路由未进入该路径，retrieval 表示在宽召回池已缺失，rerank 表示排名变化后掉出，aggregation 表示候选抽取或分组排序时丢失，outside_window 表示精排前后都在生成窗口外。候选引用和生成窗口彼此独立。该评估不运行答案生成，也不证明主动澄清有效。

2026-12-12 的两轮结果及逐题分析见[开发记录](../logs/DevLog-2026-12-12-模糊查询与候选聚合.md)。

## 多轮回忆评估

[首轮报告与演示](../docs/memory-recovery-evaluation.md) 描述 A–E 和 E+ 的口径。只在本机独立评估集合运行。工作目录为仓库根目录。已有本地快照时，首条 Python 命令只重算指标。

```bash
conda activate localrag
python -m evaluation.recovery_metrics --run v1
export HF_HUB_OFFLINE=1 NO_PROXY=127.0.0.1,localhost
export QDRANT_COLLECTION=memory_eval_zh_dev_v1
python -m evaluation.run_recovery_eval dev --run rerun1
export QDRANT_COLLECTION=memory_eval_zh_test_v1
python -m evaluation.run_recovery_eval test --run rerun1
python -m evaluation.recovery_metrics --run rerun1
```

每个划分使用 `data/processed/vcsum/recovery/{dev,test}/corpus/` 和同级 cases.jsonl。当前机器的本地制备脚本为 `PYTHONPATH=. python data/processed/vcsum/recovery/prepare.py`。重新制备会写入同名文件，已有快照无需再执行。真实语料和具体问题按计划不提交。新环境需自行准备获授权的语料与标注，分别执行 `python ingest.py --input_dir data/processed/vcsum/recovery/dev/corpus --collection_name memory_eval_zh_dev_v1 --batch_size 32`，保留集将两处 dev 改为 test。服务使用本机模型、混合索引和 cross_encoder。

标注为每行一个 JSON，含 case_id（划分名加十进制序号）、split、source_type、kind、question、allowed、target、distractor、clue、facts、evidence、refusal。target 是真实组或 null。clue 是允许用户给出的区分短语。facts 中每个事实对应 evidence 中一个位置，字段为 source（语料目录内相对路径）、start、end（字符区间，左闭右开）、utterance（会议发言号或 null）。类型与数量由 runner 的 COUNTS 固定。缺索引、内容哈希变化、跨集重名目录或不匹配标注会停止运行。开发集可指定 `--routes data/processed/vcsum/recovery/dev/routes.jsonl` 复用本机首轮路由，输入问题和改写必须吻合。

每个运行目录保留 config.json、按题编号命名的六组原始结果和 metrics.json。后者含逐题失败原因、指标分母、分来源统计、相邻组配对变化。路由失败留在分母，分母为零时比例为 null。v1 之后修改代码或更换模型需选新 --run。不同运行不要混合计分。

### 阶段 7 的正文和引用对照

保留原有 v1 目录，重新评分写入各运行目录下的 `metrics-v2.json`。仅比较启用全部回忆策略的 E+ 时，用以下命令省去其他五组。首次运行需准备好上文约定的本机语料、索引和开发路由。新实验请另取运行名。

自短答校验修复起，单处引文支持的短答如果未通过首次检查，评估会和线上一样最多重写一次。重写计入推理耗时，提示词也写入运行指纹。重写成功计为 `grounded_answer`，最终展示摘录才计为 `quote_fallback`。旧版 grounded7b 数据保留当时单次证据判断的结果。

```bash
conda activate localrag
export HF_HUB_OFFLINE=1 NO_PROXY=127.0.0.1,localhost LLM_PROVIDER=local EVIDENCE_OUTPUT_TOKENS=768
export QDRANT_COLLECTION=memory_eval_zh_dev_v1
python -m evaluation.run_recovery_eval dev --production-only --run grounded7b --routes data/processed/vcsum/recovery/dev/routes.jsonl
export QDRANT_COLLECTION=memory_eval_zh_test_v1
python -m evaluation.run_recovery_eval test --production-only --run grounded7b
python -m evaluation.recovery_metrics --run v1
python -m evaluation.recovery_metrics --run grounded7b
python -m evaluation.review_recovery_answers v1 grounded7b
```

最后一项是独立的本机模型复核，按题号打散版本顺序，仅处理双方都有回答的 E+ 题。每次提交同一问题的两条答案及各自的引文。输出保存在候选版本的 `review/` 下，含版本顺序、输入指纹、评审模型和评分，可断点继续。来源不同或输入指纹改变时停止。它受同模型偏好影响，不能等同于人工验收。人工抽查应覆盖时间改写、否定、提议、人物归属和多条结论，并单独记录结论是否超出证据。评分口径见[回答质量对照](../docs/grounded-answer-evaluation.md)。

## 评估页导出

[本机评估页](http://127.0.0.1:5173/#/evaluation) 默认展示保留集。概览读取随前端构建的离线汇总，逐题内容只在本机按需读取。显示模型取自运行配置。对话页切换模型、上传和删除文件均不会更新该报告。

### 从已有试验重建页面

以下为 2026-12-12 已完成的批次。需要本机保留两个划分的语料、标注、索引登记、配置和全量逐题输出。不要用新模型续写旧批次。

```bash
conda activate localrag
python -m evaluation.recovery_metrics --run recall_20261212
python -m evaluation.build_showcase --run recall_20261212 --date 2026-12-12
```

导出程序校验项目组的索引内容指纹、题型数量、划分、路由方式、实验臂顺序、Git 版本、提示词和配置。使用 `score` 和 `summarize` 重算，逐行对照 `metrics-v2.json`。只有两个划分都完整才写入。在 Vite 开发环境中刷新页面，生产构建需重建前端。

- `frontend/src/evaluation/snapshot.json` 只包含数字、版本、模型参数和摘要值，可以提交。
- `data/processed/vcsum/recovery/replays/<sha256>.json` 存放逐题问题、标注事实、脚本选择、实际回答和引文。该目录不入库。后端用摘要值验证文件内容。页面只接受同一批次、划分、题量和可答、拒答统计相符的记录。
- 没有原始数据的环境可以查看概览与方法。不要用其他运行的逐题文件替换当前批次。重建相同运行名和日期无法保证模型输出逐字相同。

### 复现实验设置

只有准备好上述两套专用索引后才执行。本机需启动 Splash、LM Studio 的向量服务和 Qdrant，且已缓存重排模型。当前展示批次的评测代码为 `9ce98f5`。重跑时另选名称，把日期改成实测当天。

```bash
conda activate localrag
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 NO_PROXY=127.0.0.1,localhost
export LLM_PROVIDER=local RETRIEVAL_INDEX_SCHEMA=hybrid RETRIEVAL_MODE=hybrid
export MEMORY_RECOVERY_ENABLED=true ADAPTIVE_CLARIFICATION_ENABLED=true
export EVIDENCE_OUTPUT_TOKENS=1536
export RUN=recall_new
QDRANT_COLLECTION=memory_eval_zh_dev_v1 python -m evaluation.run_recovery_eval dev --run "$RUN"
QDRANT_COLLECTION=memory_eval_zh_test_v1 python -m evaluation.run_recovery_eval test --run "$RUN"
python -m evaluation.recovery_metrics --run "$RUN"
python -m evaluation.build_showcase --run "$RUN" --date "$(date +%F)"
```

### 本次口径

| 划分 | A 向量 | B 混合 | C 重排 | D 追问 | E 限定重查 | E+ 主动补检 | E+ 无答案正确拒答 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 保留集 24 | 12/20 | 13/20 | 13/20 | 19/20 | 19/20 | 19/20 | 4/4 |
| 开发集 36 | 19/30 | 21/30 | 21/30 | 30/30 | 30/30 | 30/30 | 6/6 |

同一题的相同调用会复用，耗时仍按每次实测值计入。六种策略构成配对对照。A 到 C 遇到需澄清的情况都停止。D 借助脚本回复，从同一批候选作答。C → D 保留集新增通过 6 题，退步 0 题，全部新增来自模拟歧义题。完成耗时中位数从 4.34 秒增加到 5.07 秒。E 和 E+ 在这批题上没有新增通过。

E+ 的分母分别为可答题 20、无答案题 4、标注事实 22、引文 23 和回答单元 22。命中前三组 20/20，事实覆盖 22/22，引文支持 22/23，回答单元与引用对应 21/22。16 次生成短答，4 次回退到引文。真实会议题 5/6，模拟项目可答题 14/14。24 题完成耗时中位数 5.18 秒，P95 取升序第 23 个值，为 7.68 秒。未计用户等待、页面渲染与网络访问本应用的时间。

评分版本是 `answer-v2`。逐条核对目标组、来源、发言、位置、事实的肯定表述和段落对应关系。引文回退整段视作一个单元。无答案题要求在预算内确实证据不足、没有附引文且原因可接受。开发集和保留集按组隔离，保留集已用于回归。小样本、模板项目、自动反馈和字面匹配限制了外推，也无法证明表达自然或完全无幻觉。

## 工作台 V2 场景验收

在仓库根目录、单独的进程中执行。只使用 `examples/workspace` 中的 8 份虚构项目文档。需要可访问的本地 Qdrant、Embedding、所选精排模型和已配置的生成模型。评测索引用 `workspace_checks_zh_v2`，会话库为临时目录。首次或变更示例后带上 `--index`。仅在允许把这些虚构内容发到已配置的云端时才加 `--allow-cloud`。

```bash
conda activate localrag
python -m evaluation.run_workspace_eval --index --allow-cloud
```

默认结果保存在忽略的 `data/processed/workspace/acceptance.json`。加 `--publish` 改写本地 `frontend/src/evaluation/workspace.json`，要求已提交被测服务与样本。命令不执行 Git 推送。有失败也保留在汇总中，并以非零状态退出。发布前核对各项结果、应用目录版本、样本指纹及模型名。只提交脱敏的场景报告。

- 各场景中的所有检查都通过才记为通过。失败项计入分母。页面按任务和边界细分，不能用总通过数代替用户成功率。
- 三次回忆共用同一句模糊问题。模拟用户根据第二轮可见文字选择，另一次继续表示记不清。替换耗时只计算取备用选项的那一次请求。整条找回的时间还包括首轮、作答及原文读取。
- 计时使用 FastAPI 进程内客户端，覆盖真实服务等待，排除建索引、浏览器绘制和用户思考时间。每项只跑一次，不估计稳定性和并发性能。模型输出会波动。
- 历史问答研究的开发集、保留集与这里的项目样例不同，不能合并成一个分数。

### 项目选择对照

schema 2 保留两次目标明确的记录，每行使用当次初始检索中排名第一的候选，与脚本根据第二轮可见线索所选的项目作比较。脚本选完才用目标判断命中。未选或失败保留在分母内。这一步不额外生成基线答案。

新增的四项聊天检查覆盖延期、无项目名的追问、主动更换项目和仍没有上线日期的资料。直接查项目记录的路径可以不调用大模型。具体演示和结果边界见 [工作台讲解](../docs/product-v2.md)。
