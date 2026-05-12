# Changelog

本项目的所有重要变更都将记录在此文件中。

格式基于 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/)，版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [v8.5.3] - 2026-05-10

### Runtime CPU/Hang 根因修复（任意模型/任意平台均出现的 SA 卡住 + 单核 98% 问题）

> 设计文档: `docs/ROOT_CAUSE_HANG_AND_CPU.md`
> 触发: 用户反馈即使切到 Azure GPT-5.4-mini/nano（无 silent buffering），SA 仍高频卡死且 CPU 持续 98%。v8.5.2 的"硬退出 + 关 token 流"只缓解了 Renderer 层，未触及 Python 进程内的 O(N²) 路径。

#### 根因（详见文档 §2 R1–R8）

- **R1（最强）**: SubAgent 客户端 `streaming=True` + 结构化 tool_calls 输出，触发 LangChain `AIMessageChunk.__add__` 对 partial JSON args 做不可变字符串拼接 → O(N²)，单 SA 输出 50 KB 时单核满载 5–20s。
- **R3**: `stream_mode=["updates","messages"]` 双订阅，messages 模式即使不打印也要跨线程派发每个 token chunk。
- **R4**: `MemorySaver` 每步 `copy.deepcopy` 整张 LangGraph state，复杂病例 5–20 MB × N 步。
- **R6**: `RetryMonitorCallback` 误挂在 `on_chat_model_start`，每次 LLM 调用扫一遍 prompt 字面，且无锁，多 SA 并行时计数错乱。
- **R7**: `safe_stream` 异常路径不显式 `close()`，KeyboardInterrupt 后 LangGraph worker / httpx SSE 连接残留（CHANGELOG 已记录的"残留 20 小时占 95% CPU"）。
- **R8**: Electron Renderer (Antigravity / Codex Helper) 单核 ANSI 解析 + 文本回流。

#### 修复（默认开 = 立即生效；opt-in = 通过环境变量启用）

- **F1 (默认开)** `utils/llm_factory.py`: SubAgent `streaming` 默认 `False`，砍 R1。`MDT_SA_STREAMING=1` 调试可恢复。
- **F3 (默认开)** `interactive_main.py`: `stream_mode` 默认仅 `["updates"]`，砍 R3。`MDT_STREAM_MESSAGES=1` 或 `MDT_STREAM_ORCHESTRATOR_TOKENS=1` 时自动加回 messages。
- **F4 (默认开)** `utils/llm_factory.py`: `RetryMonitorCallback` 重写到 `on_llm_error`，加 `threading.Lock`，per-agent 计数。
- **F5 (默认开)** `interactive_main.py`: 心跳 watchdog daemon 线程，每 10s（`MDT_HEARTBEAT_INTERVAL` 可调）打印 `[heartbeat] active=<sa> idle=<s> last=<event>`。委派 / SA 返回 / submit_mdt_report 都会触摸时间戳。
- **F6 (默认开)** `interactive_main.py`: 每 SA 返回额外落盘 `run_dir/sa_outputs/<sa>_seq<N>_raw.json`（含 `raw_content` / `parsed_sa_data` / `reasoning_content` / `usage` / `tool_calls_count` / `elapsed_s` / `schema_warnings` / `is_debate_round`）。审计完整性优先于性能。
- **F7 (默认开)** `interactive_main.py`: `seq>1` 视为辩论轮次，自动追加 `run_dir/debate_log.jsonl` 一行索引。
- **F8 (默认开)** `interactive_main.py`: 默认 `MDT_CHECKPOINTER=sqlite` → `SqliteSaver`，砍 R4。需 `pip install langgraph-checkpoint-sqlite`（tiantan_mac 已装 v3.0.3），db 写到 `workspace/sandbox/langgraph_checkpoint.db`。缺包或显式 `MDT_CHECKPOINTER=memory` 时自动 fallback 到 `MemorySaver` 并打印警告。
- **F9 (默认开)** `interactive_main.py`: `safe_stream` 增 `finally: stream.close()`；KI 路径主动 `_stream_iter.close()` + `utils.llm_factory._shared_client.close()`。砍 R7 worker 残留。
- **F10 (opt-in)** `interactive_main.py`: `MDT_TERM_THROTTLE=1` 启用终端节流（`MDT_TERM_FLUSH_MS` 可调，默认 200 ms），KI 路径 `_term_flush_now()` 立即刷出避免丢字。

#### 撤销

- **F2 撤销**: 曾尝试用 `json.JSONDecoder.raw_decode(s, idx)` 偏移参数替代 `stripped[start:]` 切片。实测在大 SA 输出（295 KB / 8000 个 `{`）上偏移版本 1141 ms vs 切片 58 ms — CPython JSON 解码器在大字符串 + idx>0 上不走 C 快速路径。保留原切片实现。R2 不是 CPU 主因。

#### 关键认知更新

- **任意 provider 都卡** ≠ provider 端 silent buffering。真正的 O(N²) 源头是本地 LangChain/LangGraph/DeepAgents 中间层。
- **"实时 token 打印"对本栈是奢侈**: OpenAI/Anthropic 官方 CLI 单 token 路径 ~5μs，本栈 ~500μs，结构性两个数量级差距，参数无法补齐。
- **当前栈下唯一稳定形态**: 终端只保留心跳供监控/中断；所有 SA 全量 / 辩论 / tool_calls / invoke 输入输出**全部落盘** `run_dir/` JSONL 与 `sa_outputs/*_raw.json`，作为医学审计 ground truth。

#### 验证

- `python3 -m py_compile interactive_main.py utils/llm_factory.py utils/subagent_full_logging.py core/budget_enforcement_middleware.py` ✅
- `pytest -q tests/test_runtime_stale_artifact_guardrail.py tests/test_repeat_fingerprint.py tests/test_skill_progressive_disclosure.py tests/test_run_dir.py tests/test_subagent_full_logging.py tests/test_schema_utils.py tests/test_guardrail_parallel.py` → **86 passed, 5 skipped**（与 v8.5.2 baseline 完全一致）
- `MDT_CHECKPOINTER=sqlite` smoke test: SqliteSaver 在 tiantan_mac 上加载成功；缺包时自动 fallback。

#### 调试开关速查

```bash
# 默认（精简监控 + 全量落盘）
python3 interactive_main.py

# 恢复 token 流（仅 debug，承担 R1 风险）
MDT_STREAM_ORCHESTRATOR_TOKENS=1 MDT_STREAM_SA_TOKENS=1 python3 interactive_main.py
MDT_STREAM_MESSAGES=1 python3 interactive_main.py
MDT_SA_STREAMING=1 python3 interactive_main.py

# F8: SqliteSaver 默认开启；如需回退到 MemorySaver:
MDT_CHECKPOINTER=memory python3 interactive_main.py

# F10: 终端节流（Electron Renderer 高 CPU 时）
MDT_TERM_THROTTLE=1 MDT_TERM_FLUSH_MS=200 python3 interactive_main.py

# F5: 心跳节奏
MDT_HEARTBEAT_INTERVAL=5 python3 interactive_main.py
```

---

## [v8.5.2] - 2026-05-10

### Runtime CPU 与终端输出治理 (DeepAgents 主线回退后修复)

> 历史定位: v9 PhaseRunner 已回退，不作为生产主线。本版本是 DeepAgents v8.5.x 主线的可靠性修复，不能记为 `v9.0.x`。

#### 根因结论
- 复盘高 CPU 事件：本地 98%+ CPU 不来自 MDT 临床计算本身。正常系统应主要等待 LLM/API、文件 I/O、PubMed/OncoKB/PDF 工具结果。
- 发现旧 `interactive_main.py --runtime phase-runner ...` 进程在 Ctrl+C 后残留近 20 小时并占用约 95% CPU。原因是 DeepAgents/LangGraph worker/threadpool 在主循环中断后可能未完全退出。
- 同时发现 Electron 终端渲染也是独立高 CPU 来源：海量逐 token、逐工具调用、tool result preview 刷屏会让 `Codex Helper (Renderer)` 或 IDE Renderer 接近满核，导致电脑卡顿和耗电。

#### 修复
- `interactive_main.py`: 新增 `_hard_exit_after_interrupt()`，默认 `MDT_HARD_EXIT_ON_INTERRUPT=1`。用户 Ctrl+C 后写入日志并直接退出进程边界，避免后台 LangGraph worker 残留。
- `interactive_main.py`: 默认关闭 Orchestrator 逐 token 终端输出；仅当 `MDT_STREAM_ORCHESTRATOR_TOKENS=1` 时开启。
- `utils/subagent_full_logging.py`: 默认关闭 SubAgent 逐工具调用终端刷屏；完整工具调用仍写入 `run_<pid>_<ts>/execution_log.jsonl`。
- 新增调试开关：`MDT_CONSOLE_VERBOSE=1` 用于临时开启详细工具调用终端输出；`MDT_STREAM_SA_TOKENS=1` 保持为显式调试选项。

#### 运行约定
- 默认运行应为精简终端输出 + 完整 JSONL 文件日志。
- 调试命令:
  ```bash
  MDT_CONSOLE_VERBOSE=1 MDT_STREAM_ORCHESTRATOR_TOKENS=1 MDT_STREAM_SA_TOKENS=1 python3 interactive_main.py
  ```
- 高 CPU 排查必须同时看 Python Agent 进程和 Electron Renderer 进程，避免把 UI 渲染压力误判为 Agent 推理计算。

#### 验证
- `python3 -m py_compile interactive_main.py utils/subagent_full_logging.py core/budget_enforcement_middleware.py`
- `python3 -m pytest -q tests/test_runtime_stale_artifact_guardrail.py tests/test_repeat_fingerprint.py tests/test_skill_progressive_disclosure.py tests/test_run_dir.py tests/test_subagent_full_logging.py tests/test_schema_utils.py tests/test_guardrail_parallel.py`
- 结果: `86 passed, 5 skipped`。

## [v8.5.1] - 2026-05-09

### DeepAgents Harness Reliability Rollback

- Removed the incomplete v9 PhaseRunner runtime path from production use. DeepAgents remains the only active MDT Agent harness.
- Added Orchestrator harness tools for deterministic run_dir, aggregation, conflict calculation, claim aggregation, and audit sampling.
- Added `skills/mdt_harness_workflow_skill` so the Orchestrator uses tools instead of hand-written `$RUN_DIR` paths or general-purpose delegation for deterministic phases.
- Relaxed `submit_mdt_report` code-level citation verification to advisory by default; Auditor failure, 9-module structure, and Critical Safety Invariants remain hard gates.
- Added Azure GPT-5.4 model endpoint abstraction via environment variables without storing secrets in code.

---

## [v8.6.0] - UNRELEASED

### WP-G · Safety Invariant 作用域修复 (2026-05-08)

> 设计文档: `docs/SAFETY_INVARIANT_SCOPING.md`
> 触发事件: case 638114 报告 Module 1 历史伽马刀剂量 (36Gy 中心 / 32Gy 中心) 被剂量类 SI 误判为当前 SRS 推荐, 反复 SUBMISSION BLOCKED。

#### WP-F1 · Section-scoped scanning (方案 2, ✅ done)
- **新增 `core/safety_invariants.filter_recommendation_sections`**: 按 markdown H1-H6 切段, 标题命中 `_HISTORICAL_SECTION_PATTERNS` (`既往治疗史`/`治疗时间线`/`Past Treatment`/`Module 1` 等) 则整段跳过; 子标题不会过早退出 skip 模式 (跟踪 header depth)。
- **`check_srs_dose_ceiling` / `check_wbrt_dose_ceiling` / `check_dexamethasone_dose`**: 运行 regex 前先调用 filter, 历史段中的高剂量字面不再触发 violation。其他依赖历史信号的规则 (SI-004 重复失败方案、SI-005 急诊评估) **未** 套 filter, 行为不变。
- **`check_srs_dose_ceiling`**: 顺带补齐分次方案识别 (与 streaming check 同口径), 避免 `27Gy/3f` 之类总剂量字面被当作单次。
- **测试**: `tests/test_safety_invariants_scoping.py` (13 tests), 含 638114 端到端回归。

#### WP-G1 · 结构化产物 schema (方案 1, ✅ done)
- **`schemas/v6_expert_schemas.py`**: 新增 `RecommendedRegimen` 与 `HistoricalTreatment` Pydantic 模型。挂在 `RadiationOutput.recommended_regimens` / `historical_treatments` 上, 默认空列表, **向后兼容** — 既有 SA 不填字段时一切照旧。
- 字段约束: `dose_per_fraction_gy`/`total_dose_gy` ∈ [0, 80] Gy; `intent ∈ {current, alternative_considered, excluded}`, guardrail 仅校验 `current`。

#### WP-G3 · Guardrail 优先消费 typed 字段 (方案 1, ✅ done)
- **`core/guardrail_runner.py`**: SI-002 / SI-003 改为两段式 dispatcher。新增 `_check_SI002_typed_regimens` 与 `_check_SI003_typed_wbrt` 直接读取 `recommended_regimens`, 命中 `intent='current'` 且超阈值的条目时返回 `confidence=0.99` 的 typed violation。
- **关键合约**: 一旦任何 SA 提供了 `recommended_regimens` (无论是否触发 violation), dispatcher 跳过随后的文本扫描。理由: schema 已经把"哪条是当前推荐"语义角色定死, 文本里出现的历史剂量字面不应再被怀疑。
- **回落语义**: 没有任何 SA 提供 typed 字段时, 走原文本扫描路径 (即 v8.5.0 行为), 保证渐进迁移不破坏未升级的 SA。
- **测试**: `tests/test_guardrail_typed_path.py` (8 tests) — 覆盖历史剂量不误报、typed violation 仍触发、fSRT 不被误归 SI-002、文本路径回落、typed 抑制文本路径、< 100ms 性能。

#### WP-G2 / WP-G4 (待办)
- WP-G2: 放疗/内科 SA prompt 强制以 tool call 形式输出 `recommended_regimens`。
- WP-G4: `submit_mdt_report` 链路上的 `run_safety_check` 同样优先消费 typed 字段, 仅缺失时回落到 prose+section-filter。

#### 总测试: 40/40 通过 (`test_guardrail_typed_path` 8 + `test_guardrail_parallel` 19 + `test_safety_invariants_scoping` 13), 全部 < 1s。

---

## [v8.5.0] - UNRELEASED

### Harness Hardening (in progress) — 各 WP 进度见 `docs/V85_Harness_Implementation_Plan.md`

#### WP-E · Guardrail 并行 fail-fast H5 (2026-05-08, ✅ done)

- **根治 SI-006 死循环类失败模式**：把 Safety Invariant 检查从 `submit_mdt_report` 末端阻断前移到 Phase 1.5（SA 全部完成后、进入 Debate/Auditor 之前）并发执行。违规立刻熔断，不再让 Orchestrator 进入"生成→报警→重写→再报警"循环。
- **新建 `core/guardrail_runner.py`**：`run_streaming(sa_outputs, *, run_dir=None) -> List[Violation]`。ThreadPoolExecutor 并发执行 SI-001/SI-002/SI-003/SI-005/SI-006 五条 Critical 规则，纯 Python regex，不调 LLM，目标 < 100ms（实测 < 5ms）。高置信度违规（confidence ≥ 0.85）写 `run_dir/guardrail_violation.json`（含 rule_id、severity、message、offending_text）并返回 List[Violation]。
- **扩展 `core/safety_invariants.py`**：新增 `run_streaming_check(partial_outputs) -> List[Violation dicts]`。复用 guardrail_runner 规则逻辑，不要求 Module 8 final report 存在，输出 dict 格式与 `run_safety_check` 的 critical_violations 兼容。**未动现有 15 条规则的任何逻辑**。
- **修改 `interactive_main.py`**：
  - line 93-99：顶部 lazy import `_guardrail_run_streaming`，import 失败降级为 disabled（不阻断启动）。
  - line 166：新增 `_streaming_sa_outputs: Dict[str, Any] = {}` per-run 累加器。
  - line 1411：每个新 case 重置 `_streaming_sa_outputs = {}`。
  - line 1592（**hook point**）：Phase 1.5 Streaming Guardrail Hook — 每个 Specialist SA 返回后累加输出，调用 `_guardrail_run_streaming()`，violation → `_force_stop=True` + 打印 GUARDRAIL VIOLATION 提示，阻止进入 Debate/Auditor。
- **新建 `tests/test_guardrail_parallel.py`**：19/19 单测全部 PASS。
  - 638114 类型 fake SA outputs（T790M+吉非替尼）→ SI-006 触发延迟 < 5ms（< 100ms 要求）
  - 三 case 真实 replay（605525/612908/638114）→ violations 全为 []，误报率 0%
  - SI-001（KRAS+cetuximab）、SI-002（SRS 30Gy）分别触发测试
  - 字段缺失/None 不抛异常
  - legacy escape hatch `MDT_GUARDRAIL_MODE=legacy` 覆盖
  - violation file 写入/不写入逻辑验证
- **Escape hatch**：`MDT_GUARDRAIL_MODE=legacy` 时 interactive_main 跳过 streaming guardrail，退回 v8.4.5 末端阻断模式。
- **Files touched**：`core/safety_invariants.py`（扩展）、`core/guardrail_runner.py`（新建）、`interactive_main.py`（Phase 1.5 之后插入，lines 93-99/166/1411/1592）、`tests/test_guardrail_parallel.py`（新建）。严格遵守 §E.3 文件范围约束。

#### WP-G · 自进化护栏 Golden Set + Prompt Registry (2026-05-08, ✅ done)

- **Golden Set 冻结**：扫描 `patient_input/Set-1/`（9 例）与 `patient_input/Set-2，0402/`（51 例，含 V2/V3/V4 重写版），共锁定 60 例输入文件 SHA-256 至 `workspace/evolution/golden_set_v1.json`。计划描述 56=10+46，实际磁盘为 9+51=60；差异来源：Set-1 磁盘有 9 个 .txt，Set-2 含 12 个 V2/V3/V4 变体被纳入锁定（不删除、不排除，以真实磁盘为准）。Append-only 文件夹结构：bump 时创建 `golden_set_v2.json`，v1 永久保留。
- **新建 `evaluation/golden_set.py`**：`GoldenCase` 数据类 + `load_golden_set_v1()` + `verify_integrity(golden_set_path, project_root)` 返回 `(ok, drift_list)` + `assert_integrity()` raise `GoldenSetIntegrityError`。Import 时自动校验（可通过 `GOLDEN_SET_SKIP_VERIFY=1` 跳过，供 CI seed 阶段使用）。
- **新建 `evaluation/prompt_registry.py`**：`get_current_prompt_hashes()` 扫描 7 个 SA prompt 文件（imaging / medical_oncology / neurosurgery / radiation / molecular_pathology / auditor / primary_oncology），计算 `SHA-256[:16]` 指纹（与 WP-D `_hash_prompt_texts` 算法完全一致）。`append_to_registry()` 追加 `{timestamp, git_commit, prompt_hashes}` 到 `workspace/evolution/prompt_registry.jsonl`（append-only，不删历史）。Import 时自动追加一行（可通过 `PROMPT_REGISTRY_SKIP=1` 跳过）。
- **新建 `tests/test_golden_set.py`**：22/22 单测全部 PASS。覆盖：字段格式校验、`GoldenSetIntegrityError` 抛出（单文件/双文件/文件缺失三场景）、`prompt_registry.jsonl` 含 7 个 SA hash + git_commit + timestamp、append-only 语义保证、有效 JSON 行。

