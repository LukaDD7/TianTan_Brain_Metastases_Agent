# Version Diff：初轮RC1快照 → 两例测试后工作区

日期2026-10-18。不是新commit或应用release；行为契约1.0.0-rc.1、SA/最终payload2.0.0、默认V2关闭保持不变。运行诊断标记rc1.pilot-fix.2。

Before固定在本地frozen_rc1_source及初轮execution_receipt.json的16份源码SHA256。After为当前工作区，逐文件SHA256在pilot_manifest_20261018.json。相对Git baseline的RC1变更见VERSION_DIFF_RC1.md；此处只记录实际模型运行后发现并修复的差异。

| 对象 | Before真实失败 | After实际修复 | 验证边界 |
|---|---|---|---|
| api_tools.py SPL | 父section无直接text时漏掉剂量/警示子正文 | 层级正文、标题、表格/脚注顺序保留；无正文标题不算成功 | 同一真实XML前后回放+实时标签probe；不等于临床适用 |
| api_tools.py openFDA | warnings_and_cautions/独立table字段遗漏 | 正确警示别名与table内容 | 真实payload形状回归 |
| sa_configs.py/evidence_policy.py | standard SA用通用文件读宿主路径；中间修复误拦长工具结果 | 非影像SA引导ACI；仅允许读state已存在的框架虚拟产物 | 实际DeepAgent集成+真实标签offload读取；无宿主路径开放 |
| search_evidence.py | 工具说明诱导直接read_file | 指向受控fetch | 真实SA工具路径改善，仍可能取证不足 |
| 标签provenance/verify_citations.py | 只按hits定位来源；每个claim重复物理调用 | canonical标签来源、hash/质量；同次tool+args物理结果复用 | Case16两条标签hash匹配；partial仍保守，不冒充完整覆盖 |
| 原发肿瘤V2 Skill/上下文 | 能查的规则仍推给下轮，历史与当前/规则与实值混淆 | 明确实际取证、查询修复、SD/PD和来源填写指引；运行证据边界传给SA | Case16需定向修订才部分改善，Case8仍未闭环；prompt不是行为保证 |
| 回归测试 | RC1原有40项V2边界用例 | 现50项，加层级SPL/字段/虚拟文件/hash/复用回归 | 最终全套592 passed、1 skipped |

额外修改测试文件：tests/unit/test_systemic_contract_v2.py及nodes/node_citation_verify/tests/unit/test_node_citation_verify.py。它们的hash与最终JUnit保存在清单；未把失败轮删除。没有改formatter临床行文规则、没有降低证据门阈值、没有让Python选择临床方案。

## 当前验收状态

API连接通过；工程回归通过；真实病例仅部分改善。1个初轮完整MDT带警示完成、另1个证据失败中止；修复后两例仅SA复测，Case16另有1轮定向修订。未完成最终全流程复跑、医生盲评、15例集或A–D消融。引用真实不等于适用；临床质量不能判通过。

- [精确源码补丁](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/workspace/traces/systemic_contract_rc1/two_case_pilot_20261018/final_review/rc1_to_pilot.patch)
- [完整测试审计](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/workspace/traces/systemic_contract_rc1/two_case_pilot_20261018/PILOT_REVIEW_20261018.md)
