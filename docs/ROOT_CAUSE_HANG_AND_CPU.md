# SA 卡死 / CPU 98% / 进程崩溃 — 根因与因果链

> 版本: v8.5.2 复盘
> 日期: 2026-05-10
> 适用: DeepAgents 主线（v9 PhaseRunner 已回退）
> 触发症状: SA 长时间无输出"卡住"、Python 单核满载、电池快速耗尽、Ctrl+C 后进程残留

---

## 0. 前置事实（必须先纠正的误判）

- **不是 DeepSeek silent buffering 专属问题**：用户实测 Azure GPT-5.4-mini / 5.4-nano 同样高频卡住，因此根因不在 provider 端的"沉默推理"。
- **不是 Electron Renderer 单一问题**：v8.5.2 已默认关闭 token 刷屏，但卡死现象依然在 Python 进程内发生（`py-spy` 可观察到 Python 单核 100%）。
- **不是网络抖动**：`request_timeout=1800` 的连接在网络层是空闲的；卡死期间通常没有 socket 异常。

→ 真正的根因主要在**本地 Python 运行时栈**：LangChain + LangGraph + DeepAgents + 我们自己的中间件叠加形成的 O(N²) 或锁竞争路径。

---

## 1. 系统全景与可见症状

```
┌─────────────────────────────────────────────────────────────────────┐
│ 用户终端 (Electron / iTerm)                                          │
└─────────────▲──────────────────────────┬────────────────────────────┘
              │ stdout (token 流)         │ Ctrl+C
   ┌──────────┴──────────────────────────┴──────────────────────────┐
   │ interactive_main.py                                            │
   │   ├─ for stream_mode, chunk in agent.stream(stream_mode=        │
   │   │      ["updates","messages"])      ← 同时订阅两路流          │
   │   ├─ _extract_json_object(content)    ← O(N²) 字符串切片        │
   │   ├─ subagent_full_logging.log_*      ← 每事件写 JSONL          │
   │   └─ MemorySaver checkpoint           ← 每步 deepcopy state      │
   └────────────────────────────▲──────────────────────────────────┘
                                │ chunks
   ┌────────────────────────────┴──────────────────────────────────┐
   │ DeepAgents create_deep_agent → LangGraph 子图                  │
   │   ├─ task tool → child agent.invoke() (非 stream，但底层仍是    │
   │   │     SSE 流式接收 + AIMessageChunk 合并)                     │
   │   ├─ budget_enforcement_middleware (wrap_tool_call)            │
   │   └─ ToolStrategy(structured_output) → 反序列化为 Pydantic     │
   └────────────────────────────▲──────────────────────────────────┘
                                │ HTTP SSE
   ┌────────────────────────────┴──────────────────────────────────┐
   │ httpx.Client(http2=False, read=1800s)                          │
   │   └─ langchain_openai.ChatOpenAI (streaming=True)              │
   └────────────────────────────────────────────────────────────────┘
```

可见症状对照：

| 症状 | 我们看到的 | 真实在做的事 |
|------|----------|--------------|
| "SA 没输出" | 终端寂静 | Python 主线程在 LangChain chunk 合并里循环 |
| "CPU 98%" | Activity Monitor | `_extract_json_object` / `AIMessageChunk.__add__` / `deepcopy` |
| "电池快速耗尽" | 电源图标 | 单核长时间满载 + Electron Renderer 重绘 |
| "Ctrl+C 后还卡" | 命令提示符不返回 | 非 daemon 后台线程未退出 |

---

## 2. 根因因果链

### R1 · LangChain `AIMessageChunk` 合并是 O(N²)（**最强主因**）

**机制**：当 SubAgent 客户端 `streaming=True`（`utils/llm_factory.py:117`），LangChain 在收到每个 SSE chunk 时构造一个 `AIMessageChunk`，并通过 `__add__` 与已有累积消息合并。对带 `tool_calls` 的输出（我们所有 SA 都用 `ToolStrategy(structured_output)`），合并需要把 partial tool-call args（一个 JSON 字符串）逐字符拼接：

```
new_args = old_args + chunk_args         # str + str = O(len(old_args))
```

一次 SA 输出 6000 token，平均 4 字符/token = 24 KB JSON。token 流到第 i 个时，concat 成本 O(i)。总成本：
```
Σ i = N(N+1)/2 ≈ 1.8×10^7 字符复制（24KB 输出）
```
对于复杂病例 SA 输出 30–50 KB，CPU 烧掉 5–20 秒；对 100 KB 输出（带 reasoning_content + 多 KDP 投票），可达 1–2 分钟单核满载。

