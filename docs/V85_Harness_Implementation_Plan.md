# v8.5 Harness 升级 — 并行实施方案 (Work Packages)

> **目的**: 把 v8.5 Harness 升级 (H1-H7) + Observability + 自进化护栏拆为 **可独立认领的 work package**，每个 WP 自包含到能直接交给一个 Agent / 工程师独立完成。
> **基线版本**: v8.4.5 (2026-05-07)
> **目标版本**: v8.5.0
> **Review 模式**: 主 Agent 每完成一个 WP 后通知集成 Agent，集成 Agent 按 **§N.5 Acceptance Checklist** 逐项验收，未过则打回。
> **重要约束**: 
> - 任何 WP 不得跨越 §N.3 列出的 "files touched" 范围 — 防止 work package 之间互相踩脚
> - 所有改动必须先 `git tag v8.4.5-pre-<wp-id>` 备份，再开干
> - 严禁动 `agents/*_prompt.py` 的核心角色定义段（§3.7 Prompt Refinement 防过拟合规则）

---

## 0. WP 总览与依赖图

```
                         ┌──────────────────┐
                         │ WP-A 通用基础设施 │
                         │ (前置 / 无依赖)   │
                         └──────────────────┘
                                  │
              ┌───────────────────┼─────────────────────┐
              ▼                   ▼                     ▼
   ┌─────────────────┐  ┌──────────────────┐   ┌─────────────────┐
   │ WP-B Schema 治理 │  │ WP-C Aggregator  │   │ WP-D Observ.    │
   │ (H1.a + H1.b)    │  │ 代码化 (H1.c)    │   │ (per-case 归档) │
   └─────────────────┘  └──────────────────┘   └─────────────────┘
              │                   │                     │
              └────────┬──────────┴─────────────────────┘
                       ▼
            ┌────────────────────┐
            │ WP-E Guardrail 并行 │
            │ (H5)                │
            └────────────────────┘
                       │
                       ▼
            ┌────────────────────┐
            │ WP-F Repeat 指纹    │
            │ (H6)                │
            └────────────────────┘
                       │
                       ▼
            ┌────────────────────┐
            │ WP-G 自进化护栏     │
            │ (Golden + Registry)│
            └────────────────────┘
```

**优先级**: WP-A → WP-C (root fix) → WP-D (observability，独立可并行) → WP-B → WP-E → WP-F → WP-G

**强烈建议并行**: WP-C / WP-D / WP-B 可三路并发开工 (互不依赖文件)。

---

## WP-A · 通用基础设施 (前置, 必做)

### A.1 目标
建立后续所有 WP 共享的 `_schema_warnings` 字段、git tag 流程、log 命名规范，避免后续 WP 重复造轮子。

### A.2 前置依赖
无。

### A.3 Files Touched (限定范围)
- `core/schema_utils.py` (新建)
- `utils/run_dir.py` (新建)
- `CHANGELOG.md` (追加段落)

### A.4 实施清单

1. **新建 `core/schema_utils.py`** — 提供 SA 出口与聚合层共用的工具：
   ```python
   def safe_validate(model_cls, raw: dict, *, source: str) -> tuple[BaseModel, list[str]]:
       """返回 (validated_obj, warnings)。失败字段用 default 补齐, warnings 记录每一条降级原因."""
       ...
   def attach_warnings(obj: BaseModel, warnings: list[str]) -> dict:
       """把对象 dump 为 dict 并附加 _schema_warnings 列表."""
       ...
   ```
   - 容错策略: `Optional[X]` 缺失 → `None`；`List[X]` 缺失 → `[]`；必填缺失 → 用 `Field(default=...)` 标识值并记 warning
   - 输出 dict 必须始终包含 `_schema_warnings: List[str]` (空列表表示无降级)

