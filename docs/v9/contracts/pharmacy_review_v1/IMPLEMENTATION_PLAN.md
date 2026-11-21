# 实施与开发管理

先完成ALGORITHM_CONTRACT.md、VERSION_SEMANTICS_DIFF.md与本清单，再写runtime。沿用当前分支，保留已有未提交修改；不提交.env、不push，不覆盖旧病例产物。

1. 冻结before源码/状态，记录契约文档hash。
2. 新增药学schema与Fat Skill；按develop-skill十步组织feature目录、接口、工具、实现、单元/真实依赖集成、文档及注册。
3. 实现工具回执、患者事实候选与规范验证，保持临床决策在Skill/SA。
4. 接入Stage 2后的药学阶段、依赖失效刷新、独立验证、Clinical Auditor finding及源层修订。
5. 新V3 reader/CLI/报告呈现及旧路径兼容；全模式修复安全规则分支。
6. 跑目标单测、仓库规定回归、真实依赖集成、真实模型调用及目标病例；保留失败产物并修复工程问题。
7. 核对引用、版本、trace、私密文件边界与git diff，记录after指纹、测试和临床验收限制。

进度以最终IMPLEMENTATION.md的实际结果与manifest为准；不以清单勾选代替测试。
