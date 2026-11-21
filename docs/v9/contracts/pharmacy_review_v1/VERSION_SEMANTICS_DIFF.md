# 版本语义Diff：RC1工作区 → 药学协作契约

日期2026-10-18。Before为本次修改前的dirty working tree，已冻结在workspace/traces/pharmacy_contract_v1/development_baseline_20261018/manifest.json；不把它冒充Git HEAD。旧契约与历史pilot文件不重写。

| 项 | Before | 计划After | 原因 |
|---|---|---|---|
| 应用release | v9 beta | 不变 | 新流程显式opt-in，尚待医生验收 |
| 最终报告 | V1或systemic 2.0.0 | 新模式3.0.0 | 增加独立药学阶段与责任来源，属于语义不兼容 |
| 新流程契约 | 无 | TTBM-MDT-PHARMACY 1.0.0-rc.1 | 新算法首次工程候选 |
| 原发肿瘤SA payload | 2.0.0 | 保留2.0.0 | 仍提供临床方案草稿；新模式以独立药学审查补充 |
| 药学SA payload | 无 | 1.0.0 | 新独立角色、schema、Skill、工具、trace |
| 审查版本 | 原SA source_revision | 新增全上游context hash＋药学source revision | 任一上游方案/局部计划变化必须失效重审 |
| 完成判据 | 自报coverage＋最终混合审计 | submitted coverage、程序validation、独立clinical findings分开 | 规范通过不能替代临床可靠 |
| 工具provenance | 模型复制参数/hash | 新模式记录真实receipt并绑定claim | 不依赖模型回忆执行记录 |
| 返修 | Gate 1早期回主席改报告 | 新模式源缺陷可直接回SA | 让有工具和源方案权限的角色修复 |
| 安全 | Auditor list优先，Python回退 | 所有模式Python常开并合并语义发现 | 修复已复现的绕过，不保留缺陷兼容 |
| 旧模式/reader/checkpoint | V1/V2 | 保留；未知版本拒绝；不同context不恢复 | 不静默把旧报告升级为药学已审 |

最终实际文件Diff、测试证据与after hash将在IMPLEMENTATION.md与implementation_manifest.json中记录。当前表为编码前语义基线。