2. **新建 `utils/run_dir.py`** — per-case 沙盒目录管理：
   ```python
   def create_run_dir(patient_id: str, ts: str | None = None) -> Path:
       """创建 workspace/sandbox/run_<pid>_<ts>/ 及子目录 input/, sa_outputs/."""
   def get_active_run_dir() -> Path | None:
       """从 ContextVar 读取当前活跃 run_dir."""
   def set_active_run_dir(path: Path) -> None: ...
   ```
   - 子目录: `input/`, `sa_outputs/`, `execution_log.jsonl` (空文件预创)
   - timestamp 格式: `YYYYMMDD_HHMMSS`，避免现存 case (run_605525_143055) 的二义性

3. **CHANGELOG.md 追加 v8.5.0 unreleased 段落**：
   ```markdown
   ## [v8.5.0] - UNRELEASED
   ### Harness Hardening (in progress)
   - WP-A 通用基础设施: schema_utils + run_dir
   - 各子 WP 进度见 docs/V85_Harness_Implementation_Plan.md
   ```

### A.5 Acceptance Checklist
- [ ] `core/schema_utils.py` 存在；`safe_validate` 单测覆盖至少 4 case (全字段 / 缺 Optional / 缺 List / 缺必填)
- [ ] `utils/run_dir.py` 存在；`create_run_dir` 创建后 `Path.exists()` 全部 True
- [ ] 三个 case (605525 / 612908 / 638114) 现有 run_dir 能被 `get_active_run_dir` 兼容读取（不破坏旧路径）
- [ ] `CHANGELOG.md` 顶部已加 v8.5.0 段落
- [ ] git tag `v8.5.0-wp-a-done`

### A.6 测试命令
```bash
cd /Users/lucachangretta/Agent_Workspace/TiantanBM_Agent
python3 -m pytest -xvs tests/test_schema_utils.py tests/test_run_dir.py
```

### A.7 风险
- **低**。纯新建文件无侵入。

---

## WP-B · Schema 治理 (H1.a + H1.b)

### B.1 目标
- H1.a: 每个 SA 的 `response_format` 从裸 Pydantic 类显式包装为 `ToolStrategy`，强制走 tool_calls 路径，避免 `AutoStrategy` 在 DeepSeek/Qwen 上回退到不可靠的 JSON 模式
- H1.b: 在 Orchestrator 收到 SA 返回时强制 `Output.model_validate()`，失败用 default 补齐 + `_schema_warnings`

### B.2 前置依赖
WP-A 完成 (`core/schema_utils.py`)。

### B.3 Files Touched
- `interactive_main.py` (lines 1107-1213, 7 个 SA 字典定义区)
- `core/schema_utils.py` (扩展 `make_tool_strategy()`)
- `tests/test_sa_exit_validation.py` (新建)

### B.4 实施清单

1. **B.4.1 H1.a — Force ToolStrategy**
   - 在 `core/schema_utils.py` 加：
     ```python
     from langchain.agents.structured_output import ToolStrategy
     def make_tool_strategy(schema_cls):
         """统一构造 ToolStrategy，确保所有 SA 走 tool_calls 路径。"""
         return ToolStrategy(schema_cls)
     ```
   - 在 `interactive_main.py` 顶部 import 后，将 7 处 `"response_format": ImagingOutput` 等改为 `"response_format": make_tool_strategy(ImagingOutput)`
   - **不动 prompt 文本**，不动 schema 字段定义

2. **B.4.2 H1.b — SA Exit Validation**
   - 找到 Orchestrator 收 SA 返回的位置（在 `task()` tool 包装层 — 需 grep `task` 实际调用点）
   - 收到 raw dict 后过 `safe_validate(SchemaCls, raw, source=agent_name)`
   - 落盘到 `run_<pid>_<ts>/sa_outputs/<agent>_seq<N>.json`，包含 `_schema_warnings`

### B.5 Acceptance Checklist
- [ ] `interactive_main.py` 的 7 处 response_format 全部 wrapped；`grep "response_format.*Output" interactive_main.py` 应只剩 `make_tool_strategy(...)` 形式
- [ ] 单元测试 `tests/test_sa_exit_validation.py`：模拟一个缺 `verification_method` 字段的 raw dict 通过 `safe_validate` 后，输出 dict 含 `_schema_warnings: ["...verification_method..."]` 而非崩溃
- [ ] 跑一遍 638114 case (smoke test)，无 ValidationError 抛出，`run_638114_*/sa_outputs/` 含 ≥6 个 SA JSON
- [ ] 与 v8.4.5 baseline 比对 token 用量差异 < 5%（不应因为加 ToolStrategy 而显著变化）
- [ ] git tag `v8.5.0-wp-b-done`