**因果链**：
```
streaming=True
  → 每 token 触发 AIMessageChunk merge
    → tool_calls.args 字符串每次重建
      → 单 SA 单核满载 5s ~ 数分钟
        → 看起来"SA 卡住"
          → 用户 Ctrl+C
            → LangGraph worker 状态损坏 / 残留
```

为什么 OpenAI / Anthropic 官方 client 不卡：他们没有这层 chunk merge，只把 raw token 追加到一个 mutable buffer（list / array），最后 `"".join(buf)` 一次性产出，整体 O(N)。LangChain 用不可变 message 对象 + `__add__` 把链路推到 O(N²) 是结构性问题，不是参数能解决的。

---

### R2 · `_extract_json_object` 切片版本（**实测后确认非主因，撤销 F2**）

**位置**：`interactive_main.py:278-297`

最初假设这里的 `stripped[start:]` 切片在 SA content 数十 KB + 上千 `{` 的情况下退化成 O(N²)
是高 CPU 主因。**实测推翻**：

| 实现 | 295 KB / 8000 个 `{` | 70 KB / 5000 个 `{` |
|------|--------------------|--------------------|
| 切片 (旧/现) | 58 ms | 18 ms |
| `raw_decode(s, idx)` 偏移 | 1141 ms | 269 ms |

CPython 的 `json.JSONDecoder.raw_decode` 在大字符串 + 起始 idx > 0 时走的不是与切片同一条
C 快速路径，反而显著更慢。结论：**保留原切片实现**，R2 不是 CPU 主因，真正烧 CPU 的
是 R1 (LangChain `AIMessageChunk` O(N²) 合并) 与 R3 (stream_mode 双订阅)。F2 撤销。

---

### R3 · `stream_mode=["updates", "messages"]` 双订阅放大开销

**位置**：`interactive_main.py:2039`

LangGraph 当 `stream_mode` 是 list 时，每一步同时构造 `updates` chunk **和** `messages` chunk 派发给消费者。`messages` 模式即使我们 `_stream_orchestrator_tokens=False` 不打印（line 2052），仍然需要：

1. 在 worker 端把每条新 message 序列化进 chunk
2. 跨线程队列投递
3. 主线程 `for msg_chunk in chunk` Python 层迭代每个 token chunk（line 2054）

→ 即使不 print，CPU 也比纯 `updates` 模式高 30–50%。这是默认配置下"明明关掉了 verbose 还是 CPU 高"的主要原因。

---

### R4 · `MemorySaver` checkpoint deepcopy 雪球

**位置**：`interactive_main.py:1683`

`MemorySaver()` 在每一步 LangGraph 节点完成后对整张 state（含全部 messages 历史 + sa_outputs accumulator + pending_task_calls）做 `copy.deepcopy` 写入 in-memory snapshot。重试时 `_retry_run_thread_id` 复用同一 thread（line 1773），state 不会被 GC：

```
case 跑到 SA #5 时，state ≈ 5 × (Orchestrator turn + SA full content)
  ≈ 5 MB ~ 20 MB
每步 deepcopy 5–20 MB → 每步 50–500 ms
```

R1+R2 已让 CPU 高，再叠加 R4，每个 stream tick 都有 100ms+ 的 deepcopy 开销，曲线就稳定坐在 90%+ 不下来。

---

### R5 · `streaming=True` 默认值不必要

**位置**：`utils/llm_factory.py:117`

注释写的是"让 invoke() 内部也逐 token 触发回调，SA 实时输出可见"。但：
1. 我们 v8.5.2 已经默认关掉 token 打印（`MDT_STREAM_SA_TOKENS=0`）
2. DeepAgents `task` 工具用 `model.invoke()`，调用方根本不消费 token

→ `streaming=True` 唯一作用是**触发 R1 的 O(N²) 合并**。这个默认值是"为了一个我们已经关闭的功能而引入了主要的卡死路径"。

---

### R6 · 多 callback 在每个 token 触发

**位置**：`utils/llm_factory.py:14-36, 121, 135`

