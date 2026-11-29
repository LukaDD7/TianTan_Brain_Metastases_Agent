# V10 Minimal MDT

本目录严格遵循根目录 `TTBM_V10_MINIMAL_REBUILD_CONTRACT.md`。当前仅完成 M0。

- 保持 `load → prepare → retrieve → synthesize → review → [optional revise + re-review once] → finalize` 顺序链路，不引入 LangGraph、消息历史、专科返源、仲裁、Gate 或跨运行恢复。
- 临床数据对象集中在 `models.py`，均 `extra=forbid`；P/F/E/A ID 与证据 hash 只由 Python 分配。
- 模型真实请求、结构重试、工具调用、输入 tokens 和 wall time 必须受统一预算约束。
- reviewer 只输出 findings，不输出综合分。review unavailable 或未解决 critical/major 时，默认公开版必须移除治疗指令；内部草稿不得冒充医生版。
- `render.py` 只渲染最终 `Report`，不得新增临床内容。
- M0 的 `fakes.py` 是工程测试替身，不是临床模型。真实 provider/检索、真实病例和医生审阅不得在 M0 中提前标记完成。
- 修改后运行 `PYTHONPATH=. python -m pytest -q mdt_v10/tests`，并按根协议完成独立对抗式审计。