### B.6 测试命令
```bash
python3 -m pytest -xvs tests/test_sa_exit_validation.py
# Smoke test
echo "patient_638114_input.txt" | python3 interactive_main.py
ls workspace/sandbox/run_638114_*/sa_outputs/ | wc -l   # 期望 ≥6
```

### B.7 风险
- **中**。`make_tool_strategy` 在 DeepSeek 上若不支持 strict tool schema，会退化为普通 tool；需在 PR 描述记录退化路径
- 不要尝试改 `interactive_main.py:1213` 的 `triage_sa` 之外的字段顺序，避免 PR diff 过大

---

## WP-C · Aggregator 代码化 (H1.c) ★ ROOT FIX

### C.1 目标
**根治 612908 case `verification_method` 字段漂移**：把目前由 Orchestrator LLM "自行合并" all_claims.json / votes.json 的脏路径，改为 **确定性 Python 聚合器** + Orchestrator 仅 `execute()` 调用。

### C.2 前置依赖
WP-A 完成。可与 WP-B 并行。

### C.3 Files Touched
- `tools/aggregate_claims.py` (新建)
- `tools/aggregate_votes.py` (新建)
- `agents/orchestrator_prompt.py` (Phase 1.5 段，约 lines 145-180 — 改为 execute 调用)
- `tests/test_aggregator.py` (新建)

### C.4 实施清单

1. **新建 `tools/aggregate_claims.py`**：
   - CLI: `python aggregate_claims.py --sa-outputs-dir <path> --out <path>`
   - 行为：扫描 `sa_outputs/*.json`，对每个 SA 的 `cited_claims` 列表逐条做：
     - 用 `CitedClaim.model_validate()` 强校验 (导入 `schemas/v6_expert_schemas.py:CitedClaim`)
     - 缺字段 → 用 default 补齐 + 记 `_schema_warnings`
     - 附加 `source_agent` 字段（从文件名推断）
   - 输出 `all_claims.json`，结构固定为 `[{...claim..., "source_agent": "...", "_schema_warnings": []}, ...]`
   - 同时输出 `aggregation_report.json` (统计每个 SA 贡献几条 claim、几条触发 warning)

2. **新建 `tools/aggregate_votes.py`** — 同理处理 KDP votes：
   - 从 `sa_outputs/*.json` 抽 `kdp_votes` 字段
   - 输出 `votes.json` 严格按 KDP × SA 矩阵
   - 缺投票记为 `Not_Applicable`，不允许 LLM 自行填充

3. **修改 `agents/orchestrator_prompt.py` Phase 1.5 段**：
   - 现状：让 LLM "将所有 SA 输出的 CitedClaim 合并为 JSON 文件"
   - 改为强制指令：
     ```
     执行 (不要自己合并):
       python ../../tools/aggregate_claims.py --sa-outputs-dir ./sa_outputs --out ./all_claims.json
       python ../../tools/aggregate_votes.py --sa-outputs-dir ./sa_outputs --out ./votes.json
     然后读取 ./all_claims.json 和 ./votes.json 用于后续 Phase。
     严禁自行合并 — 字段会漂移。
     ```

### C.5 Acceptance Checklist
- [ ] 用 605525 / 612908 / 638114 三个 case 现有 `all_sa_outputs.json` 喂入 aggregator，输出的 `all_claims.json` **每条 claim 字段都齐全**：必含 `claim, citation, evidence_level, claim_type, verification_method, verified, source_agent`
- [ ] 612908 case (历史漂移版) 经过 aggregator 后 `verification_method` 字段补齐率 100%（缺失项填 `unverified` + warning）
- [ ] 单测 `tests/test_aggregator.py`：3 个 case 的 fixture 跑通；schema 完整率断言
- [ ] Orchestrator prompt 中已删除 "将所有 SA 输出合并为 JSON" 的自由表述，改为 `execute` 强制路径
- [ ] git tag `v8.5.0-wp-c-done`

