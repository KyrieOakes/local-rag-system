# 本机只使用 Miniconda localrag。新机器可覆盖 MINICONDA。
MINICONDA ?= $(HOME)/miniconda3
PY := $(MINICONDA)/envs/localrag/bin/python
ROUNDS ?= 3
STAGE := M7.6
M7_JUNIT = .local/m7/$(RUN_ID)-pytest.xml
M7_E8_ROUNDS ?= 6
M7_E7_CONCURRENCY ?= 4
export PIP_CACHE_DIR := $(MINICONDA)/envs/localrag/var/cache/pip
export HF_HOME := $(MINICONDA)/envs/localrag/var/cache/huggingface
export TORCH_HOME := $(MINICONDA)/envs/localrag/var/cache/torch
export PYTHONNOUSERSITE := 1
RUN_ID := $(shell TZ=Asia/Shanghai date +%Y%m%d-%H%M%S)

.PHONY: help setup db migrate start api worker web build offline test report report-m1 report-m2 report-m3 report-m4 report-e4 report-bank-m5 report-m5-browser report-m5-tools check office-check office-candidates office-dev office office-scale office-all office-m3
.PHONY: report-m75-flow report-m75-focus report-m76-window
.PHONY: report-m7-browser report-m7-cloud report-e7 report-e8 check-build
help:
	@echo 'make setup    安装后端、评测和前端依赖'
	@echo 'make start    初始化并运行本地资料库 http://127.0.0.1:15174'
	@echo 'make offline  仅运行不依赖数据库的校验和测试'
	@echo 'make check    运行当前里程碑验收并生成独立报告'
	@echo 'make office-dev / make office-all  虚构办公开发组 / 全量与规模。问答实调默认云端模型，DeepSeek 默认 8 路，可设 OFFICE_CONCURRENCY，可能计费'
	@echo 'make report-m6-chunks / make report-m6-rerank  仅在开发组比较切块与本机精排'
	@echo 'make report-m61-cloud / report-m61-browser  实调当前云端模型（可能计费）。report-m61-depth  本机精排'
	@echo 'make report-m75-flow / report-m75-focus  真实桌面双链路 / 开发组定向复测，调用云端模型，可能计费'
	@echo 'make report-m7-browser  桌面、原文和 M7 交互验收，模型使用协议回放'
	@echo 'make report-m7-cloud  多轮、恢复和历史比较（真实云端及本机向量）'
	@echo 'make report-e7  同候选的语义核验对比（真实云端，可能计费）'
	@echo 'make report-e8  隔离库混合负载与预留对照'
	@echo 'make api / make worker / make web    三个终端分别启动开发服务'

setup:
	@mkdir -p "$(MINICONDA)/envs/localrag/var/tmp"
	TMPDIR="$(MINICONDA)/envs/localrag/var/tmp" "$(PY)" -m pip install --no-user -r backend/requirements-dev.txt
	npm --prefix frontend ci

db:
	"$(PY)" -m backend.manage init
	docker compose up -d --wait postgres

migrate: db
	"$(PY)" -m backend.manage migrate

build:
	npm --prefix frontend run build

start: migrate build
	"$(PY)" -m backend.manage serve

api: migrate
	"$(PY)" -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 18082 --reload --reload-dir backend/app --no-proxy-headers

worker: migrate
	"$(PY)" -m backend.worker

web:
	npm --prefix frontend run dev

office-check:
	"$(PY)" -B -c 'from tests.office_source import verify; print("办公集摘要通过，文件数",verify()["files_hashed"])'
	"$(PY)" -B -m unittest discover -s evaluation/office_v1 -t .

office-candidates: db
	"$(PY)" -B -m tests.run_office --stage M5.6 --suite candidates --output "reports/M5.6/$(RUN_ID)-开发组候选"

.PHONY: report-m6-chunks report-m6-rerank report-m6-navigation report-m6-parents report-m6-browser
M6_REFERENCE ?= reports/M5.6/20261217-122545-办公集与规模
M6_CAPTURE ?= reports/M6/20261217-125520-办公开发

report-m6-navigation:
	"$(PY)" -B -m evaluation.e6 --capture "$(M6_CAPTURE)" --reference "$(M6_REFERENCE)" --output "reports/M6/$(RUN_ID)-E6分层导航"

report-m6-parents: db
	"$(PY)" -B -m evaluation.m6_parents --capture "$(M6_CAPTURE)" --output "reports/M6/$(RUN_ID)-E6分层语义召回"

report-m6-chunks: db
	"$(PY)" -B -m tests.run_e6 --suite chunks --output "reports/M6/$(RUN_ID)-E1与E2切块对照"

report-m6-rerank: db
	"$(PY)" -B -m tests.run_e6 --suite rerank --output "reports/M6/$(RUN_ID)-E6本机精排"

report-m6-browser: db build
	"$(PY)" -m tests.run_m5_browser --output "reports/M6/$(RUN_ID)-浏览器原文核验"

.PHONY: report-m61-cloud report-m61-browser report-m61-depth
report-m61-cloud: db
	"$(PY)" -B -m tests.run_m61_cloud --output "reports/M6.1/$(RUN_ID)-云端默认链路联调"

report-m61-browser: db build
	"$(PY)" -B -m tests.run_m5_browser --output "reports/M6.1/$(RUN_ID)-浏览器原文核验"
	"$(PY)" -B -m tests.run_m61_browser --output "reports/M6.1/$(RUN_ID)-浏览器云端判读"

report-m61-depth: db
	"$(PY)" -B -m tests.m61_depth --output "reports/M6.1/$(RUN_ID)-精排深度采集"

