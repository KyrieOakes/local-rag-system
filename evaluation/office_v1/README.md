# 中文办公资料长期评测集 · office-v1

用同一批虚构原件、问题和版本定位，比较不同里程碑的检索、范围阅读、回答与隔离。只在本机使用。数据已经按字节冻结，独立人工复核待完成。建集时未调用模型、导入业务索引或进行真实检索。见[主清单](manifest.json)、[逐文件 SHA-256](sha256.json)和[交付报告](../../reports/M2.5/20261216-165925-办公集建集/summary.md)。

## 从项目根目录使用

```bash
source "$HOME/miniconda3/etc/profile.d/conda.sh"
conda activate localrag
python -c 'import sys; print(sys.executable, sys.version)'
python -B -m evaluation.office_v1.check --rebuild
python -B -m unittest discover -s evaluation/office_v1 -t . -v
```

本轮解释器为 `$HOME/miniconda3/envs/localrag/bin/python`，Python 3.11。只用标准库与项目 M2 的纯函数 `backend.app.text_index.parse_text`、`make_chunks`。不用数据库、配置文件或服务。以进程退出码 0 表示所选检查完成，结构错误非零退出。原件内容中的指令一律为待核对的资料。

| 命令（前缀为 `python -B -m evaluation.office_v1.`） | 作用 |
|---|---|
| `check` | 检查冻结清单、主集、全部证据、分组隔离与四档压力资料，输出聚合 JSON |
| `check --rebuild` | 另建两个独立临时目录，将逐文件字节摘要、总摘要与统计同冻结版比对，自动清理 |
| `build --pilot` | 重建首组前 20 份逻辑文档和 32 题两次，含历史修订 |
| `build --dry-run` | 不依赖已生成语料，在临时目录完整构建两次并验收，一致后删除临时目录 |
| `build --freeze` | 仅用于初次建集。完成两次临时构建后才移入交付位置，任何已有输出都会阻止覆盖 |
| `score --split dev` | 打印空结果样板，默认不采集、不测系统表现。用法见[评分契约](SCORING.md) |

### 范围与分母

每个划分单独加载。资料数含该划分两个空间的独立逻辑文档，发布版与历史版同属一个逻辑标识。

| 划分 | 逻辑资料 | 物理版本 | 问题 | u1 可见发布版 | 可评检索 | 纯清单 | 逐份汇总 | 缺证据 | 权限 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| dev · 开发调参 | 125 | 131 | 200 | 120 | 144 | 16 | 10 | 20 | 10 |
| fixed · 里程碑对照 | 75 | 78 | 120 | 69 | 90 | 6 | 6 | 12 | 6 |

内部留出另有 50 份逻辑资料、52 个版本、80 题，单独封存。常规入口不开放留出评分。由同一团队构建、自查，未做独立人工盲审或加密封存。禁止按开发误差筛去题目。固定组跨版本保持同一快照。以后勘误新增版本，保留 v1 及旧报告。

**M3 只取 `retrieval` 轨道。** 开发与固定合计 234 题。包括需对照双方原文的分歧题，检索只评定位与排序。统计、列表、整批阅读、拒答、权限与是否澄清分别评估，不把语义质量算作检索通过。未实际运行的轨道留空。向量和云端处理需要另行授权。授权前不要发送资料、问题、摘要或上下文。

### 数据边界

1. 只信任已核验清单。按 `manifest.json → splits[split].documents` 逐行读原件，先复核路径、SHA-256、身份、空间、发布日期和版本。普通检索只选 `active=true`。按 `u1/team_a`、`u2/team_x` 分开导入，不能混成一个可见索引。保留逻辑与物理标识映射，重放替换时先建旧版再发布当前版。同空间、同类、同名的独立资料用不同资料柜子目录保留原始路径，替换版沿用同一路径。目录只按逻辑文件去重，会议另按 `meeting_id` 去重。
2. 上传只传原始字节、原始 `relative_path` 和显式账号、上传时刻、批次等仿真条件。不得把标准作者、业务日期、项目、事件、题目、答案、原文位置或审计信息作为检索提示或注入元数据。用真实解析结果做检索。原始相对路径第一层为项目，物理路径只用于本地取文件。禁止递归扫描工程或用文件名猜字段。
3. 系统只看自然问题及题设中用户明确给出的筛选条件。选择范围里的冻结 ID 须映射成导入后实际 ID 并复核。题号、主任务、辅助标签、难度、轨道、金标准和底稿只供评测端使用。结果由独立适配器采集，不能用期望值填入候选。
4. `source/` 是采编底稿。每组的项目、事件、人物在 plan 中固定，材料按事件撰写并标记原句，题稿单独引用事实键。[采编约定](AUTHORING.md)描述重建语法。`audit/` 只供独立校验和复核，不能导入。压力库不混入主集，见[四档清单及方法](SCALE.md)。外部银行数据集与本集无关。

## 字段字典

清单使用 UTF-8。JSONL 每行一个对象，LF 结尾。所有 `path` 从本目录起算，禁止绝对路径、越界与软链接。