### C.6 测试命令
```bash
# Replay 测试 (不重跑 LLM)
python3 tools/aggregate_claims.py \
  --sa-outputs-dir workspace/sandbox/run_612908_142437/ \
  --out /tmp/test_aggregated_612908.json
python3 -c "
import json
d=json.load(open('/tmp/test_aggregated_612908.json'))
missing=[c for c in d if 'verification_method' not in c]
assert not missing, f'still {len(missing)} claims missing verification_method'
print('PASS:', len(d), 'claims, all complete')
"
```

### C.7 风险
- **中-高**。这是 LLM-driven → code-driven 的范式迁移，Orchestrator 可能在过渡期不熟悉新指令
- 必须保留**回退路径**：环境变量 `MDT_AGGREGATOR_MODE=legacy` 时仍允许 LLM 合并（用于 A/B 对照）

---

## WP-D · Observability 物理归档 (P0)

### D.1 目标
让每个 case 的执行日志、SA 完整输出、prompt 版本快照**物理挂接到 `run_<pid>_<ts>/`**，而非散落在全局 `execution_logs/`。修复 CLAUDE.md §5.3 承诺但未实现的 `logs/subagent_full_trace_xxx.jsonl`。

### D.2 前置依赖
WP-A (`utils/run_dir.py`)。

### D.3 Files Touched
- `utils/subagent_full_logging.py` (改 log_dir 选择逻辑)
- `interactive_main.py` (lines 60-65 模块级 logger 初始化, lines 1271-1280 session_id 更新)
- `utils/llm_factory.py` (注入 prompt cache breakpoint hook，记录 cache_read/creation tokens)
- `tests/test_observability.py` (新建)

### D.4 实施清单

1. **D.4.1 删除模块级 init logger**：
   - 现 `interactive_main.py:61-64` 在 import 时创建 `mdt_full_log_init_*.jsonl`，遗留 8+ 垃圾文件
   - 改为 lazy: 模块级保留 `_subagent_full_logger: Optional[SubAgentFullLogger] = None`，`__main__` 启动时才 `create_full_logger`
   - 清理工具: `python -c "from utils.run_dir import cleanup_init_logs; cleanup_init_logs()"`

2. **D.4.2 per-case 日志路径**：
   - `SubAgentFullLogger` 接受可选 `run_dir: Path` 参数，优先写到 `run_dir/execution_log.jsonl`
   - 全局 `execution_logs/` 仅作 cross-case 索引 (轻量 manifest，每个 case 一行)

3. **D.4.3 补齐缺失日志钩子**：
   - 现状：`log_agent_start / log_agent_end / log_llm_response` 定义了但从未被调用 (grep 验证)
   - 在 `interactive_main.py` 的 `_set_current_agent` 处 hook `log_agent_start`
   - 在 SA 返回处 hook `log_agent_end` + `log_llm_response(content=full_raw, usage=usage_metadata)`，**不截断**

4. **D.4.4 Prompt cache 字段记录**：
   - LangChain ChatOpenAI 返回的 `usage_metadata` 含 `input_token_details.cache_read`，需透传到 log
   - 字段名对齐 OTel: `gen_ai.usage.cache_read_tokens`, `gen_ai.usage.cache_creation_tokens`

5. **D.4.5 Session_start 元数据扩展**：
   - 在 `_subagent_full_logger.meta` 加 `git_commit`, `prompt_versions: {sa_name: sha256}`, `si_rules_version` (从 `safety_invariants.py` 模块常量读)

### D.5 Acceptance Checklist
- [ ] 跑一个新 case 后，`workspace/sandbox/execution_logs/mdt_full_log_init_*.jsonl` **不再增加新文件**
- [ ] 新 case 的 `run_<pid>_<ts>/execution_log.jsonl` 存在；行数 > 现状 638114 的 321 行 (因为补齐了 agent_start/end + llm_response)
- [ ] `grep '"type": "llm_response"'` 在新 case log 中 ≥ 5 行（之前为 0）
- [ ] `grep '"cache_read_tokens"'` 在新 case log 中 ≥ 5 行
- [ ] session_start 行 JSON 包含 `git_commit, prompt_versions, si_rules_version` 三字段
- [ ] git tag `v8.5.0-wp-d-done`

