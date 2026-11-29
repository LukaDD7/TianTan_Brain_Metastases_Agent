# V10 Minimal MDT

本目录严格遵循根目录 `TTBM_V10_MINIMAL_REBUILD_CONTRACT.md`。M0 为显式 synthetic 测试模式；M1 提供 Boyue 实际接口、本地指南与可选外部检索。真实 smoke 结果以实施回执为准，M2/M3 尚未验收。

- 保持 `load → prepare → retrieve → synthesize → review → [optional revise + re-review once] → finalize` 顺序链路，不引入 LangGraph、消息历史、专科返源、仲裁、Gate 或跨运行恢复。
- 临床数据对象集中在 `models.py`，均 `extra=forbid`；P/F/E/A ID 与证据 hash 只由 Python 分配。
- 模型真实请求、结构重试、工具调用、输入 tokens 和 wall time 必须受统一预算约束。
- reviewer 只输出 findings，不输出综合分。review unavailable 或未解决 critical/major 时，默认公开版必须移除治疗指令；内部草稿不得冒充医生版。
- `render.py` 确定性渲染默认 `Report` 或选定草稿的本地科研评价视图，不得新增临床内容。`draft_review.html` 不改变默认发布与退出码，始终未获临床批准。
- M0 的 `fakes.py` 是工程测试替身，不是临床模型。CLI 只有 --test-mode 才使用 fake；实际接口失败不能回退到 fake。
- 修改后运行 `PYTHONPATH=. python -m pytest -q mdt_v10/tests`，并按根协议完成独立对抗式审计。

- M1 修订澄清：真实 reviewer 的缺证据 finding 不阻止一次撤回/纠错修订；确定性来源损坏或审核结构无效仍阻断。只重审一次，仍有重大问题就受限。
- M1 收敛：每题基础指南后先执行计划内专项，再以余量补读；结构化引用字段是唯一权威，表示差异单列 minor，不自动补挂证据。按用户本轮要求只做 A–C 针对性回归和有限独立复核，固定配置真实复验一次，保留未解决医学 findings。