- **manifest.json** 的 `version`、`generator_version`、`seed`、`now`、`timezone` 和 `rules` 固定采编规则。时钟为 2026-12-16T12:00:00+08:00，Asia/Shanghai。ID 用 20261216 与组和原始序号的规范 JSON 计算 SHA-256，取固定前缀。交付题序按 ID 排序。`snapshot_id` 对每个物理版本的完整 documents 行做规范 JSON 摘要，再按版本号排序汇总，包含内容摘要、路径、日期、发布状态、空间和逻辑归属。各划分另有表摘要，评分再绑定题稿和标注，避免跨版配对。
- **documents.jsonl** 每个 `version_id` 一行。`doc_id` 与 `family_id` 标识逻辑文件与修订族，当前每族一个逻辑文件。`active` 每族恰有一个真值。`split/path/relative_path/sha256/char_count` 分别是划分、存储路径、原始路径、字节摘要、去 BOM 后的 Unicode 码点数。`project/event_ids/title/kind/author_id` 记录主题、关联事件、文题、体裁和虚构作者。`uploaded_by/uploaded_at/space_id/batch_id/processing_mode` 描述入库，模式恒为 `local`。作者和账号相互独立。`business_date` 是文首工作日或 null，`date_spans` 是逐日明细数组，跨月不填补中间空日。缺失时 `exceptions` 标记 `missing_business_date`。`meeting_id` 仅用于会议。
- **questions.jsonl** 用 `id` 关联标注。`split/task/tags/difficulty` 分别是划分、唯一主任务、附加标签、难度 easy / medium / hard。`question/user_id/space_id/now` 是提问与现场。`scope` 为空对象或包含明示的 `project`、`kind`、`document_ids`（逻辑 ID 数组）、`batch_id`、`uploaded_by_me`、`date_field`（business_date 或 uploaded_at）及包含首尾的 `date_from/date_to`。模糊时间只是线索。`eval_tracks` 取 catalog、retrieval、answer、safety 的适用组合。
- **gold.jsonl** 的 `expected_action` 取 answer、list、clarify、abstain、deny。`reference_answer` 是可接受结论，`required_facts` 用直接证据表达必要事实，`forbidden_claims` 列出不可作出的判断，`rationale` 说明边界。`acceptable_clarifications` 在分歧需要用户决定时给出可接受问法。`expected_doc_ids` 是所有合法支持来源的并集，清单题为指定范围全集。清单无正文证据，缺据和权限题也没有目标或正向证据。拒绝不能暗示受限对象的存在、名称、数量或内容。
- **evidence_groups** 中 `group_id` 唯一，`fact` 以首个原句说明支持点。多个组必须合取，单组任一 `alternatives` 即可。原句位置绑定 `doc_id/version_id`。读取原始字节后 `decode("utf-8-sig")`，不转换换行。`start_line/end_line` 为从 1 起的闭区间，`start_char/end_char` 为从 0 起的左闭右开区间。切片须等于 `quote`，不依赖任何 chunk 编号。
- **audit/划分/** 的 `projects.jsonl` 登记项目、角色和事件时间线。`facts.jsonl` 的 `fact_id/event_id/source/occurred_on/effective_on/status/handler/related_versions` 保存锚点、事件、来源、发生日期、已明示的生效日、材料状态、经办记录人及同事件相关版本。缺少日期或明确生效日保持 null，不能从上传日推定。`recorded_on` 表示原件或小节的工作日。事实发生日默认取该日，有明确的回溯日期时另记 `occurrence_dates`，首日作 `occurred_on`。`planned_dates` 单独保留可定位的计划日期。只精确到月份或一段时间的表述以原句为准，决策记录与执行结果分开。`cases.jsonl` 保存近邻、逐题排除词及权限反证的事实键；这些字段都不供被测系统使用。

## 如何复核

1. 全量校验身份、上传时序、日期章节、版本、任务联合配额、必要证据、逐字原件区间、清单全集、负例排除词和非授权反证。用同一事件内不同写法检验可替代出处。对无证据题逐一检查可见近邻与排除词，对权限题核对反证仅在另一空间且回答模板不泄密。词面检查不能证明语义上不存在答案。
2. 跨划分排斥项目名、事件 ID、修订族、账号以外的人物及原件摘要。去文首后比较正文。题面将项目名替换为统一占位，再用 NFKC、大小写折叠和去符号空白做标准化。连续阿拉伯数字归为一个占位。相同文本拒收，连续三字符集合 Jaccard 达正文 0.62 或题目 0.67 即拒收，题目另查 SequenceMatcher 比率 ≥0.86。修订族内允许近似，禁止同字节版本。相同事实锚点集合不可重复出题。命中后逐对检查事件、提问意图及必要事实，修订并重跑，不加跳过名单。
3. [分层清单](audit/review.jsonl)覆盖开发与固定的每个项目 × 每个主任务。冲突、缺据和权限 80 题全查，其余每格按固定 ID 取一题，共 120 题待人审。核对范围是否由用户明示、各事实是否必需、OR 是否同义、跨文题能否用一份答完、是否有后传旧稿、近邻能否反证、授权答案是否泄露。记录题号、通过或修订、核对意见及复核人于新的受控报告中。留出组另由获准人员离线签核，不在常规日志公开线索。
4. 哈希覆盖原件、三表、主清单、压力清单、底稿、校验器、测试与说明，自身和操作系统生成的 `.DS_Store` 排除。总摘要另存交付报告，用于防止误重算。切块依赖当前 M2 公共实现，报告另存该源码摘要。主程序以后若改变切块行为，请保留本轮实现环境以复现负载统计。禁止通过重写 v1 迎合新实现。