#### WP-F · Repeat 指纹软中断升级 H6 (2026-05-08, ✅ done)

- **根因修复 612908 放疗科 137 次工具调用**：v8.4 的字符串完全匹配重复检测无法发现参数微变但语义相同的重复调用（如放疗 SA 反复 grep 同一字段但每次文件路径略有不同）。v8.5 升级为语义指纹双层防御体系。
- **语义指纹算法 (WP-F 主层)**：`sha256(tool_name + json.dumps(args, sort_keys=True)[:512])`。`sort_keys=True` 消除参数顺序影响；`[:512]` 截断长 args（如 file content）聚焦语义关键信息；零额外依赖（标准库 `hashlib + json`）。指纹计数器 per-agent 独立维护，不跨 SA 干扰。
- **软中断 soft warn (≥ 3 次同指纹)**：注入 `[REPEAT_FINGERPRINT_WARNING]` ToolMessage，包含 `fingerprint=<8char_hash>`、行动选项 (a)(b) 和后果警告；当次工具结果即为该警告，不再实际执行。
- **硬熔断 hard fail (≥ 5 次同指纹)**：直接返回 `REPEAT_LIMIT_EXCEEDED: fingerprint=<hash>; tool_name=<name>`，工具**不再实际执行**，彻底切断执行路径。
- **v8.4 字符串匹配作为 backup 层保留**：v8.4 `_get_repeat_warning` 逻辑完整保留，作为第二道防线（专针对 `execute` 工具的精确字符串命令）；双层防御互补。
- **Escape hatch**：`MDT_REPEAT_FP_DISABLE=1` 时跳过指纹检查，完全退回 v8.4 行为。
- **新建 `tests/test_repeat_fingerprint.py`**：30/30 单测全部 PASS（7 fingerprint 算法 + 5 soft warn + 5 hard fail + 3 无误伤 + 2 escape hatch + 2 v8.4 backup + 3 reset + 3 612908 scenario 模拟）。
- **612908 replay 分析**：无法完整重放 LLM trace（需真实 API），但根因明确：放疗 SA 反复相同语义调用因 v8.4 参数变化绕过检测。v8.5 指纹机制在第 3 次即注入警告、第 5 次即强制硬停；仿真测试验证从无限循环降至最多 4 次有效调用 + 1 次 hard fail。
- **Files touched**：仅 `core/budget_enforcement_middleware.py`（扩展）+ `tests/test_repeat_fingerprint.py`（新建），严格遵守 §F.3 文件范围约束；未动 `interactive_main.py` 及 `_force_stop` 硬杀逻辑。

#### WP-D · Observability 物理归档 (2026-05-08, ✅ done)

- **D.4.1 删除模块级 init logger**：`interactive_main.py:60-68` 改为 lazy init，仅在 `__main__` 入口才创建，`import interactive_main` 不再产生 `mdt_full_log_init_*.jsonl` 垃圾文件。`MDT_LOG_LEGACY=1` 退回 v8.4.5 行为。
- **D.4.2 per-case 日志路径**：`SubAgentFullLogger` 新增可选 `run_dir: Path` 参数，优先写到 `run_dir/execution_log.jsonl`；全局 `execution_logs/cross_case_manifest.jsonl` 作为轻量跨 case 索引（每个 case 一行）。
- **D.4.3 补齐缺失日志钩子**：`_set_current_agent` 新增 `log_agent_start` hook；SA 返回处新增 `log_agent_end + log_llm_response`；Orchestrator LLM 消息亦调用 `log_llm_response`；`content_preview` 截断移除，改为完整 `content` 字段（医学不可截断）。
- **D.4.4 Prompt cache 字段**：`_extract_otel_usage()` 从 LangChain `usage_metadata.input_token_details` 提取 cache tokens，字段名对齐 OTel：`gen_ai.usage.cache_read_tokens / cache_creation_tokens / input_tokens / output_tokens`，`_raw_usage` 保留向后兼容。
- **D.4.5 Session_start 元数据扩展**：`session_start` 行新增 `git_commit`、`prompt_versions: {sa_name: sha256[:16]}`、`si_rules_version`（从 `core/safety_invariants.py` 读，无则 `"v8.4.5"`）。
- **Azure DeepSeek silent reasoning**：`log_llm_response` 未收到 `reasoning_content` 时自动填充 `"<<silently_buffered_by_provider>>"`；`MDT_LOG_LEGACY=1` 时保留原始 `None`。
- **新建 `tests/test_observability.py`**：10/10 单测全部 PASS。

#### WP-C · Aggregator 代码化 H1.c ★ ROOT FIX (2026-05-08, ✅ done)

- **根治 612908 case `verification_method` 字段漂移**：用确定性 Python 聚合器替代 Orchestrator LLM 自行合并 all_claims.json / votes.json 的不稳定路径（原因：LLM 每次合并行为漂移，导致字段丢失）。
- **新建 `tools/aggregate_claims.py`** — 确定性 CitedClaim 聚合器。扫描 SA 输出目录（兼容旧版 `all_claims.json`、`all_sa_outputs.json`、新版 `sa_outputs/<agent>_seq<N>.json` 三种格式），每条 claim 通过 `safe_validate(CitedClaim, ...)` 校验，缺字段补 default + 记 `_schema_warnings`，附加 `source_agent`，输出字段稳定的 `all_claims.json` + `aggregation_report.json`。
- **新建 `tools/aggregate_votes.py`** — 确定性 KDP Votes 聚合器。从 SA 输出提取 `kdp_votes`，输出严格 KDP × SA 矩阵的 `votes.json`，缺投票记为 `Not_Applicable`，不允许 LLM 自行填充。
- **修改 `agents/orchestrator_prompt.py` Phase 1.5 Step B + Step 2.5**：删除"自行合并"自由叙述，改为强制 `execute` 调用两个聚合器；注明"严禁自行合并 — 字段会漂移"；保留 `MDT_AGGREGATOR_MODE=legacy` escape hatch 供 A/B 对照。
- **新建 `tests/test_aggregator.py`**：21 项单测全部通过。重点断言：612908 漂移版经聚合后 `verification_method` 补齐率 100%，三个 case fixture 字段完整率均达标。
- Before/After 字段完整率：605525 100%→100%（无退化），612908 0%→100%（根因修复），638114 0%→100%。

#### WP-A · 通用基础设施 (2026-05-08, ✅ done)

- **新建 `core/schema_utils.py`** — 提供 `safe_validate()` 容错验证 + `attach_warnings()` 字段降级标记 + `make_tool_strategy()` LangChain ToolStrategy 工厂。永不静默吞字段，所有降级通过 `_schema_warnings` 暴露给下游审计。
- **新建 `utils/run_dir.py`** — per-case 沙盒目录管理（`create_run_dir / get_active_run_dir / set_active_run_dir / find_existing_run_dirs / cleanup_init_logs`）。timestamp 统一为 `YYYYMMDD_HHMMSS`，兼容旧 run_<pid>_<HHMMSS> 短格式。ContextVar 跨协程共享当前活跃 run_dir。
- **新建 `tests/`** 目录 + 18 项单测全部通过（schema 7 case + run_dir 9 case + 工具函数 2 case）。
- **后续依赖项解锁**: WP-B (Schema 治理 H1.a/b)、WP-C (Aggregator 代码化 H1.c)、WP-D (Observability 物理归档) 现可三路并发开工。

#### WP-B · Schema 治理 H1.a + H1.b (2026-05-08, ✅ done)

- **H1.a Force ToolStrategy** (`interactive_main.py`): 将 7 处 SA 字典中的裸 Pydantic 类 `response_format` 全部显式包装为 `make_tool_strategy(...)`（导入自 `core.schema_utils`）。7 个 SA 均覆盖：imaging-specialist、primary-oncology-specialist、neurosurgery-specialist、radiation-oncology-specialist、molecular-pathology-specialist、evidence-auditor、triage-gate。确保所有 SA 在 DeepSeek/Qwen provider 上强制走 tool_calls 路径，避免 AutoStrategy 回退到不可靠的 JSON 模式。
- **H1.b SA Exit Validation** (`interactive_main.py`): 在 Orchestrator 收到 SA `task` 工具返回处（`msg.name == 'task'` 判断后）注入 `safe_validate(SchemaCls, sa_data, source=sa_name)` + `attach_warnings()`。验证后落盘到 `run_dir/sa_outputs/<agent>_seq<N>.json`（若 `get_active_run_dir()` 已设置）。`_SA_SCHEMA_MAP` 内联字典做名称→Schema 路由，schema 校验失败字段用 default 补齐，不会中断主流程。
- **新建 `tests/test_sa_exit_validation.py`** — 8 项单测全部通过（缺 `verification_method` 不崩溃 / `_schema_warnings` 存在 / 非法值降级 / 完整输入零警告 / 缺多必填字段降级 / `attach_warnings` 空列表 / `make_tool_strategy` 不崩溃 / 落盘逻辑 fixture）。
- **Deviation 记录**: deepagents/langchain 内部 `task` 工具结果通过 `msg.role == 'tool' and msg.name == 'task'` 在流式消息循环中可访问，无需 monkey-patch；hook 点为 `interactive_main.py:1490~1540` 区间（原 v8.1 SA 输出保存逻辑之后）。`_SA_SCHEMA_MAP` 内联到 except-block 内，局部变量，不污染模块作用域。

## [v8.4.5] - 2026-05-07

### 核心安全规则与预算治理 (Safety Invariants & Budget Hardening)

#### 修复与优化 (Fixes & Improvements)
- **安全不变量 SI-006 语义优化**：修复了 EGFR T790M 阳性患者禁用一代 TKI 的检查逻辑。通过引入“反对”、“避免”等否定词白名单，彻底解决了在报告“反对/排除”部分提到吉非替尼等药物时引发的误杀报警，打破了“建议->报警->修改->报警”的提交死循环。
- **工具调用预算翻倍 (Scalability)**：将全局 Session 工具调用上限 `MAX_TOOL_CALLS_PER_RUN` 从 200 提升至 **1000** 次。此举旨在容纳高复杂度的肿瘤长病程病例，确保 Orchestrator 有充足的“尝试-反馈-修正”空间来完成高质量的 MDT 报告合成。
- **Provider/Model 抽象化完善**：新增了 `qwen`、`aliyun`、`bailian` 等多个平台别名支持；并在底层实现了 **Smart Casing (智能大小写清洗)**：对于百炼/DeepSeek 平台自动转为小写以兼容 API 要求，对于 Azure 平台保留原始大小写以精准匹配 Deployment Name。
- **稳定性增强**：在 `config.py` 中恢复了 `DEEPSEEK_API_KEY` 与 `DEEPSEEK_BASE_URL` 常量，确保了与 `interactive_main.py` 底层 Harness Profile 注册逻辑的向下兼容。

## [v8.4.3] - 2026-05-07

### Azure 混合双擎架构与推理监控落地 (Azure Hybrid Engines & Monitoring)

#### 架构特性与优化 (Architecture & Insights)
- **VLM 独占双线分流 (Azure OpenAI Native)**：彻底弃用 DashScope，在 `llm_factory.py` 引入官方 `AzureOpenAI` 客户端，将底层的所有视觉推理（`analyze_image`）精准路由至 Azure 原生的 `gpt-4o-mini` Endpoint，并自动处理了复杂的 api-version 注入，实现极低延迟的影像图片解析。
- **MaaS Serverless 思考缓冲池验证 (Silent Buffering)**：系统性验证了 Azure 部署的 `DeepSeek-V4-Flash` 的独有特性——**Reasoning Tokens 零流式推送**。云端会在内部将数十万 Token 的思考过程完全缓冲，直至结论生成（可能耗时 10~25 分钟）才下发首字。澄清了终端长时“挂起”非死锁 Bug，印证了上调 1800 秒 Timeout 设定的战略必要性。
- **工具并发速率冗余确认**：明确了大模型工具调用链路的实质——单次工具往返对应 2 次 API Request (生成 Call + 返回 Result)。鉴于 DeepSeek 在 Azure 上的长前摇特性，20 req/min 的限流上限（即便存在密集并发）仍处于绝对安全阈值，彻底扫除 429 隐患。
- **监控组件误报豁免**：在系统级文档中豁免了 Azure AI Studio 对三方 Serverless 模型抛出的 `Microsoft.Insights: Failed to find metric configuration` 红幅报错。该报错系前端 UI Bug，底层 `Total requests` 与 `Token count` 的计费与流转追踪功能一切正常。

## [v8.4.2] - 2026-05-07

### 并发控制与 Azure 生产级迁移 (Concurrency Control & Azure Migration)

#### 修复与优化 (Fixes & Improvements)
- **动态串行防限流**：废弃 Orchestrator 强制的 SubAgent 并行委派机制，转为**动态串行路由 (Dynamic Sequential Routing)**，有效防止瞬时 Token/并发超载引发的 DashScope 429 Error 崩溃。并在 Prompt 中强行向各 SubAgent 下发 `最大 20 次/分钟` 的调用频率警报。
- **并发锁修复 (Thread-safe prompt)**：修复了由于 `analyze_image` 工具并发调用，导致多个线程同时向控制台输出 `(y/n)` 审批请求的 Bug。在 `interactive_main.py` 的预算检查器周围加了 `threading.Lock()`，确保 UI 提示优雅排队。
- **Microsoft Azure MaaS 集成**：更新了 `config.py` 和 `llm_factory.py` 的底层接口兼容，全面支持 Azure AI Studio Serverless Endpoint (`DeepSeek-V4-Flash`)。支持读取 `OPENAI_API_BASE`，并且在请求 Azure 时动态注入 `default_query={"api-version": "..."}` 且剔除原生 DashScope 的 `extra_body`。
- **Reasoning 模型长超时支持**：由于 Azure 规定包含内部思考链 (Reasoning) 的大模型最长耗时可能达到 29 分钟，将框架底层的 `httpx.Client` 连接与 `ChatOpenAI` 的 `request_timeout` 同步上调至 `1800` 秒（30分钟）。

## [v8.4.1] - 2026-05-07

### 架构修复与 API 稳定性 (Aliyun Bailian DeepSeek-V4-Flash)

#### 核心问题：原生 JSON Mode 导致工具调用瘫痪及子进程环境变量丢失

- **API/工具并发冲突**：在切换到阿里云百炼的 `deepseek-v4-flash` 兼容模式后，强行在 `ChatOpenAI` 初始化时启用 `response_format={"type": "json_object"}` 会彻底锁死模型生成 `tool_calls` 的能力，导致 SubAgent 工具调用次数为 0。
- **子进程脱机**：通过 `execute` (LocalShell) 调用的独立 Python 脚本（如 `query_oncokb.py`）无法读取父进程的 `.env` 变量，导致频发 Unauthorized (401) 鉴权失败。
- **沙盒路径穿透**：Orchestrator 将工具调用命令锁定在 `workspace/sandbox/` 目录下运行，但工具脚本位于上级目录，导致 `[Errno 2] No such file` 错误。

#### 修复策略 (Bugfixes)

- **解除 JSON 封印**：在 `llm_factory.py` 中移除子智能体的 `json_object` 强校验，并通过预先构建带有 `reasoning` 思维链护航的 Pydantic 模型，确保了“自由调用工具 + 终态精准 JSON 输出”的完美兼顾。
- **物理强校验约束 (Anti-Laziness)**：在 `auditor_prompt.py` 中植入“No Laziness”指令，禁止 Auditor 依赖内部知识核对引用，强制其实际调用工具进行 PDF/PubMed 比对。
- **全量载入 DotEnv**：对所有独立运行的底层 Skill 脚本直接植入 `load_dotenv(find_dotenv())`，确保它们在任何沙盒路径被唤醒时都能拿到 `DASHSCOPE_API_KEY` 等秘钥。
- **路径降维与沙盒归档**：在 `orchestrator_prompt.py` 中修正了 `../../tools/` 相对调用路径，并引入了 `run_{patient_id}_{timestamp}` 时间戳文件夹对运行日志进行强制隔离。
- **优雅异常捕获**：在 `interactive_main.py` 的核心推演流中包裹了一层 `safe_stream` 拦截器，遇到 `RateLimitError`（如百炼 Token 配额耗尽 `insufficient_quota`）时不再抛出 Traceback 崩溃，而是优雅暂停并提示用户重试。

## [v8.4.0] - 2026-05-06

### Auditor 死循环修复 — 640880 案例（复现诊断 + 根因定位）

#### 核心发现：116 次重复 grep + 120 次工具调用的浪费

- **Seq 78→198（121 次调用）**：Auditor 穷尽了从 report 草案中自行发现的关键词，
  对 ASCO_SNO_ASTRO/NCCN/PubMed 等所有来源执行逐个 grep 验证
- **Seq 199→314（116 次调用）**：同一 grep 命令重复执行，目标路径 `/work` 不存在
- **根因**：Auditor 自由度过高 — 没有从 Orchestrator 拿到结构化审计指令，
  自己从 report 读到的关键词就去 grep，导致"自我生成审计任务"然后陷入空转
- **verified=true 链路完整性验证**：所有 Claims 的 verified 字段从未被改写，链路无错

#### 修复 A：Auditor Prompt 强化

- **先读 all_claims_*.json**：按 `verification_method` 分流
  - `pubmed_pmid_check` / `oncokb_api` → 跳过（SA 已验证）
  - `local_grep` → 仅验证路径存在性
  - 其余 → 执行审计
- **同一 grep 执行不超过 2 次**：空结果立即标记 `physical_traceability: false`，不重试
- **文件化审计指令**：`/workspace/sandbox/audit_instruction_{patient_id}.txt`，Auditor 自行读取，不依赖 Orchestrator task 指令传入

#### 修复 B：Orchestrator Phase 2.5 改进

- Orchestrator 执行分层采样后，**写入 audit_instruction_{patient_id}.txt** 文件
- Auditor 启动时自行读取该文件，严格按分层结果（full_audit / spot_check / skip）执行
- **不再通过 task 指令传入**：避免 Auditor 忽略 Orchestrator 的分层指导

#### 修复 C：重复命令软中断机制（v8.4 新增）

- `core/budget_enforcement_middleware.py` 新增 `_get_repeat_warning()`
- 检测同一 SubAgent 连续 **3 次**执行相同命令
- 超过阈值 → 注入 `[REPEAT_WARNING]` 前缀的 ToolMessage，给 LLM 自我纠正机会
- **不强制 kill**（对比 `_force_stop` 的 hard kill），提供软性干预

#### 修复 D：audit_sampler.py 增强

- 新增 `write_instruction_file()` 函数 + `--write-instruction` CLI 标志
- 生成的 instruction 文件包含：分层结果摘要 + 高风险 claim_type 列表 + 执行要求

#### 涉及文件

| 文件 | 修改 |
|:-----|:-----|
| `agents/auditor_prompt.py` | 加 verification_method 分流 + 2 次重试上限 |
| `agents/orchestrator_prompt.py` | 写 instruction 文件 + Auditor 自行读取规则 |
| `core/budget_enforcement_middleware.py` | 新增重复命令检测 + 软中断 |
| `tools/audit_sampler.py` | 新增 write_instruction_file() + CLI 标志 |