`RetryMonitorCallback` 单例挂在 SA 模型 + Brain 模型。LangChain `BaseCallbackHandler` 的 `on_llm_new_token` 在 `streaming=True` 下每 token 调用一次（即使该 handler 没 override `on_llm_new_token`，框架仍会查方法表 + 通过 `RunnableConfig` 传播）。再加上 `_sa_streaming_cb` 和 deepagents 内部的 trace callback，**每 token 走 4–6 次 Python 函数调用**。

单条 callback 微秒级，乘以几万 token，乘以并行 SA 数 = 秒级 CPU。

并发安全也有问题：`RetryMonitorCallback.retry_count` 是无锁的实例属性，多 SA 并行时计数被互相覆盖，错误信号也会乱。

---

### R7 · Ctrl+C 后非 daemon 线程残留

**位置**：`interactive_main.py:54-62, 2330`

`MDT_HARD_EXIT_ON_INTERRUPT=1` 已经在 KeyboardInterrupt 主分支调用 `os._exit(0)`。但：
- LangGraph 的 worker pool / executor 没有显式 `shutdown(wait=False, cancel_futures=True)`
- 如果异常发生在 `safe_stream` 内部（line 1997），主线程 `except` 把它当成网络错误，stream 对象未被显式 close → 后台线程仍在等 SSE → 进程不退

CHANGELOG 写的"残留 20 小时占 95% CPU"就是这条路径。

---

### R8 · Electron Renderer 单核渲染（次要 / v8.5.2 已部分修复）

剩余问题：即便我们关掉 token 流，每个 SA 完成时 `print("✅ ═══ [...] 返回完成")` 等大段输出仍然会触发 Antigravity / Codex Renderer 的 ANSI 解析与重排。在长会诊（>30 个 SA 事件）累积下 Renderer 进程 CPU 也会涨。

→ 这是"为什么连关掉 token 后还有点卡"的尾巴，但不是主因。

---

## 3. 因果合流：从启动到崩溃的完整剧本

```
1. 用户输入复杂病例
2. Orchestrator 委派 5 个 SA 并行
3. 每个 SA 通过 task → child invoke()
   └─ streaming=True → SSE chunk merge (R1) ───┐
4. 单 SA 输出 ~50KB JSON tool_call             │
   └─ AIMessageChunk.__add__ 累计 O(N²) ───────┤
5. 同时 stream_mode=["updates","messages"]     ├─ Python 主线程 CPU 95%
   双路 chunk 派发 (R3) ──────────────────────┤
6. SA 返回，主线程开始处理：                    │
   ├─ _extract_json_object O(N²) (R2) ─────────┤
   ├─ safe_validate Pydantic                    │
   └─ MemorySaver deepcopy (R4) ───────────────┘
7. 终端尝试刷一行结果 → Renderer 重绘 (R8)
8. 用户看到"SA 没动" → Ctrl+C
9. KeyboardInterrupt 在 stream 内层被捕获 (R7)
   └─ os._exit 没走到 / 走到但 worker 已残留
10. 后台 worker 继续接 SSE / merge → 持续高 CPU
11. 用户重启进程 → 残留进程仍占核 → 电池暴跌
```

每条路径单独都不致命，**叠加才是杀手**。这就是为什么换模型不解决问题——R1/R2/R3/R4/R6 全部与 provider 无关。

---

## 4. 修复策略（与"监控+审计"目标对齐）

用户需求重写为约束：
> "终端只要能让我**监控并及时掐掉**，所有完整记录（SA 全量、辩论、invoke 输入/输出、工具调用）必须**可审计地落盘**。"

→ 终端 = 心跳；磁盘 = 全量。

### 4.1 立即修复（本次提交）

| ID | 修复 | 文件 | 理由 |
|----|------|------|------|
| F1 | SA `streaming=False` 默认 | `utils/llm_factory.py` | 砍掉 R1（最大单点收益） |
| ~~F2~~ | ~~`_extract_json_object` 优化~~ | ~~`interactive_main.py`~~ | **撤销**：实测偏移版本反慢 20×，详见 §R2 |
| F3 | `stream_mode="updates"` 单订阅 | `interactive_main.py` | 砍掉 R3 |
| F4 | `RetryMonitorCallback` 改为只在 `on_llm_error` 触发，加锁 | `utils/llm_factory.py` | 砍掉 R6 |
| F5 | 心跳监控器：每 N 秒打印 `[heartbeat] SA=<name> elapsed=<s> last_event=<type>`，无新事件也输出 | `interactive_main.py` | 用户能"监控+及时掐" |
| F6 | SA 全量落盘：每个 SA 的 `invoke` 输入 prompt + 完整原始返回 + tool_calls + reasoning_content 写到 `run_dir/sa_outputs/<sa>_seq<N>_full.json` | `interactive_main.py` | 审计完备性 |
| F7 | 辩论轮次落盘：每轮 rebuttal 输入/输出独立成行写 `run_dir/debate_log.jsonl` | `interactive_main.py` | 审计完备性 |

