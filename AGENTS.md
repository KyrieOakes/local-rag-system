# AGENTS.md

This file provides guidance to Codex when working in this repository.

## Development commands

Conda environment: `localrag` at `/Users/chris/miniconda3/envs/localrag`. Always activate it before Python commands:

```bash
conda activate localrag
```

```bash
# Backend
# Local Splash uses 8000, LM Studio embeddings use 1234.
uvicorn app.main:app --reload --host 127.0.0.1 --port 8001

# Finder launcher. No arguments uses meetings, --projects uses the dev collection.
./启动RAG.command --check

# Local Chinese demo (requires existing indexes, model services and frontend dependencies)
python -m scripts.run_memory_demo --projects

# Qdrant only
docker compose up -d

# Qdrant + backend + frontend
docker compose --profile full up --build -d

# Directory ingestion
python -m scripts.verify_vcsum
python ingest.py --input_dir data/processed/vcsum/v1/corpus --batch_size 32 --collection_name memory_zh_v1
python ingest.py --input_dir data/processed/vcsum/v1/corpus --batch_size 32 --collection_name my_collection

# Evaluation
pip install -r requirements-eval.txt
python evaluation/run_retrieval_eval.py \
  --dataset data/processed/vcsum/v1/references/retrieval_dev.jsonl --output-dir data/processed/vcsum/results \
  --top-k 5 \
  --experiment-name my-experiment
jupyter notebook evaluation/retrieval_eval_pipeline.ipynb

# Backend verification
python -m compileall app evaluation
python -m unittest discover tests/

# Frontend
cd frontend && npm ci
cd frontend && npm run dev
cd frontend && npm test
cd frontend && npm run lint
cd frontend && npm run build

# Repository checks
docker compose config
git diff --check
```

Copy `.env.example` only when `.env` does not exist. Configuration is loaded by pydantic-settings; `.env` overrides `app/core/config.py`. Frontend variables are documented in `frontend/.env.example`.

Never commit real API keys, tokens, passwords, or other credentials. Cloud secrets must come only from the ignored `.env` file or process environment. Source defaults and example files must remain safe. If a secret was committed, revoke it and rewrite Git history; deleting it in a later commit is insufficient.

### Reindex rules

The ingestion pipeline fingerprint includes collection, embedding endpoint/model/revision, chunk size/overlap, and splitter version.

- Content or fingerprint change triggers versioned reingestion automatically.
- A different embedding dimension cannot share an existing collection; use a new collection or clear the old one first.
- If one collection was manually cleared, rebuild into a fresh collection and switch settings after validation. The shared registry in `data/ingestion_state.db` is required for version checks across collections.

## Architecture

### Backend

- `app/main.py` — FastAPI app, configurable CORS, request IDs, optional `X-API-Key`, route registration and conversation-memory worker lifecycle.
- `app/api/evaluation.py` — `GET /evaluation/replays/{key}` serves size-bounded, digest-verified replays from the ignored recovery directory. Loopback only unless APP_API_KEY is configured and checked by middleware.
- `app/api/health.py` — `GET /health` liveness and `GET /health/ready` dependency readiness.
- `app/api/documents.py` — streamed single/batch uploads, optional folder `relative_paths` manifest, duplicate-path rejection, bounded parallel batch ingestion, per-file failure isolation, list, delete-by-ID/source compatibility and safe error mapping.
- `app/api/rag.py` — `GET /rag/model` returns the configured chat provider and model ID only, plus synchronous JSON query and SSE stream; `TOP_K` comes from settings and SSE status payloads expose factual phase state/timing/metadata.
- `app/api/conversations.py` — list/detail/delete conversation APIs with generic 500 responses.
- `POST /rag/query` and `POST /rag/query/stream` call `app/services/document_tasks.py` before batch reading, recovery and general chat. `document_intent.py` separates purpose, operation and depth. `document_catalog.py` finds uploads by name and bounded local previews. A single uncertain match or multiple possible files require confirmation. Keep server-owned `DocumentPlan` snapshots bound to the conversation, session, revision, collection and active versions. Save the result and selection atomically. Never let a model select an ID, grant permission or reset the scope.
- `app/services/document_answer.py` and `field_extraction.py` read a single checked original, build copyable sections and keep page-local quotes. Re-open the same version for column and experience follow-ups. A selected experience is a hard boundary. Repeated answers on expansion may require a new clue. Return `PARTIAL` for incomplete coverage. The optional request flag `allow_remote_fields` defaults to false and expires every turn, including selection. Never infer it from `allow_remote_upload`. Explicit local requests win.
- `app/services/rag_service.py` — full orchestration: server memory, interactive-inference priority, routing, configured dense/BM25/hybrid retrieval, optional rerank, context planning, sync/stream generation, factual running/completed/skipped/warning SSE events, synchronous completed-exchange persistence and best-effort trace scheduling.
- `app/services/ingestion_service.py` — single/batch upload adapter for the unified ingestion pipeline; validates/preserves logical relative paths, applies configured batch/concurrency limits and returns stable identity/status without exposing the server storage path.
- `app/services/document_reader.py` and `app/api/documents.py` — `GET /documents/{document_id}/content` serves verified active snapshots by UUID within the configured collection and registered root. Check the hash and active version. Optional `as_text=true` extracts PDF/DOCX text with pypdf or docx2txt. Never accept a filesystem path as input.
- `app/services/document_service.py` — stable-ID document lifecycle; ambiguous source deletion returns 409.

