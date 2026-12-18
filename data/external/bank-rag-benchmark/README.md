# Bank RAG Benchmark · 外部评测原件

把[已核对版本的 ZIP](https://github.com/sjtu-suzhou-ai-zhiwei-tech/bank-rag-benchmark/archive/228f44edf12daf51b84015fa30210fd842fa167c.zip)原样放在此处新建的 `raw/` 下。无需解压或上传到网页。若已解压，保留完整的仓库目录，包括说明、许可证、测试表和 documents 子目录。不同版本分开保留。

这里是本地存放区，应用和 Worker 不扫描此目录。M5 已用隔离库处理 100 份 PDF，结束后清理测试原件与测试表。复测时保留本机文件名 `raw/bank-rag-benchmark-1.0.0.zip`，在项目根目录运行 `make report-bank-m5`。450 道题的 Excel 表留给评测器，预期答案和目标文档不能进入知识库。

[固定清单](../../../evaluation/bank_inventory.json)保留公开文件名、摘要和统计，供导入前核验。导入结果与表格复核记录仅保存在本地 `reports/M5/20261216-181805-银行PDF导入/`。本阶段未提交银行问题。354 道开发与 96 道候选保留仅为预先划分，保留组缺少基础事实题，不能替代独立盲测。

[上游项目](https://github.com/sjtu-suzhou-ai-zhiwei-tech/bank-rag-benchmark/tree/228f44edf12daf51b84015fa30210fd842fa167c)由上海交通大学苏州人工智能研究院、上交致微（苏州）信息技术有限公司联合发布，按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/deed.zh-hans) 标注来源与改动。仅用于测试。见[本项目评估](../../../Logs/2026-12-16-02-银行RAG基准数据源评估.md)。