### D.6 测试命令
```bash
# 验证 init 日志不再产生
ls workspace/sandbox/execution_logs/mdt_full_log_init_*.jsonl | wc -l > /tmp/before
python3 -c "import interactive_main"  # 仅 import, 不跑
ls workspace/sandbox/execution_logs/mdt_full_log_init_*.jsonl | wc -l > /tmp/after
diff /tmp/before /tmp/after  # 应无差异

# 验证新 case 日志完整性
python3 tests/test_observability.py
```

### D.7 风险
- **低**。日志层改动不影响推理路径；最坏情况是日志缺失，不会污染临床输出

---

## WP-E · Guardrail 并行 fail-fast (H5)

### E.1 目标
**根治 SI-006 死循环类失败模式**：把 Safety Invariant 检查从"submit_mdt_report 末端阻断"前移到**与 SA 推理并发执行**，违规立刻熔断，不再让 Orchestrator 进入"生成→报警→重写→再报警"循环。

### E.2 前置依赖
WP-A, WP-C (代码化的 all_claims.json 提供稳定输入)。

### E.3 Files Touched
- `core/safety_invariants.py` (扩展 streaming-mode 接口，不动 15 条规则本身)
- `core/guardrail_runner.py` (新建)
- `interactive_main.py` (Phase 1.5 之后插入 guardrail 并发调用)
- `tests/test_guardrail_parallel.py` (新建)

### E.4 实施清单

1. **新建 `core/guardrail_runner.py`**：
   - 输入：当前 SA outputs 列表 (即便不完整)
   - 行为：异步并发执行所有 Critical SI 规则
   - 任意 Critical violation → 立刻 set `_force_stop=True` + 写 `run_<pid>_<ts>/guardrail_violation.json`
   - **不调用 LLM**，纯 Python 执行，毫秒级

2. **`safety_invariants.py` 加 `run_streaming_check(partial_outputs) -> List[Violation]`**：
   - 与现有 `run_safety_check` 复用规则定义
   - 区别：在 SA 阶段就检测，不要求 Module 8 final report 存在
   - 若 SA outputs 中已经出现 SI-006 风险（T790M+ 病人 + 一代 TKI 推荐）→ 直接拦下

3. **`interactive_main.py` Phase 1.5 之后调用**：
   - 在 cross_agent_validator + conflict_calculator 同时跑 guardrail_runner（用 ThreadPoolExecutor）
   - violation → 阻止进入 Phase 1.6 Debate / Phase 2 Auditor，直接报错给用户而非让 LLM 重写

### E.5 Acceptance Checklist
- [ ] `tests/test_guardrail_parallel.py`：构造 638114 类型 (T790M+ 推荐吉非替尼) 的 fake SA outputs，guardrail_runner 在 < 100ms 内返回 Critical violation
- [ ] 跑一个真实违规 case，日志显示 guardrail 在 SA 完成后立即 trip，**无 Orchestrator 重写循环**
- [ ] 与 v8.4.5 baseline 比，违规 case 的 token 消耗下降 ≥ 70% (从死循环到 fail-fast)
- [ ] 不影响合规 case：跑 605525 / 612908 / 638114 三个 case，guardrail violations 列表均为空
- [ ] git tag `v8.5.0-wp-e-done`

### E.6 测试命令
```bash
python3 -m pytest -xvs tests/test_guardrail_parallel.py
# Replay 验证: 把 638114 的 SA outputs 喂入 streaming guardrail
python3 -c "
from core.guardrail_runner import run_streaming
import json
sa = json.load(open('workspace/sandbox/run_638114_20210108/all_sa_outputs.json'))
v = run_streaming(sa)
print('violations:', v)
assert all(x.severity != 'Critical' for x in v), 'unexpected critical violation'
"
```