### RAG primitives

- `app/rag/loader.py` — PDF, TXT/MD/Markdown, DOCX loaders.
- `app/rag/splitter.py` — Markdown H1/H2/H3-aware split followed by recursive character splitting; recursive splitting for other formats.
- `app/rag/embeddings.py` — cached `OpenAIEmbeddings`; true thread-safe 256-entry LRU keyed by endpoint/model/revision/text SHA-256; client reuse.
- `app/rag/query_processor.py` — Layer 0 regex quick replies; Layer 1 JSON route/intent/rewrite/direct answer with legacy parser; malformed output and exceptions fail open to RAG.
- `app/rag/context_manager.py` — authoritative server memory, client-tail reconciliation, separate pending-compaction complete-turn buffer and recent Sliding Window, count/token-triggered strict schema-v1 rolling summaries with typed outcomes, deterministic prompt budgeting and pair-preserving truncation.
- Keep raw upload turns available for local display. Omit them from client history, mask persisted exchanges for ordinary chat and compaction, and skip recognizable legacy upload pairs before merging a client tail. The SQLite upgrade adds `conversations.summary_uploads_redacted` so older summaries that may include such data are excluded until rebuilt. Filter protected uploads and likely resumes from unrelated remote retrieval and recovery, too.
- `app/rag/conversation_store.py` — SQLite WAL store; full messages plus structured summary cursor/schema/revision/token metrics and coalesced durable `conversation_memory_jobs`; exchange/job atomic commit, leases/retries, legacy half-turn cursor repair, schema migration, busy timeout, striped locks and `turn_id` idempotency. Read/delete failures propagate so APIs can distinguish storage errors from empty/404 results.
- `app/rag/memory_worker.py` — process-local single worker for durable rolling-summary jobs; startup backfill, lease recovery, exponential retry/dead state, graceful stop and user-query-aware admission.
- `app/rag/bm25.py` — shared Qdrant `qdrant/bm25` document/query construction; multilingual tokenizer and language configuration must remain identical at ingest and query time.
- `app/rag/vectorstore.py` / `retriever.py` — cached Qdrant access plus backward-compatible dense, BM25-only and dense+BM25 RRF/DBSF retrieval; Hybrid collections use named dense/sparse vectors while legacy collections keep unnamed dense vectors.
- `app/rag/reranker.py` — explicit `RerankCandidate(document, retrieval_score)` contract with a backward `vector_score` alias; NoOp, Cross-Encoder and legacy keyword Fusion; safe first-stage fallback.
- `app/rag/prompt.py` / `chain.py` — untrusted-memory/context boundaries and LCEL sync/async generation.
- `app/rag/query_logger.py` — thread-safe JSONL query traces with conversation/turn/routing/stage timings.
- `app/core/background_tasks.py` — bounded fixed worker executor, queue backpressure and graceful shutdown.
- `app/core/inference_coordinator.py` — tracks active interactive requests and admits new background summary inference only while the user path is idle.

### Ingestion