office-dev: db
	"$(PY)" -B -m tests.run_office --stage $(STAGE) --suite dev --output "reports/$(STAGE)/$(RUN_ID)-办公开发"

office: db
	"$(PY)" -B -m tests.run_office --stage $(STAGE) --suite main --output "reports/$(STAGE)/$(RUN_ID)-办公主集"

office-scale: db
	"$(PY)" -B -m tests.run_office --stage $(STAGE) --suite scale --output "reports/$(STAGE)/$(RUN_ID)-办公规模"

office-all: db
	"$(PY)" -B -m tests.run_office --stage $(STAGE) --suite all --output "reports/$(STAGE)/$(RUN_ID)-办公集与规模"

office-m3: db
	"$(PY)" -B -m tests.run_office --stage M3 --suite all --output "reports/M3/$(RUN_ID)-办公集检索与规模"

offline: office-check
	"$(PY)" tests/baseline/check.py
	"$(PY)" evaluation/parse/check.py
	PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 "$(PY)" -m pytest -q -m "not integration"
	npm --prefix frontend test

# 每道业务题创建独立的 myrag_test schema，不需要运行开发 API。
test: db
	@mkdir -p .local/m7
	@status=0; PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 "$(PY)" -B -m pytest -q --junitxml="$(M7_JUNIT)" || status=$$?; \
	"$(PY)" -B -m evaluation.reliability --junit "$(M7_JUNIT)" --output "reports/$(STAGE)/$(RUN_ID)-可靠性增量" || exit 1; \
	exit $$status
	npm --prefix frontend test

report-m1: db
	"$(PY)" -m tests.run_m1 --rounds "$(ROUNDS)" --output "reports/M1/$(RUN_ID)-原件接收"

report-m2: db
	"$(PY)" -m tests.run_m2 --output "reports/M2/$(RUN_ID)-基础入库"
	@echo '报告已写入 reports/M2/$(RUN_ID)-基础入库/summary.md'

report-m3: db
	"$(PY)" -m tests.run_m3 --output "reports/M3/$(RUN_ID)-基础检索"
	@echo '报告已写入 reports/M3/$(RUN_ID)-基础检索/summary.md'

report-m4: db
	"$(PY)" -m tests.run_m4 --output "reports/M4/$(RUN_ID)-问答回归"
	@echo '报告已写入 reports/M4/$(RUN_ID)-问答回归/summary.md'

report: db
	"$(PY)" -B -m tests.run_m7 --output "reports/$(STAGE)/$(RUN_ID)-办公格式与问答回归"
	@echo '报告已写入 reports/$(STAGE)/$(RUN_ID)-办公格式与问答回归/summary.md'

check-build:
	npm --prefix frontend run build -- --outDir ../.local/check-web

report-m76-window: db
	"$(PY)" -B -m tests.run_context_window --live --output "reports/$(STAGE)/$(RUN_ID)-窗口对照"

report-m75-flow report-m75-focus: STAGE := M7.5
report-m75-flow: export MYRAG_CHECK_BUILD=1
report-m75-flow: db check-build
	"$(PY)" -B -m tests.run_m75_flow --live --output "reports/$(STAGE)/$(RUN_ID)-桌面全链路"

report-m75-focus: db
	"$(PY)" -B -m tests.run_m75_focus --live --concurrency "$(M7_E7_CONCURRENCY)" --output "reports/$(STAGE)/$(RUN_ID)-开发组定向复测"

report-m7-browser: export MYRAG_CHECK_BUILD=1
report-m7-browser: db check-build
	"$(PY)" -B -m tests.run_m5_browser --output "reports/$(STAGE)/$(RUN_ID)-浏览器原文核验"
	"$(PY)" -B -m tests.run_m7_browser --output "reports/$(STAGE)/$(RUN_ID)-桌面多轮与恢复"

report-m7-cloud: db
	"$(PY)" -B -m tests.run_m7_cloud --output "reports/$(STAGE)/$(RUN_ID)-云端多轮联调"

report-e7: db
	"$(PY)" -B -m tests.run_e7 --concurrency "$(M7_E7_CONCURRENCY)" --output "reports/$(STAGE)/$(RUN_ID)-E7语义核验"

report-e8: db
	"$(PY)" -B -m tests.run_e8 --rounds "$(M7_E8_ROUNDS)" --output "reports/$(STAGE)/$(RUN_ID)-E8混合负载"

report-m5-tools:
	"$(PY)" -m evaluation.e5_tools --output "reports/M5/$(RUN_ID)-解析工具对照"

report-m5-browser: db build
	"$(PY)" -m tests.run_m5_browser --output "reports/M5/$(RUN_ID)-浏览器原文核验"

report-bank-m5: db
	"$(PY)" -m tests.run_bank_m5 --output "reports/M5/$(RUN_ID)-银行PDF导入"

# 另启一个终端运行 npm --prefix frontend run dev -- --port 15175，18082 留给隔离测试 API。
report-e4: db
	"$(PY)" -m tests.run_e4 --rounds "$(ROUNDS)" --output "reports/$(STAGE)/$(RUN_ID)-浏览器流式对照"

check: office-check test check-build report

.PHONY: setup-rerank rerank-local
setup-rerank:
	@mkdir -p "$(MINICONDA)/envs/localrag/var/tmp"
	TMPDIR="$(MINICONDA)/envs/localrag/var/tmp" "$(PY)" -m pip install --no-user -r local_rerank/requirements.txt
	"$(PY)" -B -m local_rerank.weights

rerank-local:
	"$(PY)" -B -m uvicorn local_rerank.server:app --host 127.0.0.1 --port 8082 --no-proxy-headers --no-access-log