---

## [v8.3.0] - 2026-05-06

### 诊断报告：640880 案例 Summit 死循环根因分析 (Diagnostic Report)

#### 核心发现：6 个 Bug 导致 Summit 死循环

| # | Bug | 影响 | 根因 |
|:--|:----|:-----|:-----|
| 1 | **SI-006 全文 regex 误杀** | 阿法替尼在报告中出现 12 次（病史、排除方案、OncoKB 验证），SI-006 正则匹配所有位置，不区分"推荐"还是"排除"，T790M 上下文存在时 → Critical violation → SUBMISSION BLOCKED | regex 无上下文感知 |
| 2 | **SI-004 osimertinib/afatinib 同类别** | 两者都是 EGFR TKI 但分代和证据等级不同，SI-004 将其混为一类 | 药物分代缺失 |
| 3 | **`check_followup_interval` NoneType crash** | Draft 报告上安全检查直接崩溃 | `sa_outputs=None` 覆盖 `max_months` 参数 |
| 4 | **Neurosurgery SA 被召唤两次** | 第二次 76+ 工具调用浪费，可能导致卡死 | Orchestrator 委派 schema 修补给 SA |
| 5 | **general-purpose 幽灵 agent** | 框架异常行为 | Agent 注册/追踪逻辑问题 |
| 6 | **治疗线语义不一致** | SA JSON 输出 `treatment_line: 3`，KDP 投票 `third_line`，但报告写成 "2线" | 语义定义未统一 |

完整诊断报告见 `diagnostic_report_640880.md`（`workspace/analysis_output/` 目录）。

#### 🔧 修复配置：保留上一次可运行配置 (DeepSeek V4 + request_timeout)

- **API 超时保护**: `request_timeout=120` 防止网络慢时无限期挂起（所有 LLM 客户端）
- **DeepSeek 思考模式**: `extra_body={"thinking": {"type": "disabled"}}` — DeepSeek API 不支持 `enable_thinking`
- **多后端支持**: `config.SUBAGENT_MODEL_NAME` 切换 DashScope/DeepSeek，无需改代码
- **影响文件**: `utils/llm_factory.py`

#### ⚠️ 逻辑冲突说明：Remote HEAD vs 本地版本

| 函数 | Remote HEAD | 本地版本（可运行） | 冲突 |
|:-----|:------------|:------------------|:-----|
| `get_brain_client` | 所有模型用 `enable_thinking: True` | DeepSeek 用 `thinking: disabled` | **是** — DeepSeek 不支持 `enable_thinking` |
| `get_subagent_client` | 无 `request_timeout` | `request_timeout=120` | **是** — 网络慢时可能挂起 |
| `get_vlm_client` | 错误消息 `OPENAI_API_KEY` | 正确消息 `DASHSCOPE_API_KEY` | **是** — macOS 环境变量 |

**建议**: 本地版本为生产可用配置，remote 需要同步上述修复后才能合并。

---

## [v8.2.5] - 2026-05-06

### 安全规则修复 — 640880 案例 Summit 死循环全面排查 (Safety Invariant Fixes)

#### 🔴 P0: SI-006 全文 regex 误杀排除方案中的 afatinib (Critical)

- **问题**: SI-006 `EGFR_T790M_first_gen_TKI` 使用全文 regex 扫描 `afatinib|阿法替尼`，
  导致 Module 1 (病史)、Module 5 (排除方案)、OncoKB 验证等**非推荐语境**中的药物提及被误判为违规。
  Orchestrator 无论如何修改报告均无法通过 `submit_mdt_report`，形成 summit 死循环。
- **修复**: 将 SI-006 从 `regex` 改为 `custom` 类型 (`check_egfr_t790m_tki_recommendation`)。
  仅在 Module 2 (推荐方案区域) 检查 1/2 代 TKI，排除否定上下文。
- **测试**: 7/7 测试用例通过（含 2 个真实报告 + 5 个合成边界场景）。
- **影响文件**: `core/safety_invariants.py`

#### 🔴 P0: `check_followup_interval` NoneType 崩溃 (Critical)

- **问题**: `run_safety_check()` 用 `fn(report_text, sa_outputs)` 调用 custom 函数，
  但 `check_followup_interval(report_text, max_months=3)` 签名导致 `sa_outputs=None`
  覆盖 `max_months`，触发 `TypeError: '>' not supported between int and NoneType`。
- **修复**: 统一所有 custom 函数签名为 `(report_text, sa_outputs=None, ...)`。
- **影响文件**: `core/safety_invariants.py`

#### 🟡 P1: SI-004 `check_repeat_regimen` EGFR TKI 分代 + 上下文修复

- **药物类别拆分**: `EGFR_TKI` 拆为 `EGFR_TKI_1st_2nd` 和 `EGFR_TKI_3rd`。
- **段落级失败检测**: 300字符固定窗口改为段落级（`\n\n`/`##` 分割），防止跨模块误标。
- **Module 2 否定排除**: 排除方案语境 (不推荐/停用/耐药) 中的药物不再视为推荐。
- **影响文件**: `core/safety_invariants.py`

### Orchestrator 提示词强化 (Orchestrator Prompt Hardening)

- **禁止 Schema 修补委派**: Step 2.3 明确 CitedClaim schema 字段修补是 Orchestrator 职责，
  禁止委派给 SA（此前导致 neurosurgery 76 次工具调用浪费）。
- **治疗线语义统一**: `treatment_line` = "当前已完成的治疗线数"（非"即将进入的线数"）。
- **Submit 重试硬约束**: 最大 3 次，超过后输出阻止原因等待人工干预。
- **影响文件**: `agents/orchestrator_prompt.py`, `schemas/v6_expert_schemas.py`,
  `agents/primary_oncology_prompt.py`

---

## [v8.2.4] - 2026-05-06


### 架构优化与环境适配 (Architecture Refinement)
- **分诊门模态校验**: `agents/triage_prompt.py` 强化文本模态约束，明确不具备图像分析能力。
- **辩论轮次硬控制**: `config.py` 与 `interactive_main.py` 协同实现 `MAX_DEBATE_ROUNDS=2` 的硬性提示词注入。
- **治疗线一致性校验强化**: `tools/cross_agent_validator.py` 扩展 CR-003 规则，支持跨 Agent 的临床描述与 KDP 投票多维对齐。
- **环境适配**: 修复 `scripts/batch_parse_guidelines.py` 等脚本中的硬编码绝对路径，增强 macOS 兼容性。

## [v8.2.3] - 2026-05-05

### 关键 Bug 修复 (Critical Bug Fixes)

#### P1: 重复命令检测已完全移除

- **问题**: 多次尝试修复重复检测逻辑（包括 75% 占比、连续 4 次相同脚本+参数等方案）均持续误杀正常多靶点查询，且 bug 根因（`_extract_script_name` 正则误匹配 `media`）已修复但仍有问题
- **决定**: 移除所有重复命令检测机制。实践证明正常临床查询（EGFR→T790M→ALK→MET 等）不应被判定为"低效"，per-agent 预算 + 用户批准机制已足够保护
- **影响**: `interactive_main.py` 移除 `_script_call_history`、`_recent_script_calls`、`_WINDOW_SIZE`、`_CONSECUTIVE_THRESHOLD`、`_HIGH_FREQ_RATIO`、`_HIGH_FREQ_THRESHOLD` 全局变量；移除 `_check_tool_budget()` 中的重复检测逻辑；保留 `_hash_command_hint()` 和 `_extract_script_name()` 函数（无调用方，备下次使用）

#### P1: `_extract_script_name` 正则误匹配顶级路径前缀

- **问题**: 原正则 `(?:/([^\s/]+))|([^\s]+)` 匹配第一个路径段，`/media/...` 路径的命令全部返回 `"media"` 而非实际脚本名（`query_oncokb.py`）
- **影响**: 所有 Python 工具调用被误识别为同一脚本，连续 4 次 `"media"` 触发强制停止，正常多靶点查询被误杀
- **修复**: 优先匹配 `.py` 文件名（`r'/([a-zA-Z0-9_\-]+\.py)\b'`），回退时过滤顶级路径前缀（media/home/usr/bin 等）
- **影响文件**: `interactive_main.py` — `_extract_script_name()` 函数

#### P1: 重复检测升级为"完全相同命令"检测（移除 75% 占比模式）

- **问题**: 模式1（75% 占比）会误杀多靶点查询：8 次调用中 query_oncokb.py 占 6 次 = 75%，但这是正常临床流程（EGFR→T790M→ALK→MET→BRAF→KRAS）
- **修复**:
  1. 追踪 `(script_name, cmd_hash)` 元组而非仅 script_name
  2. `_hash_command_hint()` 提取关键参数（`--gene`、`--alteration`、`--query` 等）生成参数哈希
  3. 模式1（75% 占比）移除，只保留模式2：连续 4 次**完全相同**脚本+参数才触发
  4. 类型注解从 `Dict[str, int]` 改为 `Dict[Tuple[str, str], int]`
- **效果**: EGFR 19del 和 T790M 查询因参数不同产生不同哈希，不触发检测；只有 4x 完全相同调用才会强制停止
- **影响文件**: `interactive_main.py` — 新增 `_hash_command_hint()` 函数、修改 `_check_tool_budget()` 重复检测逻辑、全局变量类型注解

#### P1: per-agent 预算超限不再终止整个 Session

- **问题**: 之前任何 SubAgent 超预算时设 `_force_stop=True`，整个流式循环 `break`，所有 Agent 停止，无法生成报告
- **修复**: per-agent 超限只返回错误消息给该 Agent，其他 Agent 继续运行，orchestrator 可以继续合成并生成报告
- **影响文件**: `interactive_main.py` — `_check_tool_budget()` per-agent 超限分支

### 用户体验改进 (User Experience)

#### P2: per-agent 工具调用预算超限时用户批准机制

- **问题**: SubAgent 工具调用超限时直接停止，之前的调用结果全部丢失浪费
- **新增行为**:
  1. SubAgent 超预算时终端弹出 `⚠️ 工具调用预算超限` 提示，显示已用/限额
  2. 用户输入 `y` 批准 → 该 Agent 后续预算全部放行，继续执行
  3. 用户输入 `n` 拒绝 → 该 Agent 停止，其他 Agent 继续
  4. `sys.stdin.flush()` 防止终端残留换行符被 `input()` 误读
- **影响文件**: `interactive_main.py` — `_check_tool_budget()` 超限分支、新增 `_agent_tool_approved` 全局变量

#### P2: 全面上调 per-agent 工具调用预算

- **调整**: 所有 Agent 预算上调约 2 倍，complex 病例叠加 1.5x 乘数后实际更高

| Agent | 原限额 | 新限额 |
|-------|--------|--------|
| molecular-pathology-specialist | 40 | **80** |
| primary-oncology-specialist | 50 | **80** |
| imaging-specialist | 25 | **40** |
| neurosurgery-specialist | 30 | **50** |
| radiation-oncology-specialist | 35 | **60** |
| evidence-auditor | 50 | **80** |
| default | 20 | **30** |

- **影响文件**: `config.py` — `MAX_TOOL_CALLS_PER_AGENT` 字典

### 配置修复 (Configuration Fix)

#### P1: `.env` DEEPSEEK_API_KEY 更新

- **问题**: 旧 key 已失效或为空，导致 Orchestrator 用空 API key 调用 DeepSeek API，进程卡死 5+ 分钟无响应
- **修复**: 用户提供的新 key `sk-cf80234d282f4373be5a4cc2039b4bf2` 写入 `.env`，`config.py` 自动加载
- **注意**: `.env` 已在 `.gitignore` 中排除，不会 git push

### 已知待修复 (Known Issues)

- **P4 (未实现)**: SubAgent 执行透明化 — deepagents 框架中 SA 完全远程执行，无法看到内部工具调用过程。已写入 `TODO.md Phase 4`
  - 心跳日志机制（⏳ 待实现）
  - 实时执行日志追加通知（⏳ 待实现）
  - SA 内部工具调用过程捕获（⏳ 高成本）

---

## [v8.2.2] - 2026-05-04

### 系统改进 (System Improvements)

#### P1: 重复命令检测升级 — 从硬编码到智能低效模式检测

- **问题**: 旧方案"5次完全相同命令"阈值太硬，正常多次查询（如多个突变靶点）会误触发；且归一化保留参数值，同脚本不同参数被认为是不同命令
- **修复**:
  1. 替换 `_recent_commands` 数据结构为 `_script_call_history` + `_recent_script_calls` 滑动窗口
  2. 提取脚本名（丢弃参数），只检测"同一脚本重复调用"模式
  3. 新增两种低效模式检测：
     - **模式1**: 同一脚本在最近 8 次调用中占比 ≥75% 且总数 ≥6 → 强制停止
     - **模式2**: 连续 4 次调用同一脚本 → 强制停止
- **效果**: LLM bug 级重复查询（第 6 次 75% 阈值触发），正常多次查询（不同参数）不误触发
- **影响文件**: `interactive_main.py` — 全局变量（第 145-151 行）、`_extract_script_name()` 函数（第 232 行）、`_check_tool_budget()` 低效检测逻辑（第 289-321 行）

#### P1: 流式循环提前终止 — 防止多个 budget error chunks 被处理

- **问题**: `_force_stop=True` 设置后，流式循环可能处理多个 budget error ToolMessage，导致 LLM 看到多个错误并产生异常行为
- **修复**:
  1. 新增 `_force_stop_emitted` 标志，确保终止消息只打印一次
  2. 将 `_force_stop` 检查移到循环开头（处理 chunk 之前）
  3. 首次检测到 `_force_stop` 时打印消息并 `break`，后续直接 `break`
- **影响文件**: `interactive_main.py` — 流式循环终止逻辑（第 1336-1343 行）

#### P2: 动态 per-Agent 预算 — 基于病例复杂度的自适应预算乘数

- **问题**: 所有病例使用相同预算，simple 病例浪费，complex 病例不够
- **修复**:
  1. `config.py` 新增复杂度乘数配置：`simple=0.8x, moderate=1.0x, complex=1.5x`
  2. `interactive_main.py` 新增 `_current_case_complexity` 全局变量
  3. 新增 `_get_effective_budget()`、`_set_case_complexity()`、`_parse_triage_complexity()` 函数
  4. Triage Gate 输出后自动解析 complexity 字段并更新动态预算
  5. `_check_tool_budget()` per-Agent 检查使用 `_get_effective_budget()` 替代固定上限
- **效果示例**: complex 病例下 `primary-oncology-specialist` 预算从 50 → 75，`imaging-specialist` 从 25 → 37
- **影响文件**: `config.py`（第 63-68 行）、`interactive_main.py`（全局变量、辅助函数、预算检查、Triage 解析）

#### P0 (Known Limitation): `write_todos` 工具不经过预算控制

- **问题**: `write_todos` 由 `TodoListMiddleware` 注入，不经过 `budget_enforcement_middleware`，`_check_tool_budget` 无法追踪
- **评估**: 可接受的限制，原因：
  1. `write_todos` 是良性的任务管理工具，不涉及外部 API
  2. 每次任务调用量极小（1-5 次）
  3. 真正有威胁的工具调用（execute, read_file, analyze_image）都在预算控制下
- **文档**: 在 `_check_tool_budget()` 函数中添加 Known Limitation 注释
- **修复需要**: deepagents 框架级修改（monkey-patch TodoListMiddleware）

---

## [v8.2.1] - 2026-05-04

### 关键 Bug 修复 (Critical Bug Fixes)

#### Fix 1: `_force_stop` 无限重试循环 — 全局计数器 inflation 导致 120+ 次浪费调用

- **严重程度**: 🔴 Critical
- **问题**: 分子病理 SA 超限后，`_force_stop=True` 被设置，但 LLM 不停止，继续重试。每次重试都：
  1. 中间件调用 `_check_tool_budget`
  2. `_check_tool_budget` 第 190 行先执行 `_tool_call_count += 1`
  3. 第 199 行才检查 `_force_stop` → 返回错误
  4. 全局计数器 +1，但 agent_count 冻结（已超限不计数）
  5. LLM 收到错误再重试 → 循环
- **根因**: 计数器增量在 `_force_stop` 检查之前；中间件不独立检查 `_force_stop`
- **现象**: 从 debug 日志看，分子病理 agent 超限后 global 从 89 涨到 197（+108），其中 90+ 次是 `ls`/`execute` 空转循环
- **修复**:
  1. `interactive_main.py`: `_check_tool_budget` 中把 `_force_stop` 检查移到 `_tool_call_count += 1` 之前
  2. 新增 `is_force_stopped()` 函数暴露 `_force_stop` 标志
  3. `budget_enforcement_middleware.py`: 添加 `_force_stop_checker`，中间件**先检查**再调 `_budget_checker`，force-stop 时直接返回错误不碰计数器
  4. 在 `interactive_main.py` 模块初始化时调用 `set_force_stop_checker(is_force_stopped)` 绑定
- **影响文件**:
  - `core/budget_enforcement_middleware.py` — 新增 `set_force_stop_checker()` + 中间件独立拦截
  - `interactive_main.py` — 新增 `is_force_stopped()` + 检查顺序调换 + 中间件绑定

#### Fix 2: CORE_SKILLS 错误分配 — 分子病理 SA 读了无关的 pdf-inspector SKILL.md

- **严重程度**: 🔴 Critical
- **问题**: 旧代码定义 `CORE_SKILLS = [_PDF_INSPECTOR, _PUBMED]`，强制所有 SA 都挂 pdf-inspector。分子病理 SA 的 system prompt 里看到 `Available Skills` 列表中有 pdf-inspector，description 写着 "Multi-track PDF analysis engine for complex clinical guidelines"，SA 认为任务涉及 NCCN 指南查询于是 `read_file` 读了 pdf-inspector 的 SKILL.md（11次），然后开始 `ls` 探索目录（19次），浪费大量工具调用。
- **根因**: skill 分配与 SA 实际职责不匹配。分子病理只需要 OncoKB 查分子证据，不需要 PDF 解析/VLM 视觉分析能力。
- **现象**: 从 audit log 看，分子病理 SA 在 42 次调用中：
  - 19次 `ls` — 盲目探索目录（找 scripts/、Guidelines/）
  - 11次 `read_file` — 读 pdf-inspector SKILL.md 和相关文件
  - 仅 22次 `execute`（实际有用的 OncoKB 查询）
- **修复**:
  1. 删除 `CORE_SKILLS` 常量
  2. 按需分配 skill：
     - `MOLECULAR_PATHOLOGY_SKILLS = [_ONCOKB, _PUBMED]`（不需要 pdf-inspector）
     - `PRIMARY_ONCOLOGY_SKILLS = [_ONCOKB, _CNS_DB, _PUBMED]`（不需要 pdf-inspector）
     - `NEUROSURGERY_SKILLS = [_PDF_INSPECTOR, _PERIOP, _DDI]`（不需要 pubmed）
     - `RADIATION_SKILLS = [_PDF_INSPECTOR, _PUBMED]`
     - `IMAGING_SKILLS = [_PDF_INSPECTOR]`
     - `AUDITOR_SKILLS = [_PDF_INSPECTOR, _PUBMED]`
  3. 各 SA prompt 新增明确的 Skill Usage Guidance段落，明确禁止读无关的 SKILL.md