- `app/rag/ingestion/checksum_store.py` — authoritative SQLite `document_registry`, atomic version activation, durable predecessor-cleanup queue, stable collection-scoped IDs and legacy migration.
- `scripts/benchmark_upload_embeddings.py` compares repeatable synthetic Chinese workloads against loopback embedding services. Use `--file-workers` to hold file concurrency fixed. This measures embedding only and does not reindex. See `docs/benchmarks/embedding-2026-12-12.csv` and the benchmark DevLog.
- `app/rag/ingestion/batch_embedder.py` — OpenAI-compatible embedding requests through a process-wide bounded executor; validates response indexes and restores original batch/chunk order.
- `app/rag/ingestion/bulk_writer.py` — metadata/count/dense-sparse schema validation, deterministic versioned point IDs, synchronous batched upsert, optional same-point named dense + BM25 sparse vectors, exact version/ID deletes, document listing.
- `app/rag/ingestion/ingest_pipeline.py` — scan → identity/version → load/split → embed → new Qdrant version → atomic registry activation/cleanup enqueue → idempotent predecessor cleanup; explicit upload batches can use bounded independent-document workers while the outer lifecycle lock remains held; exact rollback, pending-cleanup retry, legacy upload adoption and safe removed-file reconciliation.
- `app/utils/file_utils.py` — async-offloaded bounded upload writes/content checks, UUID storage, extension/content/relative-path validation and deletion restricted to `data/raw`.

Standalone upload identity is the normalized original filename. Folder upload identity is the normalized browser relative path, so `backend/README.md` and `frontend/README.md` remain distinct and a replacement now requires the current version on HTTP uploads. Default collisions are guarded, and an unchanged upload reuses the registered original. Relative paths are metadata/identity only; bytes remain under UUID names in `data/raw`. Directory CLI identity is the canonical path. Qdrant and SQLite do not share a transaction; the code writes the new Qdrant version first, atomically activates it with a durable SQLite cleanup record, then retries predecessor cleanup. This is a local saga, not distributed ACID.

- `app/services/upload_receipts.py` stores 32 recent batches per collection in SQLite `upload_receipts`. A submitted position maps to an exact ID and version or failure. Do not backfill from filesystem timestamps, older batches or directory scans.
- `GET /documents` lists manual uploads first. SQLite `document_upload_order` retains the latest successful position per current upload independently of receipt retention. Bootstrap from valid receipts. Remove stale ranks on deletion or replacement. Preserve manifest order inside a batch and use registry time for older unranked uploads. The library defaults to this order, with folder grouping as an option. These changes need no new packages, embedding changes or reindex.
- `POST /documents/delete-batch` accepts 1–100 distinct document IDs with expected versions. Validate within the in-process ingestion lock. Never fall back to matching by path for a bulk action. Keep directory originals.

- `app/services/document_recall.py` resolves persisted file selections, new-turn document sets and scoped references before ordinary retrieval. Only local receipt metadata defines the set. Model hints must be literal and cannot select paths. `upload_receipts.previous_match` may suggest an older matching upload for confirmation, never silently replace an explicit batch.
- `app/services/upload_intent.py` handles recent upload commands and anchored follow-ups. A classifier asking to clarify must stop before any body read. `ConversationStore.recent_exchanges` looks at up to three completed pairs for older conversations. Never use assistant prose, client history, unrelated retrieval sources or model-supplied paths as file authority. Stop on topic changes. Require fresh per-turn permission for remote filename disambiguation.
- `app/services/recent_uploads.py` resolves receipts, reports `uploads` and `upload_count` locally, and reads `upload_summary` or `upload_question` against active versions. A list shows up to 12 entries. A read page includes up to 24 active documents. Keep `upload_position` distinct from the zero-based paragraph `claim_index` and persist `upload_has_more` only for a continuation. Metadata-only sources are not evidence. Filtered sources carry `upload_scope` on the first item. Keep the confirmed subset across list, count, paging and elliptical requests. Document choices have local 1-based option numbers distinct from original receipt positions.
- `app/services/upload_digest.py` reads one file at a time locally or up to three per cloud request group, then orders only checked notes. `rag_service.py` streams file progress and cancels further submissions when disconnected. Recheck the active receipt after generation. No index schema or embedding concurrency change.
- `upload_batch_id` can select an existing receipt in the configured collection. Require per-turn `allow_remote_upload` before using cloud reading. Reuse `workspace/reading.py` and verify quotes, facts and active versions. A long-file summary must state that it uses excerpts. Preserve negation and numeric units when normalizing a paraphrase.

