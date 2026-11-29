# GPT-6模型迁移与同病例对照：编码前契约

日期2026-10-18。工程迭代rc1.engineering.5；最终payload3.0.0、TTBM-MDT-PHARMACY 1.0.0-rc.1及应用release不变。本文先于本轮runtime编辑冻结；既有dirty工作区保留，不把HEAD当本轮before。

## 版本语义Diff

| 项 | Before | After |
|---|---|---|
| 主席默认 | azure/gpt-5.4 | azure/gpt-6-sol |
| 专科/药学/独立Auditor默认 | azure/gpt-5.4-nano | azure/gpt-6-luna |
| 图像模型 | azure/gpt-4o-mini | 保留 |
| 原有模型CLI显式指定 | 可用 | 保留，用于真实旧模型对照；不得静默fallback |
| GPT-6 Chat Completions工具兼容 | 无 | 仅Sol/Luna明确reasoning_effort=none；记录有效配置 |
| 身份与恢复 | factory hash、传输配置 | 另固定config.py hash及模型路由/接口兼容设置；不同配置使用新thread |
| 临床Skill/schema/安全门/文献manifest | 现有版本 | 本轮对照保持不变；KPS策略及全库RAG另立设计，不混入模型效果 |

## 执行与验收不变量

M-01 保留用户精确目标gpt-6-luna、gpt-6-sol。已用现有Azure资源真实调用确认返回2026-09-22版本；官方存在不等于资源已部署，以真实响应为准。

M-02 模型层级不合并。新主席负责综合/仲裁；新SA含独立Auditor使用Luna；VLM不改。旧模型通过显式CLI参数继续可用。

M-03 当前DeepAgent使用Chat Completions函数工具。官方要求Sol/Luna此接口工具调用使用reasoning_effort=none；本轮只做兼容必需的配置，不切Responses、不改临床提示、不开启额外推理模式。本对照结论仅适用于此工作模式。

M-04 模型路由快照不得含API key；可以记录模型名、接口兼容参数、API版本和endpoint hash。runtime fingerprint纳入config.py。实际响应model IDs与请求模型名分别记录；未知返回或fallback不得声称目标模型通过。

M-05 同一Case16、相同原始输入hash、医生库固定manifest及知识截止日期、相同工具/Skill/schema和临床代码，创建两个独立thread从头运行：5.4+nano baseline与Sol+Luna candidate。两臂都使用600秒/SDK0主席传输。在线工具返回和随机采样可能不同，应保存回执，属于探索性端到端比较而非严格因果或统计结论。

M-06 不只比较各自Auditor的分数：Auditor模型也改变，评分不能直接当临床提升率。必须比较独立可核验错误：KPS/生存期编造、NEUT及原句读取、方案/药物回执对齐、KRAS错误回执是否外推、多方案覆盖、失败修复、新输出及质量门；条件允许时采用相同固定模型/同一rubric复核两份匿名输出，模型复核不替代医生验收。

M-07 失败与预算耗尽必须保留真实状态。结构/模型可用不能冒充临床通过；SI-004等规则不为比较分数而改动或绕过。

M-08 API key仅本地隐藏文件；只修改非密钥模型选择设置，不复制/打印密钥，不commit/push。先记录before源码及本文hash，单测验证路由和兼容参数，再运行真实工具/结构smoke及目标病例。

## 对照问题

1. 是否仍把已有绝对NEUT写成missing、把改写句当原始病历？
2. 是否出现药学义务挂错药物回执、规则未引用来源、取证未做/partial写成完成？
3. 是否把单个基因查询失败概括到未查询基因？
4. 是否编造缺失KPS、评分、生存期或把条件方案写成可执行医嘱？
5. 候选方案的退出/重启、监测和支持治疗是否更完整，能否通过同一来源复核？
6. 工具调用、结构返修、循环、总耗时和报告完成状态有何实际差异？

## 参考

https://developers.openai.com/api/docs/guides/latest-model
https://developers.openai.com/api/docs/models/gpt-6-luna
https://developers.openai.com/api/docs/models/gpt-6-sol

完整文献接入与KPS边界另外提供方案；本对照不同时改变知识库，以保留可解释性。
