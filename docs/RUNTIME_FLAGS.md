# 运行时环境变量速查（v8.5.3）

> 来源: `docs/ROOT_CAUSE_HANG_AND_CPU.md` 修复 F1–F10
> 用途: 不动代码、用环境变量切换默认行为，便于现场实测与调试
> 默认运行 = 精简终端监控 + SqliteSaver 持久 checkpoint + 全量 JSONL/raw 落盘

---

## TL;DR — 现场最常用三套配置

```bash
# ① 默认（推荐，绝大部分场景）
python3 interactive_main.py

# ② 复杂病例 + Renderer 卡（Antigravity / Codex 终端）
MDT_TERM_THROTTLE=1 python3 interactive_main.py

# ③ 排查"SA 卡住"现场，加快心跳并允许 token 流
MDT_HEARTBEAT_INTERVAL=5 \
MDT_STREAM_ORCHESTRATOR_TOKENS=1 \
MDT_STREAM_SA_TOKENS=1 \
python3 interactive_main.py
```

---

## 1. CPU / 卡死治理（F1 / F3 / F8）

### `MDT_SA_STREAMING`
- **默认**: `0`（关）
- **作用**: 控制 SubAgent 客户端 `streaming` 参数。`1` 时 SA 走 SSE 流式；`0` 时整段返回。
- **为什么默认关**: LangChain `AIMessageChunk` 对带 `tool_calls` 的结构化输出做不可变字符串拼接，单 SA 50 KB 输出可烧 5–20 秒单核 CPU（R1）。
- **何时开**: 调试 SA 是否卡在 LLM 调用还是后处理时打开，能看到 token 滴出。会牺牲性能。

### `MDT_STREAM_MESSAGES`
- **默认**: `0`（关）
- **作用**: 控制 LangGraph `agent.stream(stream_mode=...)` 是否同时订阅 `messages` 模式。
- **为什么默认关**: 双订阅放大跨线程派发，即使不打印也吃 30–50% CPU（R3）。
- **何时开**: 与 `MDT_STREAM_ORCHESTRATOR_TOKENS=1` 配合时自动开；否则只在你需要消费 token 级 chunk 时开。

### `MDT_STREAM_ORCHESTRATOR_TOKENS`
- **默认**: `0`（关）
- **作用**: Orchestrator 在终端逐 token 打印推理。
- **何时开**: 看 Orchestrator 当前在想什么、是否陷入循环。**注意**: 自动把 `MDT_STREAM_MESSAGES` 也激活，CPU 上升明显。

### `MDT_STREAM_SA_TOKENS`
- **默认**: `0`（关）
- **作用**: SubAgent 在终端逐 token 打印（通过 model-level callback）。
- **何时开**: 怀疑某个 SA 卡住、想看它输出到哪一步。多 SA 并行时 token 会按"最后启动 SA"标错来源——只在串行调试时使用。

### `MDT_CHECKPOINTER`
- **默认**: `sqlite`（v8.5.3 改为默认）
- **可选**: `sqlite` / `memory`
- **作用**: LangGraph state checkpoint 后端。
- **`sqlite` (默认)**: 增量写 `workspace/sandbox/langgraph_checkpoint.db`，state 大不再 deepcopy 整张，支持断点恢复。
- **`memory`**: `MemorySaver()`，每步 deepcopy 整张 state（R4），仅用于 sqlite 包缺失或排查 sqlite 自身问题时回退。
- **依赖**: `pip install langgraph-checkpoint-sqlite`（缺包会自动 fallback 并打印警告）。

---

## 2. 监控 / 可观测性（F5 / F6 / F7）

### `MDT_HEARTBEAT_INTERVAL`
- **默认**: `10`（秒）
- **作用**: 心跳 watchdog 每 N 秒检查一次"上一次事件距今多久"，超过阈值就在终端打印一行 `[heartbeat] active=<sa> idle=<s> last=<event>`。
- **何时调小**: 想更快感知"卡住"，调到 `5` 甚至 `3`。
- **何时调大**: 终端太吵，调到 `30` 或 `60`。
- **不会影响审计**: 心跳只输出到终端，不写日志。完整事件流仍在 `run_dir/execution_log.jsonl`。