### Frontend

产品以桌面端为主。功能设计、开发和验收优先保证桌面窗口下的操作体验。默认无需专门适配或验收手机端。

- `frontend/src/uploadChat.js` and `components/UploadLinks.jsx` display the server file list once with direct original/summary actions. Show the remote filename/excerpt notice before sending. `Thread.jsx` links each statement to its own source even when display order differs from upload order. `useChat.js` restores an active upload chat in the current tab. Never summarize on upload, page load or conversation restore.
- `Composer.jsx` and `ClarificationCard.jsx` require a fresh opt-in for cloud form reading. Render field actions only on complete, cited sections. Keep the ordinary prose view for streaming and old replies. `SourceChunk.page` and `claim_index` are zero-based.

- `frontend/src/App.jsx` — responsive shell, theme and sidebar preferences, shortcuts, document count and current chat model. `presentation.js` formats labels, history and document names. Only the local Splash ID `local/UD-Q4_K_M` maps to `本地-Qwen4`. Cloud labels preserve the configured model ID.
- `frontend/src/useChat.js` — conversation lifecycle, server recovery, abortable SSE, pending clarification and client message tail.
- `frontend/src/components/` — Composer (prompt suggestions, IME, smart/forced retrieval and `@rag`), Thread (Markdown, steps, warnings and statement-specific source actions), Sidebar (groups and search), Upload (folder preview and batch results), Library (version-checked selection and deletion), Settings (appearance and dependency readiness), Dialog and Icon.
- `frontend/src/components/Library.jsx` opens the lazy `DocumentPreview.jsx` and its CSS. The authenticated Blob request in api.js supports local PDF display, plain text, download and Markdown with react-markdown plus remark-gfm. Raw HTML and embedded images are disabled.
- `frontend/src/clarification.js` — match statements, order readable excerpts, build invitations and split literal quotes. `components/SourceReader.jsx` and `SourceReader.css` provide the latest answer invitation, compact history actions and a native dialog with a mobile bottom sheet. `CopyButton.jsx` handles answer, quote and excerpt copying. The reader uses existing sources without another API request.
- `frontend/src/folderUpload.js` — asynchronous File System Access/WebKit directory traversal, extension/system-file filtering and relative-path duplicate detection.
- `frontend/src/importPlan.js`, `components/Upload.jsx` and `components/Library.css` handle NFC collision planning, copy/skip/guarded replacement, import results and retry. Snapshot drag handles before the first await. Preserve all original names when allocating suffixes. Never automatically retry destructive operations.
- `frontend/src/streamPresentation.js` — stable phase updates including warnings, failed-stage marking, elapsed-time extraction and chunk-to-document Source tag grouping.
- `frontend/src/api.js` — configurable `VITE_API_BASE_URL`, optional API key, sequential 20-file multipart upload batches with relative-path manifests, Axios JSON calls and abortable fetch/SSE reader.
- `frontend/src/App.css` — light/dark themes, responsive layout, dialogs and reduced-motion/transparency/contrast preferences. Raw evidence, user text and code preserve formatting.
- `frontend/src/index.css` — CSS reset, system fonts and color scheme. `frontend/public/mark.svg` and `orb.svg` are local assets.
- `frontend/.dockerignore` — excludes local Vite env files, dependencies and build output from the frontend image context.
- `frontend/Dockerfile` / `frontend/nginx.conf` — multi-stage production build and SPA serving.

App.jsx still coordinates the UI. components/ClarificationCard.jsx and EvidencePanel.jsx share literal excerpts, with phase and document labels in Chinese. sessionStorage stores only the active pending conversation ID. Free-text hints may elicit one targeted confirmation but never lock a group. Chinese greetings use a local keyword reply. Browser artifacts under output/playwright are ignored.

### Chinese meeting development

The legacy English training samples, reports and local_rag_docs / local_rag_docs_hybrid_v1 indexes have been retired. Use the prepared VCSum corpus and local references.