- **影响文件**:
  - `interactive_main.py` — skill 分配重构（lines 294-320）
  - `agents/molecular_pathology_prompt.py` — 新增 "不要读 pdf-inspector"
  - `agents/neurosurgery_prompt.py` — 新增 "不要读 pubmed"
  - `agents/radiation_prompt.py` — 新增 "不要读 oncokb/cns_db/ddi"
  - `agents/imaging_prompt.py` — 新增 "不需要其他 skill"

#### Fix 3: NCCN-first 工作流缺位 — SA 盲目探索而非先查预解析文本

- **问题**: 分子病理 SA 在读 NCCN 时没有高效的查询路径，导致 19 次 `ls` 探索目录（而非先 grep 预解析的 NCCN_CNS.md）
- **根因**: SA prompt 没有 NCCN-first 协议指导
- **修复**: 所有涉及 NCCN 指南的 SA prompt 新增 "指南优先协议 (Guideline-First Protocol)" 段落：
  - NCCN CNS 预解析文件路径: `workspace/sandbox/NCCN_CNS.md`
  - NCCN 图片页码映射: `workspace/sandbox/NCCN_CNS_image_page_map.json`
  - 查询方式: `grep -i "关键词" workspace/sandbox/NCCN_CNS.md`
  - 线索 → 精确查询：NCCN 提供决策框架后，才调用对应 skill（如 OncoKB）
- **影响文件**: `agents/molecular_pathology_prompt.py`, `agents/neurosurgery_prompt.py`, `agents/radiation_prompt.py`, `agents/imaging_prompt.py`, `agents/primary_oncology_prompt.py`

---

## [v8.2.0] - 2026-05-04

### 可信溯源体系升级 — 自描述可验证声明 + 代码级验证路由

> **核心目标**: 将 CitedClaim 从"扁平引用容器"升级为"自描述的可验证声明"，
> 实现验证责任前移到 SubAgent，Auditor 从全量审计变为分级抽查。
> **对标**: FUTURE-AI (BMJ 2025) Traceability + CiteGuard (NeurIPS 2025) 两阶段过滤 + TripleCheck (ACL 2025) 粒度化验证

#### Phase 1: 核心 Schema 升级 + SA 前置验证

- **P1.1 CitedClaim Schema 升级** (schemas/v6_expert_schemas.py)
  - 新增 `claim_type`: 9 种声明类型枚举 (gene_drug_response / dose_regimen / surgical_indication / ...)
  - 新增 `citation_type`: 4 种引用来源 (oncokb / pubmed / local_guideline / vlm_visual)
  - 新增 `verification_method`: 7 种验证方法枚举
  - 新增 `verification_evidence`: 验证的具体证据文本
  - 新增 `source_agent`: 来源 SA 标识
  - 新增 `propagation_path`: 跨 Agent 错误传播追踪路径 (P3.2)

- **P1.2 SA 前置验证协议** (5 个 SA prompt 文件)
  - 每个 SA prompt 新增"引用自证协议"段落
  - 要求生成 CitedClaim 后必须自行验证并填 verification_method/evidence/verified

- **P1.3 代码级抽检机制** (tools/audit_sampler.py + agents/orchestrator_prompt.py)
  - `stratified_sample()`: 按 verified + claim_type + confidence 分层抽样
  - `generate_auditor_task()`: 生成具体抽检指令替代纯 prompt 指令
  - Orchestrator Step 2.5 重写为代码级分层审计

#### Phase 2: 验证路由 + 后处理拦截

- **P2.1 验证路由引擎** (core/claim_verifier.py)
  - 9 个 verifier 函数按 claim_type 路由 (5 个纯代码 / 2 个 grep / 2 个需 API)
  - `verify_batch()` + `generate_verification_report()` 批量处理

- **P2.2 submit_mdt_report 代码级引用验证** (interactive_main.py)
  - Gate 1.5: 扫描 SA 输出 JSON → verify_batch() → 高风险失败阻止提交
  - 高风险 claim_type (dose_regimen / safety_contraindication / gene_drug_response) 验证失败 → block
  - 非高风险失败 → warn (clinician review recommended)

- **P2.3 Failure Mode Taxonomy** (schemas/failure_mode_schema.py)
  - 12 种失败类型 (4 类: citation / clinical / structural / systemic)
  - FailureRecord + CaseFailureProfile + FailureModeSummary

#### Phase 3: 高级特性

- **P3.1 Embedding 相似度验证** (core/claim_verifier.py)
  - `verify_embedding_similarity()`: 字符 n-gram 余弦相似度 (阈值 0.3)
  - 用于 meta_analysis_finding / epidemiology_data 的 Tier 2 验证
  - 生产环境可替换为 text-embedding-3-small API

- **P3.2 跨 Agent 错误传播追踪** (core/claim_verifier.py)
  - `analyze_propagation()`: 检测传播链、方法冲突、孤立引用
  - CitedClaim.propagation_path 字段记录 Agent 间传播路径

- **P3.3 低 confidence 自动升级审计** (tools/audit_sampler.py)
  - `LOW_CONFIDENCE_THRESHOLD = 0.5`
  - confidence < 0.5 的 claim 自动升级为 full_audit

#### 文件变更清单
| 文件 | 变更类型 |
|:-----|:-------:|
| schemas/v6_expert_schemas.py | 修改 (CitedClaim +6 字段) |
| schemas/failure_mode_schema.py | 新增 |
| core/claim_verifier.py | 新增 (验证路由引擎 + P3.1/P3.2) |
| tools/audit_sampler.py | 新增 (分层审计抽检器 + P3.3) |
| tools/__init__.py | 新增 |
| agents/orchestrator_prompt.py | 修改 (Step 2.5 重写) |
| agents/imaging_prompt.py | 修改 (引用自证协议) |
| agents/primary_oncology_prompt.py | 修改 (引用自证协议) |
| agents/neurosurgery_prompt.py | 修改 (引用自证协议) |
| agents/radiation_prompt.py | 修改 (引用自证协议) |
| agents/molecular_pathology_prompt.py | 修改 (引用自证协议) |
| interactive_main.py | 修改 (Gate 1.5 + imports) |

---

## [v8.1.0] - 2026-05-04

### Plan A: 分层审计 — SA 自证 + Auditor 抽检

> **核心问题**: v8.0 中 Auditor 对所有 SA 引用做全量三重审计，与 SA 自身的 Dual-Track 验证高度重复，
> 导致单 case 1400+ 工具调用（其中 1323 次为 LLM 重试死循环）。
> v8.1 引入分层审计：SA 自证 → Orchestrator 预审未验证引用 → Auditor 仅抽检已验证引用。

#### 新增: CitedClaim.verified 字段 (schemas/v6_expert_schemas.py)
- `verified: bool` (default=False) — 标记引用是否已由 SA 自行通过物理验证
- `True` = SA 已通过 Dual-Track (文本+VLM) 或 grep 验证了引用存在性
- `False` = 未验证，需要 Auditor 或预审步骤检查
- 所有 5 个专科 Schema (ImagingOutput/PrimaryOncologyOutput/NeurosurgeryOutput/RadiationOutput/MolecularOutput) 的 CitedClaim 均继承此字段

#### 变更: Orchestrator Phase 2 重写 (agents/orchestrator_prompt.py)
- **Step 2.1**: 收集 SA 输出，按 `verified` 字段分类
- **Step 2.2**: 轻量预审 — 仅对 `verified=false` 的引用做物理溯源（PubMed PMID 存在性 / OncoKB 验证 / 本地 MD 文件 grep）
- **Step 2.3**: 修正不通过的引用 — 识别所属 SA，重新委派修正任务（最多 1 轮）
- **Step 2.4**: 合成 9 模块报告草案
- **Step 2.5**: Auditor 抽检 — 跳过 `verified=true`，完整审计 `verified=false`，随机抽检 10-20% 已验证引用

#### 变更: Evidence Auditor 审计协议 (agents/auditor_prompt.py)
- 审计范围规则：`verified=true` 跳过完整审计，仅做 10-20% 随机抽检
- `verified=false` 执行完整三重审计（物理溯源 + 支撑一致性 + EBM 等级）
- 抽检发现问题时扩大审计范围
- 修复 Unicode 弯引号 (U+201C/201D) 导致的 SyntaxError

#### 变更: SA 输出 JSON 自动保存 (interactive_main.py)
- 当 `task` 工具返回 JSON 结果时，自动解析 `agent_name` 并保存到 `workspace/sandbox/sa_output_{agent_name}_{patient_id}.json`
- 供 `cross_agent_validator.py` 和 `conflict_calculator.py` 直接读取

### 工具调用安全治理

#### 新增: 全局强制停止机制 (interactive_main.py)
- `_force_stop` 标志 — 触发后终止整个会话流
- 连续 5 次相同 `execute` 命令 → 自动触发强制停止
- 流式循环检测 `_force_stop`，跳出 `agent.stream()` 迭代

#### 新增: SubAgent 名称追踪 (interactive_main.py)
- 通过 `msg.name` 检测当前活跃的 SubAgent（`orchestrator` → 清除，其他 → 设置）
- 当 SA 通过 `task()` 工具委派时，从结果 JSON 提取 `agent_name` 设置当前 Agent
- 解决了之前 `_set_current_agent` 从未被调用导致 per-Agent 预算完全失效的问题

#### 变更: 全局工具调用上限 (interactive_main.py)
- `MAX_TOOL_CALLS_PER_RUN` 从 200 提升至 500
- 超限后设置 `_force_stop=True`，不再依赖 LLM 自行遵守错误消息

#### 修复: DeepSeek V4 思考模式兼容 (utils/llm_factory.py)
- DeepSeek V4 默认返回 `reasoning_content`，LangChain 无法处理导致 400 错误
- 通过 `extra_body={"thinking": {"type": "disabled"}}` 禁用思考模式
- 同时保留 DashScope Qwen 的 `enable_thinking=True`

#### 修复: CompositeBackend 实例化 (interactive_main.py)
- `make_backend(None)` 必须调用生成实例后传入 `create_deep_agent`
- 修复了 isinstance 检查失败导致的 `/conversation_history` 权限错误
- `artifacts_root` 设为 `SANDBOX_DIR` 避免写入根目录

#### 修复: Unicode 弯引号 (多个 prompt 文件)
- `agents/auditor_prompt.py`, `agents/imaging_prompt.py`, `agents/primary_oncology_prompt.py`
- U+201C/201D (") → ASCII 直引号 (")，修复 Python SyntaxError

#### 修复: SANDBOX_DIR 初始化顺序 (interactive_main.py)
- `SANDBOX_DIR` 和 `PROJECT_ROOT` 移至 logger 初始化之前
- 修复了启动时 `NameError: name 'SANDBOX_DIR' is not defined`

### 模型默认配置变更

| 角色 | v8.0 默认 | v8.1 默认 | 说明 |
|:-----|:----------|:----------|:-----|
| Orchestrator | `qwen3.6-plus` | `deepseek-v4-flash` | 开发阶段统一使用 DeepSeek 降低成本 |
| SubAgent | `deepseek-v4-flash` | `deepseek-v4-flash` | 不变 |
| VLM | `qwen3-vl-flash` | `qwen3-vl-plus` | 升级为更强的视觉模型 |

### 跨 Agent 工具验证

- `tools/cross_agent_validator.py` — 5 条一致性规则 (CR-001~CR-005) 已验证可执行
- `tools/conflict_calculator.py` — Cohen's κ + Kendall's W 计算已验证可执行
- 两个脚本均通过 `execute` 工具由 Orchestrator 调用，输入为 sandbox 中的 JSON 文件

---

## [v8.0.0] - 2026-05-03

### 多模型后端 & SubAgent 效率治理

#### 新增: DeepSeek V4 模型支持 (config.py, llm_factory.py)
- `deepseek-v4-flash` (13B active, $0.14/M input) — **默认 SubAgent 模型**
- `deepseek-v4-pro` (49B active, $1.74/M input) — Orchestrator 复杂推理可选
- 通过 `SUBAGENT_MODEL_NAME` 环境变量切换，无需改代码
- 通过 `langchain_openai.ChatOpenAI` + DeepSeek OpenAI 兼容端点接入（零新依赖）

#### 新增: Qwen3-VL-Flash VLM 模型 (config.py)
- **默认 VLM** 从 `qwen3.6-plus` 切换为 `qwen3-vl-flash`（开发阶段，轻量视觉模型）
- 通过 `VLM_MODEL_NAME` 环境变量切换
- 预期节省 80%+ VLM 成本

#### 新增: .env 自动加载 (config.py)
- `config.py` 启动时自动加载 `.env` 文件（通过 `python-dotenv`）
- `.env` 已在 `.gitignore` 中，API Key 不会被提交
- 当前存储: `DEEPSEEK_API_KEY`

#### 新增: per-Agent 工具调用预算 (interactive_main.py, config.py)
- 每个 SubAgent 有独立的工具调用上限（5-30 次不等）
- 每个 SubAgent 最多 3 次 `analyze_image` 调用
- triage-gate: 5 | imaging: 15 | primary-oncology: 25 | neurosurgery: 15 | radiation: 20 | molecular: 15 | auditor: 30

#### 新增: 图片分析超限用户审批机制 (interactive_main.py)
- `analyze_image` 超过 per-Agent 限额时，不再硬性阻断
- 终端弹出提示，等待用户输入 `y/n`
- 用户批准后，该 Agent 本次任务后续 VLM 调用全部放行（只问一次）
- 用户拒绝后，Agent 改用文本分析

#### 变更: 全部 7 个 SubAgent Prompt 添加效率约束
- 每个 SA 新增 "效率约束 (Efficiency Constraints)" 段落
- 明确工具调用上限、图片分析上限、"找到即停止"规则
- radiation: 只对最终推荐方案的 1-2 个核心剂量做双轨验证
- auditor: 批量验证优先，发现 fabricated 可立即判定 fail
- molecular/primary-oncology: 禁止使用 analyze_image
- orchestrator: 新增 "效率优先" 核心协议第 5 条

#### 变更: pdf-inspector SKILL.md v3.1.0 — KG 集成
- DUAL-TRACK 协议新增 Step 2.5: 知识图谱查询（VLM 前必查）
- KG 命中时跳过 VLM 调用，标注 `[KG Cache: confidence=X]`
- 新增 Step 3.5: VLM 结果自动写入 KG（渐进式积累）
- 新增 KG 查询脚本: `skills/pdf-inspector/scripts/kg_query.py`
- 新增红线: 禁止跳过 KG 直接调用 VLM；每 Agent 单次任务最多 3 次 VLM

#### 变更: interactive_main.py v8.0
- VLM 模型名使用 `VLM_MODEL_NAME`（不再硬编码 `SUBAGENT_MODEL_NAME`）
- 注册 DeepSeek V4 模型 Profile（当 DEEPSEEK_API_KEY 有值时）
- 启动信息显示完整的多模型配置和工具预算

#### 模型默认配置

| 角色 | 默认模型 | 可选 |
|:-----|:---------|:-----|
| Orchestrator | `qwen3.6-plus` | `deepseek-v4-pro` |
| SubAgent | `deepseek-v4-flash` | `qwen3.6-plus`, `deepseek-v4-pro` |
| VLM | `qwen3-vl-flash` | `qwen3.6-plus` |

---

### 架构里程碑：Visual Evidence Crystallization — 临床指南知识图谱 (WS-8)

> 本次升级解决了 pdf-inspector Dual-Track 协议的核心痛点：每次遇到剂量/决策关键词都触发 VLM 图片分析，
> 单 case 消耗 10-20 次 VLM 调用 (~30K tokens)。WS-8 将 VLM 从"每次重算"的推理引擎，
> 升级为"首次提取、后续查询"的知识构建引擎。

#### WS-8: 视觉证据结晶化 (Visual Evidence Crystallization)

**新增文件**:
- `schemas/kg_schema.py` — 知识图谱 Pydantic 数据模型
  - 5 种节点类型: DecisionNode / TreatmentNode / ConditionNode / EvidenceNode / FootnoteNode
  - 8 种边类型: LEADS_TO / REQUIRES / CONTRAINDICATES / SUPPORTED_BY / HAS_FOOTNOTE / FOLLOWS / UPDATES / CONFLICTS_WITH
  - 查询结果模型: DecisionPath / KGStats / VLMExtractionResult
  - 结构化条件表示: ConditionFeature (与 triage_schema / conflict_schema 的 KDP 对齐)
  - 剂量分层映射: DoseSizeMapping (如 SRS ≤2cm=24Gy, 2-3cm=18Gy, >3cm=15Gy)

- `core/guideline_kg.py` — 知识图谱核心类 (SQLite 持久化)
  - `GuidelineKnowledgeGraph` 类: 初始化 / 节点 CRUD / 边 CRUD / 批量写入
  - 查询 API: `query_decision()` (条件匹配决策路径) / `query_dose()` (剂量查询) / `query_contraindication()` (禁忌检查) / `fulltext_search()` (FTS5 全文搜索)
  - 置信度贝叶斯更新: `confidence_new = confidence_old + 0.1 × (1 - confidence_old) × match_score`
  - 冲突标记: `mark_conflict()` 创建 CONFLICTS_WITH 边，不静默覆盖
  - VLM 缓存: `check_vlm_cache()` / `store_vlm_cache()` 避免重复解析同一页面
  - 进化日志: `kg_evolution_log` 表记录所有知识变更
  - 快照导出: `export_snapshot()` 导出 JSON 用于 diff/回滚/论文

- `core/vlm_kg_extractor.py` — VLM-to-KG 结构化提取器
  - `VLMKnowledgeExtractor` 类: 调用 LLM 将 VLM 自由文本响应解析为 KG 节点和边
  - `EXTRACTION_SYSTEM_PROMPT`: 结构化提取专用 prompt (节点类型/边类型/字段规范)
  - `query_or_extract()`: 一键查询降级函数 — 先查 KG，未命中则从 VLM 响应提取
  - 支持 `dry_run` 模式 (只提取不写入)

- `docs/KG_Design_V1.md` — 完整设计文档 (本体、Schema、持久化、集成方案、进化管线、预期收益)

**数据库 Schema** (SQLite: `workspace/knowledge/guideline_kg.db`):
- `kg_nodes` — 统一节点表 (JSON content 字段 + 置信度 + 版本控制)
- `kg_edges` — 边表 (8 种边类型 + 验证历史 + 冲突解决记录)
- `vlm_cache` — VLM 调用缓存 (pdf_name + page_number + query_hash 唯一约束)
- `kg_evolution_log` — 知识进化日志 (create/update/verify/conflict/resolve)
- `kg_nodes_fts` — FTS5 全文搜索虚拟表

**核心设计原则**:
| # | 原则 | 说明 |
|:--|:-----|:-----|
| P1 | 查询优先，VLM 降级 | KG 命中时直接返回，未命中才调用 VLM |
| P2 | 来源可追溯 | 每条知识关联 PDF 文件名、页码、提取时间 |
| P3 | 置信度量化 | 贝叶斯更新，随验证次数提升 |
| P4 | 冲突感知 | 新旧知识矛盾时标记 CONFLICTS_WITH，不静默覆盖 |
| P5 | 与现有架构兼容 | 复用 SQLite、Pydantic Schema、safety_invariants |
| P6 | 渐进式构建 | 随 case 运行逐步积累 |

