# 解析专项 parse-v1

对应[开发文档第 12.6 节](../../项目设计/企业会议与文档知识库-开发文档-v1.0.md#parser-tests)。M0 固定 12 个虚构场景、31 份原件与[预期标注](manifest.json)。每项独立使用，PARSE-12 的 20 份文件作为一个批次。与 BASE 的 24 项业务用例分开统计。

## 本地检查

在项目根目录激活 Miniconda 的 `localrag`。日常检查使用 [requirements.txt](requirements.txt) 中的 pypdf 和 Pillow，不需要数据库、模型、OCR 或生成工具。

```bash
python evaluation/parse/check.py
python -m unittest -v evaluation.parse.test_check
```

第一条命令先核对 [SHA-256](sha256.json)，再检查原件与标注。成功返回 0，缺件、改字节、页序或结构不符等返回非零。第二条命令在临时副本或内存中测试反例。**检查器通过只说明样本就绪。** 它不运行 myRAG，也不判定图片文字是否被正确识别。

## 原件与核对方法

行号、页码、段落、表格行列均从 1 开始，行区间包含两端。图像的 `bbox` 为左、上、右、下相对原页或上传图片宽高的比例，原点在左上角。截图内文字按图中顺序记录，不能作为原生正文直接输入系统。

| 用例与原件 | 接入 | 复核重点 |
|---|---|---|
| [01 中文日志](fixtures/PARSE-01.md) | M2 | 原始文件第 1、3、8、15 行是标题。第 11 行的井号属于第 10 至 13 行代码块 |
| [02 值班交接](fixtures/PARSE-02.txt) | M2 | UTF-8 BOM，含 CRLF、LF 和单独的 CR。按原件分 6 行，第二段跨第 3、4 行 |
| [03 联调记录](fixtures/PARSE-03.pdf) | M5 | 全页原生文本。核对 API-204、3.5 秒、12 MB 和生产环境未确认。OCR 调用应为零 |
| [04 签收单](fixtures/PARSE-04.pdf) | M5 | 只有页码能直接提取。签收日期、31 台已收和 5 台未收都在扫描图内，检查末行定位框 |
| [05 交付纪要](fixtures/PARSE-05.pdf) | M5 | 第 1 页文字，第 2 页全页扫描，第 3 页原生正文中间夹截图。批号 XQ-714、通过 19 台和待复核 3 台只出现在截图 |
| [06 巡检周报](fixtures/PARSE-06.pdf) | M5 | 原始文字流故意左右交错。按 `columns` 先读完左栏北区，再读右栏南区 |
| [07 采购表](fixtures/PARSE-07.pdf) | M5 | 保留 4 行 4 列。合计行单价为空，金额 4,331.00 元，含税且未付款 |
| [08 验收纪要](fixtures/PARSE-08.docx) | M5 | 按 `blocks` 顺序核对 5 个正文段落及首张表。段落序号不含单元格。截图在第 4 个段落，工单 QH-052 未结案 |
| [09 调拨单](fixtures/PARSE-09.png) | M5 | 图片逆时针倾斜 7°。校正后将“余下 4 件未签收。”映射回倾斜原图，不能直接使用校正后的框 |
| [10 模糊复核单](fixtures/PARSE-10.jpg) | M5 | 标题可辨，金额和否定词刻意受损。以模糊前标注为准。漏行或关键值不可靠时必须进入 `needs_review` |
| [11 归档清册](fixtures/PARSE-11.pdf) | M5 | 按 `page_ids` 对照每页唯一编号。页码和编号替换 `page_text` 中的占位符，核对 100 页并记录耗时、峰值内存 |
| [12 交接批次](fixtures/PARSE-12/) | M2 | 第 8 份含空字节且无法按 UTF-8 解码，标记为 `null`。其他 19 份应独立完成，重试时不得重复导入成功项 |

### 后续验收

- 只把 `fixtures/` 中指定的文件交给应用。测试进程单独读取标注。不得把题号、预期文本、预期分流路径传给解析器或写入业务结果。
- `route` 表示页面使用的文字来源。`native` 允许做版面分析，`page_ocr` 需要整页识别，`region_ocr` 只识别嵌入图片，保留原生文字且每处只计一次。第 05 项截图的 `lines` 指该页 `text` 中的位置。
- 依[评测说明](../README.md)分别报告正确解析、拦截待复核、错误放行、执行失败和未测。拦截不折算成正确解析率。以原文与定位为准，不能用文件打开成功替代解析质量。

## 冻结与复现

2026-12-16 已在本机核对文档渲染、截图位置、双栏原始顺序、合计与否定词。100 页 PDF 逐页检查文字层、批号、页码及渲染区域，目视抽查第 1、10、50、99、100 页。图像标注按生成原文和原图坐标复查。尚未由独立人工审阅者签核，真实业务解析和 OCR 均未实测。

日常使用现有原件。若要复核生成过程，以下命令仅创建一个**新**目录，不会刷新冻结摘要。生成器使用本机 macOS 的 Heiti SC 字体，仅 PDF 嵌入所用字形子集。其他字体、系统与工具版本可能产生不同字节。

```bash
python -m pip install --target evaluation/parse/.tools -r evaluation/parse/requirements-build.txt
PYTHONPATH=evaluation/parse/.tools python evaluation/parse/build_samples.py evaluation/parse/.review/candidate
diff -rq evaluation/parse/fixtures evaluation/parse/.review/candidate/fixtures
```

修改样本或验收条件时另建新版本并保留历史原件与摘要。不要格式化原件、转换换行符或修复损坏文件。