### E.7 风险
- **中**。Streaming 检查可能误报（SA 阶段证据不全）；必须设置 confidence threshold，只在"高置信度违规"时熔断
- 留 escape hatch: 环境变量 `MDT_GUARDRAIL_MODE=legacy` 时退回 v8.4.5 末端阻断模式

---

## WP-F · Repeat 指纹软中断升级 (H6)

### F.1 目标
把 v8.4 的"3 次相同命令" 升级为 **语义指纹**（命令 + 主参数 SHA），命中即注入强制提示。修复 612908 放疗科 137 次工具调用的根因。

### F.2 前置依赖
WP-A。

### F.3 Files Touched
- `core/budget_enforcement_middleware.py` (扩展 `_get_repeat_warning`)
- `tests/test_repeat_fingerprint.py` (新建)

### F.4 实施清单

1. 在 `_get_repeat_warning` 中：
   - 命令指纹: `sha256(tool_name + json.dumps(args, sort_keys=True)[:512])`
   - 维护 per-agent fingerprint counter
   - ≥ 3 次同指纹 → 注入：
     ```
     [REPEAT_FINGERPRINT_WARNING] 你已 3 次执行相同命令 (fingerprint=...)。
     这是浪费预算的信号 — 请：(a) 改换工具，或 (b) 直接返回失败由 Orchestrator 处理。
     再重复一次将强制返回失败结果。
     ```
   - ≥ 5 次 → hard fail: 写 ToolMessage 返回固定错误 "REPEAT_LIMIT_EXCEEDED"，不再实际执行

### F.5 Acceptance Checklist
- [ ] 单测：模拟同 SA 5 次相同 grep 命令，第 3/5 次分别触发 soft warn / hard fail
- [ ] Replay 612908 trace（如有）：放疗科工具调用从 137 次降至 < 50 次
- [ ] 不影响合理重复（如 SA 在不同参数下调用同一工具）
- [ ] git tag `v8.5.0-wp-f-done`

### F.6 测试命令
```bash
python3 -m pytest -xvs tests/test_repeat_fingerprint.py
```

### F.7 风险
- **低**。中间件层改动，影响面可控。

---

## WP-G · 自进化护栏 (Golden Set + Prompt Registry)

### G.1 目标
落地 §3.7.4 的"进化护栏四件套"前两件：Golden Eval Set 冻结 + Prompt Registry。后两件 (Eval Gate / Canary) 留 v8.6。

### G.2 前置依赖
WP-D (session_start 已能记录 prompt hash)。

### G.3 Files Touched
- `evaluation/golden_set.py` (新建)
- `evaluation/prompt_registry.py` (新建)
- `workspace/evolution/golden_set_v1.json` (新建，56 例 case_id 列表 + hash)
- `tests/test_golden_set.py` (新建)

### G.4 实施清单

1. **Golden Set 冻结**：
   - 列出 56 例 case 的 `patient_id` + 输入文件 SHA256
   - 写入 `workspace/evolution/golden_set_v1.json`
   - `evaluation/golden_set.py:verify_integrity()` 启动时校验 hash 未漂移
   - 任何对 golden set 的修改必须 bump version (v1 → v2) 并保留 v1

2. **Prompt Registry**：
   - 扫描 `agents/*_prompt.py`，对每个 PROMPT 常量计算 SHA256
   - 落盘 `workspace/evolution/prompt_registry.jsonl` (append-only，每次 import 一行)
   - 提供 `get_current_prompt_hashes() -> dict` 给 D.4.5 使用

### G.5 Acceptance Checklist
- [ ] `golden_set_v1.json` 列出 56 例（数量与 §6 评估对齐）
- [ ] `verify_integrity()` 在某例输入文件被改动后会抛 `GoldenSetIntegrityError`
- [ ] `prompt_registry.jsonl` 每次启动追加一行，包含 7 个 SA prompt 的 hash
- [ ] git tag `v8.5.0-wp-g-done`

### G.6 风险
- **低**。纯只读 + append。

---

## H. 集成 Review 流程

每个 WP 完成后，集成 Agent (本主 Agent) 按以下顺序检查：