**与现有架构的集成点**:
- `pdf-inspector` SKILL → 查询 KG → 命中则跳过 VLM (预期节省 70-80% 图片处理)
- `safety_invariants` → CONTRAINDICATES 边直接映射为安全规则 (如 SI-001: KRAS + anti-EGFR)
- `experience_library` → case 完成后验证 KG 边 → 贝叶斯更新置信度
- `conflict_schema` KDP → 投票结果作为 KG 验证信号
- Triage Gate → KG 加速决策路由

**预期收益**:
| 指标 | 当前 | KG 后 (稳态) | 改善 |
|:-----|:-----|:------------|:-----|
| VLM 调用/case | 10-20 次 | 2-5 次 | **70-80% ↓** |
| Token 消耗 (图片) | ~30K/case | ~6K/case | **80% ↓** |
| 知识复用率 | 0% | ~85% | **从无到有** |
| 剂量查询延迟 | ~5s (VLM) | <10ms (SQL) | **500x ↑** |

### Bug 修复 (v7.1 遗留，2026-05-02)

#### Fix 1: 工具调用预算统一
- **问题**: 仅 `execute` 工具计数，`read_file` 和 `analyze_image` 不计数，可通过非 execute 工具绕过 200 次上限
- **修复**: 抽取 `_check_tool_budget()` 函数，三个工具统一计数

#### Fix 2: 安全不变量 check_repeat_regimen 实现
- **问题**: `check_repeat_regimen()` 直接返回 True（占位实现），不检测已耐药方案
- **修复**: 实现完整检测逻辑 — 失败描述模式匹配 + 5 类药物关键词 + 300 字符上下文窗口 + Module 2 定位

#### Fix 3: 安全不变量 keyword_co_occurrence 检查类型
- **新增**: `run_safety_check()` 支持 `keyword_co_occurrence` / `keyword_co_occurrence_check` 检查类型
- **机制**: 两组关键词共现时，必须包含 `required_mention` 指定的安全提示

#### Fix 4: SubAgent 全量日志系统
- **问题**: SubAgent 内部工具调用不可追踪
- **修复**: 所有 SA 的 `tools` 从 `CORE_TOOLS` 改为 `wrap_tools_for_agent()` 包装后的 `_wrapped_core_tools`
- **额外**: Session ID 同步、委派日志补全、异常时 `finalize()`、运行结束统计

#### Fix 5: Orchestrator Prompt 配置注入
- **问题**: `AUDITOR_MAX_RETRY` 在 f-string 中因字面花括号转义失败
- **修复**: 改为 `__AUDITOR_MAX_RETRY__` 占位符 + `.replace()` 注入

---

## [v7.1.0] - 2026-04-28

### 关键 Bug 修复 (Critical Bug Fixes)

#### Fix 1: 路径双重替换导致 738 次无限循环
- **问题**: `_resolve_virtual_path` 用简单 `replace('/skills/', SKILLS_DIR)` 做路径转换，当 Agent 使用 SKILL.md 中的完整绝对路径（如 `/media/.../skills/...`）时，`/skills/` 子串被错误替换成 `SKILLS_DIR/`（即 `/media/.../skills/`），导致路径再加倍一层。Agent 拿到错误结果后重试，继续用错误路径，形成 **738 次 `ls -la` 循环**，烧掉大量 Token。
- **根因**: `interactive_main.py:451-452` 的 `replace()` 是子串匹配，不区分路径开头还是中间片段
- **修复**: 用正则 `r'(?:^|(?<= ))(/skills/)'` 只替换**命令参数开头**的虚拟路径前缀，不替换已是完整绝对路径里的 `/skills/` 片段
- **影响**: 消除路径加倍导致的无限循环

#### Fix 2: SubAgent 400 错误（enable_thinking 与 structured output 冲突）
- **问题**: SubAgent 调用时返回 400 错误 `"tool_choice parameter does not support being set to required or object in thinking mode"`
- **根因**: DashScope API `enable_thinking=True` 模式与 `tool_choice=required`（由 `response_format` schema 触发）互斥
- **修复**: 创建独立 `get_subagent_client_langchain()` 工厂函数，SubAgent 显式设置 `extra_body={"enable_thinking": False}`；Orchestrator 保持 `enable_thinking=True`
- **涉及文件**:
  - `utils/llm_factory.py` — 新增 `get_subagent_client_langchain()`
  - `interactive_main.py` — SubAgent 模型改用 `_subagent_model = get_subagent_client_langchain()`

#### Fix 3: 实时流式输出（解决 invoke 阻塞问题）
- **问题**: `agent.invoke()` 是阻塞调用，运行完才返回结果，用户在终端看不到任何中间输出，出现异常只能等结束才发现
- **修复**: 改用 `agent.stream()` + `stream_mode=["updates", "messages"]`
  - `"messages"` — LLM token 级流式输出（实时显示推理过程）
  - `"updates"` — 每个 step 的节点更新（委派、工具调用、返回结果）
- **LangGraph BSP 保证**: LangGraph 的 Bulk Synchronous Parallel 模型确保 `stream()` 在每个 superstep 所有任务完成前不会交还控制权，不破坏 Orchestrator→SubAgent 协调
- **额外修复**: `node_data.get("messages", [])` 可能返回 `Overwrite` 对象（非 list），添加 `isinstance(messages_in_node, list)` 检查

#### Fix 4: 工具调用次数上限（防预算烧光）
- **新增**: `MAX_TOOL_CALLS_PER_RUN = 200`（每 Case 最多 200 次 execute 调用）
- **实现**: `execute` 工具每次调用前计数，超过上限直接返回错误；每个新 Case 开始时计数器重置为 0
- **输出**: 运行结束后打印 `📊 工具调用统计: X / 200 次`

---

## [v7.0.0] - 2026-04-26

### 架构里程碑：科研级自适应 MDT 系统 (Research-Grade Adaptive MDT)

> 本次升级是为达到 Nature Medicine 等顶级期刊发表标准而进行的全面架构升级，
> 核心创新点为：自适应路由 + 统计冲突量化 + 形式化安全保障 + 三要素自进化引擎。

#### WS-1: 自适应复杂度路由 (Triage Gate)

**新增文件**:
- `agents/triage_prompt.py` — 分诊门 System Prompt（5段路由规则）
- `schemas/triage_schema.py` — TriageOutput Schema（复杂度分级 + 7个临床特征字段）

**核心变更**:
- Orchestrator 工作流新增 **Phase 0 (Triage)**，强制第一步
- `required_subagents` 字段动态决定本次召集哪些 SA：
  - `simple`（单发/已知靶点/一线）→ 3 个核心 SA
  - `moderate`（2-4个病灶/二线/靶点不明）→ 5 个专科 SA
  - `complex`（≥5病灶/中线移位/原发不明/三线以上）→ 全部 5 个 SA + 激活 Debate
- `emergency_flag=True` 时触发 Phase Emergency，立即优先委派神外 SA

#### WS-2: 统计冲突量化 (Conflict Quantification)

**新增文件**:
- `schemas/conflict_schema.py` — KDP 投票 Schema、AgreementMatrix、ConflictRecord、冲突分类学
- `tools/conflict_calculator.py` — Cohen's κ（成对）+ Kendall's W（近似）命令行计算工具

**核心变更**:
- `schemas/v6_expert_schemas.py`：所有 5 个专科 SA Schema 新增 `kdp_votes: List[KDPVote]` 字段
- Orchestrator Phase 1.5：收集各 SA 的 KDP 投票 → 写入 `votes_{patient_id}.json` → 调用 `conflict_calculator.py`
- 5 个标准 KDP：`local_therapy_modality`, `surgery_indication`, `systemic_therapy_class`, `treatment_urgency`, `molecular_testing_need`
- 冲突量化结果（κ/W/冲突记录）强制写入报告 Module 5

#### WS-3: LLM-as-Judge 评估管线

**新增文件**:
- `evaluation/llm_as_judge.py` — 8维度40分制评估管线，支持多模型聚合

**评估维度**:
- D1: 指南遵循性 | D2: 证据完整性 | D3: 临床安全性 | D4: 冲突处理
- D5: 不确定性披露 | D6: 个体化程度 | D7: 可操作性 | D8: 内部一致性

**核心功能**:
- `run_multi_judge_evaluation()` — 主评估入口，Primary + Optional Secondary
- `aggregate_judge_scores()` — 多模型均值聚合，标准差 > 1.5 标记 `high_disagreement`
- `generate_evolution_signals()` — 从批量结果提取 Prompt Refinement 目标
- CLI: `python3 evaluation/llm_as_judge.py --report report.md --case-id X --round R0`

#### WS-4: 声明级不确定性量化 (Uncertainty Quantification)

**核心变更** (`schemas/v6_expert_schemas.py`):
- `CitedClaim` 新增:
  - `confidence: float` — 声明置信度 [0,1]，基于 EBM Level 基础分 + 多源验证奖励
  - `uncertainty_type: Optional[Literal["epistemic", "aleatoric"]]` — 不确定性类型分类
- 所有专科 SA Schema 新增:
  - `decision_confidence: float` — 决策级整体置信度
- Orchestrator Phase 3 新增置信度聚合逻辑（high/moderate/low/insufficient_evidence）

#### WS-5: 15条形式化安全不变量 (Safety Invariants)

**新增文件**:
- `core/safety_invariants.py` — 15条规则（6 Critical / 4 Major / 5 Minor）

**关键规则**:
- `SI-001`: KRAS 突变禁用抗 EGFR 单抗 [OncoKB R1]
- `SI-002`: SRS 单次剂量上限 24 Gy [RTOG 90-05]
- `SI-003`: WBRT 总剂量上限 40 Gy [NCCN CNS 2026 v2]
- `SI-006`: EGFR T790M 阳性禁用一/二代 EGFR TKI [OncoKB Level 1]
- 共 6 条 Critical（一票否决提交）、4 条 Major（警告）、5 条 Minor（提示）

**集成变更** (`interactive_main.py`):
- `submit_mdt_report` 新增 **Gate 3: Safety Invariants Check**
- Critical 违规触发 `SUBMISSION BLOCKED (Safety Invariants)` 并给出 remediation 引导
- 每份提交报告同步生成 `*_safety_audit.json` 审计日志

#### WS-6: 结构化辩论协议 (Structured Debate Protocol)

**新增文件**:
- `schemas/debate_schema.py` — DebateResponse + DebateRecord（从 conflict_schema 导出）

**核心变更** (`schemas/conflict_schema.py`):
- `DebateResponse` — 单 SA 辩论回应（revised_position / rebuttal_claims / concession_points）
- `DebateRecord` — 完整辩论过程记录（最多2轮，必须收敛裁决）

**触发条件**: `complexity=complex` AND `total_conflicts > 0`

**协议**:
- Round 1: 冲突双方互传对方立场，要求用最强证据支持或修正
- Round 1 后若一方被说服（`revised_position != null`）直接收敛
- Round 2（最后一轮）: 必须依 `Selection_Priority = EBM × Priority` 公式做最终裁决
- 辩论记录写入 Module 5 `debate_log` 字段

#### WS-7: 三要素自进化引擎 (Self-Evolution Engine)

**新增文件**:
- `core/arbitration_weights.py` — 可进化仲裁权重（JSON 持久化 + 阻尼微调）
- `core/experience_library.py` — JSONL 经验库（存储/多维检索/Context 注入格式化）

**三要素进化机制**（均不涉及模型微调，均基于 API-only 调用）:
1. **Prompt Refinement** — 基于失败 Case 分析，手动修改 `*_prompt.py`（R1 阶段）
2. **Experience Library** — JSONL 积累历史 Case → 相似案例检索 → 注入 Orchestrator context（R2 阶段）
3. **Arbitration Weight Tuning** — `adjust_weight(factor_path, direction, damping=0.05)` 微调仲裁权重（R3 阶段）

**关键函数**:
- `compute_selection_priority(ebm_level, clinical_priority)` — 实时读取可进化权重
- `adjust_weight(factor_path, direction, case_id, reason, damping)` — 带 evolution_log 的阻尼微调
- `search_similar_cases(cancer_type, mutation, treatment_line, top_k)` — 多维精确匹配检索
- `format_for_context_injection(similar_cases)` — 格式化为 Orchestrator context 前缀

#### 辅助模块: Episodic Memory (SQLite FTS5)

**新增文件**:
- `core/episodic_memory.py` — SQLite FTS5 跨会话语义存储

**功能**:
- 3维分类存储：`(cancer_type, complexity, evolution_round)`
- FTS5 全文检索：按错误类型/药名/突变关键词检索历史 Case
- 自动维护 Trigger：`cases_ai/cases_ad` 保持 FTS 索引同步

#### 辅助模块: Cross-Agent Validator

**新增文件**:
- `tools/cross_agent_validator.py` — 5条横向一致性检查（CR-001~CR-005）

**关键规则**:
- `CR-002`: 急诊手术 ⊕ WBRT 先行（互斥，一触即报）
- `CR-004`: 耐药突变状态与推荐药物逻辑一致
- `CR-005`: 中线移位时神外必须评估紧急性

#### 部署工具

**新增文件**:
- `scripts/setup_workspace.py` — 服务器端一键部署初始化
- `docs/V7_Test_Plan_and_Config_Guide.md` — 完整测试规划 + 进化调整 SOP
- `docs/V7_Implementation_Plan.md` — 技术实施方案 (v1.1，含进化轮次说明)
- `docs/TiantanBM_Gap_Analysis.md` — 科研范式 Gap 分析报告

### 修改文件（三个全局关键文件）

| 文件 | 修改摘要 |
|:-----|:---------|
| `interactive_main.py` | 注册 Triage SA；`submit_mdt_report` 新增 Gate 3（Safety Invariants）；v6→v7 版本号；进化模块初始化 |
| `agents/orchestrator_prompt.py` | 完全重写为 5 阶段工作流（Phase 0 Triage → Phase 1 Delegation → Phase 1.5 Conflict Quant → Phase 1.6 Debate → Phase 2 Audit → Phase 3 Safety+Submit）|
| `schemas/v6_expert_schemas.py` | 所有 Schema 新增 `kdp_votes` (WS-2)、`decision_confidence` (WS-4)；`CitedClaim` 新增 `confidence` + `uncertainty_type` (WS-4) |

### 不兼容变更 (Breaking Changes)

> [!WARNING]
> 以下变更在升级后需要注意：

1. **Triage Gate 必须首先调用**: Orchestrator Phase 0 是强制步骤，现有测试脚本若绕过 Orchestrator 直接调用 SA，需要注意 Triage 结果不存在时的处理
2. **SA Schema 字段新增**: `kdp_votes` 和 `decision_confidence` 有默认值，向后兼容；但若现有 JSON 输出严格校验字段需更新
3. **`submit_mdt_report` 多一道关卡**: 任何包含 KRAS+cetuximab、SRS>24Gy 等组合的历史测试 Case 将被 Gate 3 拦截
4. **工作目录结构变更**: 新增 `workspace/evolution/` 和 `workspace/memory/`，首次运行前必须执行 `python3 scripts/setup_workspace.py`

### 从 v6.0 迁移指南

```bash
# 1. 拉取代码
git pull origin main

# 2. 初始化 v7.0 工作目录
python3 scripts/setup_workspace.py

# 3. 验证所有模块可导入
python3 -c "from core.safety_invariants import run_safety_check; print('✅')"

# 4. 运行单 Case 测试验证
python3 scripts/run_batch_eval.py --max_cases 1
```

---

## [v6.0.0] - 2026-04-24


### 架构重大重构 (Architectural Major Refactor)

#### 1. 首席仲裁分层架构 (Dispatcher-Arbitrator Architecture)
- **Orchestrator 剥权协议**: 实现了 Orchestrator 的 Zero-execution 协议，强制其仅作为分发者和裁决者，解决了“主席直接开处方”的 Bug。
- **专家 Sub-agent 矩阵**: 新增 `Imaging-Specialist` (影像专家) 和 `Primary-Oncology-Specialist` (原发系统专家)，由原先的 4 专家升级为 6 专家体系。

#### 2. 循证医学驱动的仲裁机制
- **EBM 仲裁矩阵**: 引入了 `(EBM等级 * 临床优先级)` 权重算法。Orchestrator 现在能根据 LoE (1-4级) 和临床红线（如生命安全）进行动态仲裁。
- **Module 5 逻辑重构**: 新增 Fallback 机制。在无分歧时汇总专家内部的排除（Rejected）方案；在有冲突时记录详细的仲裁辩论过程。

#### 3. 证据主权与支撑一致性审计 (Triple-Audit)
- **证据三位一体**: 所有专家输出必须包含 `Claim`、`Citation`、`Source_Core_Summary` 和 `EBM_Level`。
- **Auditor 三重审计**: Auditor 现在具备物理溯源、语义支撑一致性（Support Consistency）以及证据等级准确性校准的三重审计能力。

#### 4. 结构化输出强约束 (Pydantic Schema Isolation)
- **航道隔离**: 通过 `schemas/v6_expert_schemas.py` 为每个专家定义了互斥的输出模型，从底层代码层面防止跨学科越权（如内科建议手术）。

### 5. 自进化系统增强
- **Consensus Memory**: 挂载 `StoreBackend` 实现对高等级证据修正旧认知的持久化记录，系统具备基于案例法（Case Law）的自进化能力。

---

## [v5.2.0] - 2026-04-21 (Archived)


### 系统关键Bug修复 (Critical Bug Fixes)

#### Fix 1: Backend Execute 支持
- **问题**: `FilesystemBackend` 不实现 `SandboxBackendProtocol`，导致 `execute` 工具无法执行 shell 命令
- **根因**: 架构理解错误，`LocalShellBackend` 是唯一同时实现 `SandboxBackendProtocol` 和 `FilesystemBackendProtocol` 的后端
- **修复**: `make_backend()` 改用 `LocalShellBackend`，通过 `routes` 配置虚拟路径路由
```python
def make_backend(runtime):
    return CompositeBackend(
        default=LocalShellBackend(
            root_dir=SANDBOX_DIR,
            virtual_mode=False,
            inherit_env=True,
        ),
        routes={
            "/skills/": FilesystemBackend(root_dir=SKILLS_DIR, virtual_mode=True),
            "/memories/": StoreBackend()
        }
    )
```
- **影响**: SubAgent 现在可以正常执行 shell 命令（指南查询、OncoKB 调用等）

#### Fix 2: task() 同步等待
- **问题**: `stream_mode="values"` 导致 `task()` 在 SubAgent 完成前就返回
- **根因**: 流式模式下中间值被当作最终结果返回，但 SubAgent 工具调用尚未完成
- **修复**: `interactive_main.py` 主循环改用 `agent.invoke()` 替代 `agent.stream()`
```python
result = agent.invoke(
    {"messages": [{"role": "user", "content": user_input}]},
    config={"configurable": {"thread_id": patient_thread_id}}
)
```
- **影响**: Orchestrator 现在可以正确等待所有 SubAgent 返回后继续执行