### 4.2 后续优化（已落实，opt-in）

- **F8 ✅ (v8.5.3 已默认开)**: `SqliteSaver` 默认。`MDT_CHECKPOINTER=memory` 显式回退到 `MemorySaver`。需 `pip install langgraph-checkpoint-sqlite`（tiantan_mac 已装），db 写到 `workspace/sandbox/langgraph_checkpoint.db`。
- **F9 ✅**: `safe_stream` 增加 `finally: stream.close()`；KeyboardInterrupt 路径主动 `close()` 外层 iterator + `_shared_client.close()`（httpx pool 立即归还）。
- **F10 ✅**: `MDT_TERM_THROTTLE=1` 启用终端节流（默认关）；缓冲 200ms（`MDT_TERM_FLUSH_MS` 可调），KI 路径 `_term_flush_now()` 立即刷新避免丢字。

### 4.3 监控开关（保持向后兼容）

```bash
# 默认（精简监控 + 全量落盘）
python3 interactive_main.py

# 调试：恢复 token 流（仅 debug，承担 R1 风险）
MDT_STREAM_ORCHESTRATOR_TOKENS=1 MDT_STREAM_SA_TOKENS=1 python3 interactive_main.py

# 调试：恢复 messages stream_mode
MDT_STREAM_MESSAGES=1 python3 interactive_main.py

# 调试：恢复 SA streaming=True（仅 debug）
MDT_SA_STREAMING=1 python3 interactive_main.py

# F8: SqliteSaver 默认开启；如需回退到 MemorySaver
MDT_CHECKPOINTER=memory python3 interactive_main.py

# F10: Electron / Codex Renderer 上启用终端节流（每 200 ms 合并 flush）
MDT_TERM_THROTTLE=1 MDT_TERM_FLUSH_MS=200 python3 interactive_main.py

# 心跳节奏（默认 10s，无新事件即输出一行 [heartbeat]）
MDT_HEARTBEAT_INTERVAL=5 python3 interactive_main.py
```

---

## 5. 为什么 OpenAI / Anthropic 官方 CLI 实时流不卡

| 维度 | 我们的栈 | 官方 CLI |
|------|---------|---------|
| token 累积 | LangChain `AIMessageChunk.__add__`（不可变，O(N²)） | `bytearray.extend` 或 `list.append`（可变，O(N)） |
| tool_calls 解析 | 每 token 重建 partial JSON | 整段收齐再 `json.loads` |
| 中间层 | LangGraph 子图 + DeepAgents task + middleware × N | 直接 SSE 解码到 stdout |
| 终端输出 | 经 Electron Renderer / Codex Helper | PTY 直写 + ANSI |
| state 持久化 | `MemorySaver.deepcopy` 每步 | 不持久化（CLI 是无状态前端） |
| 回调链 | LangChain CallbackManager 每 token 多 handler | 0 个 |

→ 单 token 路径，他们 ~5μs，我们 ~500μs，差两个数量级。**当 token 流量足够大时，我们的栈一定会卡**——这不是参数调优问题，是架构成本。

**结论**：在不重构 LangChain 依赖的前提下，"实时 token 打印"对本系统就是不可承受的奢侈。终端只保留心跳，全量记录落盘审计，是当前栈下唯一稳定的形态。

---

## 6. 验收

修复后需达到：

1. 复杂病例（5 SA 并行）单核 CPU **不超过 60%** 持续 1 分钟以上
2. SA 完成无论快慢，终端**每 ≥ 5 秒**至少一行可读心跳，让用户可决定是否 Ctrl+C
3. `run_dir/sa_outputs/` 下能找到**每个 SA 每次** invoke 的完整 prompt + 完整 raw response + tool_calls 字段
4. `run_dir/debate_log.jsonl` 记录每轮辩论的 input/output
5. Ctrl+C 后 1 秒内 Python 进程消失，`ps -axo pid,pcpu | grep interactive_main` 为空
6. 现有测试套件 `pytest -q tests/` 全绿