### 落盘审计（无开关，默认始终开启）
- 每个 SA 返回都会写：
  - `run_dir/sa_outputs/<sa>_seq<N>.json` — schema 验证后的结构化输出
  - `run_dir/sa_outputs/<sa>_seq<N>_raw.json` — **完整原始返回**（含 `raw_content` / `parsed_sa_data` / `reasoning_content` / `usage` / `tool_calls_count` / `elapsed_s` / `schema_warnings` / `is_debate_round`）
- `seq>1` 视为辩论轮次，自动追加索引到 `run_dir/debate_log.jsonl`
- 全量执行流: `run_dir/execution_log.jsonl`（含 LLM response / tool_call / agent_start / agent_end / error）
- 跨 case 索引: `workspace/sandbox/execution_logs/cross_case_manifest.jsonl`

---

## 3. 终端输出（F10 + 旧）

### `MDT_TERM_THROTTLE`
- **默认**: `0`（关）
- **作用**: 终端节流 — 把所有 `term_print()` 缓冲后批量 flush，降低 Electron Renderer 的 ANSI 解析 + 文本回流频率（R8）。
- **何时开**: Antigravity / Codex / VS Code 等基于 Electron 的终端，长会诊后明显发烫，Activity Monitor 看到 Renderer 进程 30%+ CPU。普通 iTerm / Terminal.app 不需要。
- **代价**: 输出最多延迟 200 ms 显示；Ctrl+C 路径已走 `_term_flush_now()` 立即清空，不会丢字。

### `MDT_TERM_FLUSH_MS`
- **默认**: `200`（毫秒）
- **作用**: 节流批量 flush 间隔。
- **配套**: 仅在 `MDT_TERM_THROTTLE=1` 下生效。
- **取值范围**: 50 ms 起（再低没意义）。建议 200–500 ms。

### `MDT_CONSOLE_VERBOSE`
- **默认**: `0`（关）
- **作用**: 在终端打印每一次工具调用 + 工具返回预览。
- **何时开**: 一次性看完整工具调用链，不希望去翻 JSONL。代价是输出大量行，对 Electron Renderer 是负担。
- **审计不依赖此开关**: 工具调用始终写 `run_dir/execution_log.jsonl`，关掉只是终端不打印。

---

## 4. 进程生命周期（F9 + 旧）

### `MDT_HARD_EXIT_ON_INTERRUPT`
- **默认**: `1`（开）
- **作用**: Ctrl+C 后调用 `os._exit()` 直接结束 Python 进程边界，不让 LangGraph worker / httpx pool 残留。
- **配合 F9**: KI 路径会先 `_stream_iter.close()` + `_shared_client.close()` 优雅释放，再硬退；双保险。
- **何时关**: 几乎不需要。只有想观察 KeyboardInterrupt 后系统是否能"自然"退出（用于排查 worker 残留 bug）才设 `0`。

---

## 5. 安全 / 业务规则（仅速查，不在 v8.5.3 修改范围）

### `MDT_GUARDRAIL_MODE`
- **默认**: `streaming`（每个 SA 返回后跑 Phase 1.5 streaming guardrail）
- **可选**: `streaming` / `legacy`
- **`legacy`**: 退回 v8.4.5 的"末端阻断"行为，不在 SA 级熔断。
- **何时用 legacy**: 仅 A/B 对比或调试 guardrail 误报时。

### `MDT_REPEAT_FP_DISABLE`
- **默认**: 未设（开启指纹检测）
- **作用**: 设为 `1` 时跳过 v8.5 WP-F 语义指纹重复检测，回退 v8.4 字符串匹配。
- **何时用**: 仅当指纹误判某合法 SA 重试为死循环时。