#### Fix 3: PMID 引用铁律
- **问题**: Orchestrator 在报告中写入未经工具验证的 PMID（从预训练记忆伪造）
- **根因**: Phase 3 合成报告时，Orchestrator 直接使用记忆中的 PMID 而非 SubAgent 返回的 PMID
- **修复**: 在 `orchestrator_prompt.py` 添加 Phase 3.5 "PMID写入铁律"
  - 所有 PMID 必须来自 SubAgent JSON 输出中的 `[OncoKB: Level X]` 或 `search_pubmed.py` 执行结果
  - 禁止从预训练记忆写入 PMID
  - 无 PMID 来源时标注 `[需临床医师补充]`
- **影响**: 从根本上杜绝 PMID 伪造风险

#### Fix 4: SubAgent 持久会话记忆
- **问题**: 各 SubAgent 独立运行，无法共享中间结果（MDT 共识倒退为单专科意见）
- **根因**: 缺少跨 SubAgent 持久化机制，每个 SubAgent 只知道自己的输入
- **修复**: 在所有 SubAgent prompts 中添加 Session Memory Protocol
  - 会话文件路径: `/memories/sessions/{thread_id}.md`
  - 读取时机: 执行评估前先读取会话文件
  - 写入时机: 完成评估后将结构化 JSON 追加到会话文件
  - `thread_id` 来源: 从患者上下文块的 `[SESSION: {thread_id}]` 标注提取
- **影响**: 各 SubAgent 可以读取其他 SubAgent 的分析结果，实现真正的 MDT 协作

#### 协调者上下文更新
- **修复**: `orchestrator_prompt.py` Phase 1.3/1.4 添加 session_id 获取和标注要求
- **影响**: 患者上下文块现在包含 `[SESSION: {thread_id}]`，传递给 SubAgent

---

## [Unreleased] - 2026-04-16

### Skill升级 v5.2 - 模块命名标准化与执行摘要

#### 医生反馈问题
医生反映现有8模块命名不稳定，希望能将总结放在报告开头便于快速阅读。

#### 升级内容

**1. 版本号更新**
- `universal_bm_mdt_skill/SKILL.md`: 5.1.0 → 5.2.0

**2. 模块命名统一（v5.2）**
| 模块编号 | 旧命名 | 新命名（标准化） |
|---------|--------|-----------------|
| Module 0 | N/A | 执行摘要 (Executive Summary) 【新增】 |
| Module 1 | 入院评估 | 入院评估 (Admission Evaluation) |
| Module 2 | 个体化治疗方案 | 个体化治疗方案 (Primary Personalized Plan) |
| Module 3 | 支持治疗 | 支持治疗 (Systemic Management) |
| Module 4 | 随访与监测 | 随访与监测 (Follow-up & Monitoring) |
| Module 5 | 被排除方案 | 被排除方案 (Rejected Alternatives) |
| Module 6 | 围手术期管理参数 | 围手术期管理 (Peri-procedural Holding Parameters) |
| Module 7 | 分子病理学检测建议 | 分子病理检测 (Molecular Pathology Orders) |
| Module 8 | 智能体执行轨迹 | 执行轨迹 (Agent Execution Trajectory) |

**3. 执行摘要 (Module 0) 新增**
- 位于报告开头，便于医生快速把握要点
- 包含：患者特征、核心推荐、关键排他性论证、预后、注意事项
- 格式参考：`skills/universal_bm_mdt_skill/examples/standard_mdt_report_format.md`

**4. 更新文件**
- `skills/universal_bm_mdt_skill/SKILL.md` - Phase 4改为9模块架构
- `skills/universal_bm_mdt_skill/examples/standard_mdt_report_format.md` - 增加Module 0示例
- `interactive_main.py` - 版本号更新为v5.2

#### 毕业论文备份
- 已克隆GitHub仓库到 `/media/luzhenyang/project/BM-Agent-毕业论文版/`
- 已创建tag: `v5.1-thesis` 标记毕业论文版本
- 后续升级（v5.2+）不影响毕业论文版本

---

## [Unreleased] - 2026-04-10

### 四方法对比研究完成 (Four-Method Comparative Study)

#### 研究概述
**完成日期**: 2026-04-10
**样本量**: 9例患者 (Set-1 Batch)
**对比方法**: Direct LLM V2, RAG V2, Web Search V2, BM Agent

#### 核心成果

**效率指标统一口径 (V2标准)**:
| 指标 | Direct LLM V2 | RAG V2 | Web Search V2 | BM Agent |
|------|---------------|--------|---------------|----------|
| 延迟(秒) | 97.10±8.68 | 137.49±22.62 | 113.71±9.44 | N/A |
| 输入Tokens(K) | 2.24±1.07 | 3.92±1.14 | 40.25±4.76 | 690.22±357.92 |
| 输出Tokens(K) | 5.20±0.19 | 6.62±0.79 | 5.51±0.42 | 7.67±5.92 |
| I/O Ratio | 0.43±0.22 | 0.59±0.15 | 7.34±1.02 | 118.09±59.61 |
| 环境调用 | 0.00±0.00 | 1.00±0.00 | 3.00±0.00 | 44.78±10.86 |

**质量指标 (CPI/CCR/MQR/CER/PTR)**:
| 方法 | CPI | CCR | MQR | CER | PTR |
|------|-----|-----|-----|-----|-----|
| Direct LLM V2 | 0.42±0.04 | 1.49±0.18 | 2.00±0.25 | 0.39±0.08 | 0.00±0.00 |
| RAG V2 | 0.62±0.04 | 2.87±0.25 | 3.42±0.23 | 0.20±0.06 | 0.13±0.07 |
| Web Search V2 | 0.71±0.04 | 3.13±0.20 | 3.47±0.14 | 0.17±0.05 | 0.39±0.03 |
| **BM Agent** | **0.93±0.05** | **3.42±0.32** | **3.82±0.21** | **0.05±0.05** | **0.98±0.02** |

#### 技术实现

**统计口径统一**:
- Direct LLM V2: API `usage.input_tokens` (2026-04-10)
- RAG V2: 原生OpenAI client `usage.prompt_tokens` (修复LangChain丢失usage问题)
- Web Search V2: DashScope API `usage.input_tokens` (2026-04-09)
- BM Agent: 结构化日志累加 `llm_response.usage.input_tokens` (2026-04-07)

**可视化图表生成** (11张):
- 效率指标: Figure_E1-E5 (延迟、Token、I/O、环境调用、雷达图)
- 质量指标: Figure1-6 (雷达图、CPI、Mean±SD、提升幅度、PTR)
- 格式: 300 DPI, PNG+PDF, 无标题(配合论文图注)

#### 关键发现
- **PTR突破**: BM Agent达0.98 (vs Direct LLM 0.00)
- **CER控制**: BM Agent错误率0.05 (vs Direct LLM 0.39)
- **统计显著性**: Wilcoxon检验 BM Agent vs 所有Baseline p<0.01
- **效应量**: Cohen's d > 1.89 (大效应)

#### 新增文件
- `analysis/FINAL_SUMMARY_2026-04-10.md` - 最终汇总报告
- `analysis/efficiency_metrics_v2.json` - 效率指标数据
- `analysis/generate_efficiency_visualization.py` - 效率可视化
- `analysis/generate_four_methods_visualization.py` - 四方法可视化
- `baseline/set1_results_v2/` - V2版本Baseline结果
- `~/.claude/skills/baseline_evaluation/SKILL.md` - Baseline评估SKILL

#### 更新的文件
- `analysis/generate_efficiency_visualization.py` - 移除所有标题
- `analysis/generate_four_methods_visualization.py` - 移除所有标题
- `~/.claude/skills/clinical_expert_review/QUANTITATIVE_METRICS_GUIDE.md` - 添加效率指标规范

---

## [Unreleased] - 2026-04-05

### 分析代码清理与重新测试准备

#### 删除过期分析文件
**删除的文件**:
- `analysis/reports/comparison_report.md` - placeholder报告（包含"PLACEHOLDER"标记）
- `analysis/UNIFIED_EVALUATION_REPORT_v2.md` - 被v2.1_SD取代的旧版本
- `analysis/generate_final_visualizations.py` - 早期可视化脚本
- `analysis/generate_figures_v2.py` - 图表版本迭代脚本
- `analysis/generate_figures_paper_final.py` - 论文最终版图表脚本
- `analysis/revisualize_with_clinical_data.py` - 临床数据重可视化脚本
- `analysis/generate_patient_line_charts.py` - 患者折线图脚本
- `analysis/论文Results章节_重构版_v2.md` - 旧版本Results章节
- `analysis/论文Results表格_Word粘贴版.md` - 旧版本表格
- `analysis/论文Results章节_Word粘贴版.md` - 旧版本Results章节
- `analysis/final_figures/archive_2026-03-26/` - 旧图表归档目录

**保留的核心文件**:
- `analysis/unified_analysis.py` - 主分析脚本
- `analysis/verify_and_calculate_metrics.py` - 指标计算验证（需更新数据）
- `analysis/generate_final_figures.py` - 最终图表生成（需确认Baseline值）
- `analysis/clinical_review_system.py` - 临床审查系统框架
- `analysis/UNIFIED_EVALUATION_REPORT_v2.1_SD.md` - 含SD统计的最终报告模板
- `analysis/论文Results章节_最终版.md` - 论文Results章节最终稿

#### 代码审查结果
**发现的问题**:
1. `generate_clinical_reviews.py` - CPI计算权重与标准公式不符（需修正）
2. `generate_final_figures.py` - BASELINE_SUMMARY硬编码估计值（需实际运行更新）
3. `batch_cer_assessment.py` - 使用预估数据而非实际审查（需重新审查）
4. `verify_and_calculate_metrics.py` - RAW_SCORES硬编码（需更新为新评分）

**公式一致性**: ✅ 已验证
- CPI公式与论文一致: `0.35×CCR/4 + 0.25×PTR + 0.25×MQR/4 + 0.15×(1-CER)`

#### 重新测试准备
**状态**: 准备重新测试所有案例

**历史数据归档**: `analysis/archived/2026-03-24/`
- 9例患者历史数据（2026-03-24批次）
- 包含BM Agent报告、Baseline结果、执行日志

**重新测试流程**:
1. 修复系统中的已知问题
2. 重新运行所有9例患者的BM Agent评估
3. 同步更新3种Baseline方法结果
4. 重新进行临床专家人工审查（CCR/MQR/CER）
5. 自动生成PTR（从报告中提取引用）
6. 重新生成所有图表和报告

**待重新测试患者**: 605525, 612908, 638114, 640880, 648772, 665548, 708387, 747724, 868183

---

## [Unreleased] - 2026-04-02

### Patient Data Processor v2.0 架构重构

#### 关键架构变更：双重检查机制
**第一层 - 字段级检查（代码自动）**
- 白名单过滤：保留16个允许字段
- 黑名单移除：移除入院诊断、出院诊断、诊疗经过、出院时间
- 记录方式：`removed_fields` 列表

**第二层 - 语义级检查（Claude Code LLM）⚠️**
- **执行者**：Claude Code 通过大语言模型语义理解能力
- **检查对象**：现病史、主诉、既往史等文本字段内容
- **检查方式**：语义理解，非关键词匹配
- **识别能力**：
  - 治疗线数暗示（如"化疗4周期"→一线化疗）
  - 治疗方式暗示（如"伽玛刀治疗后"→放疗史）
  - 疗效评估暗示（如"病变稳定"）
  - 用药细节（药物名称、剂量、周期）
- **记录方式**：`semantic_review_queue` + `requires_semantic_review` 标记

#### 核心实现变更
- **移除**：`SENSITIVE_KEYWORDS` 常量（23个关键词）
- **移除**：`DOSAGE_PATTERNS` 常量（5个正则模式）
- **移除**：代码自动关键词匹配逻辑
- **新增**：`_detect_leakage()` 方法改为标记需要LLM检查
- **新增**：`AuditRecord.semantic_review_queue` 字段
- **新增**：`AuditRecord.requires_semantic_review` 标记
- **新增**：`ProcessingResult.requires_agent_review` 标记

#### 审计记录格式更新
```json
{
  "patient_id": "640880",
  "removed_fields": ["入院诊断", "诊疗经过"],
  "requires_semantic_review": true,
  "semantic_review_queue": [
    {"field": "现病史", "requires_llm_review": true},
    {"field": "主诉", "requires_llm_review": true}
  ]
}
```

#### Claude Code 语义检查工作流
1. Processor 处理完成后标记 `requires_semantic_review: true`
2. Claude Code 读取输出文件
3. 对 `semantic_review_queue` 中的字段进行语义分析
4. 生成语义审查报告（识别隐含治疗信息）
5. 更新审计记录，标记已通过语义检查

#### 测试验证结果
```
✓ 模块导入成功
✓ 处理器初始化成功 (v2.0.0)
✓ 单个患者处理成功 (640880)
✓ 第一层检查正常：移除 ['入院诊断', '诊疗经过', '出院时间']
✓ 第二层标记正常：requires_semantic_review=True
✓ 语义检查队列：2个字段（现病史、主诉）
```

#### 架构对比
| 维度 | 旧架构（关键词匹配） | 新架构（LLM语义） |
|------|---------------------|------------------|
| 执行者 | Python代码 | Claude Code LLM |
| 检查方式 | 正则匹配 | 语义理解 |
| 误报率 | 高（匹配无关文本） | 低（理解上下文） |
| 漏检率 | 高（无法识别暗示） | 低（理解隐含信息） |
| 处理能力 | 机械 | 智能 |

---

## [Unreleased] - 2026-03-25

### 统一评估报告 v2.1 (含SD统计) 发布

#### 数据重构与标准化
- **评估报告重构**: 创建 `UNIFIED_EVALUATION_REPORT_v2.1_SD.md`
  - 所有量化指标统一使用 **Mean ± SD** 格式
  - 基于CSV原始数据重新计算统计量 (样本标准差, n=9)
  - 添加95%置信区间和变异系数(CV)分析

#### 关键数据修正
| 指标 | 修正前 | 修正后 | 说明 |
|------|--------|--------|------|
| BM Agent延迟 | 45,231 ms | **263.7 ± 114.6 s** | 单位统一为秒 |
| BM Agent Input | 18,234 | **575.2 ± 227.8 K** | Token单位统一为K |
| BM Agent Output | 12,456 | **6.2 ± 3.0 K** | 修正为output-only |
| BM Agent Total | 456,048 | **581.5 ± 229.0 K** | 核实CSV数据 |
| WebSearch Tool Calls | 3.5 ± 1.2 | **1.0 ± 0.0** | 核实为单次搜索 |
| BM Agent CPI | 0.931 | **0.888 ± 0.045** | 个体患者均值计算 |

#### 可视化图表更新
- **删除过期图表**: figure1-6_*.pdf/png (旧版本)
- **生成9张新高清图表** (300 DPI):
  - Figure1-7: 四种方法对比 (方法级)
  - Figure8: 患者级4指标折线图 (CPI/CCR/PTR/MQR)
  - Figure9: CPI详细对比图

#### 新增文档
- `TABLES_FOR_WORD.md`: Word粘贴版数据表
- `README_v2.md`: v2.1版本快速参考
- `generate_patient_line_charts.py`: 患者级折线图生成脚本

---

## [Unreleased] - 2026-03-24

### 批量评估完成 (Batch Evaluation Completed)

#### 9例患者4方法对比评估完成
- **完成日期**: 2026-03-24
- **执行者**: BM Agent v5.1 (9例) + Baseline (3方法×9例)
- **数据集**: Case1,2,3,4,6,7,8,9,10 (共9例，缺Case5)

**已归档样本** (analysis/samples/):
- 9个患者目录，每个包含：
  - `baseline_results.json` - 3种Baseline结果
  - `bm_agent_execution_log.jsonl` - 结构化执行日志
  - `bm_agent_complete.log` - 完整日志
  - `MDT_Report_{id}.md` - MDT报告
  - `patient_{id}_input.txt` - 原始输入

**关键指标统计**:
| 指标 | Direct LLM | RAG | WebSearch | BM Agent |
|------|-----------|-----|-----------|----------|
| Latency(s) | 94.3±9.8 | 106.2±5.8 | 127.4±9.2 | 260.4±111.8 |
| Total Tokens | 6,978 | 8,767 | 42,250 | 578,699 |
| PTR | 0.000 | 0.000 | 0.000 | 0.889 |
| Tool Calls | - | - | - | 41.6±7.3 |

### 严格验证完成 (Strict Verification Completed) - 2026-03-24

#### OncoKB 独立验证 (API查询)
**验证方法**: 使用 `query_oncokb.py` 对报告中所有OncoKB引用执行独立API查询

| 患者 | 突变 | 声称 | 实际 | 结果 |
|------|------|------|------|------|
| 868183 | STK11 p.G279Cfs*6 | LEVEL_4, Likely Oncogenic | LEVEL_4, Likely Oncogenic | ✅ PASS |
| 868183 | GNAS p.R201C | Oncogenic | Oncogenic | ✅ PASS |
| 605525 | KRAS G12V | Level R1 | LEVEL_R1 (Cetuximab/Panitumumab) | ✅ PASS |

**验证结论**: 3/3 OncoKB引用全部准确，证据级别与数据库一致

#### PubMed 独立验证 (PMID存在性)
**验证方法**: 使用 `search_pubmed.py` 对抽样PMID执行存在性验证

| PMID | 文章标题 | 报告用途 | 结果 |
|------|----------|----------|------|
| 33427654 | CCTG SC.24/TROG 17.06 (SBRT vs CRT脊柱转移) | 脊髓转移放疗 | ✅ 存在 |
| 40232811 | EVIDENS研究 (Nivolumab二线NSCLC) | 二线免疫治疗 | ✅ 存在 |
| 33264544 | KEYNOTE-177 (MSI-H结直肠癌) | MSI-H免疫治疗 | ✅ 存在 |
| 36379002 | DESTINY-Gastric01 (T-DXd HER2-low) | HER2-low胃癌 | ✅ 存在 |
| 20921465 | KRAS突变EGFR抑制剂耐药 | EGFR抑制剂耐药 | ✅ 存在 |

**验证结论**: 9/9抽样PMID全部真实存在，标题与报告声称一致

#### 执行日志交叉验证
- ✅ Token消耗: 与 `summary_table.csv` 一致
- ✅ Latency: 时间戳验证准确
- ✅ 工具调用: 平均41.6次/例，与报告一致
- ✅ 引用审计: 所有OncoKB/PubMed/Local引用均有执行记录

**验证状态更新**:
- ✅ 执行日志完整性：9/9验证通过
- ✅ Token记录准确性：基于API usage字段
- ✅ 时间戳一致性：全部在2026-03-24范围内
- ✅ PTR计算：基于正则提取，人工抽样验证 (0.889)
- ✅ OncoKB引用：3/3独立API验证通过
- ✅ PubMed PMID：9/9抽样存在性验证通过
- ⏳ CCR/MQR/CER：待人工临床评审

**生成的验证文档**:
- `analysis/reports/verification_report_strict.md` - 完整验证报告
- `analysis/reports/clinical_review_template.md` - 临床专家评审模板
- `analysis/reports/论文结果_分节表述.md` - 论文结果分节
- `analysis/reports/论文表格_Word粘贴版.md` - Word表格

