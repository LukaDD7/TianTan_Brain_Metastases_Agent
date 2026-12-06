# V10.1 最小可靠性修复验证

**REQUIRES CLINICAL REVIEW**

本轮基线为 `5d787042`，验证覆盖真实病例定点复验、同稿发布复演和本地合成回归。

## Boyue 模型探测

在本地配置的认证下，`GET /models` 返回 HTTP 200，共 60 个模型 ID。DeepSeek 条目为 `deepseek-v4-flash-0731`、`deepseek-v4-pro`、`deepseek-v4-pro-0813`、`deepseek-v4.1-flash` 和 `deepseek/deepseek-flash`。

精确目标 `deepseek-v4.1-pro` 未列出。无患者数据的强制 Function Calling 探针返回 HTTP 403，未返回模型名、工具调用、可解析参数或用量。V10.1 CLI、`MultiConfig`、`config.py` 的脑模型及专科参数、V10.0 入口和使用 Flash 的启动脚本均保留现有设置。V10.1 及 V9 路由测试覆盖默认值和显式覆盖。替代 Pro ID 待 PI 确认。

## 改动及验证

| 路径 | 实施与观察 |
| --- | --- |
| `prompts/roles/molecular_pathology_grouped.md` | 要求每个报告组有独立的实际原文。Case 19 使用同一份输入、Schema 和 `glm-5.2` 对照，`P0010` 的同一份完整原文从三份降为一份，原文逐字核对一致，五项 assessment 保留，首答完整接纳。使用既有分组接口。 |
| `prompts/evidence_auditor.md` | 编排未绑定来源、事实和证据适用性、行动依赖、药学和前轮 Finding 五项核对。Case 21 含 Delta 的同一稿件以同一模型和 Schema 重审，发现四项问题，其中 `sequence/0` 和 `sequence/1` 是先前遗漏的重大来源绑定问题。另一份固定 Fresh 稿仍返回零项 Finding。 |
| `prompts/orchestrator.md`、`prompts/revise_local.md` | 要求用描述性语言记录既往剂量、疗程与累计暴露。派生量注明病历依据及计算过程。未来执行参数集中到行动。合成检查核对提示和局部改动进入实际请求。这里的验证没有使用真实病例重新生成 Chair 或 Revision。 |
| `pharmacy.py`、`decision.py`、`pipeline.py` | Runtime 在当前行动范围与回执唯一且精确匹配时绑定待核或安全异议回执。待核行动不进入 Auditor 的药学确认候选。相关替代方案改动后，Runtime 更新范围并在观察模式申请新核对。Case 21 两项 `unreviewed` 回执均绑定 A3。绑定改变稿件指纹后，独立 Provider 审阅与新稿配对，共七项 Finding、四项重大问题。默认报告仍为 `restricted`，科研稿保留逐项药学状态。 |
| `safety.py`、`pipeline.py` | 默认发布逐项筛查正文并暂缓不合格行动及依赖，保留完整科研稿和原始同稿审阅。Case 21 Fresh 的选定稿与审阅均原样复演，默认报告由零项可见行动变为保留 A2、A6、A8，仍为 `restricted`。Case 38 离线回放隔离三项行动，其中一项缺少直接量值或单位依据，保留其余七项行动、十四项 assessment 和八项缺口。 |

动作与回执的身份、选定稿与审阅的配对、以及最终呈现范围依赖 Runtime 的确定性校验。单靠提示无法修复这些绑定和发布问题。派生历史量如果缺少运行时可核对的原文量值，仍可留在科研稿供审阅。独立对抗复核覆盖了误绑缺口、正文转述被暂缓行动、重复量值、明确的历史给药、待核与安全异议并存、备选方案变化及旧稿续跑。

V10.1、V10.0、Boyue 与 GPT-6 模型路由及批量启动回归共通过 960 项。四个合成异常回执测试报告 Pydantic 序列化告警。单轮测试中发现坏响应替身使用的亚秒期限受本地调度影响，调整该测试的显式期限后，完整回归通过。

## Provider 用量与材料

实际派发 8 次模型 POST。7 次 `glm-5.2` 请求均返回该模型名及用量，合计输入 419,878、输出 50,410 tokens。目标 Pro 的 403 请求未回传用量。Provider 未回传费用，实际费用未知。模型列表 GET 和离线回放单独记账。

原始病历、发出的请求、Provider 原答、发布复演及研究报告保存在授权本地目录。上述证据支持工程复验。病例的临床采用仍需临床独审，本轮未新增 Fresh E2E。