- For VCSum run `python scripts/prepare_vcsum.py` and `python -m scripts.verify_vcsum`. Only index `data/processed/vcsum/v1/corpus` into the isolated hybrid collection `memory_zh_v1`. See evaluation/README.md for local evaluation commands. Keep raw data, references and reports out of Git.
- The version fingerprint includes the grouping schema and relative source. Directory scans preserve relative paths. The reserved `vcsum-<id>/transcript.md` layout uses a meeting group and zero-based utterance IDs, folder paths use project groups and loose files use document groups.
- `retrieve_relevant_documents(group_id=...)` scopes all retrieval modes, including both fusion prefetch branches. Versioned points are checked against a batched SQLite snapshot with at most two refills. Legacy unversioned payloads remain compatible. The HTTP query contract is unchanged.
- Splash works with the existing OpenAI-compatible chat adapter. RAG_API_PORT configures the Compose host mapping only. For Vite set VITE_API_BASE_URL in frontend/.env.

### Phase 2 memory recovery

- MEMORY_RECOVERY_ENABLED defaults to true at startup. app/rag/query_processor.py validates user spans in the existing single route call. app/schemas/clarification.py defines recovery-only models. No model-supplied group filters.
- app/services/rag_service.py shares RetrievalPlan between sync and SSE. The recovery route requests at least 20 results and can rank the whole pool via rank_all. app/rag/candidate_aggregator.py returns at most 3 supported groups with 3 independent evidence chunks each. The normal generation and sources limits remain separate.
- Only recovery responses include an optional recovery object or a recovery SSE event. frontend/src/api.js forwards it to onRecovery when provided. ClarificationCard and EvidencePanel show inline candidate evidence. Thread and SourceReader show the sources of completed answers. Run python -m evaluation.run_candidate_eval against the local memory_zh_v1 development collection. Reports stay in data/processed/vcsum/results/.
- No extra dependencies or database migrations. See tests/test_candidate_aggregator.py for the offline contracts.

### Evaluation

- `evaluation/run_retrieval_eval.py` — production retriever runner; compares dense/BM25/hybrid modes and records index schema, fusion/prefetch and BM25 configuration in the `retrieval-eval-v1` provenance alongside `metric_semantics_version=evidence-label-v2`, dataset hash and Git state.
- `evaluation/retrieval_metrics/matching.py` — stable evidence labels; unmatched gold remains in the denominator.
- `evaluation/retrieval_metrics/evaluator.py` — evidence-level Recall/Precision/MRR/NDCG while preserving original ranks; chunk-level context quality.
- `evaluation/retrieval_eval_pipeline.ipynb` — deterministic demo/live analysis and multi-experiment comparison; LIVE Rerank records attempted/applied/fallback, DEMO disables Rerank, primary metrics use only top K, and comparison rejects incompatible provenance.
- `data/processed/vcsum/v1/references/retrieval_dev.jsonl` — 10 local Chinese labels from the prepared development release.
- Notebook runtime packages (`pandas`, `matplotlib`, `seaborn`, `jupyter`, `nbconvert`) are pinned in optional `requirements-eval.txt`; the backend image installs only `requirements.txt`.

Historical reports without `metric_semantics_version=evidence-label-v2` are not comparable to current results. Do not cite their scores as current evidence.

- Phase 3 engine: app/rag/recovery_pipeline.resolve bounds a task to two clarifications and one additional search. evidence_evaluator validates model-selected literal spans in the budgeted prompt. clarification.ask builds options from verified quotes only.

- Phase 4: ADAPTIVE_CLARIFICATION_ENABLED defaults off and requires MEMORY_RECOVERY_ENABLED. Both query endpoints accept optional feedback (session_id, revision, option_id). app/rag/feedback.py resolves pending choices before routing. app/rag/clarification_store.py checks revisions and stores the task atomically with the exchange. Stale choices produce 409 or an SSE error. Conversation detail restores the current pending clarification. Final answers have verified literal evidence. Explicit comparisons stay on standard RAG. `evidence_evaluator.scope_choice` checks competing recalled groups before answer generation using concrete clue coverage and unique literal evidence. Distinguish explicit selections from soft hints. SSE reports `scope` separately from evidence validation. File clarification uses the same revisioned store with `kind=documents` and operates independently of the deployment flags for meeting/project recovery. Restore both variants through `app/schemas/conversation.py`.