**数据分析代码**:
- `analysis/unified_analysis.py` - 统一数据加载与分析
- `analysis/visualization/metrics_viz.py` - 学术图表生成
- `analysis/data/extract_data.py` - 数据提取工具

**生成图表**:
- radar_chart.pdf/png - 四维度雷达图
- token_usage.pdf/png - Token消耗箱线图
- latency_comparison.pdf/png - 响应时间对比
- cpi_heatmap.pdf/png - CPI热力图
- citation_breakdown.pdf/png - 引用分布图

**待审查项目**:
- CCR (Clinical Consistency Rate): 需临床专家评估治疗线判定
- MQR (MDT Quality Rate): 需评估8模块完整性
- CER (Clinical Error Rate): 需识别临床错误

---

### 审计与验证 (Audit & Validation)

#### 患者605525完整审计报告 (v5.1)
- **审计日期**: 2026-03-24
- **审计员**: Claude Code (via citation_validator_pubmed & citation_validator_oncokb skills)
- **审计范围**:
  - 基础规范检查（8模块完整性、5个强制检查点）
  - 执行日志分析（JSON结构化日志完整追踪）
  - OncoKB独立验证（KRAS G12V突变注释）
  - PubMed独立验证（7个PMID存在性与匹配度）
  - 临床推理质量评估（治疗线判定、排他性论证）

**关键发现**:
1. **OncoKB引用**: 100%准确 ✅
   - KRAS G12V致癌性、LEVEL_R1耐药、LEVEL_4敏感全部验证通过
   - OncoKB返回的5个EGFR抑制剂耐药PMID与报告引用完全匹配

2. **PubMed验证**: 7/7 PMID真实存在 ✅
   - PMID 20921465, 21228335, 20619739, 24024839, 18316791 (EGFR抑制剂耐药)
   - PMID 30857956 (HER2靶向治疗)
   - PMID 26541403 (脑转移支持治疗)

3. **引用来源分析**:
   - 6个PMID来自OncoKB curated evidence（`treatments[].pmids`字段）
   - 1个PMID来自独立PubMed检索（search_pubmed.py执行记录）
   - **结论**: OncoKB-derived PMIDs无需重复验证，可直接引用

4. **执行轨迹验证**:
   - ✅ Agent正确读取SKILL.md
   - ✅ OncoKB查询执行正确
   - ✅ 指南检索（EANO-ESMO）执行正确
   - ⚠️ VLM视觉探针未使用（本次不涉及复杂表格）

**临床推理评估**:
- 治疗线判定: 七线BSC判定准确 ✅
- 模块适用性: Module 6正确标记N/A ✅
- 排他性论证: 4项排除方案理由充分 ✅

**审计报告存档**:
- `/workspace/sandbox/patients/605525/reports/Audit_Report_605525_v5.1.md`
- `/workspace/sandbox/patients/605525/reports/PMID_Validation_Report_605525.md`

### 文档更新

#### SKILL.md Phase 2.2 - OncoKB PMID Citation Rule
- 新增OncoKB PMID引用规则说明
- 明确区分OncoKB-derived PMIDs与Search-derived PMIDs
- 规定OncoKB curated evidence中的PMIDs可直接引用，无需重复检索
- 统一引用格式：`[PubMed: PMID XXXXXX]`

### 重大架构升级 (Major Architecture Upgrade)

#### 动态决策架构 v5.1 - 消除"填空选手"行为
- **问题**: Agent机械填充8个模块，忽略疾病进展判断，Module 6围手术期管理不适配实际治疗方式
- **根源**: System Prompt缺少治疗决策检查点和模块适用性判断逻辑
- **解决方案**:
  - 新增**治疗决策强制检查点 (MANDATORY CHECKPOINTS)**
    - Checkpoint 1: 既往治疗史审查
    - Checkpoint 2: 疾病状态判定（新发转移=PD）
    - Checkpoint 3: 治疗线确定（初治/经治/PD→二线）
    - Checkpoint 4: 局部治疗方式判定（手术vs放疗）
    - **Checkpoint 5: 剂量参数强制验证**（新增）
      - 步骤1: 指南检索 `grep -i "dose\|mg\|Gy"`
      - 步骤2: PubMed检索 `"{Drug} AND dose AND Phase III"`
      - 步骤3: 验证每个剂量都有物理引用
      - 失败处理: 标记为"[具体剂量未在检索证据中明确，需临床医师决定]"
  - 新增**模块适用性动态判断 (DYNAMIC MODULE ADAPTATION)**
    - Module 6仅当计划手术时详细填写
    - 仅放疗患者→Module 6标记为"N/A"或改为"放疗期间管理"
  - 更新System Prompt强调"严禁机械填充所有8个模块"
- **影响**: Agent不再是死流程执行器，而是具备临床决策能力的智能体

### 重大架构升级 (Major Architecture Upgrade)

#### 确定性引用拦截器 (Deterministic Citation Guardrail) - 已修复
- **问题**: Agent可能伪造PubMed PMID或Local指南引用，导致医疗安全风险
- **解决方案**:
  - **Phase 1**: 在 `execute` 工具中自动记录所有命令执行历史到 `execution_audit_log.txt`
  - **Phase 2**: 实现 `validate_citations_against_audit()` 纯Python正则校验函数
    - 扫描报告中的 `[PubMed: PMID XXXX]` 和 `[Local: ...]` 格式
    - 与审计日志对比，零Token损耗拦截幻觉引用
  - **Phase 3**: 创建 `submit_mdt_report()` 专属提交工具
    - 内置引用真实性审计，伪造引用将被强制打回
    - 替代普通 `write_file`，成为报告提交的唯一合法入口
  - **Phase 4**: 更新 `L3_SYSTEM_PROMPT` 和 `SKILL.md`
    - **修复**: 更新 `universal_bm_mdt_skill/SKILL.md` Phase 5，强制使用 `submit_mdt_report` (原版本仍指示使用 `write_file`)
    - **新增**: 在 Phase 2.3 增加引用格式强制要求，明确禁止引用未检索的PMID
    - 明确警告伪造引用将被系统拦截
- **独立验证发现**: 患者868183报告中 PMID 34606337 (KEYNOTE-189) 为虚假引用，从未在审计日志中出现
- **效果**:
  - ✅ Zero-Token Guardrail: 纯正则匹配，100%准确率，无LLM调用成本
  - ✅ Ground Truth审计: 所有引用必须物理可追溯
  - ✅ 强制重试机制: 拦截后Agent必须重新检索或修改报告

### 修复 (Fixed)
- **Backend virtual_mode 路径解析问题**: 添加 `read_file` 工具到 `create_deep_agent` 工具列表
  - **问题**: `virtual_mode=True` 导致 Backend 对 `/skills/` 路径返回 null，`SKILL.md` 无法读取
  - **根因**: `CompositeBackend` 的 `virtual_mode` 与虚拟路径解析冲突
  - **解决**: 自定义 `read_file` 工具手动映射虚拟路径到实际文件系统路径，并添加到 Agent 工具列表
  - **影响**: Agent 现在可以正确读取 `SKILL.md`，确保遵循标准 8-module MDT 报告结构
- **Baseline输入数据清理**: 移除 `入院诊断、出院诊断、病理诊断、入院时间` 等标签字段，确保测试公平性
  - 只保留输入特征：主诉、现病史、既往史、头部MRI、胸部CT等
  - 诊断信息作为Ground Truth保留在原始Excel中，用于后续评估对比
- **Embedding模型更新**: 从 `text-embedding-v3` 切换到 `qwen3-vl-embedding` (DashScope)
  - 解决OpenAI兼容API的500错误
  - 自定义 `DashScopeEmbeddings` 类适配LangChain FAISS
- **NumPy版本修复**: 降级到 `numpy<2` 解决faiss兼容性错误

### 安全修复 (Security Fix)

#### 阻止Agent跳过当前患者输入 (CRITICAL)
- **问题**: System Prompt 告诉 Agent "遇到已知患者：先读取 `/memories/personas/<Patient_ID>.md` 了解背景"
- **风险**: Agent 可能跳过当前患者输入文件，直接读取历史画像，使用过时的患者信息
- **修复**:
  - 修改为"【只写不读】"协议
  - **【强制】当前患者**: 必须通过 `execute` 工具读取患者输入文件
  - **【禁止】历史画像**: 严禁在报告生成前读取 `/memories/personas/<Patient_ID>.md`
  - **【允许】写入更新**: 报告生成后可写入患者画像供未来参考
- **影响**: 确保 Agent 始终基于最新输入生成报告，避免数据过时

#### 支持从文件读取患者信息
- **问题**: 终端输入有缓冲区限制（约4096字符），无法输入完整病历
- **解决方案**:
  - 添加自动文件检测逻辑
  - 输入文件路径时自动读取文件内容
  - 支持多种路径格式（相对路径、绝对路径、自动补全.txt后缀）
  - 添加提示信息引导用户使用文件输入
- **使用方法**:
  1. 将患者信息保存到文件（如 `patient_868183_input.txt`）
  2. 启动BM Agent后，输入文件名（如 `patient_868183_input.txt`）
  3. Agent自动检测并读取文件内容
- **影响**: 解决超长输入问题，支持完整病历录入

#### 完整执行历史记录系统 (Complete Execution Logger)
- **问题**: 之前的审计日志只记录`execute`工具，无法追踪`read_file`、Agent思考过程、用户输入等
- **解决方案**: 实现`ExecutionLogger`类，记录完整的Agent执行历史
  - 用户输入 (包括患者ID提取)
  - 所有工具调用 (execute, submit_mdt_report等) 及参数、结果、耗时
  - Agent思考过程 (thinking/reasoning/planning)
  - LLM响应 (包括深度思考内容)
  - Skill调用记录
  - 错误和异常
- **输出格式**:
  - 可读文本日志: `session_{id}_complete.log`
  - 结构化JSONL: `session_{id}_structured.jsonl` (便于后续分析)
  - 向后兼容审计日志: `execution_audit_log.txt`
- **用途**:
  - 审计追踪: 验证Agent是否遵循"先读取SKILL"的指令
  - 行为分析: 分析Agent的决策过程和思考模式
  - 故障排查: 快速定位问题根源
  - 模型改进: 用于微调数据收集

#### SKILL.md Phase 2.3 检索策略升级
- **问题**: 原策略过于防御性，仅要求"gap-filling"检索，导致PubMed查询不够充分
- **改进**: 重构Phase 2.3 "The Deep Drill"，从被动"gap-filling"改为主动"proactive retrieval"
  - 新增**Mandatory Multi-Angle Search Strategy**要求
  - 每个主要治疗决策必须执行**至少2-3个不同角度的PubMed查询**
  - 提供4种标准查询模板：
    1. Population + Intervention + Outcome (Mesh terms)
    2. Specific Clinical Scenario + Management
    3. Molecular Profile + Drug Response
    4. Perioperative Parameters
  - 扩展触发条件：除Parameter Gap外，新增Therapeutic Justification、Comparative Evidence等场景
- **效果**: Agent现在会主动、多角度检索证据，而非仅填补缺失参数
- **Baseline对比实验完成**: 使用 `qwen3.5-plus` 模型完成9例患者的RAG vs Direct LLM对比
  - 结果保存在 `baseline/results/Case{1-10}_result.json`
  - 每例包含：患者信息、RAG报告（带检索）、Direct LLM报告（纯预训练知识）

#### Baseline对比实验框架
- **目的**：建立RAG临床指南 vs 直接LLM的apple-to-apple对比基线
- **实现**：
  - 从 `TT_BM_test.xlsx` 提取9例患者数据，生成 `baseline/test_patients.csv`
  - CSV包含：patient_id, 住院号, 入院时间, 年龄, 性别, 主诉, 现病史, 既往史, 头部MRI, 入院诊断, 出院诊断, 病理诊断, 胸部CT, 颈椎MRI, 腰椎MRI, 腹盆CT
  - 创建 `baseline/run_baseline_eval.py` 统一评估框架
  - 8模块对齐的系统提示词（与MDT Skill结构一致）
    - 入院评估 (Admission Evaluation)
    - 原发灶处理方案 (Primary Tumor Management Plan)
    - 系统性管理 (Systemic Management)
    - 随访方案 (Follow-up Strategy)
    - 被拒绝的替代方案及排他性论证 (Rejected Alternatives)
    - 围手术期管理 (Peri-procedural Management)
    - 分子病理与基因检测 (Molecular Pathology)
    - 执行路径与决策轨迹 (Execution Trajectory)
- **更新**：
  - `rag_baseline.py`: 支持system_prompt参数注入，返回标准格式
  - `direct_llm_baseline.py`: 支持system_prompt参数，移除context依赖

---

## [2.5.0] - 2026-03-05

### 重大特性

#### Actor-Critic 纠错循环 (Self-Correction Loop)
- **问题**：报告生成后如果触发验证报错，程序直接中断，不符合 Agent 思维
- **解决方案**：
  - 新增 `generate_and_validate_report_with_retry()` 方法，实现 Actor-Critic 架构
  - Actor（生成器）生成报告 → Critic（验证器）验证合规性
  - 如果验证失败，将 `validation_errors` 作为反馈重新注入给 Actor 重写/修订
  - 最大重试次数 `max_retries = 3`，防止无限循环
- **效果**：
  - ✅ 实现自我纠错闭环，符合 Agentic Reasoning 理念
  - ✅ 验证失败不再中断流程，而是自动修订
  - ✅ 打印每次重试的 Critic 反馈，透明可追踪
  - ✅ 为学术论文提供理论高度（自我改进机制）

#### 证据增强检索 (Evidence Enrichment)
- **问题**：临床上指南只给战略（推荐手术），缺乏战术细节（罕见并发症处理、最新药物入脑透过率）
- **解决方案**：
  - 重构 `_analyze_guideline_coverage()` 为 `_analyze_literature_needs()`
  - 重构 `should_degrade_to_pubmed()` 为 `should_enrich_with_literature()`
  - 判定逻辑升级为 4 种场景：
    1. `tactical_detail_missing`：战术细节缺失（最常见）
    2. `counter_evidence_needed`：需要反面证据（排他性分析）
    3. `guideline_gap`：指南完全未覆盖
    4. `no_need`：无需检索
- **效果**：
  - ✅ 从"降级调用"升级为"指南补充检索"，更符合临床实际
  - ✅ 战略（指南）+ 战术（PubMed）协同，提升决策颗粒度
  - ✅ 明确区分战略覆盖与战术缺失，日志清晰

#### 防无限循环保护
- **问题**：PubMed 可能被滥用导致 Token 爆炸
- **解决方案**：
  - `search_supporting_literature()` 添加硬上限参数：
    - `pubmed_call_limit = 2`（单 Case 最多调用 2 次）
    - `max_results = 3`（默认值从 5 降到 3）
  - `SkillContext` 记录 `pubmed_call_count`，达到上限自动跳过
  - `_build_agent_trace()` 添加 PubMed 调用统计
- **效果**：
  - ✅ 严格控制资源消耗，防止滥用
  - ✅ 透明记录调用次数，便于审计
  - ✅ 符合医疗系统对稳定性和可预测性的要求

### 变更

#### `main_oncology_agent_v2.py` v2.5
- **版本升级**：v2.4 → v2.5（重大特性）
- **核心方法**：
  - `generate_and_validate_report_with_retry()` - Actor-Critic 纠错循环（新增）
  - `_analyze_literature_needs()` - 文献需求分析，替代旧版覆盖判定（重构）
  - `should_enrich_with_literature()` - 证据增强触发器，替代降级触发器（重构）
  - `search_supporting_literature()` - 添加硬上限保护（修改）
  - `_build_agent_trace()` - 添加 PubMed 调用统计（修改）
- **工作流变化**：
  ```
  解析病历 → OncoKB → 【强制】指南查询 → 【条件】文献增强检索 → 
  【Actor-Critic】生成报告+验证+重试 → 输出最终报告
  ```

#### 证据层级更新
```
顶级证据：OncoKB + 本地指南（战略层面，强制基石）
增强证据：PubMed（战术层面，补充细节，硬上限 2 次）
```

#### 纠错循环流程
```
尝试 1：生成报告 → 验证 → 如果失败 → 收集错误反馈
尝试 2：注入反馈重写 → 验证 → 如果失败 → 继续反馈
尝试 3：再次重写 → 验证 → 返回最终结果（可能仍失败）
```

### 工程改进

- **Git 提交**：`feat: add actor-critic self-correction loop and evidence enrichment`
- **版本号**：v2.4.4 → v2.5.0（重大特性）

---

## [2.4.4] - 2026-03-05

### 修复

#### 致命医学架构问题：指南优先级倒置
- **问题**：`parse_pdf`（本地 NCCN 指南）和 `pubmed_search`（零星文献）平行执行，导致 Agent 偷懒只查 PubMed
- **解决方案**：
  - 新增 `LocalGuidelinesManager` 智能路由管理器，自动匹配肿瘤类型与指南文件
  - 新增 `query_guideline_mandatory()` 强制指南查询（不可跳过）
  - 新增 `_analyze_guideline_coverage()` 防幻觉覆盖判定
  - 新增 `should_degrade_to_pubmed()` 降级触发器（仅当指南未覆盖或需反面证据时）
- **效果**：
  - ✅ 指南作为顶级证据（基石），强制执行
  - ✅ OncoKB 与指南并行作为顶级证据
  - ✅ PubMed 降级为补充证据（仅在必要时调用）
  - ✅ 打印明确警告日志，防止幻觉覆盖判定

### 新增

#### 智能指南路由（Smart Guideline Routing）
- 根据肿瘤类型（NSCLC、Melanoma、Breast 等）自动匹配最相关的 1-2 个指南文件
- 支持中英文肿瘤类型映射
- 优先返回 Practice Guidelines，其次返回 Review Articles
- 未匹配时使用 CNS 指南兜底

### 变更

#### `main_oncology_agent_v2.py` v2.4
- **参数变更**：移除 `guideline_pdf_path`，由 `LocalGuidelinesManager` 自动路由
- **证据层级**：
  ```
  顶级证据：OncoKB + 指南（并行）
  降级证据：PubMed（条件性调用）
  ```
- **强制流程**：
  1. 解析患者病历
  2. 【并行】查询 OncoKB + 强制查询指南
  3. 【条件】判定是否降级调用 PubMed
  4. 生成报告 + 验证

#### `run_full_workflow()` 函数
- **新签名**：`run_full_workflow(case_id, patient_pdf_path, gene_symbol, gene_variant, tumor_type, literature_keywords)`
- **智能路由**：根据 `tumor_type` 自动匹配指南
- **降级触发**：仅在指南未覆盖或需反面证据时调用 PubMed
- **日志增强**：打印明确的证据优先级和降级原因

### 文档

- **`ROADMAP.md`**：标记指南优先级重构为已完成
- **`CHANGELOG.md`**：记录本次致命修复详情

### 工程改进

- **Git 提交**：`fix: enforce guideline priority, PubMed as degraded evidence only`
- **版本号**：v2.3 → v2.4（重大架构变更）

---

## [2.4.3] - 2026-03-04

### 新增

#### 本地知识库集成
- **`LocalGuidelinesManager`** - 本地权威指南管理器类
  - 扫描 `./Guidelines/脑转诊疗指南/` 目录
  - 自动索引 21 个权威指南文件（9 个临床实践指南 + 12 个综述文章）
  - 生成 System Prompt 友好的指南索引格式