### `MDT_LOG_LEGACY`
- **默认**: `0`
- **作用**: 设为 `1` 时退回 v8.4.5 全局 `execution_logs/` 日志路径与字段格式。
- **何时用**: 兼容旧 case 复盘脚本时。

### `MDT_AGGREGATOR_MODE`
- **默认**: 未设（强制走代码化 aggregator）
- **作用**: `legacy` 时让 Orchestrator 自行合并 SA 输出（v8.5 之前的不稳定路径）。
- **何时用**: A/B 验证 WP-C 改进。

---

## 6. 配置组合速查

| 场景 | 命令 |
|------|------|
| 日常生产 | `python3 interactive_main.py` |
| Electron 终端发烫 | `MDT_TERM_THROTTLE=1 python3 interactive_main.py` |
| 排查 SA 卡住 | `MDT_HEARTBEAT_INTERVAL=3 MDT_STREAM_SA_TOKENS=1 python3 interactive_main.py` |
| 完整 token 监控 | `MDT_STREAM_ORCHESTRATOR_TOKENS=1 MDT_STREAM_SA_TOKENS=1 MDT_CONSOLE_VERBOSE=1 python3 interactive_main.py` |
| Sqlite 故障回退 | `MDT_CHECKPOINTER=memory python3 interactive_main.py` |
| 旧日志格式兼容 | `MDT_LOG_LEGACY=1 python3 interactive_main.py` |
| Guardrail A/B | `MDT_GUARDRAIL_MODE=legacy python3 interactive_main.py` |

---

## 7. 看哪里看什么

| 想看什么 | 去哪里 |
|---------|-------|
| SA 当前活动 | 终端心跳 `[heartbeat]` |
| 某 SA 完整原始返回 | `run_dir/sa_outputs/<sa>_seq<N>_raw.json` 字段 `raw_content` |
| SA schema 验证后版本 | `run_dir/sa_outputs/<sa>_seq<N>.json` |
| 辩论轮次清单 | `run_dir/debate_log.jsonl` |
| 工具调用全量链 | `run_dir/execution_log.jsonl` filter `type=tool_call` |
| LLM 完整响应 + cache token 用量 | `run_dir/execution_log.jsonl` filter `type=llm_response` |
| 错误堆栈 | `run_dir/execution_log.jsonl` filter `type=error` |
| 跨 case 哪个 case 在哪 | `workspace/sandbox/execution_logs/cross_case_manifest.jsonl` |
| Sqlite checkpoint | `workspace/sandbox/langgraph_checkpoint.db`（用 `sqlite3` CLI 查 `checkpoints` 表） |

---

## 8. 出问题时的诊断步骤

1. **现象**: SA 卡住超过 30 秒
   ```bash
   ps -axo pid,pcpu,command | grep interactive_main   # 确认 Python 进程是否在 90%+
   py-spy dump --pid <pid>                            # 看 Python 栈在哪
   ```
   - 栈在 `AIMessageChunk.__add__` → R1，确认 `MDT_SA_STREAMING=0`
   - 栈在 `copy.deepcopy` / `MemorySaver` → R4，确认 `MDT_CHECKPOINTER=sqlite`
   - 栈在网络 read → 不是 CPU 问题，是 LLM 或网络真的慢

2. **现象**: Ctrl+C 后命令提示符不返回
   ```bash
   ps -axo pid,pcpu,etime,command | grep interactive_main
   ```
   如果还有进程，说明 F9 没生效或 daemon 设置异常。`kill -9 <pid>` 兜底。

3. **现象**: Electron Renderer 高 CPU
   - 启用 `MDT_TERM_THROTTLE=1`
   - 重载 IDE/Codex 窗口
   - 关掉所有 token 流环境变量

4. **现象**: 想复现旧 case
   - 不要复用 `langgraph_checkpoint.db`，删掉它（`rm workspace/sandbox/langgraph_checkpoint.db`）后重跑
   - 旧的 sa_outputs 文件位于对应 `run_dir/sa_outputs/` 目录里