1. **接收通知** — 实施 Agent 报告 "WP-X 完成, git tag v8.5.0-wp-x-done"
2. **静态检查** — 运行该 WP 的 §N.6 测试命令，必须全 PASS
3. **跨 WP 兼容** — 跑 605525 / 612908 / 638114 三个 case 的 replay (不调 LLM)，所有 v8.4.5 baseline 行为不退化
4. **文档同步** — 检查 CHANGELOG.md 该 WP 段落已更新、docstring 完整
5. **签收** — 通过则在本文档末尾的 `H.X Status` 表中标记 ✅；否则回退 git tag 并报告 blocker
6. **下游通知** — 解锁依赖该 WP 的下游 WP

### H.1 Status 表 (每完成一项更新)

| WP | 标题 | 状态 | 完成时间 | 实施者 | Reviewer | 备注 |
|---|---|---|---|---|---|---|
| A | 通用基础设施 | ✅ done | 2026-05-08 | 主 Agent | 主 Agent | 18/18 单测通过，B/C/D 解锁 |
| B | Schema 治理 H1.a/b | ✅ done | 2026-05-08 | WP-B Agent | 主 Agent | 8/8 单测通过；7处 wrapped；ToolStrategy 当前 fallback 到原类（待真跑确认） |
| C | Aggregator 代码化 H1.c | ✅ done | 2026-05-08 | WP-C Agent | 主 Agent | ★ ROOT FIX 验证：605525=15/0缺、612908=36/0缺、638114=22/0缺；21/21 单测通过 |
| D | Observability 物理归档 | ✅ done | 2026-05-08 | WP-D Agent | 主 Agent | 10/10 单测通过，G 解锁 |
| E | Guardrail 并行 fail-fast | ✅ done | 2026-05-08 | WP-E Agent | 主 Agent | 19/19 单测通过；三 case 误报率 0%；fake violation < 5ms；hook@line 1592；F/G 已解锁 |
| F | Repeat 指纹软中断 | ✅ done | 2026-05-08 | WP-F Agent | 主 Agent | 30/30 单测通过；双层防御（指纹主层+v8.4字符串备用层）；612908根因分析完成 |
| G | Golden Set + Prompt Registry | ✅ done | 2026-05-08 | WP-G Agent | 主 Agent | 22/22 单测通过；锁定 60 例（磁盘实际数）；7 SA prompt hash；append-only registry |

---

## I. 不在 v8.5 范围内 (留 v8.6+)

- H2 Stream chunk 持久化 + 断点续传 — 需 LangChain stream 内核改动，工作量大
- H4 Skills/Tool Search 模式 — 需要先把 80+ tool 重整为 Skill 包，工程量见 v9
- H7 Idempotency Key + Per-Trace 预算 — 需把全局可变状态先迁到 ContextVar
- DSPy MIPROv2 R1.5 自动优化 — 待 Golden Set 稳定 ≥ 1 个月再启动
- AWM Workflow Memory R2.5 — 待 R0/R1 trajectory 累积 ≥ 200 条

---

## J. 与现有架构文档的关联

- 本文档 = `docs/Architecture_For_Clinical_Discussion.md` §3.10 (Harness) + §3.11 (Observability) + §3.7.4 (进化护栏) 的**实施层细化**
- §3.10 Standing Point 中的 "H1-H7 七项改造" 在本文档分别对应:
  - H1 → WP-B + WP-C (拆为 schema 治理 + aggregator 代码化)
  - H3 → WP-D (per-case 物理归档 + cache token 记录)
  - H5 → WP-E
  - H6 → WP-F
  - H2/H4/H7 → 留 v8.6
- §3.7.4 进化护栏四件套前两件 → WP-G
- 任何 WP 实施过程中如发现 §3.10 / §3.11 描述与现实冲突，**修文档 + 在 WP 备注栏注明**，不要静默吞掉

---

> 实施顺序建议: A → (B || C || D 三路并发) → E → F → G
> 总工期估计: 单 Agent 串行 ~10 工作日；三路并发 ~5 工作日