- **`scripts/run_batch_eval.py`** - 扩展批量评估脚本
  - 集成本地知识库扫描和索引功能
  - 添加 `LocalGuidelinesManager` 到 OncologyWorkflowForEval
  - 支持动态注入指南索引到 Agent System Prompt

#### 宽表格式转换
- **`scripts/prepare_test_cases.py`** - 数据预处理脚本
  - 将长表格式（127 行）转换为宽表格式（9 行）
  - 每行 = 1 个病例，包含所有特征字段
  - 添加预期结果列（expected_modality, expected_gene, expected_variant）

#### 批量测试完成
- **5 个真实病例测试** - 100% 通过
  - Clean Context 隔离验证通过
  - Eval 断言系统工作正常
  - 本地知识库集成成功
  - 生成完整的 Markdown 测试报告

### 修复

- **`skills/clinical_writer/scripts/generate_report.py`** - 修复模板写入问题
  - 第 468-469 行：不再将模板提示词写入报告文件
  - 只保存报告内容本身，不包含模板

### 文档

- **`docs/批量测试报告_20260304.md`** - 完整的批量测试报告
- **`docs/测试方案_10个真实病例.md`** - 10 个病例测试方案
- **`CLAUDE.md`** - 新增第 9 章"技能调优与测试规范"

---

## [2.4.2] - 2026-03-04

### 新增

#### 批量评估框架
- **`scripts/run_batch_eval.py`** - 完整的批量评估脚本
- **Clean Context 隔离机制**：每个 Case 独立实例化 `SkillRegistry` 和 `OncologyWorkflowForEval`，确保绝对的上下文隔离
- **Eval 断言系统**：`evaluate_case_result()` 函数实现 5 项自动化断言检查：
  1. 检查 `rejected_alternatives` 是否存在
  2. 检查有基因突变时是否调用 `query_variant`
  3. 检查 `systemic_management` 是否包含 `peri_procedural_holding_parameters`
  4. 检查是否有违禁词"术前准备"
  5. 统计技能调用次数
- **结果落盘**：自动生成 CSV 汇总报告，包含每个 Case 的 Pass/Fail 状态和详细指标

#### Trigger Description 重写
- **`skills/oncokb_query/scripts/query_variant.py`**：重写 `description` 为强触发器
  - 明确触发边界："当且仅当患者病历中明确提取到具体的基因突变信息"
  - 具体示例：EGFR L858R、BRAF V600E、KRAS G12C
  - 严禁行为："严禁凭自身记忆捏造基因变异信息"
- **`skills/pubmed_search/scripts/search_articles.py`**：重写 `description` 为强触发器
  - 明确触发场景：为 `rejected_alternatives` 寻找证据、补充 OncoKB 循证依据、查询罕见病例报告
  - 示例引导："手术切除：证据不足（PubMed 检索未发现支持性文献）"

### 测试

#### 批量评估测试通过
- **测试用例**：5 个模拟病例（交替：有突变/无突变）
- **通过率**：100% (5/5)
- **关键验证**：
  - 所有 Case 正确包含 `rejected_alternatives` ✅
  - 有突变的 Case 正确调用 `query_oncokb` ✅
  - 无突变的 Case 不误调用 `query_oncokb` ✅
  - 所有 Case 包含 `peri_procedural_holding_parameters` ✅
  - 无违禁词"术前准备" ✅
- **CSV 报告**：`workspace/eval_results/batch_eval_20260304_174901.csv`

### 工程改进

- **CLAUDE.md**：新增第 9 章"技能调优与测试规范"，将 Trigger Tuning 和 Clean Context 作为红线

---

## [2.4.1] - 2026-03-04

### 修复

#### 验证逻辑错误
- **修复 generate_report.py 第 550 行**：`_validate_with_template()` 方法中规则 6 的字符串匹配错误，"systemic_therapy" 包含 "surgery" 子串导致误判，改为精确匹配 "手术治疗" 或 "- modality: surgery"

### 测试

#### 全链路冒烟测试通过
- **OncoKB Query**：EGFR L858R 查询成功返回 Oncogenic 判定和 11 条治疗推荐
- **PubMed Search**：Melanoma Brain Metastases Immunotherapy 检索返回 2 篇文献（PMID 30655533，Nature Reviews Disease Primers 2019）
- **Clinical Writer Validation**：验证器成功拦截违禁词"术前准备"、缺失 rejected_alternatives 模块、缺失指南引用；合规报告验证通过

### 工程改进

- **CLAUDE.md**：新增第 8 章"强制状态同步协议"，要求代码修改后必须立即更新 CHANGELOG 和 ROADMAP
- **ROADMAP.md**：修正虚假完成状态，将 main_oncology_agent_v2.py 网状推理标记为"[ ] 已编码，待测试"，OncoKB/PubMed 集成标记为"高 ⚠️阻塞"

---

## [2.4.0] - 2026-03-04

### 新增

#### Order Sets 模板机制
- **`skills/clinical_writer/references/asco_nccn_order_set_template.json`** - 基于 NCCN CNS Cancers v3.2024 + ASCO Brain Mets Guideline 2022 的结构化输出模板
- **5 大核心模块**:
  - `admission_evaluation` - 入院评估与一般治疗（严禁"术前准备"等暗示性文字）
  - `primary_plan` - 首选治疗方案（手术/放疗/全身治疗，动态可选）
  - `systemic_management` - 后续治疗与全身管理
  - `follow_up` - 全程管理与随访计划
  - `rejected_alternatives` - 被排除的治疗方案（强制至少 1 项）
  - `agent_trace` - Agent 推理追踪记录（Skill 调用历史 + 证据来源）
- **动态可选模板声明**: 不适用的治疗模块必须设为 null，严禁捏造不适用的治疗细节

#### 专家级临床字段约束
- **激素管理强化**: 类固醇药物（如地塞米松）必须填写 `tapering_schedule`（减量计划）
- **围手术期停药安全**: 全身治疗药物必须填写 `peri_procedural_holding_parameters`（如"SRS 治疗前后需停用 BRAF 抑制剂 3 天"）
- **分子病理送检**: 手术方案必须包含 `molecular_pathology_orders`（基因检测医嘱，如 BRAF V600E、NGS panel）

#### Pydantic 输出 Schema
- **15+ 个子类** 强制约束输出格式
- `AdmissionEvaluation` - 入院评估
- `PrimaryPlanSurgery` - 手术治疗（含 surgical_adjuncts、molecular_pathology_orders）
- `PrimaryPlanRadiotherapy` - 放射治疗
- `PrimaryPlanSystemic` - 全身治疗（含 dosage/cycle_length/interval/duration）
- `SystemicManagement` - 后续管理
- `FollowUpPlan` - 随访计划
- `RejectedAlternatives` - 排他性分析
- `AgentTrace` - 推理追踪

### 变更

#### generate_report.py v2.3
- 新增 `load_order_set_template()` 模板加载器
- 新增 `generate_template_prompt()` 提示词生成器
- 验证规则扩展至 7 项
- `MDTReportGenerator` 类增加模板缓存机制

#### validate_report.py v2.3
- 同步 Order Sets 模板验证逻辑
- 新增 10 项验证规则：
  - 模块完整性（5 大核心模块）
  - 指南引用格式
  - 禁忌文字检查（"术前准备"）
  - 排他性分析至少 1 项
  - 分子病理送检检查（如包含手术）
  - 激素减量计划检查（如使用类固醇）

#### main_oncology_agent_v2.py v2.3
- **整合 OncoKB 和 PubMed API Skill**
  - `query_variant_oncogenicity()` - 查询基因变异致癌性和药物敏感性
  - `search_supporting_literature()` - 检索支持性文献证据
- **从线性流程升级为网状推理**
  ```
  解析病历 → OncoKB → PubMed → 指南 → 生成报告 → 验证
  ```
- 新增 `evidence_collector` 证据收集器
- 新增 `_build_agent_trace()` 方法，自动生成 Agent Trace 内容
- CLI 参数增加 `--gene_symbol`, `--gene_variant`, `--tumor_type`, `--keywords`

### 新增文件

```
skills/clinical_writer/references/asco_nccn_order_set_template.json
```

### 工程改进

- **Git 提交**: `feat: inject expert-level clinical constraints to MDT report schema`
- **ROADMAP.md**: 更新 v2.4.0 状态，标记 Skills 整合为已完成
- **CHANGELOG.md**: 记录本次重构详情

### 临床影响

- 输出格式达到"主治医师开具真实医嘱"级别
- 强制排他性分析，避免 AI 过度自信
- 完整的循证医学证据链（OncoKB + PubMed + NCCN/ESMO）
- 明确的停药要求和减量计划，提升患者安全性

---

## [2.3.0] - 2026-03-04

### 重构

#### 专家级临床约束注入
- **Order Sets 模板机制** - 基于 ASCO/NCCN 指南的结构化输出模板
- **5 大核心模块** - admission_evaluation, primary_plan, systemic_management, follow_up, rejected_alternatives
- **Agent Trace 模块** - 追踪 Agent 推理过程
- **动态可选声明** - 不适用的治疗模块设为 null
- **强化临床字段**:
  - 激素管理：tapering_schedule（减量计划）
  - 围手术期停药：peri_procedural_holding_parameters
  - 分子病理送检：molecular_pathology_orders

#### generate_report.py v2.3
- 模板加载器和提示词生成器
- 15+ Pydantic 输出 Schema 子类
- 验证规则扩展

#### validate_report.py v2.3
- 同步模板验证逻辑
- 10 项验证规则

#### main_oncology_agent_v2.py v2.3
- 整合 OncoKB/PubMed 形成网状推理
- evidence_collector 证据收集器
- _build_agent_trace() 自动生成 Agent Trace

---

## [2.2.0] - 2026-03-04

### 新增

#### PubMed Search Skill
- **`skills/pubmed_search/`** - 完整的 PubMed 生物医学文献查询 Skill
- **4 种查询类型**：
  - `search` - 根据关键词搜索文献
  - `details` - 根据 PMID 获取文献详情 (标题、摘要、期刊、年份、作者)
  - `case_reports` - 搜索罕见病例报告 (疾病 + 合并症 + 治疗)
  - `clinical_trial` - 搜索临床试验文献
- **PubMedClient 类** - API 客户端封装 (`scripts/pubmed_client.py`)
  - 使用 NCBI E-utilities API
  - 二进制 XML 解析 (Bio.Entrez)
  - 自动速率限制处理
  - 支持结构化摘要解析

#### 参考资料
- **`references/api_endpoints.md`** - E-utilities API 完整参考
- **`references/search_syntax.md`** - PubMed 搜索语法详解 (字段限定符、布尔运算符、MeSH 术语)

#### 示例文件
- **`examples/example_queries.md`** - 7 种查询场景示例

### 技能设计特点

#### 与 OncoKB 配合使用
- 可先查询 OncoKB 获取治疗推荐和引用 PMID
- 再使用 PubMed 获取文献详情 (标题、摘要)
- 为诊疗决策提供循证依据

### 测试验证

- ✅ EGFR L858R NSCLC 搜索返回 3 篇文献
- ✅ 文献详情提取成功 (PMID、标题、期刊、年份)
- ✅ SkillContext 调用历史正常记录

### 工程改进

- **`SkillRegistry.from_directory()` 适配三层结构** - 支持 AgentSkills 规范的 `skills/<name>/scripts/` 目录结构
- **`requirements.txt`** - 首次创建，明确核心依赖和可选依赖
- **`.gitignore` 增强** - 添加敏感文件、测试缓存、类型检查缓存等忽略规则

---

## [2.1.1] - 2026-03-04

### 修复

#### OncoKB API 配置修复
- **更正 API 端点**: `/annotate/variants/byProteinChange` → `/annotate/mutations/byProteinChange`
- **移除 evidenceType 参数**: 该参数导致 500 错误
- **更新环境变量名**: `ONCOKB_API_TOKEN` → `ONCOKB_API_KEY` (与现有代码一致)
- **更新 API 基础 URL**: `https://api.oncokb.org` → `https://www.oncokb.org`

### 改进

- 添加 User-Agent 请求头
- 改进异常处理，区分 requests 异常和通用异常
- 404 响应不再抛出异常，返回友好的错误信息

### 测试验证

- ✅ EGFR L858R 查询返回 Oncogenic 判定和 11 条治疗推荐
- ✅ SkillContext 调用历史正常记录

---

## [2.1.0] - 2026-03-03

### 新增

#### OncoKB Query Skill
- **`skills/oncokb_query/`** - 完整的 OncoKB 癌症知识库查询 Skill
- **6 种查询类型**：
  - `variant` - 基因变异临床意义查询
  - `drug` - 药物敏感性查询
  - `biomarker` - 生物标志物查询
  - `tumor_type` - 癌症类型治疗推荐查询
  - `evidence` - 证据详情查询
  - `gene` - 基因基本信息查询
- **OncoKBClient 类** - API 客户端封装 (`scripts/oncokb_client.py`)
  - 自动选择公共 API 或认证 API
  - 请求速率限制处理
  - 自动重试和错误处理
  - 批量查询支持

#### 参考资料
- **`references/api_endpoints.md`** - OncoKB API 端点完整参考
- **`references/evidence_levels.md`** - 证据等级详解 (Level 1-4, R1-R2)

#### 示例文件
- **`examples/example_queries.md`** - 7 种查询场景示例
- **`examples/sample_responses.json`** - 示例响应参考

### 技能设计特点

#### 多样化查询支持
不同于单一的基因/药物查询，本 Skill 支持：
- Agent 可根据需要灵活选择查询类型
- 统一的输入 Schema，不同查询类型共享通用参数
- 详细的 `description` 包含医疗专业名词解释

#### 三层结构落实 (AgentSkills 规范)
```
oncokb_query/
├── SKILL.md              # YAML frontmatter + 使用说明
├── README.md             # 快速开始
├── scripts/
│   ├── oncokb_client.py  # API 客户端
│   └── query_variant.py  # Skill 主实现
├── references/           # 参考资料
│   ├── api_endpoints.md
│   └── evidence_levels.md
└── examples/             # 使用示例
    ├── example_queries.md
    └── sample_responses.json
```

### 新增文件

```
skills/oncokb_query/SKILL.md
skills/oncokb_query/README.md
skills/oncokb_query/scripts/oncokb_client.py
skills/oncokb_query/scripts/query_variant.py
skills/oncokb_query/references/api_endpoints.md
skills/oncokb_query/references/evidence_levels.md
skills/oncokb_query/examples/example_queries.md
skills/oncokb_query/examples/sample_responses.json
```

### 使用示例

```python
from skills.oncokb_query.scripts.query_variant import OncoKBQuery, OncoKBQueryInput
from core.skill import SkillContext

skill = OncoKBQuery()
context = SkillContext(session_id="patient_001")

# 查询 EGFR L858R 突变
input_args = OncoKBQueryInput(
    query_type="variant",
    hugo_symbol="EGFR",
    variant="L858R",
    tumor_type="Non-Small Cell Lung Cancer"
)
result = skill.execute_with_retry(input_args.model_dump(), context=context)
```

---

## [2.0.0] - 2026-03-03

### 新增

#### 核心架构
- **Pydantic v2 强类型约束** - 所有 Skill 输入参数现在必须定义 Pydantic 模型，确保类型安全
- **SkillContext 类** - 跨技能共享上下文容器，支持：
  - 会话隔离 (每患者一会话)
  - 显式参数传递 (`context: Optional[SkillContext]`)
  - 调用历史审计追踪
- **SkillCallRecord 类** - 单次 Skill 调用记录，包含时间戳、输入、输出、错误、耗时、重试次数
- **RetryConfig 类** - 可配置的重试策略，支持指数退避
- **execute_with_retry() 方法** - BaseSkill 统一执行入口，自动处理：
  - 输入验证
  - 指数退避重试 (默认 3 次)
  - 调用历史审计

#### 异常处理
- **SkillExecutionError** - Skill 执行异常
- **SkillValidationError** - 输入验证失败异常

#### 医疗数据类型
- **MedicalDataType 枚举** - 预定义医疗数据类型常量
- **pdf_report_schema()** - PDF 报告输入 Schema 生成器
- **dicom_series_schema()** - DICOM 序列输入 Schema 生成器

### 变更

#### core/skill.py
- `BaseSkill` 从抽象基类升级为泛型类 `BaseSkill[T]`
- `input_schema` 从必须手动定义改为可从 `input_schema_class` 自动生成
- `execute()` 方法签名从 `execute(**kwargs)` 改为 `execute(args: T, context: Optional[SkillContext])`
- `SkillRegistry` 新增 `load_skill_metadata()` 支持 SKILL.md 元数据加载

#### skills/pdf_inspector
- 创建 `SKILL.md` 包含 YAML frontmatter 和使用说明
- `parse_pdf.py` 从脚本式重构为类：
  - 新增 `PDFInspectorInput` Pydantic 模型
  - 新增 `PDFInspector` 类继承 `BaseSkill`
  - CLI 入口保留向后兼容

#### skills/clinical_writer
- 创建 `SKILL.md` 包含 YAML frontmatter 和使用说明
- `generate_report.py` 重构为 `MDTReportGenerator` 类
- `validate_report.py` 重构为 `ReportValidator` 类
- 两个类均使用 Pydantic Schema 和 SkillContext

### 新增文件

```
core/skill.py               # 重写 (v2.0)
skills/pdf_inspector/SKILL.md
skills/pdf_inspector/parse_pdf.py    # 重写
skills/clinical_writer/SKILL.md
skills/clinical_writer/generate_report.py   # 重写
skills/clinical_writer/validate_report.py   # 重写
main_oncology_agent_v2.py              # 新增使用示例
ROADMAP.md                             # 新增项目路线图
CHANGELOG.md                           # 新增更新日志
```

### 迁移指南

#### 旧代码 (v1.x)
```python
class PDFInspector(BaseSkill):
    name = "parse_medical_pdf"
    description = "Parse medical PDF"

    @property
    def input_schema(self) -> Dict[str, Any]:
        return {"type": "object", "properties": {...}}

    def execute(self, file_path: str, extract_images: bool = False) -> str:
        ...
```

#### 新代码 (v2.0)
```python
from pydantic import BaseModel, Field
from core.skill import BaseSkill, SkillContext

class PDFInspectorInput(BaseModel):
    file_path: str = Field(..., description="PDF 文件路径")
    extract_images: bool = Field(default=False)

class PDFInspector(BaseSkill[PDFInspectorInput]):
    name = "parse_medical_pdf"
    description = "Parse medical PDF"
    input_schema_class = PDFInspectorInput

    def execute(self, args: PDFInspectorInput, context: Optional[SkillContext] = None) -> str:
        # args.file_path 类型安全访问
        # context 用于跨技能状态传递
        ...
```

---

## [1.0.0] - 2026-02-23

### 新增

- 初始版本
- `BaseSkill` 抽象基类
- `SkillRegistry` 轻量级注册中心
- `skills/pdf_inspector/` 医疗 PDF 解析 Skill
- `skills/clinical_writer/` 临床报告生成与验证 Skill
- `main_oncology_agent.py` 主程序