- Phase 6: evaluation/run_recovery_eval.py runs paired A–E plus E+ on independent memory_eval_zh_dev_v1 and memory_eval_zh_test_v1 collections only. python -m evaluation.recovery_metrics scores complete local trials. Keep cases, excerpts, transcripts and per-case results under ignored data/processed/vcsum/recovery. docs/memory-recovery-evaluation.md records the frozen v1 limitations.

- 启动RAG.command activates localrag and calls scripts/run_memory_demo.py --open. The macOS launcher can reuse an existing page or wake installed local apps and the existing Docker container. --check probes dependencies without starting services.
- scripts/run_memory_demo.py starts local Vite 5173 and API 8001 with per-collection CONVERSATION_DB_PATH, ADAPTIVE_CLARIFICATION_ENABLED=true and EVIDENCE_OUTPUT_TOKENS=1536 (ordinary server default 768). Use --projects for the separate development index and simulated interface example, omit it for the 22 original meetings. No modifications to .env. Both modes use real collections.

- With adaptive clarification on, query_processor.py asks for a topic or speaker when only recency and attendance are supplied. If proposed citations are invalid, evidence_evaluator.py can ask about independent literal options from multiple matching meetings. The recovery limits and version checks still apply. The SSE retrieval message reflects the final action.
- Phase 7: `app/rag/prompt.py` and `evidence_evaluator.py` ask for 1–3 statements with aligned literal spans. `answer_guard.py` checks copied passages, times, quantities, units, uncertainty and polarity. A single text-only rewrite can use the question and independent verified excerpts. Each paragraph must pass the same checks against its fixed quote. Explicit quote requests skip rewriting. Injected judges must supply their own rewrite callback. `recovery_pipeline.py` separates paragraphs with blank lines and labels fallback excerpts. Preserve `claim_index` in JSON, SSE and history. Keep a flat fallback in Thread for older messages.
- `evaluation.run_recovery_eval --production-only` runs E+ only. `evaluation.recovery_metrics` writes `metrics-v2.json` with gold fact coverage and statement binding. `evaluation.review_recovery_answers` is a separate local-only, paired model review. Keep raw reviews under the ignored run directory. See `docs/grounded-answer-evaluation.md`.

### Product V2

- `app/rag/recognition.py` prepares at most one additional set of literal, distinctive cues across the same groups in the same order. Only the pending question exposes `has_alternative` and `cue`. The private reserve lives in `RecoveryTask`, is consumed on feedback and uses the existing revision and version checks. The two-question limit includes swapping cues.
- `启动RAG工作台.command` runs `scripts.run_memory_demo --workspace --open` with separate ports 5174/8002, database, sessionStorage key and `workspace_zh_v2` collection. `examples/workspace/` contains original fictional material. It is isolated from VCSum and the development and holdout evaluations.

- `app/api/workspace.py` exposes `GET /workspace` and `POST /workspace/ideas`. `app/services/workspace/library.py` binds samples to the active registry, original reader and versions. Only the local loopback model may make automatic background suggestions. `frontend/src/workspace/` renders the dynamic home and `#/workspace`. Revalidate after uploads/deletions.

- `POST /workspace/timeline` builds at most 120 events for up to 24 selected versions. Preserve unknown dates and explicit revisions. Only compare like fields within one project or explicitly selected loose files. Browser review IDs are revision-bound and never change the files. `app/rag/record_facts.py` also checks selected-group citations in chat.

- `POST /workspace/read` and `GET /documents/{document_id}/content` pin a single registered version. Expose `X-Document-Version` for the reader. Keep `SourceChunk` identities through new and saved answers. Verify quote offsets only on the submitted evidence window. Never send reading context to a remote provider without explicit opt-in.

- `POST /workspace/brief` recomputes the selected timeline. Send only eligible records to the model. Preserve disputed fields as personal choices with all relevant citations. Weekly summaries use the chosen seven-day range. Client drafts remain in tab memory and can be copied or downloaded.

- Both launchers and `--check` respect `LLM_PROVIDER`. Skip Splash in cloud mode. Keep `CLOUD_MEMORY_WORKER_ENABLED` off unless history backfill and automatic summaries are explicitly intended. Never include credentials in logs or frontend settings.

