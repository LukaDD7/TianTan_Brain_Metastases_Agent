# 系统治疗Contract当前状态

后续药学分工与独立验证已另立[药学V3契约与实施记录](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/contracts/pharmacy_review_v1/README.md)。本目录的旧版本与pilot快照保留；V3没有被回写为V2已验收。

2026-10-18：已完成两例真实模型诊断测试并修复工具缺陷，结论为部分改善、临床验收未通过/未完成。最后复测范围为SA，尚未完成修复后的完整MDT验收。V2仍默认关闭。

- [两例测试结论（最新）](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/contracts/systemic_therapy_v1/PILOT_20261018.md)
- [本轮实际Diff](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/contracts/systemic_therapy_v1/PILOT_VERSION_DIFF_20261018.md)
- [本轮运行与指纹清单](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/contracts/systemic_therapy_v1/pilot_manifest_20261018.json)

2026-10-17：已实现`1.0.0-rc.1`工程候选版；以下为当日实施快照。

- [实施结果、验证与未完成项](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/contracts/systemic_therapy_v1/IMPLEMENTATION_RC1.md)
- [实际版本Diff](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/contracts/systemic_therapy_v1/VERSION_DIFF_RC1.md)
- [RC1行为契约](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/contracts/systemic_therapy_v1/CONTRACT_RC1.md)

原`PLAN.md`、`CONTRACT.md`、`VERSION_DIFF.md`与`contract_manifest.json`保持为已审阅的`1.0.0-draft.1`历史快照。其中“尚未实施”描述的是审阅时点；原实施以本目录RC1文件和implementation_manifest.json为准；后续测试和修复以2026-10-18的PILOT文件及pilot_manifest_20261018.json为准。应用release仍未变更，代码尚未提交或推送。