- `python -m evaluation.run_workspace_eval --index` exercises only the eight fictional samples in `workspace_checks_zh_v2`. Require `--allow-cloud` for remote generation and `--publish` to update the checked-in aggregate `frontend/src/evaluation/workspace.json`. Acceptance.jsx shows task and boundary checks separately from the historical meeting experiment.

- `app/services/workspace/lookup.py` resolves a narrow question about a named project or an immediately preceding, verified project answer. Share the timeline’s change/conflict rules. Use only the server’s most recent saved citations for short follow-ups, never a client-provided scope. In Thread.jsx only link to a single project with all references current.

- The catalogue may expose a `project_question` from local project previews. Keep shared-topic recall suggestions distinct and never auto-send a suggestion. Remote selection explanations and summaries must remain opt-in.

- Workspace report schema 2 contains two paired project-selection examples and four chat consistency cases. Preserve missed picks and exercise ordinary and follow-up questions. See `docs/product-v2.md`. Brief tests check claims separately from hash identifiers.

- Conversation summaries may include the last reply’s single cited project/meeting (last_source_group) or an unanswered clarification (awaiting_choice). Require same collection, task and final assistant message. No candidate labels or transcripts in the list. Sidebar, search and delete confirmation share the context. This metadata describes saved references, never current document availability.

### Evaluation page

- `frontend/src/evaluation/` is loaded via `#/evaluation`. The current chat and draft remain mounted. Overview and method read the checked-in aggregate snapshot. Review alone requests the matching private replay via the configured API.
- `python -m evaluation.build_showcase --run NAME --date YYYY-MM-DD` validates both six-arm, non-frozen splits against the registry, manifests, recomputed scores and `metrics-v2.json`. Commit only `frontend/src/evaluation/snapshot.json`. Never copy replays, raw prompts or excerpts into the frontend or Git. Run from the repository root. See `evaluation/README.md` for the full procedure.

### Infrastructure and tests

- Qdrant is pinned to `qdrant/qdrant:v1.18.2` in Compose. Hybrid rollout must use a new collection with `RETRIEVAL_INDEX_SCHEMA=hybrid`; do not point that schema at the legacy unnamed-vector collection.
- The full Compose profile uses `host.docker.internal` for host-local LLM/embedding services.
- Root and frontend-specific `.dockerignore` files keep local env files and tool configuration out of Docker build contexts.
- Python runtime/evaluation packages in `requirements.txt` / `requirements-eval.txt` and frontend packages in `package-lock.json` are version-pinned inputs.
- `.github/workflows/ci.yml` runs Python 3.11 tests plus Node 22 frontend logic tests, lint and build.
- Current offline suite: 600 Python unittest cases plus 88 Node frontend tests. They mock external boundaries and do not prove real model/Qdrant/browser/load behavior.

## Dev log habit

After every completed coding task (bug fix, feature, refactor), generate a structured DevLog in `logs/` named `DevLog-YYYY-MM-DD-简短描述.md`.

Use `logs/DevLog-2025-04-30-文档管理API.md` as the structural reference. Include date, tags, overview, changed files, API design, implementation details, dependencies, verification, edge cases and impact analysis. The `.continue/rules/dev-log.md` rule also applies.

## AGENTS.md maintenance

After every code change except log-only changes, update this file to reflect endpoints, dependencies, responsibilities, architecture and test count. Stale architecture guidance is worse than none.

## 校招准备文档维护

`校招准备.md` is the user's on-demand campus-recruiting study guide. Do not update it as routine maintenance.

Only update or rebuild it when the user explicitly asks to update, refresh, rewrite or regenerate the “校招准备” file. When triggered:

1. Read all `logs/DevLog-*.md` files and `logs/项目说明与进度.md`.
2. Inspect current code and configuration; clearly distinguish superseded history from current behavior.
3. Keep it detailed, beginner-friendly, interview-oriented and easy to memorize.
4. Cover purpose, architecture, data flows, module responsibilities, iteration timeline, decisions, tradeoffs, failures/fallbacks, evaluation semantics/results, limitations, roadmap, high-frequency questions, oral versions and revision checklists.
5. Never present aspirations, historical bugs or old evaluation numbers as current capability.
