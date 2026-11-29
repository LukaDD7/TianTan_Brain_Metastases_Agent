# 系统可靠性与耗时优化台账

更新：2026-11-28。负责人：当前主 Agent；复核：独立上下文对抗式审计。

目标：稳定运行，减少重复执行及非必要模型/工具动作。当前工作树包含先前大量未提交修改；本台账只归属下列增量，不将整个工作树视为已审计基线。

## 执行约束

- 前轮按用户要求暂停provider与病例；最新授权允许在工程检查具备条件后验证。boyue短超时探测已返回OK，完成独立审计后启动一个真实病例；不启用整病例自动重试。
- 代码修改后先独立审计、逐项核实与修复，再做离线回归。单元测试与本地假执行器不能代表真实病例通过。
- 保留原有代码、运行产物与历史摘要。批处理恢复不得静默覆盖旧尝试，warning 报告的“已保存”和质量通过分别统计。

## 已实施事项

| 编号 | 优先级 | 缺陷与影响 | 实现与状态 |
| --- | --- | --- | --- |
| SYS-001 | P1 | v1 回执缓存的检查、执行、持久化非原子；并发相同查询可重复请求并突破两次失败上限。缓存检查还复制整批回执。 | 上轮完成：`ReceiptStore.call_lock/call_rows` 精确调用锁与索引。锁范围为同一 store 实例。8 worker 离线负对照中，关闭锁执行8次；开启后成功1次、失败/异常2次。 |
| SYS-002 | P1 | resume 只看完成标签，可跳过退出失败或实际报告缺失的病例。 | 已实施：严格整数退出码0、实际可解析报告、完成状态共同决定 skip；存在 final_checks 时核对报告 hash。legacy 无 checks 的已保存报告仍可跳过，但不能据此取得 quality pass。 |
| SYS-003 | P1 | 摘要覆盖写入；重试之间不落盘。进程中断可丢失尝试记录，恢复重复计算。 | 已实施：同目录临时文件、flush/fsync、原子 replace；启动前持久化 running 占位，完成后立即更新，每次重试独立落账。失败保留原摘要；畸形摘要显式报错。 |
| SYS-004 | P1 | 非 resume 可覆盖已有 run_dir；并发 resume 抢同一目录；稀疏摘要或孤儿日志可使编号重复并复用旧数据库。 | 已实施：非空目录要求 resume；resume 要求已有摘要；目录级进程锁；编号结合已有条目数量、最大已记账编号和磁盘目标避让；目录与日志独占创建，碰撞发生在子进程启动前。 |
| SYS-005 | P2 | 非对象 final_checks、非数组 warning、畸形路径/状态等会使整个恢复抛异常；bool 退出码可被当作0。 | 已实施：读取边界验证字段类型；报告畸形标记无效，摘要畸形拒绝恢复；退出码排除 bool/字符串/浮点。 |
| SYS-006 | P2 | 两个批处理测试硬编码向真实 traces 目录写入，产生权限依赖与固定名称冲突。 | 已实施：改用 pytest 临时目录和本地假执行器；回归不需要写真实病例目录。 |
| SYS-007 | P1 | 全文中的timeout、429、历史已恢复故障会触发整病例重跑。 | 已实施：只认日志末尾traceback的首条异常，使用类型白名单；只允许严格LangGraph任务名/UUID执行尾注。后续正常日志或临床文本一律不能授权重试。 |
| SYS-008 | P1 | 取消批处理时graph/后代可遗留；非stream日志到结束才保存。 | 已实施：两模式统一Popen独立session与实时落盘；CLI SIGTERM/SIGHUP转异常退出，清理进程组并回收leader、关闭stdout。真实OS回归覆盖stream真假、leader提前退出真假及后代忽略SIGTERM。 |
| SYS-009 | P1 | 检查脚本immutable=1忽略正在写入的WAL，真实运行报no checkpoints；完整query另走可写连接；错误session可被唯一线程fallback静默替代。 | 已实施：WAL感知的只读URI、连接显式关闭与路径转义；完整snapshot使用只读saver且保留graph pending writes语义；两个resolver严格校验session。真实运行复现、离线SQLite/真实V9 pending task验证和独立审计均完成。 |
| SYS-010 | P2 | R1完成门已PASS，终态却被通用无报告分支误称SA执行不完整，遮蔽stable pharmacy真正停止原因。 | R1结束后修复：已耗尽stable pharmacy修订且仍有源修复问题时，进入既有stable source stop。真实终态只读回放确认仍stop/END、零模型调用，不增加预算、不放行未绑定引用。 |
| SYS-011 | P1 | R1药学46次请求消耗4,894,497输入tokens；稳定修订缺少任务范围内的旧Output，连续10次读取`/conversation_history/`，其中5次约8万字符，旧框架文件读取又在后续请求重复进入上下文。 | 已实施：按revision scope提供精确旧claims/assessment；旧文件读取仅保留最新已返回同批全文，其余请求侧预览；skill禁止同义改写反复检索。直接结构化完成共用精确prior，旧两/三消息checkpoint确定性迁移。独立两轮审计闭合。真实R2局部改善；R3虽确认旧Output已进入修订输入，一次修订仍执行15次历史`read_file`并产生18次请求，说明软提示未约束工具行为，药学瓶颈不能关闭。 |
| SYS-012 | P1 | R2审核105次请求；citation verify仍有legacy实时工具重跑、无handle参数恢复及报告/claim重复上下文。 | 按`MINIMAL_EVIDENCE_AUDIT_PLAN.md`实施：外部claim必须显式绑定本run保存回执；Python不执行工具；claim仅按模型可见内容、患者记录和策略版本复用；报告级审核只保留当前报告、患者记录和确定性警示。CLI仅v1。真实R2零API回放、独立对抗审计与最终回归完成；已闭合多hit来源串用、报告临床字段漏审及超长投影异常。保存R2报告的真实新审核降至23次请求、216,901输入tokens，覆盖完整但Gate 1仍失败；报告文字问题未进入结构化findings的缺陷另记。 |
| SYS-013 | P1 | R3把临床修订与机械记账绑在一起：模型重写义务ID、回读历史、复述证据；报告summary还能与空findings及`auditor_passed=true`矛盾。 | Stable/recovery义务行删除模型-facing ID，由Python按任务范围及临床签名绑定，歧义fail closed且不购买身份修复；stable修订在模型可见与执行层同时禁止`read_file`；schema repair使用真实上游唯一claim ID，保留findings/safety合法上游引用，不扩大matrix/monitoring契约；整体审核删除模型summary，材料性findings进入既有Gate 1失败/修订路径；preserve说明限制为短结论。R3真实patch零模型回放及离线回归见下文，整病例效果未验证。 |
| SYS-014 | P1 | SYS-013候选的真实Case8药学修订在首个模型请求前因重复工具可见性middleware被拒绝，随后清理路径引用未创建的agent；通用SA exhausted文案再次遮蔽stable停止原因。 | 合并为单一可见性实例并保留`read_file`双层禁止；agent创建失败时跳过checkpoint回放；`sa_completion`下稳定药学耗尽直接进入既有stable stop。三项最小复现及关联/标准回归通过，停止原因已用真实终态零模型只读回放核实；不能据此替代修正版本整病例重跑。 |
| SYS-017 | P1 | SYS-016真实rev1同时修改药名、option、行序和新增/删除义务，运行时删除模型ID后按临床相似性猜旧ID，唯一修订被身份推断耗尽。 | 删除恢复与stable路径的身份启发式；保留/修改行显式复制旧`obligation_id`，仅授权整表替换可用`NEW`并由Python分配未使用ID。缺失、重复、未知、越权或scoped NEW失败关闭；临床内容、执行绑定、撤回披露和审核门不变。聚焦回归430项通过，独立审计、标准套件和真实Case8见下文。 |

## 本轮改动归属

- `scripts/run_field_packet_batch.py`：摘要写入、目录锁、恢复判定、目标编号、执行占位与类型边界。
- `tests/unit/test_batch_recovery_integrity.py`：新增离线恢复与并发/中断/碰撞回归。
- `tests/unit/test_run_field_packet_batch.py`：保留 legacy 实际产物兼容测试；将“缺失报告仍跳过”的旧期待改为重跑并使用新编号；测试文件隔离。
- 上轮 `core/evidence_receipts.py`、`tests/unit/test_receipt_call_coalescing.py` 继续纳入关联回归。
- 续轮 `tests/unit/test_batch_retry_and_cancel.py`：终止错误身份、真实本地LangGraph异常尾注、Python取消及真实CLI SIGTERM进程树回归。
- 实测中新增 `scripts/query_session_state.py`、`scripts/dump_sa_trace.py` 及 `tests/unit/test_live_sqlite_inspection.py`：只读观测修复，不改变R1已冻结的运行源码。
- SYS-011：`core/clinical_sa_middleware.py` 只投影模型请求中的旧框架文件读取；`core/stable_pharmacy_revision.py` 导出任务授权旧对象；`core/v9_orchestrator_graph.py` 在稳定修订/直接完成中承接精确prior并迁移旧checkpoint；`skills_sa/oncology_pharmacy_sa/SKILL.md` 约束同义重复检索。对应回归在 `tests/unit/test_clinical_compaction.py`、`tests/unit/test_stable_pharmacy_revision.py`。
- SYS-013：`schemas/pharmacy.py`新增无ID的修订义务草稿；`core/stable_pharmacy_revision.py`负责身份绑定；`core/clinical_sa_middleware.py`统一额外工具排除；`core/schema_repair.py`按真实上游集合处理悬空引用；`core/audit_identity.py`与graph统一确定性summary及材料性finding指标。对应药学、上下文、schema repair、holistic/claim审核与Skill契约均已更新。
- SYS-014：`core/clinical_sa_middleware.py`把extra中的可见性策略合并进单一实例；`core/v9_orchestrator_graph.py`仅增加创建失败清理保护和stable停止分支优先级。回归位于`test_clinical_compaction.py`、`test_stable_pharmacy_revision.py`、`test_pharmacy_execution_repair.py`；不改变claim身份、证据绑定、修订次数或Gate阈值。

## 审计记录

1. 第一轮发现：编号按条目数量会覆盖稀疏/孤儿尝试；warning 数值触发 len 异常；False 退出码等于0。主 Agent 逐项核实后修复，并补回归。
2. 第二轮发现：摘要中的数值路径、数组状态仍可穿过加载边界并中止恢复。主 Agent 核实后增加路径/状态类型校验及回归。
3. 最终复审未发现新的实质缺陷，独立运行两份批处理测试49项通过。未将审计结论等同于真实病例通过。
4. SYS-007/008独立审计发现：历史traceback仍可授权重跑、非stream未统一取消、SIGTERM未走清理路径。逐项核实修复后，审计再发现LangGraph add_note尾注需严格兼容；补真实本地StateGraph回归并修复。最终复审未发现新的阻断项，之后才启动真实病例。
5. SYS-009审计发现完整query可写与session静默fallback，已核实修复；monitored_connect回归捕获字符串`"none"`误传为SQLite路径，修正为Python `None`。最终审计用真实V9任务+pending write验证只读snapshot全程SELECT且保留任务身份。
6. SYS-009增量补齐`--agent all`遗漏的药学专科，注册表对照回归防漂移；审计发现其他session的可选SA库会使all整体中断，修复为隔离错误且不回退其他病例，最终复核通过。
7. SYS-010独立对抗审计确认仅纠正终止解释，未改claim、任务身份、修订预算、绑定或终稿准入；仍走原确定性stop/END，无新增模型请求。不能据此认定R1通过，无需为该解释修复重跑整病例。
8. SYS-011首轮独立审计发现：直接完成仍截断长摘要、第三消息破坏旧两消息checkpoint顺序、最新文件读取会被后续其他工具误预览。修复后第二轮又发现上一版三消息`/prior`残留及同一AIMessage并行读取被提前预览；主Agent逐项用真实`add_messages`和零API探针核实并修复。最终复审确认五项闭合，无新增模型请求，证据绑定、任务身份、修订预算和终稿准入未放宽；所有探针均为离线验证，不替代真实R2。
9. SYS-013首轮独立审计发现两项高危：真实`_python_metrics`路径未让`clinical_findings`否决Gate 1；无法匹配时按位置绑定可在完整apply中交换义务身份。另发现同Output重复claim ID被误判唯一、身份歧义额外模型恢复、审核长评论仅软约束及异常摘要歧义。主Agent逐项修复并补真实路径反例；增量复审又发现direct recovery仍购买第二次身份修复、claim后置降级未重算摘要，已删除该二次恢复分支并在最终状态确定后重算摘要。最终定向复核确认两项闭合，限定范围无新高危；1008个无精确匹配的两行loose-matching案例未接受非唯一映射。以上仍是代码/合成反例审计，不替代真实病例。
10. SYS-014独立审计未发现高危/中危，指出两个低危覆盖边界：多个visibility实例只保留首个会丢失后续排除项，工厂失败测试未进入stable rev1。已改为当前专科基线与全部实例排除项的并集，并用真实工厂同时验证`read_file/search_evidence`不可见；测试补入有效prior、rev1和目标任务。定向复核确认两项闭合且无新增高危/中危；最终Case8重跑仍是独立必要证据。
11. SYS-015首轮独立审计未发现P-05/P-06错绑，但发现full recovery的跨scope option扩展歧义可能静默丢行。主Agent首次闭合时把已唯一恢复的合法未授权行也误拒；第二轮审计用nested options和same_drug反例指出该中危可用性回归。最终只拒绝仍无ID且兼容授权prior的行，两个合法负例通过；最终复核无高危、中危或实际低危，matrix、真实回执hydration、任务授权及withdrawal校验不变。

## 验证记录

- 上轮：针对回执/交接/绑定329项通过；全量单元首轮1952通过、2跳过，26个权限相关失败在沙箱外复验通过。该结果只属于上轮工作树。
- 本轮：批处理恢复、回执、checkpoint、运行产物关联回归 **113 passed in 3.12s**；最终独立复审的批处理两组 **49 passed**；相关文件 `git diff --check` 通过。
- 输入检查：协议中的 `demo_set_a_field_packets`、`demo_set_b_field_packets` 在本工作树不存在，对应 dry-run 返回 FileNotFoundError。实际存在 `Set-1_field_packets`、`Set-2_field_packets`，两者各 limit=1 的显式 dry-run 通过。仅作目录清单验证，不自动更换协议默认评估输入。
- 前轮未运行真实病例；最新续轮已按用户授权启动R1，尚无整病例提速或临床有效性结论。
- 最新续轮：批处理三组最终 **69 passed in 2.30s**（含真实进程树）；回执/checkpoint/产物关联 **64 passed**；只读检查+完整specialist execution单元 **72 passed, 1 skipped**。这些是离线工程验证，不代替R1结论。
- R1结束后SYS-010：药学修复、gate回归及协议要求的Orchestrator/formatter/state/prognosis测试 **394 passed in 58.97s**；真实终态只读回放保持END，未调用模型或更新checkpoint。未为终止解释修复重跑整病例。
- SYS-011：上下文/稳定药学/执行/药学契约关联回归 **359 passed, 1 skipped**；协议要求的Orchestrator/formatter/state/prognosis组合 **116 passed**；标准单元与节点/专科套件 **2040 passed, 2 skipped in 101.27s**。相关 `git diff --check` 通过。上述均为当前工作树离线回归，不是R2临床或效率通过。
- SYS-012：首轮回执、增量审核、报告安全及systemic/handoff关联回归 **307 passed**；两项高风险审计修复后关联回归 **271 passed**；最终标准单元、节点、专科与evidence reliability套件 **2169 passed, 2 skipped in 103.22s**；真实安装的全文PDF集成 **3 passed**。CLI `--help`确认`--evidence-reliability {v1}`，`git diff --check`通过。以上是R3前的离线验证；真实病例运行另记于下文。
- SYS-013初版：关联回归424项、标准套件2027项通过；首轮独立审计后修正六项发现，增量复审再闭合两项残余。最终药学/上下文/schema repair/holistic/claim审核关联回归 **430 passed in 2.96s**；协议标准单元、节点、专科与triage套件 **2033 passed, 2 skipped in 100.71s**；协议指定Orchestrator/formatter/state/prognosis加完整evidence-reliability套件 **263 passed in 52.13s**；`git diff --check`通过。上述只覆盖当前离线实现，不代替真实病例效果。
- SYS-014：三项真实工厂/创建失败/停止原因最小复现通过；两项低危审计发现修复后，最终上下文、stable药学、执行恢复与specialist execution关联回归 **363 passed, 1 skipped in 10.06s**；标准单元、节点、专科与triage套件 **2036 passed, 2 skipped in 96.80s**。相关文件`git diff --check`通过。修正版冻结于`workspace/traces/sys014_acceptance_candidate_20261128/`，236份源码，归档SHA-256为`cae74e2d2b90117c1a49310f8a0c8ad0813f98378e445f9873afddc0d49948ac`；与父候选仅五份运行/测试文件不同。真实重跑在`workspace/traces/case8_sys014_acceptance_20261128/`，失败终态见下文。
- SYS-015：两轮审计修复并复核后，stable药学、执行恢复、上下文与specialist execution关联回归 **368 passed, 1 skipped in 6.33s**；标准单元、节点、专科与triage套件 **2041 passed, 2 skipped in 96.94s**。候选冻结于`workspace/traces/sys015_acceptance_candidate_20261128/`，236份源码，与SYS-014仅`core/stable_pharmacy_revision.py`、`core/v9_orchestrator_graph.py`及其身份测试三份文件不同；归档SHA-256为`cc7dfba09e93be12643a24f4b1362bd3b4a60b41c02e2fdd900942d820a3f29e`。未创建git commit；冻结只界定运行源码，不代表病例验收通过。

### 实际运行 R1（续轮）

- 输入：显式指定 `Set-1_field_packets` 的 Case8，精确文件身份留在本地source_manifest与病例台账，按独立病例处理；不是自动映射缺失demo目录。
- 路径：`/private/tmp/tiantan-system-live-20261127-la6192rj/`。`source_manifest.json`记录HEAD、核心源码哈希、模型与超时/重试配置；`batch/summary.json`为恢复台账，case日志与SQLite/SA traces独立保存。
- 模型：chair与specialist均为 `boyue/deepseek-v4.1-flash`；`--pharmacy-review-v1`，evidence reliability默认v1、profile自动选择doctor-full-v1，整病例 `--retries 0`。
- 请求不活动/读取界限：brain 300s、specialist 180s；SDK retries均1。该配置仅用于本次受控实测，未修改产品默认值。
- 已结束：2325.29秒（38.75分钟），退出码2，`failed_or_incomplete`，无JSON/HTML终稿，Gate 1/2/3未执行。没有整病例自动重试。
- 肿瘤初稿结构失败后单独修订成功，独立审查通过；其他四个临床专科输出保留。药学修订解决两项患者事实引句问题，`binding_ph_09`仍无有效真实源绑定。stable模式的一次药学修订已用尽，按现有策略停止，未放行该引用。不能称为全链路通过。
- 原终止解释误称SA执行不完整，SYS-010在R1结束后修复；本地`post_run_terminal_replay.json`明确区分原运行与修后只读回放，原`source_manifest.json`未刷新冒充修后运行。
- 逐请求遥测：120次模型请求，120个唯一request ID，输入7,796,699 tokens、输出299,749 tokens，最大单次文本439,807字符。数据是API报告的用量，不是账单费用，也不是只取某个SA最后一条usage。控制台SA `tokens=175405`等值不能解释成整个阶段累计用量；此前进度表述仅作临时观察，以此校正。
- 节点耗时：药学初稿783.20秒、肿瘤修订275.40秒、药学修订273.12秒。并行节点duration之和不可当墙钟耗时。
- 本地结果索引：`execution_metrics.json`（终态与计数）、`terminal_diagnostic.json`（任务与修订详情）、`post_run_terminal_replay.json`（修后零API回放）、`batch/summary.json`、原始病例日志与`final_checks.json`。临床原文和原始运行产物未加入Git。
- 外部证据依赖：实际回执含OncoKB 401，以及PubMed、ClinicalTrials、标签检索SSL/连接失败；本地指南可用。本轮不关闭TLS验证、不伪造证据、不将缺失检索改判为无治疗证据。必须分别报告系统失败处理与证据服务完整性。

### SYS-011 零 API 回放与修复边界

- R1药学逐请求累计46次、4,894,497输入tokens，是本轮优先优化对象。稳定修订对同一`/conversation_history/`连续读取10次，其中5次约8万字符；缺少任务级旧Output是重复重建历史的直接原因。
- 使用R1真实消息做零API只读回放：旧文件读取投影在药学修订末端最多减少约415,552个重复字符；任务级精确旧Output约15.8k字符，包含`ph_09/ph_11/ph_12`。这是请求字符量估算，不是实测token或账单节省，也不证明模型不再重读。
- 对比将一般最近证据窗口从12缩至6仅在初稿后段减少约1%，因此未采用，也未压缩全部临床上下文。修复只针对重复框架文件内容和缺失的任务级旧对象。
- 正常修订保持`task,support`两消息，旧三消息通过`RemoveMessage`清理；pre-event/post-event重试不重复注入。直接结构化完成使用同一精确任务级prior，超出180,000字符预算时在模型调用前失败，不截断旧文或省略后续跑。
- 修复冻结前未启动真实R2；随后已完成下述R2。离线回归不能代替真实请求数、token、证据绑定和终稿admission，也不能据此认定外部证据服务已恢复。

### 实际运行 R2（SYS-011 修复后）

- 路径：`/private/tmp/tiantan-system-r2-20261127-0sAosEwj/`。`source_manifest.json`记录源码指纹；与R1相比只有SYS-011列出的四份运行源码变化。同一Case8、`boyue/deepseek-v4.1-flash`、brain/subagent 300/180秒、SDK retries均1、整病例retries 0，启用`--pharmacy-review-v1`。
- 已结束：4083.4秒（68.1分钟），returncode 0，完成状态`research_report_saved_with_unresolved_gates`，`quality_passed=false`。JSON/HTML研究报告已保存；Gate 1通过，Gate 2/3未执行，override budget exhausted，inline citation audit通过。已保存不等于质量通过。
- 药学仅1次SA修订，修订后0条binding finding，未复现R1的`binding_ph_09`停止。报告共生成3次（初稿+2次修订）；逐批`node_evidence_audit`是引用语义审核，不应全部称为“修订”。
- 第一版报告Citation Verify EGR=0.898且inline audit通过，但Gate 1语义审核EGR=0.8219178、SCR=0.7752809并失败；最终Gate 1 EGR=0.8857143、SCR=0.9529412并通过。这直接证明“引用有有效回执/可读取”不等于“证据支持对应临床句子”。
- 全病例遥测：176次模型请求，输入5,083,349 tokens、输出464,070 tokens，最大单次请求745,100字符。相比R1，输入下降但请求数、输出token、最大请求和墙钟时间均恶化，不能宣称整体效率已解决。
- 药学遥测：20次请求，输入1,695,464 tokens、输出48,495 tokens，最大304,849字符；R1对应为46次、4,894,497、124,625、439,807。SYS-011对药学局部消耗有明显改善。
- `node_evidence_audit`：105次请求，输入1,729,418 tokens、输出331,856 tokens，最大508,810字符；是R2请求数与输出token的主要来源。下一优先项是新增/变化claim的增量语义审核与跨轮缓存，而不是继续不加区分地压缩药学。

### SYS-012 真实 R2 产物零 API 回放

- 只读加载R2终态：85条active claims、97个receipts、患者记录3,023字符。新citation verify只读取保存结果，结果为77条物理校验通过、5条失败、3条负向/错误记录排除；没有实时工具或模型调用。该结果不是quality pass。
- 旧策略指纹跨版本复用为0，符合策略迁移边界。仅做确定性what-if：保留R2判断并为相同claim/证据/患者记录计算新策略指纹后，同版85/85复用、合并覆盖complete；改变一条claim或一条证据均只待审1条，改变患者记录则85条全部待审。没有把旧模型结论冒充新模型审核。
- 旧52个成功claim批次的实际请求文本共1,454,294字符；新22批共405,194字符（含system prompt）。旧holistic为508,810字符；补回当前报告的systemic/pharmacy结构化临床字段后，新holistic为126,255字符。首版合计由1,963,104降至531,449字符；完全未变化版本的claim请求为0，仅保留一次126,255字符的报告级审核。均为字符量，不冒充新token账单或真实运行结果。
- 报告行文变化不使claim判断失效，但每版仍执行报告级临床一致性、引用角色和安全审核；患者记录变化必须使全部claim判断失效。
- 独立对抗审计首轮发现两项高风险问题：多hit receipt可误用sibling hit provenance，以及报告级审核漏掉最终渲染的systemic/pharmacy assessment。现已分别绑定selected provenance、补入有界临床投影并添加反例；二次只读复核确认闭合。随后发现超长临床投影的ValueError可逸出节点，现已改为不截断、零审核模型调用、指标不可解释且Gate 1不通过的fail-closed返回；最终专项复核未发现该边界的崩溃、误放行、旧审核污染或错误任务关闭。上述均为离线代码与回放验证，不构成真实病例quality pass。

### SYS-012 保存 R2 报告的真实新审核

- 只读加载R2 session `mdt_session_9bec73e2` 的512,427字符报告、97个receipts和3,023字符患者记录，依次执行新citation verify、真实boyue `node_evidence_audit`与确定性Gate 1；未运行专科、未执行外部工具、未修改R2 checkpoint。完整结果：`workspace/traces/r2_minimal_evidence_real_audit_20261127/result.json`。
- citation verify日志口径为77条通过、5条来源校验失败、3条负向/错误检索排除；结果JSON的`verification.failed=8`是把后三条也计入最终`physical_replay_status=failed`，不是两次运行结果矛盾。
- 审核耗时662.378秒，23次请求（22个claim批+1次报告级审核）均complete；输入216,901 tokens、输出95,795 tokens、最大128,637字符。相比旧R2审核的105次、1,729,418、331,856、508,810，分别下降78.1%、87.5%、71.1%、74.7%。这是同一保存报告上的真实新审核结果，不是整病例重跑。
- 85/85条claim审核覆盖complete，无执行失败、缺失或重复；旧策略指纹复用0条，85条均为新审核。Gate 1未通过：EGR=0.628571（44/70条外部claim具有有效物理来源），SCR=0.823529（70/85条语义支持；15条失败），两项均低于0.85。效率改善不等于quality pass。
- 输出仍偏高：模型对许多`preserve` claim也生成逐条长说明，23次请求产生95,795输出tokens。报告级文字summary列出8项材料性临床问题，但`clinical_findings=[]`、`detected_violations=[]`且`auditor_passed=true`；本次Gate 1仅因EGR/SCR失败。该文字结论未进入结构化闭合，是实测暴露的独立问题，不能把它记为临床安全审核通过。

### SYS-013 保存 R2 报告的真实审核复验

- 使用同一R2 session与报告SHA-256，只执行保存回执citation verify、真实boyue审核和确定性Gate 1；未运行专科、未调用外部证据工具、未修改R2 checkpoint。结果：`workspace/traces/r2_minimal_evidence_real_audit_sys013_20261128/result.json`，对应上述SYS-013冻结候选版本。
- 436.373秒、24次请求均complete，输入226,672 tokens、输出79,976 tokens、最大128,731字符。相对SYS-012同报告真实审核，输出下降16.5%、耗时下降34.1%；请求由23增至24是因为`active_claims_006`有一次有界身份修复，不是循环。输入226,672较216,901增加4.5%，不能宣称所有维度都下降。
- 85/85覆盖complete、无执行错误；8项材料问题进入`clinical_findings`及确定性summary，`detected_violations=0`。Gate 1仍未通过：EGR=0.728571、SCR=0.905882，前者低于0.85；审核通过=false与结构一致。新旧语义评分变化属于不同真实审核输出，不作质量改善承诺，也不据此放行。

### 实际运行 R3（SYS-012 修复后）

- 路径：`workspace/traces/case8_minimal_evidence_r3_20261127/`，session `mdt_session_92a0dc16`。同一Case8与boyue模型、brain/subagent 300/180秒、SDK retries均1，启用pharmacy v1；直接调用标准graph入口，不使用整病例重试。源码指纹保存在`workspace/traces/batch_runs/case8_minimal_evidence_r3_source_manifest.json`。此前三次batch启动均因AppleDouble `._.batch.lock`触发非空目录保护而在graph执行前退出，零模型调用；未为此修改评估代码。
- 已结束：2425.613秒（40.4分钟），进程失败，`sa_completion`停止，无最终报告，Gate 1/2/3均未执行。药学一次修订后的直接结构化恢复返回未闭合JSON，最终Output失败且稳定修订预算耗尽；9个源任务未闭合。终态不是安全规则通过，也不是研究报告保存。
- 逐请求遥测：109次请求、109个唯一request ID，记录输入7,112,151 tokens、输出260,523 tokens，最大单次请求360,371字符。109次transport均为complete；失败是结构化内容错误，不是provider网络错误。一个肿瘤结构化完成请求缺少usage，故为已记录API用量而非完整账单保证。
- **药学口径纠正**：与R2台账相同的`node_label=oncology-pharmacy-specialist`口径下，R3为49次、输入4,436,267、输出105,324；R2为20次、1,695,464、48,495。若把结构化helper全部归入，R3为50次、4,469,772、170,860，R2为22次、1,712,922、54,344。此前“50 vs 20”混用了两种口径，不能作为严格对比。
- **初稿触发修订**：31次初稿provider请求、60次工具调用后，首个`OncologyPharmacyOutput`引用本专科不存在的`po_e05`，被`SpecialistOutputRejected`拒绝；可用ID是`ph_01...ph_12/ph_p1...ph_p4`。直接schema repair虽得到可保存Output，仍有8项findings：不存在的`po_e05/cl_251f4bc139293647`、`ph_p1...ph_p4`四条患者事实缺少准确连续原句、`P-04/P-05`两项取证义务未执行，因此进入一次稳定修订。
- **一次修订为何变成18次请求**：恢复93条历史消息和61个既有工具调用；message 94约第4,646字符处确有`TASK-SCOPED PRIOR PHARMACY OUTPUT`，且明确说明旧对象由Python保留、不要读取`/conversation_history/`。因此不是旧Output漏传。模型仍新增16次工具调用，其中15次用不同offset读取自己的会话历史，offset 2566还重复一次；`read_file`不经过相同工具调用的exact dedup，不同offset也不会命中完全相同调用去重。trace没有记录模型主观理由，只能确认软指令未约束实际工具行为。
- **修订与恢复为何仍失败**：约10,592字符的`StablePharmacyRevisionOutput`把两个义务ID都写成`P`，触发确定性重复ID拒绝，未保留Skill要求的`P-04/P-05`。随后task-scoped `OncologyPharmacyRecoveryOutput`请求输出65,536 completion tokens，JSON仍未闭合并重复“参考已退热（无发热）”。恰好65,536 tokens与输出上限事件一致，但ledger未保存finish_reason，故上限只是高一致性假设，不是已证明事实。预算耗尽后按既有stable source stop终止。
- **R3未执行citation verify、claim审核或holistic报告审核，evidence-audit请求为0。** 因此R3本身不能评价SYS-012；新审核实测见上一节。R3相对R2的原始总量还受到执行范围更短影响，不能当作同范围效率通过。当前证据把瓶颈分为两个独立部分：R2保存报告上的下游审核已由105次降到23次；R3上游药学契约遵循与历史回读仍使病例在审核前失败。
- 机器可读结果：`execution_metrics.json`（含完整失败时间线和两种药学口径）与`traces/mdt_session_92a0dc16/final_checks.json`。未为重跑而放宽结构、证据或安全约束。

### SYS-013 R3 真实 patch 零模型回放

- 只读加载R3药学trace，取message 129的真实StablePatch及message 94的任务范围/旧Output。原提交两个义务ID均为`P`；新schema不再向模型暴露该字段，Python恢复为`P-04/P-05`。两行的`option_ids/drug_or_regimen/purpose/explanation`与原提交逐项相同，模型调用为0。
- 这直接消除了R3的重复义务ID拒绝面，并避免为身份歧义追加模型修复。`read_file`同步/异步可见性与执行拒绝、合法/非法跨专科引用、同签名歧义删除、新义务执行守卫、材料性finding Gate 1失败均有离线反例。
- 尚未重跑整病例，因此不能声称15次历史回读在真实模型中必然消失、最终长JSON不再失败或药学49次请求已经下降。保存R2报告的新版真实审核与独立审计结果另记，不覆盖旧结果。
- 独立审计闭合后，候选版本冻结于`workspace/traces/sys013_acceptance_candidate_20261128/`：`source_manifest.json`记录236个运行/测试源码文件的SHA-256、HEAD、病例、模型和传输配置，`RUNTIME_AND_TESTS.tar.gz`保存对应源码；该候选版本不等于验收通过。boyue连通性探针实测返回OK。

### SYS-013 冻结候选 Case8 终态（未通过）

- 路径：`workspace/traces/case8_sys013_acceptance_20261128/`，session `mdt_session_b01f6c83`。使用标准graph入口、同一Case8/boyue模型及300/180秒、SDK retries 1、无整病例重试配置；运行1455.246秒（24.25分钟），退出码2，无JSON/Markdown终稿或研究报告，Gate 1/2/3未执行，无残留graph进程。
- 五个临床专科均完成；分子和肿瘤分别经过有界结构化恢复。药学初稿35次工具调用后有四项结构/引句问题，进入一次stable修订。修订在首个模型请求前因两个同名`SpecialistToolVisibilityMiddleware`被真实框架工厂拒绝，随后清理路径出现`UnboundLocalError`；本次修订0次模型请求、0次工具调用、0条有效新Output。剩余findings不能解释为临床修订失败。
- 原终态仍由通用`sa_completion` exhausted文案停止；SYS-014修复后对该保存终态做零模型只读回放，得到既有stable stop及END，未修改checkpoint。原运行事实保留，不回写为修复后运行。
- 逐请求ledger：90次请求均complete，输入4,754,086 tokens、输出193,481 tokens，最大请求250,712字符。两个structured-completion helper未提供token usage，因此这是已记录用量而非完整账单保证。运行清单`run_manifest.json`已落账为`terminal_execution_failure`；这次结果不计验收通过。

### SYS-014 冻结候选 Case8 终态（未通过）

- 路径：`workspace/traces/case8_sys014_acceptance_20261128/`，session `mdt_session_2edb1ab0`。使用标准graph入口、同一Case8/boyue模型及300/180秒、SDK retries 1、无整病例重试配置；运行1247.463秒（20.79分钟），退出码2，无JSON/Markdown终稿或研究报告，Gate 1/2/3未执行，无残留graph进程。`run_manifest.json`已更新为`terminal_failure_no_report`，不能用稳定停止文案冒充验收通过。
- 五个临床专科均完成；分子和肿瘤各经过一次有界结构化完成。药学初稿42次工具调用后进入一次stable修订；修订实际执行约12次provider请求，未再发生重复middleware、清理异常或`read_file`历史回读。这证明SYS-014三个执行修复进入了真实路径，但不等于病例通过。
- rev1真实StablePatch把P-05呋喹替尼写成`fruquintinib`，P-06左甲状腺素写成`levothyroxine`；P-06还把同一`interaction`义务从原两个options合法扩至三个，新增`opt_a_ivo_hold_chemo`。旧匹配器要求同药名，或同purpose加option集合完全相等，因此拒绝恢复已有ID并报`Unresolved stable pharmacy evidence obligation identities`。这是修订身份恢复失败，不是无证据放行。
- SYS-015当前修复只允许同purpose且非空prior options是candidate options子集时进入既有唯一匹配；不按位置猜测，多个兼容prior仍失败关闭。真实保存patch的零模型apply已越过身份错误，随后因模型替换matrix漏掉`opt_f_trial`被既有完整覆盖校验拒绝；不自动补matrix、不放宽覆盖，交由既有单次有界contract repair在下次真实运行验证。
- 逐请求ledger：79次、79个唯一request ID，全部complete；记录输入5,083,686 tokens、输出156,230 tokens，最大请求408,677字符。一个structured-completion helper未提供usage，故为已记录用量而非完整账单保证。普通药学node label为30次、输入2,847,965、输出93,046 tokens。SYS-014失败记录与后续SYS-015候选分开保存。

### SYS-015 冻结候选 Case8 终态（未通过）

- 路径：`workspace/traces/case8_sys015_acceptance_20261128/`，session `mdt_session_8f950ed5`。标准graph入口、同一Case8/boyue模型、brain/subagent 300/180秒、SDK retries 1、无整病例重试；运行3770.850秒（62.85分钟），退出码2。无JSON/Markdown终稿或研究报告，Gate 1/2/3均null，无残留graph进程。`run_manifest.json`已落账为`terminal_failure_no_report`，本运行不是验收通过。
- 影像、分子、神外、放疗完成；肿瘤初稿在66次工具调用后发生`ReadError`和`RemoteProtocolError`，经两次定向修订通过结构门。药学初稿56次工具调用，stable rev1未再回读历史；P-05/P-06英文化和option合法扩展的身份恢复已越过，最终药学Output有效且SA completion PASS。
- 唯一未闭合项为`binding_ph_ivi_identity`：claim引用`fetch_evidence_receipt`的`E465c5b94428d4420`，其父`normalize_drug_name_skill(依沃西单抗)`确实返回`matched_alias/status=success`及545字正文。10个源修复任务中9个resolved、此1个unresolved；stable一次修订耗尽后按既有`clinical_source_repair`停止，未放行引用。
- 逐请求ledger：100次、100个唯一request ID，98 complete、2 error（均为肿瘤provider传输失败）；记录输入5,618,088 tokens、输出323,691 tokens，最大单次432,160字符。两个失败请求无usage，故为已记录用量而非完整账单保证。普通肿瘤35次/输入1,909,803/输出103,218；普通药学30次/2,574,486/106,467；`call_specialist_revision`2次/107,859/52,869。总修订3次：肿瘤2、药学1。

### SYS-016 规范化元数据的撤回修复（真实Case8未通过）

- 只读核对保存回执、`handoff.successful/positive_evidence`及既有契约后确认：父调用并非失败，但`normalize_drug_name_skill`被有意定义为操作元数据而非正面药学正文；真实claim又包含机制/安全身份描述。因此不把成功规范化升级为临床证据，不放宽EGR或引用绑定。
- 实际缺陷是通用`parent_receipt_has_no_successful_evidence`仍指示重新执行search/label/read，导致模型在同一正确read上重复消耗。SYS-016仅把直接与read-parent规范化引用明确分类为`normalization_metadata_is_not_clinical_evidence`，仍拒绝绑定；recovery改为使用既有`withdraw_claim_ids`、清理授权关联、填写撤回披露，规范名留在`medication_reconciliation`，标签/临床来源缺口留在findings/limitations。
- `skills/evidence_reliability/tests/unit/test_handoff.py`增加真实依沃西单抗形状和直接handle绕过反例；既有失败标签、partial及正向证据规则不变。初次关联回归180项通过；标准单元、节点、专科、triage及完整evidence-reliability套件为 **2190 passed, 2 skipped in 102.14s**。SYS-015保存state的真实`ph_ivi_identity`零模型复验仍为verified=0/failed=1，但错误和recovery已变为确定撤回路径。
- 用真实rev1 Output、原始任务和真实receipts做零模型撤回应用：按任务授权清理`evidence_support_matrix/medication_reconciliation/option_reviews/eligibility_and_safety/findings`后，`ph_ivi_identity`删除、悬挂引用为0、披露保留；未修改其他临床规则。该复验证明撤回路径可执行，不是新病例通过。
- 首轮独立对抗审计未发现证据误放行，但发现两项中危集成缺口：完整Output恢复投影会丢弃撤回字段；legacy局部修补仍可能对规范化错误换柄/重读。现已让recovery schema及projection显式保留`withdraw_claim_ids/withdrawal_disclosure`，apply仍做授权/披露/悬挂引用检查；该原因不再进入局部换柄，legacy直接normalize也拒绝；增加人读任务说明和正文清理要求。审计还提示只删claim不足以撤回正文中的机制/安全表述，已写入明确recovery，真实独立审核仍需验证。
- 修复后关联回归 **536 passed in 15.11s**；标准单元、节点、专科、triage及完整evidence-reliability套件 **2194 passed, 2 skipped in 98.87s**。真实rev1数据另完成`OncologyPharmacyRecoveryOutput→动态schema→完整Output投影→apply`零模型链路，撤回字段保留、目标claim删除、悬挂引用为0。该链路验证不代替真实模型或整病例。
- 增量独立审计确认两项中危及legacy直柄/人读说明缺口均已闭合，无未闭合高危或中危；撤回字段穿过recovery、projection、StablePatch和apply，越权撤回仍失败关闭，未增加预算或绕过独立审核。保留低危/残余风险：通用legacy提示字段不完全一致、正文语义清理依赖独立审核、真实整病例覆盖尚待取得，不为这些残余风险放宽准入门。
- 审计后重新冻结`workspace/traces/sys016_acceptance_candidate_20261128/`；236份源码与SYS-015相比仅11份预期运行/测试文件变化，归档、manifest和工作树逐字节复核一致，归档SHA-256为`1f9b140fdc79474a887b5a954265d591dfb6e52c17a9b0fc7e0d636a3c95a8d6`。旧临时归档指纹已废弃。
- SYS-016真实Case8已结束：`workspace/traces/case8_sys016_acceptance_20261128/`，session `mdt_session_4e35258e`；同一输入、boyue模型、300/180秒、SDK retries 1、无整病例重试，不复用旧checkpoint。运行1714.269秒（28.57分钟），退出码2，无JSON/Markdown终稿或研究报告，Gate 1/2/3均null，无残留graph进程；`run_manifest.json`为`terminal_failure_no_report`，本运行不计验收通过。
- 药学初稿连续3轮duplicate-only、累计13次重复工具后由直接结构化完成取得Output；6个validation finding、0个binding finding，进入唯一一次stable修订。SYS-015的规范化元数据binding问题未复现；rev1确实提交7条义务及患者引句、option关联和limitations修正，但运行时删除其ID后按药名/purpose/option/位置猜测，无法同时表达英文药名修正、呋喹替尼`po_opt2→po_opt3`、option扩展和新增/删除，最终报`Unresolved stable pharmacy evidence obligation identities`并在`sa_completion`停止。这是身份恢复失败，不是药学任务未执行，也不是证据约束放宽。
- 92次唯一请求全部complete；记录输入5,926,525 tokens、输出249,042 tokens，最大单次409,368字符。普通药学32次、输入2,934,957、输出81,305 tokens；另有一个structured helper无usage，因此不是完整账单保证。真实rev1还存在“revision note称撤回P-04/P-07却提交同临床类别新行”等一致性问题，显式ID只负责准确表达保留/修改/新增，不能替代既有撤回校验和独立临床审核。

### SYS-017 显式义务身份（真实 Case8 未通过）

- 修改`schemas/pharmacy.py`、`core/stable_pharmacy_revision.py`、`core/v9_orchestrator_graph.py`、`skills_sa/oncology_pharmacy_sa/SKILL.md`及对应测试：删除`restore_recovery_obligation_identities`及药名/purpose/option签名、位置匹配；三条完成/恢复路径统一要求保留或修改行复制精确旧ID。真正新增行仅在授权整表替换写`NEW`，Python分配最小未使用`P-xx`；ID-scoped upsert不得新增。Skill中的旧中文指令也已同步，避免模型同时收到“不要提交ID”和“复制旧ID”的矛盾要求。
- 缺失、空白、周围空白、重复、未知、越权旧ID均失败关闭；完整恢复即使随后会投影掉越权行，也不能绕过身份检查。无授权`evidence_obligations`字段时不凭空增加义务任务；旧行药名、purpose、option、说明和行序变化不触发重绑定。既有真实执行回执、未执行新义务拒绝、整表删除的来源不匹配与完整披露校验保持不变。
- 新增SYS-016形状回归：同一整表含中英文药名修正、`po_opt2→po_opt3`、option扩展、重排和`NEW`，验证旧ID不交换、新增ID不碰撞；另有缺ID、重复、未知、越权、scoped NEW、完整恢复及执行/撤回归档反例。删除只验证旧猜测算法的冗余测试，不删除安全门测试。提示同步后的关联回归 **549 passed in 7.41s**、标准套件 **2191 passed, 2 skipped in 98.10s**只覆盖该审计前快照，不冒充最终修复结果。
- 首轮独立对抗审计未发现已证实的高危安全绕过，但发现三项中危及一项低危：contract/full recovery可将已授权义务表提交为`None`并仅改limitations；原始prior缺/重ID抛普通`ValueError`而多买一次无效模型修复；后续`NEW`可复用limitations中已披露撤回的ID；旧checkpoint专用旁路仍会改写重复占位ID且与正常apply不一致。
- 主Agent逐项复现并修复：授权scope下`rows=None`直接失败关闭；prior身份错误统一为`StablePharmacyIdentityError`；新增ID保留当前及`disclosed_withdrawal_ids`识别的已撤回ID；彻底删除旧自动改名旁路，合法`NEW`只走正常恢复与apply。曾尝试projection后用动态Stable schema终检，但真实回归显示它会把可省略的授权引用误变必填，已撤回该过度修复，仍由明确guard拒绝漏交义务表。未改执行回执、撤回披露、独立审核、修订预算或Gate。
- 首轮审计修复后的中间快照曾达到关联552项、标准2194项通过；增量复核又发现scoped `[]`漏交和坏prior在省略/空义务表时仍可能购买repair两项中危。最终把raw prior身份预检移到apply最前，scoped省略/`None`/`[]`均失败关闭，full直接StablePatch仍允许合法的limitations-only省略，full `[]`仍交撤回校验，完整recovery的显式`None`仍由guard拒绝。
- 最终独立复核确认上述两项及首轮全部发现闭合，无未闭合高危或中危；`disclosed_withdrawal_ids`只保留ID，不改写临床内容或扩大撤回权限。最终stable药学单文件 **153 passed in 1.64s**，关联套件 **560 passed in 7.97s**，标准套件 **2202 passed, 2 skipped in 99.25s**；`git diff --check`通过。相对SYS-016仅五份受控文件变化。
- SYS-017冻结于`workspace/traces/sys017_acceptance_candidate_20261128/`，236份受控源码和测试，归档SHA-256为`78243f13b2948ab5c5814f22248d637f62a20264d9ddc8b05a0b73b12fb20047`；tar内文件与工作树逐字节一致，未创建git commit。
- 真实Case8目录`workspace/traces/case8_sys017_acceptance_20261128/`，session `mdt_session_4b97ec30`。同一输入、boyue模型、300/180秒、SDK retries 1、全新checkpoint且无整病例重试；运行4926.198秒（82.10分钟），退出码2，无残留graph进程，无JSON/Markdown终稿或研究报告。`final_report_present=true`仅指checkpoint中的当前草稿，不是发布产物；Gate 1=false、Gate 2/3=null，终因`current_report_audit_incomplete`和override budget exhausted停止。
- 药学目标修复已真实生效：初稿65次工具调用后有7个validation finding、0个binding finding；唯一一次stable rev1成功，Submitted Revision Review为7/7 resolved、0 open，修订后药学validation/binding均为0，不再出现义务身份无法恢复。38个覆盖信号经主席仲裁未追加SA修订。
- 最终审核73/77条claim有结论；`active_claims_012`中的`ph_15/ph_16/ph_17/ph_20`首次与repair响应均只因`audit_comments`超过240字符被Pydantic整批拒绝。两次都是`string_too_long`，没有传输失败、错误claim ID或空支持结论证据；该说明文字长度并非临床安全条件，却使审核coverage不完整、EGR/SCR不可解释并消耗报告修订预算。终态证据保存在`audit_diagnosis.json`、`session_state.md`和`pharmacy_trace.json`。
- 171次唯一模型请求全部transport complete；已记录输入7,573,776 tokens、输出449,439 tokens，最大单次578,226字符。9个请求无usage，故不是完整账单保证。普通药学27次/输入2,733,014/输出114,398，evidence audit 59次/输入717,070/输出232,939，最大请求来自failure arbitration。完整逐标签数据见`execution_metrics.json`。

### SYS-018 删除审核说明长度的非必要硬失败

- 仅修改`core/audit_identity.py`和`tests/unit/test_holistic_audit_contract.py`：删除`RawAuditFinding.audit_comments`的`max_length=240`，保留非空schema约束及“至多240字符”的软提示；不截断说明，不改变claim ID、支持/适用性、revision handoff、raw response、EGR/SCR、恢复、预算或Gate。节点级回归证明长说明下的临床判断一次完成且不再购买批内repair。
- 独立对抗审计确认首次、批内repair、同报告recovery和兼容路径共用同一schema；缺行、空列表、错误/乱序ID、非direct仍preserve、空替换及重复原文替换均继续失败关闭，不支持判断即使coverage complete也不会使SCR/Gate通过。无未闭合高危或中危。既有纯空白评论校验和理论receipt体积列为低危边界，不在本次扩大改动。
- 关联回归 **147 passed in 8.12s**，标准套件 **2202 passed, 2 skipped in 103.00s**。SYS-018冻结于`workspace/traces/sys018_acceptance_candidate_20261128/`，236份受控源码/测试仅上述两份相对SYS-017变化，归档SHA-256为`5ab73daf93c54f2eec9d16e888d91aa56075f9fae9b32513adda1dfd7e382c04`，tar与工作树逐字节一致。冻结不等于真实Case8验收通过。

### SYS-018 冻结候选 Case8 终态（未通过）

- 路径：`workspace/traces/case8_sys018_acceptance_20261128/`，session `mdt_session_3fa12bef`。标准graph入口、同一Case8/boyue模型、brain/subagent 300/180秒、SDK retries 1、全新checkpoint且无整病例重试；运行4185.529秒（69.76分钟），退出码2，无残留graph进程，无JSON/Markdown终稿或研究报告。`run_manifest.json`已落账为`terminal_failure_no_report`；Gate 1/2/3均null，报告生成与审核未执行，因此本次真实病例没有覆盖SYS-018的长审核说明路径。
- 五个临床专科完成；药学初稿累计31次工具调用并发生ReadError/RemoteProtocolError等3次传输失败，最终未产生有效Output。唯一一次stable rev1通过直接结构化完成取得完整Output，但hydration报`obligation_has_no_selected_source_component:P-04`并失败，`formal_repair_attempted=false`；stable修订耗尽后按既有source stop终止，3个源任务为两个unresolved、一个pending。
- P-04实质原因是模型把贝伐珠单抗围手术期义务绑定到`po_o3`，而当前`po_o3`唯一药物组件是fruquintinib；完整option定义已存在于修订支持上下文，不是上下文缺失。模型不能靠猜测映射option，运行时也不得自动改药名、换option或删除义务。
- 同一候选另有7条患者事实引句不合格：`ph_pt_regimen_cycle1/ph_pt_cycle2_ivon/ph_pt_hb/ph_pt_surgery_bev/ph_pt_htn_stopped/ph_pt_aed_unrecorded/ph_pt_weight`。它们使用“病历原句”包装、解释、多段拼接或省略号；现有canonicalizer对保存Output的零模型回放规范化成功数为0。这7条不是外部证据回执丢失；日志笼统归为missing receipt的文案不等于实际原因。
- 完整Output路径在hydration ValueError后直接失败，没有stable patch路径已有的一次契约修复；患者引句canonicalize又只在hydration成功后执行。SYS-019将只补这个入口：提供精确错误、紧凑source-option组件映射和已识别患者引句问题；仍重新执行hydration、撤回/新未执行义务拒绝、引用绑定和独立审核。若同次调用已购买直接结构化恢复，不追加第二个模型修复，而在直接完成上下文中预防性提供相同映射和引句约束。
- 逐请求ledger：98次、98个唯一request ID，95 complete、3 error（均为药学传输错误）；记录输入4,972,845 tokens、输出244,181 tokens，最大单次294,387字符。5个请求无usage，故为已记录用量而非完整账单保证。普通药学19次/输入1,305,171/输出28,915；总SA修订1次，无失控重复修订。机器可读证据见`execution_metrics.json`、`revision_diagnosis.json`、`audit_diagnosis.json`和`pharmacy_trace.json`。

### SYS-019 完整 Output 的一次窄契约修复（待真实验收）

- 相对SYS-018仅修改`core/v9_orchestrator_graph.py`、`schemas/pharmacy.py`、`tests/unit/test_stable_pharmacy_revision.py`。完整药学Output因可识别的source-option组件映射错误而hydration失败时，若同次调用尚未购买直接结构化/schema恢复，允许一次无工具窄修复；直接恢复路径预先获得紧凑option组件映射与患者引句约束，之后不得再购买hydration repair。第二次hydration、引句、binding或撤回失败均直接记录失败，不增加第二轮药学修订。
- 修复模型不再收到或重写整份Output，只能返回指定既有obligation的`option_ids`、显式撤回ID及披露、指定患者claim的连续原文引句。Python保留药物原文、purpose、explanation、所有claim/handle/receipt和无关字段；revision修复先检查任务scope，撤回另需output-wide obligation/limitation授权。撤回披露由Python追加到旧limitations，并逐ID检查撤回动作、原因、剩余限制和明确下一步。
- 独立对抗审计首轮实际复现同ID换药、弱披露和scope外撤回；修复后次轮又复现括号联合药物及`or→+`身份碰撞。最终通过删除药物文本编辑能力而非新增复杂规范化器闭合。第三轮确认恶意药物/purpose/explanation/evidence字段均不应用，无未闭合高危或中危。窄scope的新claim引句仍失败关闭；既有特殊组合原文解析边界不在本次扩大修改。
- 保存SYS-018真实Output、真实options/receipts的零模型replay以合法小修复对象撤回无当前组件的P-04并修正7条引句，完整hydration、撤回及新未执行义务校验通过，剩余义务P-01/P-02/P-03、患者引句finding为0。结果：`workspace/traces/case8_sys018_acceptance_20261128/sys019_zero_model_replay.json`；这是确定性路径证据，不是真实模型或临床通过。
- 最终关联回归 **875 passed, 1 skipped in 10.77s**，标准套件 **2211 passed, 2 skipped in 99.27s**，`git diff --check`通过。SYS-019冻结于`workspace/traces/sys019_acceptance_candidate_20261128/`，236份受控源码/测试，tar与工作树逐字节一致，归档SHA-256为`7a5aae6477ca96684041bf3649b13fffe411cb74e17fd1260b75857c769f0a73`；未创建git commit。冻结不等于验收通过。

### SYS-019 冻结候选 Case8 终态（未通过）

- 路径：`workspace/traces/case8_sys019_acceptance_20261128/`，session `mdt_session_61b80834`。标准graph入口、同一Case8/boyue模型、brain/subagent 300/180秒、SDK retries 1、全新checkpoint且无整病例重试；运行1160.67秒（19.34分钟），退出码2，无JSON/Markdown终稿或研究报告，Gate 1/2/3均null。PID 15476已退出，进程复核为0；`run_manifest.json`已落账为`terminal_failure_no_report`，本运行不是验收通过。
- 药学一次stable rev1把既有义务P-06/P-07都提交成占位`P`，触发精确旧ID校验并失败；初次的9个finding是7条安全规则缺来源关联及P-06/P-07未执行，不是9条患者引句。修订预算耗尽后按既有stable source stop在`sa_completion`停止，未发布终稿。
- 66次唯一模型请求全部complete；记录输入3,723,471 tokens、输出131,666 tokens，最大单次355,902字符。3个structured helper无usage，故为已记录用量而非完整账单保证。普通药学12次/输入1,040,124/输出41,463 tokens，总SA修订1次，无失控重复修订。逐请求数据见`execution_metrics.json`。
- SYS-020对真实保存rev1做零模型回放：仅在药物原文、purpose、option集合完全相等且候选唯一时恢复占位ID，得到P-01至P-07，apply与hydration通过；仍有P-06/P-07两个`clinical_review` finding，不能据此认定病例已可继续。结果见`sys020_zero_model_replay.json`。

### SYS-020 精确身份恢复与真实回执匹配（冻结候选，待真实验收）

- 相对SYS-019实际有7份受控文件变化：`core/stable_pharmacy_revision.py`、药学`review_contract.py`、药品别名表及四份对应测试；`core/pharmacy_output_hydration.py`最终与父候选字节一致，不列入变更。ID-scoped修订中的占位`P`只在候选已授权、未被显式占用，且`drug_or_regimen/purpose/option_ids`逐项完全相等且唯一时恢复旧ID；歧义、变更签名、越权和显式冲突继续失败关闭，full-scope不变。
- “链接本输出ph_ claim”任务允许读取并链接既有药学claim，但只有被本次授权目标临床行实际引用的既有claim才获得upsert权限；撤回范围在扩展前冻结，链接不授权撤回或派生无关行写权限。真实rev1新增6条并修改4条既有claim，这4条均由目标规则实际引用。ID-scoped临床行重复身份在应用前拒绝，避免先借链接取得权限再改链；引用列表及义务占位`P/NEW`不由该重复行规则误伤。
- P-06根因是`_target_names`把`如daraxonrasib/RMC-6236类`整体作为名称，而真实`pharmacy_label_lookup(daraxonrasib)`回执无法匹配。别名表只加入可信`daraxonrasib = RMC-6236`；仅在两端均被别名表识别为同一canonical且无否定语境时拆分示例名，不推断其他类级药物身份，不把`osimertinib/RMC-6236`等不同药物拆开，也不把失败正文变成成功。
- `fulfilled`被确定性降级为`partial_content`后仍执行药物身份、来源组件、途径和jurisdiction核验，避免示例药成功正文遮蔽类级身份错误；完整章节逐项回读和“完成声明”检查只适用于`fulfilled`。合法partial测试补齐上游carboplatin组件，保留空回执、错药、错专科和伪造回执负例，没有为空组件方案放开绕过。
- SYS-019真实patch零模型回放：P-06/P-07恢复正确；P-06绑定真实句柄`Ea6d0ee7280e7d611`并成为`attempted_failed`，原DailyMed正文BrokenPipe/openFDA 404披露不变。P-07未具名抗癫痫药仍为`not_attempted`且只有`wv_f1b93109a4f901ad`一个`clinical_review` finding，不伪造执行；既有独立审核可对无法完成且已披露的限制判`blocked`，稳定admission要求精确Output身份及报告warning披露。结果：`workspace/traces/case8_sys019_acceptance_20261128/sys020_zero_model_replay.json`。
- 最终独立审计复现了“未使用/未采用/不用/不应使用/不可使用”等词表外否定仍继承示例药回执的中危；现已在完整`part`上覆盖这些形式及`未曾使用/不再使用`，并为7种表述增加完整hydration→review负例。最终复核确认五种原反例、括号内否定、重复ID改链、示例药成功正文和真实rev1回放均闭合，无未闭合高危或中危。
- 最终药学专项 **437 passed, 1 skipped in 3.11s**，标准套件 **2230 passed, 2 skipped in 102.83s**。SYS-020已冻结于`workspace/traces/sys020_acceptance_candidate_20261128/`，236份受控源码/测试与SYS-019相比仅上述7份变化，归档SHA-256为`e85e6c97cc643f012ca61a05cd0c0aff4fe6e666f39bd1f235c0966a79685e31`，tar与工作树逐字节一致，未创建git commit。
- 真实Case8已于`workspace/traces/case8_sys020_acceptance_20261128/`完成，session `mdt_session_676ed97c`，PID 20551；同一输入、boyue模型、300/180秒、SDK retries 1、全新checkpoint、无整病例重试。运行1997.182秒（33.29分钟），退出码2，无JSON/Markdown终稿或研究报告，Gate 1/2/3均null；精确进程复核无残留，`run_manifest.json`已落账为`terminal_failure_no_report`，本运行不是验收通过。
- 药学初稿25次工具调用、10个validation finding、0个binding finding；唯一一次stable rev1把irinotecan的purpose从implementation改为safety，药物原文及`option_ids=[PO-3]`不变，但SYS-020把purpose也当作占位ID身份而整批拒绝。90次唯一请求中89 complete、1个分子专科`APIConnectionError`；记录输入4,928,236、输出214,251 tokens，最大请求357,813字符，3个请求无usage。详见`execution_metrics.json`与`revision_diagnosis.json`。
- SYS-021使用上述真实rev1零模型回放：保留“药物原文+purpose+option”全等优先匹配，再允许“药物原文+option”唯一匹配恢复旧ID；purpose仍按临床字段修订，授权、歧义、显式占用和越权校验不变。加入可信irinotecan盐型/中文别名后，apply与hydration已恢复P-01至P-06且binding findings为0；但完整review仍误报P-04/P-05身份。逐项诊断确认irinotecan仅被未知Bluepoint厂家和hydrochloride标题词拦截，bevacizumab仅被VEGZELMA、生物类似药后缀-adcd和Celltrion标题词拦截，两者active/canonical/route均已匹配。修复这些误报前不冻结、不启动新真实病例。

### SYS-021 目的变更、真实标签身份与行序串案闭合（冻结候选，真实 Case8 未通过）

- 相对SYS-020仅6份受控文件变化：stable修订身份恢复、标签身份解析、药品别名表及三份对应测试；药学execution/review契约最终与父候选字节一致。两阶段占位恢复先匹配完整purpose，再只在无全等候选时按药物+option唯一恢复；独立审计发现“两个相同purpose占位竞争一个全等ID后会交换正文”的中危行序串案，已改为全等候选被占用即失败关闭，正逆序和显式占用均拒绝。正常purpose修订及SYS-019回放不回归。
- `reconcile_drug`仅在来源声明活性成分/通用名解析为目标药时归一完整盐型短语；已知品牌括号内允许规范4字母生物类似药后缀，加入可信Vegzelma别名和真实厂家Bluepoint/Celltrion。组合、否定、未知品牌、错active/canonical、其他药厂家及错途径负例全部保留。曾尝试删除厂家白名单，被nivolumab厂家负例立即阻止并撤回。
- 审计所列低危边界保留：失败/策略阻断回执的标题不走完整品牌复核，但失败回执不能形成CitedClaim或正面治疗证据。尝试对失败回执新增标题复核会把合法浓度`450 MG/45 ML`误伤为复方，也会改变既有blocked-by-policy语义，因此未纳入本候选。
- 最终专项 **400 passed, 1 skipped in 2.51s**，标准套件 **2238 passed, 2 skipped in 103.23s**，`git diff --check`通过。真实SYS-020 rev1完整零模型回放仅剩P-01依沃西单抗真实检索失败的clinical_review，P-04/P-05身份误报及binding finding均为0；结果见`workspace/traces/case8_sys020_acceptance_20261128/sys021_zero_model_replay.json`。SYS-019旧回放仍仅P-07 clinical_review。
- 增量独立审计确认原中危闭合，无未闭合高危或中危。SYS-021冻结于`workspace/traces/sys021_acceptance_candidate_20261128/`，236份受控源码/测试，归档SHA-256为`39891dc76772b90264342af05096ceb73829cd58482734f33349d6d07cc876fc`，tar与工作树逐字节一致，未创建git commit。
- 真实Case8已于`workspace/traces/case8_sys021_acceptance_20261128/`完成，session `mdt_session_3fd74080`，PID 23894；同一输入、boyue模型、300/180秒、SDK retries 1、全新checkpoint、无整病例重试。运行1222.872秒（20.38分钟），退出码2，无JSON/Markdown终稿或研究报告，Gate 1/2/3均null；精确进程复核无残留，`run_manifest.json`已落账为`terminal_failure_no_report`，本运行不是验收通过。
- 药学初稿43次工具调用、18个validation finding、0个binding finding；一次stable rev1提交完整Output，其中已授权P-01依沃西单抗义务保持药物及`option_ids=[PO-OPT-1,PO-OPT-2]`不变，purpose由safety改为implementation且ID为占位`P`。SYS-021恢复器本可唯一恢复P-01，但完整Output入口先把所有`P`当未知ID拒绝，后续projection/restore没有执行；StablePatch入口没有这层不一致。修订耗尽后按既有stable source stop终止，未发布终稿。
- 69次唯一请求中68 complete、1个药学`APIConnectionError`；记录输入3,773,381、输出180,946 tokens，最大单次468,166字符，2个请求无usage。逐请求数据见`execution_metrics.json`，真实prior/patch、任务和停止状态见`revision_diagnosis.json`。SYS-022只统一完整Output与StablePatch的身份验证入口，不增加修订预算、不改绑定或安全门。

### SYS-022 完整 Output 与 StablePatch 身份入口统一（冻结候选，真实 Case8 未通过）

- 相对SYS-021仅2份受控文件变化：`core/v9_orchestrator_graph.py`和`tests/unit/test_stable_pharmacy_revision.py`；`core/stable_pharmacy_revision.py`最终与父候选字节一致。ID-scoped完整Output预检不再把所有占位`P`直接拒绝，而交给同一个确定性恢复器验证；两个完整Output入口在投影前调用同一恢复器，避免投影按旧ID白名单丢弃可唯一恢复的行。显式未知/重复/越权ID、scoped `NEW`、full-scope `P`继续失败关闭。
- 独立对抗审计首轮发现两项中危：只修limitations时被无关义务误拦，以及full-scope `NEW`被提前分配后二次恢复误拒。现已只对ID-scoped字段执行投影前恢复；无义务权限和full-scope保持原投影，NEW仅在apply唯一分配。两个入口、多个NEW、未执行NEW拒绝、显式占用及同purpose占位正逆序均经独立复现；最终无未闭合高危或中危，未增加模型修复或修订预算。
- 药学专项 **182 passed in 1.82s**，最终标准套件 **2246 passed, 2 skipped in 103.37s**，`git diff --check`通过。SYS-019/020旧零模型回放保持原结果。SYS-021真实保存Output的SYS-022回放已从`P`唯一恢复P-01、保留purpose=implementation及原药物/options；随后被既有`revision_introduces_unexecuted_obligations:P-01`拒绝，因为模型仍提交未执行状态。没有伪改检索状态，也不声称该旧Output已通过binding或完整review；结果见`workspace/traces/case8_sys021_acceptance_20261128/sys022_zero_model_replay.json`。
- SYS-022冻结于`workspace/traces/sys022_acceptance_candidate_20261128/`，236份受控源码/测试，归档SHA-256为`48a419a9b2a7182115a7e8784a27807d9942ce42852458279630f20ce719bba8`，tar与工作树逐字节一致，未创建git commit。冻结不等于真实验收通过。
- 真实Case8已于`workspace/traces/case8_sys022_acceptance_20261128/`结束，session `mdt_session_b35a3a46`，PID 26806；同一输入、boyue模型、300/180秒、SDK retries 1、全新checkpoint、无整病例重试。运行2467.211秒（41.12分钟），退出码2，无JSON/Markdown终稿或研究报告，Gate 1/2/3均null；精确进程复核无残留，`run_manifest.json`已落账为`terminal_failure_no_report`，本运行不是验收通过。
- 药学初稿后有唯一一次stable修订；真实提交是ID-scoped StablePatch，不是完整Output，三行均使用占位`P`，涉及P-03替莫唑胺、P-04卡培他滨、P-05左甲状腺素。该路径未经过SYS-022新增的完整Output预检/投影入口，而在既有`apply_stable_pharmacy_revision`身份恢复处失败；`formal_repair_attempted=false`，没有为StablePharmacyIdentityError追加模型修复。修订后workflow有1个validation finding、0个binding finding，按既有stable source stop在`sa_completion`结束，未放宽执行状态或引用绑定。
- 127次唯一模型请求全部complete；记录输入8,752,150、输出321,925 tokens，最大单次454,707字符，2个请求无usage，因此为已记录用量而非完整账单保证。普通药学42次/输入4,235,713/输出164,337 tokens；其中初稿33次/输入3,382,068/输出110,212，stable修订9次/输入853,645/输出54,125，说明主要消耗在初稿的持续检索与逐轮全历史重传，不只是修订。药学修订新增约12次工具调用，累计83次工具调用、129条消息。效率未改善且较上一轮显著回升，逐标签数据见`execution_metrics.json`，真实patch和停止状态见`revision_diagnosis.json`。

### SYS-023 StablePatch 闭合集合与跨专科真实读取（审计后冻结前）

- 使用SYS-022真实checkpoint、原始StablePatch、任务和160条回执做零模型回放，不重新解释或改写模型临床正文。三个占位`P`中，替莫唑胺和卡培他滨先由完整签名唯一恢复；剩下的左甲状腺素仅在授权集合全部提交、已有唯一锚定、只剩一个占位和一个未分配旧ID且purpose/options不变时恢复为P-05。单行无锚定、多歧义、集合不完整、方案变化、显式占用及未知/越权ID继续失败关闭。
- P-03/P-04的上游专科标签父回执确实被药学通过`fetch_evidence_receipt`逐节读取；旧账本只加载药学scope，导致真实读取无法接入。现所有合法回执都可解析父来源，但只有药学scope的真实read才能把跨专科parent接入attempt；终审还要求该parent和对应药学read同时被选中。上游只有parent、药学没有read，或伪造完成状态时仍拒绝，不把任意上游调用算作药学执行。
- 加入可信左甲状腺素中英文/盐型/优甲乐别名，明确不与左乙拉西坦混淆。真实P-05由此能关联已执行标签和相互作用回执，但回放仍保留`levothyroxine × ivonescimab`未执行的真实缺口，不能将P-05伪改为fulfilled。
- 回放还定位两项独立的确定性误报：撤回说明中的结构标签`local_rejected_alternatives`被当作“撤回被拒绝”；现仅忽略这个容器标签，真正`rejected/驳回/不撤回`语义仍拒绝。标签身份终审的厂家白名单把OPKO、NORTHSTAR、PREFERRED等真实厂家误判为冲突；现厂家括号只用于剥离厂家并拦截其中已识别的其他药名，活性成分、canonical、途径、组合/否定及其他产品标题药名检查不变。补齐本地缺失的nivolumab别名后，既有其他药厂家负例仍全部通过。
- 最终真实零模型回放：StablePatch apply、hydration及claim binding通过，P-03/P-04为fulfilled，P-05保持partial_content且仅有上述真实相互作用组合缺口，`binding_findings=[]`，未放宽证据、安全或Gate。结果见`workspace/traces/case8_sys022_acceptance_20261128/sys022_stable_patch_zero_model_replay.json`；这不等于真实整病例通过。
- 首轮独立对抗审计无高危，但确认厂家字段粘连其他药名可绕过冲突的中危及两项低危：陈旧授权ID泄漏`StopIteration`、厂家普通`and/plus/without`被误当组合/否定。现已用本地药品别名规范化子串覆盖粘连冲突、把组合/否定检查限定在剥离厂家后的产品标题，并让缺失剩余prior显式进入`StablePharmacyIdentityError`；真实拒绝语义和其他药厂家负例不变。
- 增量独立复核确认上述中危及陈旧ID问题在三入口闭合，随后指出跨词规范化子串会把合法厂家`SALIM TANG`误拼为Alimta。最终改为厂家原文的ASCII词边界匹配，中文/英文粘连的明确药名仍拒绝，目标自身品牌/盐型和合法厂家不受影响。最终聚焦及药学契约回归 **541 passed, 1 skipped in 3.71s**；标准套件 **2265 passed, 2 skipped in 102.56s**；`git diff --check`通过。真实SYS-022零模型回放仍为P-03/P-04 fulfilled、P-05仅缺真实相互作用组合、binding为0。
- 最终独立窄复核通过：无未闭合高危/中危或具体错误放行漏洞，直接`reconcile_drug`验证16/16，厂家跨词、粘连冲突、组合/否定及自身品牌均符合预期；独立侧handoff **68 passed**、聚焦超集 **580 passed, 1 skipped**，未修改文件。现按13份预定受控变化冻结SYS-023；冻结不代表真实Case8已经验收。
- SYS-023冻结于`workspace/traces/sys023_acceptance_candidate_20261128/`，236份受控源码/测试，较SYS-022恰好13份变化，归档SHA-256为`b58b27d9e52b5c5015616b7a12d6fa8a93d5ce9fbef15eb4db39442b7a9dd6f5`，tar与工作树逐字节一致，未创建git commit。
- 真实Case8已于`workspace/traces/case8_sys023_acceptance_20261128/`结束，session `mdt_session_8ad2d85c`，PID 31409；同一输入、boyue模型、300/180秒、SDK retries 1、全新checkpoint、无整病例重试。运行1825.706秒（30.43分钟），退出码2，无JSON/Markdown终稿或研究报告，Gate 1/2/3均null；精确进程复核无残留，`run_manifest.json`已落账为`terminal_failure_no_report`，本运行不是验收通过。
- 五个非药学专科均形成有效Output；药学初稿11次模型请求、28次实际检索/读取工具调用，hydration与binding通过，初稿只有7条患者事实连续原文引句finding。唯一一次stable修订以2次模型请求完成，7条原finding均确定性关闭，未再发生SYS-022的占位身份失败；但模型把`cond_ivo_safety_monitoring`从本地`ph_14`等引用改为上游`cl_d9b720d6e97dd8a1/cl_36220f15a518f745`后，出现1条不存在claim finding并按stable source stop结束。
- 只读终态比对确认这两个ID由模型在真实修订视图中可见，并非凭空编造：`cl_36220f15a518f745`实际位于分子专科`drug_safety_disclosures[2].citation`，`cl_d9b720d6e97dd8a1`位于`molecular_citations`。后者被接受、前者被误拒，因为`_upstream_claim_index`只扫描顶层`*_citations`，而既有`iter_specialist_claim_collections`已把嵌套安全/试验citation纳入hydration与发现。SYS-024只统一该索引与既有枚举器，未知、重复和无效上游Output仍拒绝，不改变stable预算、证据绑定或Gate。
- 58次唯一请求中57 complete、1个原发肿瘤`APIConnectionError`后由既有checkpoint恢复；记录输入3,003,659、输出184,128 tokens，最大请求367,652字符，2个请求无usage。药学13次/输入1,093,994/输出104,098 tokens，较SYS-022的42次/4,235,713/164,337明显下降，但初稿28次工具调用仍有8次已读章节重复；该效率边界另记，不与本候选正确性修复混合。详见`execution_metrics.json`、`revision_diagnosis.json`、`pharmacy_trace.json`。

### SYS-024 嵌套上游 claim 索引统一（审计后冻结前）

- 相对SYS-023仅预定修改`skills_sa/oncology_pharmacy_sa/scripts/review_contract.py`及其`test_pharmacy_contract.py`。`_upstream_claim_index`复用既有`iter_specialist_claim_collections`，使顶层`*_citations`与已hydrate的`drug_safety_disclosures[].citation/clinical_trial_options[].citation`使用同一身份清单；`valid_clinical_output`、药学自身排除、未知ID和重复ID拒绝不变。
- 新增两类嵌套真实引用接受及嵌套+顶层同ID歧义拒绝测试，旧实现两例均按预期失败，修复后相关正逆例 **15 passed**。真实SYS-023终态零模型回放只选择最新药学rev1，不复用旧rev0；回放后workflow `status=clear/findings=[]`、binding为0，`clinical_approval=false`仍保留给后续审核。结果见`workspace/traces/case8_sys023_acceptance_20261128/sys023_nested_claim_zero_model_replay.json`；这不是新真实病例通过。
- 首轮独立对抗审计排除高危错误放行、跨病例串案、伪造handle绕过和循环导入，但发现1项中危完整性缺口：嵌套claim已可用于rule，却仍被findings的旧顶层集合误报不存在。主Agent新增nested finding正例及重复反例，先在旧行为实际失败，再仅以`global_claims.update(upstream_claims)`并入同一已验证索引；歧义检查独立保留。相关正逆例 **17 passed**。
- 原审计员增量复核确认该中危闭合、无新发现及无未闭合高中危；单个nested finding通过，同/跨Output重复及未知ID均拒绝，`current_review`与`validate_review`一致，真实SYS-023 rev1仍clear。最终关联回归 **610 passed, 1 skipped in 3.46s**，标准套件 **2268 passed, 2 skipped in 104.32s**，两份变更文件`git diff --check`通过。
- SYS-024冻结于`workspace/traces/sys024_acceptance_candidate_20261128/`，236份受控源码/测试，较SYS-023恰好上述2份变化，归档SHA-256为`419c8c2aa4ada9737b90a02b60714b1b0e020a68ec876e4c423c3833495ccc15`，tar与工作树逐字节一致，未创建git commit。冻结与离线通过均不代表真实病例通过。
- 真实Case8已于`workspace/traces/case8_sys024_acceptance_20261128/`结束，session `mdt_session_a17966cc`，PID 33796；同一输入、boyue模型、300/180秒、SDK retries 1、全新checkpoint、无整病例重试。运行1567.859秒（26.13分钟），退出码2，无JSON/Markdown终稿或研究报告，Gate 1/2/3均null；精确进程复核无残留，`run_manifest.json`已落账为`terminal_failure_no_report`，本运行不是验收通过。
- 药学初稿16次模型请求、30次工具调用中10次完全重复，连续3轮duplicate-only后由既有`ToolCallLoopDetected`停止，没有结构化Output。重复集中在`fetch_evidence_receipt`的同药同章节读取；当前dedup对这类调用重放完整缓存正文及原`next_read`，而不是返回终止性重复提示。随后188,553字符的直接结构化完成请求发生`RemoteProtocolError: peer closed connection without sending complete message body (incomplete chunked read)`，未购买药学修订，graph在`sa_completion`停止。SYS-024的嵌套引用修复没有在本真实运行中获得执行机会，不能据此判定其无效。
- 原发肿瘤初稿32次请求、58次工具调用中13次完全重复，出现`SpecialistOutputRejected`，但一次直接结构化完成成功，Stage 1通过。逐请求ledger共78个唯一请求，77 complete、1 error；记录输入3,963,818、输出154,810 tokens，最大请求261,898字符，2个请求无usage，因此为已记录用量而非完整账单保证。详见`execution_metrics.json`、`revision_diagnosis.json`及`pharmacy_trace.live.json`。
- 大请求传输边界已只读确认：`utils/llm_factory.py`对超过60,000字符的请求将`LLMTransportRetryBudget.max_retries`设为0，所以本次188,553字符的直接完成没有应用环境中的SDK retries 1。是否改变该既有策略须结合原设计测试决定；下一轮优先修复已证实的重复读取反馈，不借网络失败擅自增加模型预算。

### SYS-025 区分投影恢复与失控重复（冻结候选，真实 Case8 运行中）

- 先实施“可见正文重复即抑制、投影隐藏后允许恢复”，再用SYS-024真实药学47条消息逐轮回放，立即否定了它作为本病例修复的假设：10次历史重复全部发生在原正文已被投影隐藏之后，新策略下仍为10次合法恢复、0次抑制、0字符节省。因此不能把“重复参数”直接等同为无效检索，也未冻结该中间方案。
- 最终保留可见性同步作为分类依据：每次同步/异步模型请求按精确tool call及默认参数归一化键记录“该窗口正文是否被本次投影省略”；正文仍可见的重复返回既有紧凑终止提示并进入outer loop guard，只有缓存正文确因投影隐藏而可重放的调用分类为`receipt_body_recovery`，不增加重复轮数或重复计数。合法恢复会重置连续重复轮次；空批仍保持原轮数，seeded checkpoint、并发单次执行、`next_read`、模型调用上限、证据绑定和Gate不变。
- 新增真实ToolNode、同步/异步投影、默认参数、连续重复分类及完整SA流回归；普通search重复仍在第3轮停止，同批Output确认和fallback行为不变。SYS-024真实trace零模型回放覆盖16个历史模型轮次、21次receipt调用：旧守卫最大3轮且停止，新守卫10次均识别为投影恢复、最大0轮且不停止，新增失控重复计数为0。结果见`workspace/traces/case8_sys024_acceptance_20261128/sys025_duplicate_policy_zero_model_replay.json`；这不预测真实模型随后一定提交Output，也不构成整病例通过。
- 首轮两位独立审计实际复现三类组合缺陷：无正文suppression覆盖原正文可见性、seeded checkpoint被投影重新开启正文replay、error/partial/partial raw被误当可恢复正文。新增反例均在旧实现失败；最终suppression不再覆盖body-bearing记录，seeded同时被visibility和outer recovery拒绝，replay仅接受status=success且通过投影同一个`_failed_result`判定的读取。两名原审计员增量复核确认全部闭合、无新增高中危，真实ReceiptStore同步/异步恢复、next_read和物理执行次数均符合契约。
- 最终关联回归 **288 passed, 1 skipped in 25.30s**，V9标准套件加完整evidence-reliability **2272 passed, 2 skipped in 103.74s**，变更文件`git diff --check`通过。相对SYS-024受控源码恰有5份变化：`core/tool_dedup_guard.py`、`core/clinical_sa_middleware.py`、`core/v9_orchestrator_graph.py`及两份对应测试。大请求零传输重试策略本轮未修改。
- SYS-025冻结于`workspace/traces/sys025_acceptance_candidate_20261128/`，236份受控源码/测试，冻结脚本拒绝任何超出预定5份的变化；tar与工作树逐字节一致，归档SHA-256为`f3999050369fcdd09aa80ce9c829c885b9dc1ca138cb2405df7dc98d1b249a8e`，未创建git commit。冻结不等于真实验收通过。
- 真实Case8已于`workspace/traces/case8_sys025_acceptance_20261128/`结束，session `mdt_session_a3a10c32`，PID 36837；同一输入、boyue模型、300/180秒、SDK retries 1、全新checkpoint、无整病例重试。运行1886.780秒（31.45分钟），退出码2，无JSON/Markdown终稿或研究报告，Gate 1/2/3均null；精确进程复核无残留，`run_manifest.json`已落账为`terminal_failure_no_report`，本运行不是验收通过。
- SYS-025解决了已证实的误停：药学不再被`ToolCallLoopDetected`终止，初稿20次模型请求、49次工具调用后成功产生完整Output。初稿6项finding中4项患者事实连续原文引句在一次stable修订中修复，未发生结构崩溃、身份串案或失控重复修订。药学修订3次请求、5次工具调用后提交StablePatch，随后独立submitted review完成。
- 剩余P-06/P-07不是外部服务失败：呋喹替尼回执声明单一活性成分FRUQUINTINIB、canonical fruquintinib、oral；左甲状腺素回执声明canonical levothyroxine、产品及oral，但active_ingredients为空。两者均已保持`partial_content`并披露限制、未自报fulfilled。确定性身份finding仍默认`closure_policy=mechanical_absence`，独立审核因此只能记录“真实缺陷仍存在”，即使修订指令明确允许partial_content并披露，也不能按既有`clinical_review/blocked`限制通道闭合。SYS-026只修这一策略错位：partial_content身份限制可经独立审核作为可见限制处理；fulfilled的错误身份仍保持mechanical_absence，证据绑定、安全硬门、修订预算不变。
- 81次唯一模型请求全部complete；记录输入4,669,295、输出266,628 tokens，最大单次400,623字符，0个请求缺usage。药学23次/输入2,061,114/输出104,343 tokens，占总输入44.1%；初稿约310,272字符，修订首请求400,623字符。相比SYS-024请求数78→81、输入396万→467万，说明消除误停改善了可完成性但没有解决效率。逐请求数据见`execution_metrics.json`，终态任务和Gate见`final_checks.json`，药学完整轨迹见`pharmacy_trace.final.json`。

### SYS-026 合法 partial 身份限制交由独立审核闭合（冻结候选，待真实验收）

- 相对SYS-025仅4份受控文件变化：药学`review_contract.py`及契约测试、`core/v9_orchestrator_graph.py`、`tests/unit/test_run_artifacts.py`。药品/途径身份finding仅在任务为`partial_content`时使用`closure_policy=clinical_review`，允许独立审核将已执行、已披露且仍存在的限制判为blocked并经既有stable admission进入可见warning；`fulfilled`身份错误仍必须机械消失。没有修改身份匹配、回执校验、claim绑定、修订预算或Gate。
- 首轮独立对抗审计发现1项中危：`route_after_submitted_revision_review`未允许合法的stable blocked审核结果，导致admission即使成立仍直接END、无报告。现已仅在stable pharmacy、clinical_review且Output/revision身份精确匹配时接受blocked并路由`node_pharmacy_review`；非药学、mechanical blocked、unresolved、陈旧审核及binding异常均不放行。原审计员增量复核确认闭合，无未闭合高危或中危。
- 最终关联回归 **560 passed in 9.25s**，V9标准套件加完整evidence-reliability **2275 passed, 2 skipped in 107.77s**，4份变更文件`git diff --check`通过。错药、错途径及伪造回执不会因此获得真实相关回执或通过机械绑定，反向测试保留。
- 使用SYS-025真实checkpoint和最新药学Output做零模型回放：P-06/P-07均归为clinical_review；模拟blocked审核后stable admission current=true、生成2条明确披露，最终路由为`node_pharmacy_review`、`stable_stop_required=false`、binding findings为空。结果见`workspace/traces/case8_sys025_acceptance_20261128/sys026_identity_policy_zero_model_replay.json`；模拟审核不是实际独立审核，该回放不是病例验收通过。
- SYS-026冻结于`workspace/traces/sys026_acceptance_candidate_20261128/`，236份受控源码/测试，较SYS-025恰好上述4份变化，归档SHA-256为`7e1868963b374a17207a0662c56bd1bdb6219f3a67def52fdb12c31aea94be02`，tar与工作树逐字节一致，未创建git commit。冻结与离线通过均不代表真实病例通过。
- 真实Case8已于`workspace/traces/case8_sys026_acceptance_20261128/`结束，session `mdt_session_3010a8ef`，PID 39714；同一输入、boyue模型、300/180秒、SDK retries 1、全新checkpoint、无整病例重试。运行1696.864秒（28.28分钟），退出码2，无JSON/Markdown终稿或研究报告，Gate 1/2/3均null；精确进程复核无残留，`run_manifest.json`已落账为`terminal_failure_no_report`，本运行不是验收通过。
- 药学初稿31次模型请求、57次工具调用后成功Output，12个validation finding、0个binding finding。唯一stable修订用2次模型请求完成，提交P-04单行及其他已授权字段：左甲状腺素从PO-1/PO-2/PO-4收窄为实际所属PO-4，purpose从interaction改为implementation，并把10条患者事实改成连续病历引句；但义务ID写成占位`P`。现有恢复器的全等、purpose回退和闭合集合分支均要求options不变，因而拒绝整份修订，12项原finding未进入独立审核，按既有stable source stop结束。SYS-026的partial→clinical_review策略在初稿P-04身份finding中已生效，但本次尚未获得修订后独立审核执行机会。
- 74次唯一模型请求全部transport complete；记录输入4,695,097、输出174,371 tokens，最大单次386,183字符，1个直接结构化请求无usage。药学33次/输入2,808,253/输出104,067 tokens，占总输入59.8%。没有失控重复修订、传输失败或身份串案；主要消耗仍是药学初稿。逐请求数据见`execution_metrics.json`，真实任务、Output及错误见`terminal_diagnosis.json`，终态和Gate见`traces/mdt_session_3010a8ef/final_checks.json`，完整药学轨迹见`pharmacy_trace.final.json`。
- SYS-027仅评估一个窄入口：当授权集合、提交集合、剩余prior和占位行都恰好为1，且药物原文完全一致时，可由授权身份唯一恢复旧ID，允许本次已授权的purpose/option正文修订；药物变化、未授权ID、多行、多候选和显式占用继续失败关闭。先对真实保存patch做零模型回放，再决定是否实施；不增加修订预算或模型请求。

### SYS-027 单目标授权修订的占位身份恢复（冻结候选，待真实验收）

- 相对SYS-026仅修改`core/stable_pharmacy_revision.py`及其测试。新增正例在旧代码实际失败后通过：仅当无显式锚定、授权ID数=提交行数=1、唯一占位对应唯一剩余prior且药物原文完全相等时恢复旧ID，允许该义务对象原本就获授权的purpose/options修订。多行闭合集合仍要求purpose/options不变；换药、越权、重复、NEW、通配占位及缺失prior继续失败关闭。
- 独立对抗审计未发现可复现高危或中危。审计员用真实session变异验证：未授权P-05、换药、显式占用、多行、多授权、未知/无药option均拒绝；伪造fulfilled/receipt/canonical不进入结果，hydration重算真实partial_content与回执。明确边界是义务级授权不是字段级授权，临床审核仍需判断purpose是否合理；本次没有扩大该既有权限。
- 真实SYS-026 patch零模型回放：P恢复为P-04，完整apply/hydration通过，10条患者引句和option归属finding消失；只剩同一P-04身份限制且为clinical_review，binding findings为空。模拟其blocked、其余11项resolved后stable admission current=true、生成1条披露，路由`node_pharmacy_review`且stable stop=false。失败运行额外产生的pending错误任务在成功回放中不存在，已从模拟ledger剔除并显式记录；数据库SHA-256前后一致。结果见`sys027_single_identity_zero_model_replay.json`，不是实际独立审核或病例通过。
- 最终关联回归 **374 passed in 9.93s**，V9标准套件加完整evidence-reliability **2277 passed, 2 skipped in 105.73s**，两份变更文件`git diff --check`通过。未增加模型修复、检索或修订预算。
- SYS-027冻结于`workspace/traces/sys027_acceptance_candidate_20261128/`，236份受控源码/测试，较SYS-026恰好上述2份变化，归档SHA-256为`4ddd98dddcc76d505d995ba29d9ac749781f855307004c2a3aa134b23cd65aa5`，tar与工作树逐字节一致，未创建git commit。冻结不等于真实验收通过。
- 真实Case8已于`workspace/traces/case8_sys027_acceptance_20261128/`结束，session `mdt_session_23100155`，PID 41817；同一输入、boyue模型、300/180秒、SDK retries 1、全新checkpoint、无整病例重试。运行2071.534秒（34.53分钟），退出码2，无JSON/Markdown终稿或研究报告，Gate 1/2/3均null；精确进程复核无残留，`run_manifest.json`已落账为`terminal_failure_no_report`，本运行不是验收通过。
- 药学初稿23次模型请求、45次实际工具调用；一个`evidence_support_matrix`误用上游客claim `po_e08`导致Output拒绝，直接schema修复未能通过，节点只保留失败候选的矩阵片段。独立药学审核实际执行并产生8个validation finding、0个binding finding。唯一stable修订以2次模型请求成功形成rev1，未再发生占位身份拒绝；随后独立submitted review实际执行，原9项任务全部resolved。终态剩余3项均为rev1完整Output首次接受完整义务校验后产生的新任务：P-07 fruquintinib身份限制、P-08 levothyroxine身份限制及option归属；其`attempts=0`，没有失控重复修订。P-08把levothyroxine挂到不含该成分的PO-OPT-1是真实模型归属错误，不能作为误报删除。
- 90次唯一模型请求全部complete；记录输入5,280,618、输出254,575 tokens，最大单次292,781字符，0个请求缺usage。药学25次/输入1,960,659/输出104,533 tokens。逐请求数据见`execution_metrics.json`，真实任务及Output见`terminal_diagnosis.json`，Gate与执行原因见`final_checks.json`，药学完整轨迹见`pharmacy_trace.final.json`。
- 只读归因发现初稿修复链的确定性规则不一致：Output schema只允许药学findings和eligibility/safety引用上游客claim，matrix等字段必须引用本地ph claim；但`dangling_evidence_references`与`repair_specialist_output`在提供upstream outputs时把上游客claim当作所有字段的合法ID。模型修复删掉matrix的`po_e08`后，reconciler反而以“只能删除未知引用”为由拒绝，导致完整初稿不能进入首轮完整义务校验，问题被分批暴露并耗尽仅一次修订。SYS-028仅统一该引用域，不增加修订预算、不放宽绑定或临床finding。

### SYS-028 初稿引用域与正式 claim 索引统一（冻结候选，待真实验收）

- 相对SYS-027仅修改`core/schema_repair.py`及其执行测试。新增共享引用域判断：药学matrix、option review、monitoring等本地字段即使存在同名上游客claim也须删除，只有findings和eligibility/safety可保留真实唯一上游客claim；本地claim、顺序和其他临床字段不变。真实上游`po_real`放入matrix/monitoring的扩展反例在旧实现实际失败，新实现无需模型即通过。
- 首轮独立对抗审计发现1项中危：修复器旧索引只含顶层claim，会误删神经外科`surgical_rationale`合法引用，并漏掉顶层+嵌套的混合重复。现`upstream_claim_ids`复用`valid_clinical_output`与`iter_specialist_claim_collections`，与正式审核同样覆盖顶层、手术理由及两类嵌套citation，排除药学自身和无效Output，只承认全局唯一ID。原审计员用真实`cl_443a9a28c9f5c4d9`及混合重复复现确认闭合，无未闭合高危或中危。
- 真实SYS-027初稿零模型回放：先按runtime分配义务ID并hydrate，再由新修复器确定性删除matrix `po_e08`，schema和完整hydration成功；rev0即一次性暴露2条患者引句、1条相互作用覆盖和2条身份限制，binding findings为0，数据库SHA-256不变。结果见`workspace/traces/case8_sys027_acceptance_20261128/sys028_initial_reference_domain_zero_model_replay.json`；这不是新真实病例通过，也不预测模型能一次修完所有finding。
- 最终关联回归 **396 passed in 3.11s**，V9标准套件加完整evidence-reliability **2277 passed, 2 skipped in 104.11s**，两份变更文件`git diff --check`通过。没有新增模型修复、检索、整病例重试或修订预算。
- SYS-028冻结于`workspace/traces/sys028_acceptance_candidate_20261128/`，236份受控源码/测试，较SYS-027恰好上述2份变化，归档SHA-256为`70a9f6bdee45a1aa1179b8c197fe63dc921b7acdfe4496873ae450ce3e8f5fba`，tar与工作树逐字节一致，未创建git commit。冻结与离线通过均不代表真实病例通过。

### SYS-028 冻结候选 Case8 终态（达到研究报告验收路径，质量门未通过）

- 路径：`workspace/traces/case8_sys028_acceptance_20261128/`，session `mdt_session_d5e8cbfa`，PID 45482；同一Case8/boyue模型、brain/subagent 300/180秒、SDK retries 1、全新checkpoint且无整病例重试。运行3669秒（61.15分钟），退出码0，精确进程复核无残留graph进程。已保存实际`report.json`、`report.md`、`report.html`及`final_checks.json`；Markdown明确标注“研究报告，质量门未全通过”，`final_artifact_status=unresolved`、`clinical_approval=false`。这达到既定“带明确未决临床Gate的研究报告”终态，不是quality pass或临床批准。
- 本次药学初稿由16次普通模型请求和1次直接结构化完成形成，35次实际工具调用；初稿仅1个P-07患者事实/执行状态finding，`binding_findings=[]`，不再出现SYS-027的matrix非法上游引用修复拒绝。唯一stable修订4次请求、增加5次实际工具调用后形成rev1，独立submitted review实际执行并将P-07判为resolved，同时保留可见限制；primary连接失败的1次定向修订也经独立审核resolved。终态2个源任务均resolved、open=0，报告来源快照与6个当前Output ID/revision逐项一致。
- Preflight对36条信号决定0个新SA修订并继续。Orchestrator初次报告后Gate 1为EGR 0.623、SCR 0.746；有界报告修订中一次`REF-18`冲突被inline audit拒绝，下一次Orchestrator修订后inline PASS，没有结构崩溃或无限回路。第二次审计复用未变claim，仅新增1次模型请求；最终70条claim无残留`[REF-X]`，物理核验54 verified、16 failed，语义Gate 1最终EGR 0.615、SCR 0.757，仍低于0.85。override budget exhausted后保存研究报告；Gate 2/3均为null（未执行），不得写成已通过。
- 127个唯一请求中122 complete、5 error；记录输入4,825,297、输出255,719 tokens，最大单次630,388字符（failure arbitration），11个请求无usage，故为已记录用量而非完整账单保证。药学含直接helper共21次请求，记录输入1,797,843、输出27,682 tokens；证据审计两轮共21次请求，记录输入237,822、输出95,728 tokens，并有1次180秒无传输超时后按原策略重试。相比SYS-027输入下降约8.6%，但请求90→127、最大请求292,781→630,388，效率问题未根治；主要剩余消耗是SA检索、终稿每4条claim一批的审核和大仲裁上下文。
- 剩余阻断是可复现的真实证据/临床问题：多条患者事实claim没有可重放执行handle；依沃西单抗、左甲状腺素、伊立替康、贝伐珠单抗等外部正文检索存在SSL/司法辖区缺口，OncoKB也未成功；ANC、血小板、CrCl、肝功能、DPYD、TSH/FT4等给药决策值缺失。报告已撤回错误绑定的依沃西单抗疗效/毒性数值并披露上述限制，没有降低证据绑定、安全硬门或Gate阈值。逐请求证据见`execution_metrics.json`和`final_checks.json`，终态任务见`terminal_diagnosis.json`，药学完整轨迹见`pharmacy_trace.final.json`，运行参数与文件路径见`run_manifest.json`。

### SYS-029 Gate 1 分源测量与确定性回放职责（审计完成，冻结后待真实验收）

- 对SYS-028最终70条active claim逐条重算，确认旧EGR把`tool_name=patient_record`之外的52条都放入外部分母，混入了4条已验证但未写该tool的患者事实和11条未绑定患者观察；同时要求deterministic `verified=true`与模型`physical_traceability=true`。模型把33条患者事实全部误判为物理不可回放，即使其中22条已通过确定性病历校验。原始EGR为32/52=0.615，SCR为53/70=0.757。逐claim证据、新旧分子分母及ID清单见`workspace/traces/case8_sys028_acceptance_20261128/gate1_metric_definition_analysis.json`。
- 新定义不调整0.85阈值：外部EGR只衡量外部证据，以确定性`verified`和完整唯一审核为分子条件；患者观察按独立`patient_fact_traceability_rate`衡量，未绑定事实仍在分母且失败；SCR继续要求`support=true + semantic=direct + applicable/extrapolated`，partial不折算通过。空来源域为N/A而非0/1，空报告和审核不完整仍失败。临床findings与重大安全违规继续独立veto。
- SYS-028零模型回放：外部EGR 32/37=0.8649通过；患者记录溯源22/33=0.6667失败；SCR 53/70=0.7571失败；8条clinical findings及1条重大安全违规不变，overall仍FAIL。30条确定性失败claim全部进入30条remediation，无失败漏修。报告hash和全部审核判断前后不变。证据见同目录`sys029_gate1_zero_model_replay.json`，这不是新真实病例或质量通过。
- 修复路由与指标使用同一确定性物理判定；当前active claim缺`verified`也fail closed。患者事实修复只要求`N/A + 唯一、连续、有临床信息的病历原文`，明确禁止外部handle和无意义检索；hydration→citation verify闭环及重复引句拒绝均有回归。审核模型只复制deterministic物理布尔值，不再重新猜测receipt；语义支持和适用性仍由模型独立判断。Markdown/HTML显示外部EGR、患者记录溯源和SCR，并区分无分母与审计未完成。
- 独立对抗审计第一轮发现legacy缺verified时修复路由丢失、报告反馈四象限与Gate不一致、患者修复误要外部handle三项中危；第二轮发现preserved REF baseline覆盖deterministic状态、患者指令漏N/A/唯一性、formatter对`audit_result=None`崩溃三项中危。全部修复并加入反例后，原审计员终轮复核无未闭合高危或中危。保留低危边界：同组患者claim混合物理/语义失败时reason仍由首行概括，但所有失败行和观察均进入指令，无漏任务或放行；完全无report的legacy arbitration保留旧投影兼容，默认handoff当前报告不使用该fallback。
- 最终聚焦回归302 passed；扩展关联回归532项中仅一个旧EGR显示断言失败，更新为external-only语义后通过；V9标准套件加完整evidence-reliability、formatter和prognosis为**2323 passed, 2 skipped in 107.15s**。受控变化恰好8份：4份实现（report metrics、graph Gate/路由、audit prompt、formatter）和4份对应测试；`py_compile`与`git diff --check`通过。未修改阈值、claim正文、任务身份、修订预算、证据绑定或安全硬门。
- SYS-029冻结于`workspace/traces/sys029_acceptance_candidate_20261129/`，236份受控源码/测试与SYS-028相比恰好上述8份变化，tar与工作树逐字节一致，归档SHA-256为`1c72944c8544842dd5bedc940b55e1fe593f24426051b2950d5f880c47322d20`，未创建git commit。冻结与离线通过均不代表真实病例通过。
- 真实Case8已按同一输入、boyue模型、300/180秒、SDK retries 1、全新checkpoint且无整病例重试运行至终态：路径`workspace/traces/case8_sys029_acceptance_20261129/`，session `mdt_session_7d51c247`，PID 55393，后台任务`bash-k177iazp`。运行1636.743秒（27.28分钟），退出码2，无JSON/Markdown/HTML终稿或研究报告，Gate 1/2/3均为null（未执行）；精确进程复核无残留，运行后236份受控源码仍与冻结指纹一致。本运行不是验收通过，也没有获得新Gate的真实病例数值。
- 五个非药学专科均形成有效Output；药学初稿31次模型请求、51次实际工具调用后形成rev0，出现2项患者事实/取证finding，binding findings为0。唯一stable修订用6次模型请求完成真实补充检索，但提交P-05呋喹替尼和P-06左甲状腺素两行时都把obligation ID写成占位`P`，且P-06同时改变option集合；多行恢复器无法按既有规则唯一、安全地接受，rev1因此`PharmacyContractValidationError`，没有成功新Output或独立submitted review。原2项任务保持unresolved，新增1项mechanical身份任务pending，最终按stable source stop在`sa_completion`终止；只有1次修订，无失控修订、结构崩溃或跨病例身份/引用串案。该阻断发生在Gate 1之前，与本轮EGR/SCR定义无关，不为追求通过而追加预算或改身份规则。
- 79个唯一请求全部transport complete；记录输入5,045,609、输出138,427 tokens，最大单次397,054字符，2个直接结构化请求无usage。药学37次/输入3,185,612/输出66,622，其中初稿31次/输入2,711,950，修订6次/输入473,662；药学初稿仍是主要消耗。因本次未进入终稿、审核和仲裁，不能把请求数或最大上下文下降解释为完整流程效率改善。逐请求数据见`execution_metrics.json`，真实patch、任务与停止原因见`terminal_diagnosis.json`，完整药学轨迹见`pharmacy_trace.final.json`，参数与终态路径见`run_manifest.json`。

### SYS-030 完整授权集合末行 option 扩展身份恢复（真实验收未通过，目标分支未执行）

- 相对SYS-029仅修改`core/stable_pharmacy_revision.py`及其测试。ID-scoped完整授权提交在已有锚点、仅剩一个占位行和一个remaining prior时，除原purpose/options全等恢复外，允许一种窄扩展：药物原文完全相等、purpose不变、prior/revised options均为字符串列表且各自唯一、prior非空、不同option集合为真超集。换药、purpose同时变化、option删除/替换、重复伪扩展、歧义、显式占用和越权仍失败关闭；单行既有恢复规则不变。
- 新增正例在旧实现实际失败后通过，并覆盖正逆序、purpose同时变化、换药和重复伪扩展。真实SYS-029保存patch零模型回放恢复P-05/P-06，apply与hydration通过，源数据库SHA-256不变；完整review仍有P-05 `clinical_review`身份限制及P-06 `mechanical_absence`相互作用执行缺口（levothyroxine×ivonescimab、levothyroxine×temozolomide），没有吞掉真实finding。证据见`workspace/traces/case8_sys029_acceptance_20261129/sys030_option_extension_zero_model_replay.json`，不是新病例或Gate通过。
- 独立对抗审计agent-17首轮无高中危，发现重复option可凭列表长度伪装扩展的低危；改为唯一字符串真超集并补反例后，原审计员复核L1闭合、无未闭合高危或中危。保留既有低危边界：exact/explicit通用路径不额外保证option显示唯一，本次新增分支不能借重复值恢复。
- 最终聚焦回归445 passed；V9标准套件加完整evidence-reliability、formatter和prognosis为**2328 passed, 2 skipped in 100.30s**，`py_compile`与`git diff --check`通过。未增加模型请求、修订预算或改变证据绑定、Gate和安全硬门。
- SYS-030冻结于`workspace/traces/sys030_acceptance_candidate_20261129/`，236份受控源码/测试与SYS-029相比恰好上述2份变化，tar与工作树逐字节一致，归档SHA-256为`574e84e807b589b321d94f494f6a1f56627a4b5796ab75d949c07113f4c2b408`，未创建git commit。冻结、审计和零模型回放均不代表真实Case8通过。
- 真实Case8运行至终态但未通过：路径`workspace/traces/case8_sys030_acceptance_20261129/`，session `mdt_session_6d27e82b`，耗时1520.958秒（25.35分钟），退出码2，无终稿，Gate 1/2/3均未执行；运行后236份冻结文件哈希全部一致且无残留graph进程。五个非药学专科rev0成功，药学rev0/rev1均失败，最终仍为stable source stop。
- 本次阻断不是P-05/P-06身份拒绝，SYS-030新增身份恢复分支没有获得真实执行机会。药学初稿最后请求达到65,536 completion tokens，Output JSON被截断；异常把约11万字符病理重复文本带入`error_message`。初稿schema修复任务同时把该错误放入description和required_action，工作流finding又复制一次，唯一修订因此形成341,565字符任务，在模型调用前被既有180,000字符上限拒绝；修订实际模型请求和工具调用均为0。原始输出、任务、两份药学record及停止原因见`terminal_diagnosis.json`。
- 82个唯一请求全部transport complete；记录输入5,453,614、输出220,924 tokens，最大单次314,895字符，2个直接结构化请求无usage。药学34次/输入3,198,666/输出129,007，是主要消耗；没有进入Gate、终稿审核或报告生成，不能据此认定SYS-030临床身份修复有效或系统已稳定。逐请求用量见`execution_metrics.json`，参数与终态见`run_manifest.json`。

复验命令：

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q \
  tests/unit/test_batch_recovery_integrity.py \
  tests/unit/test_run_field_packet_batch.py \
  tests/unit/test_receipt_call_coalescing.py \
  tests/unit/test_evidence_receipts.py \
  tests/unit/test_checkpoint_recovery.py \
  tests/unit/test_run_artifacts.py
```

### SYS-031 病理结构输出与失败诊断紧凑化（离线审计完成，冻结后真实验收）

- 真实SYS-030证明修订放大源是执行诊断而非临床claim：113,216字符截断JSON异常在schema修复任务和workflow finding中复制三次，形成341,355字符任务。现仅在`core/v9_orchestrator_graph.py`及`tests/unit/test_specialist_execution.py`实施边界修复：执行错误最多6,000字符，保留1,500字符头和4,000字符尾及省略数；日志、SA record和schema diagnostic共用该边界，不重试分类、修订预算、证据绑定、Gate或临床Output不变。
- 独立对抗审计agent-18首轮发现非空巨型`raw_text`及失败全局message旁路。最终对失败raw_text仅保留有界预览、原长度和SHA-256；失败全局消息改为明确的`clinical_output_status=unavailable`摘要，不再复制完整candidate。完整repair_candidate仍只在record供机械修复和审计，不截断临床字段或handle。新增回归覆盖真实`sa_completion_gate→workflow_validation→prepare→dispatch` Send，以及失败record进入无checkpoint修订时原文不再出现。
- 审计建议的task+supporting总字符硬拦经既有反例证明过宽：supporting本就有确定性驱逐/投影，两个既有大规模supporting修订用例必须继续。已撤回该过宽改动，保留原18万字符不可驱逐task上限。原审计员复核确认中危闭合、无新增高中危；大型Pydantic中部字段路径专用摘要及backend写失败加固仍是可选低危改进。
- 保存的SYS-030真实异常零模型投影：错误113,216→5,552字符，任务指令341,355→18,369字符，JSONDecodeError及line/column保留，源数据库hash不变；见`workspace/traces/case8_sys030_acceptance_20261129/sys031_bounded_error_zero_model_replay.json`。这不是新病例、Gate通过或模型输出质量证明。
- 最终聚焦回归**531 passed, 1 skipped**；完整套件**2330 passed, 2 skipped in 103.80s**，`py_compile`和`git diff --check`通过。SYS-031冻结于`workspace/traces/sys031_acceptance_candidate_20261129/`，236份受控文件较SYS-030恰好上述2份变化，归档逐字节验证通过，SHA-256为`9ca462589988cce3c7582280b8d1c5bf73678e77a12817c06637cbf7b5207ad7`，未创建git commit。
- 冻结版真实Case8已完成：session `mdt_session_31a20261`，同一输入SHA `261737064bf431e8d568a5491863b08af3b3c1b1a300a86ac308a8e933797d17`，wall time **3500.331s**，退出码0，无残留graph进程。127次唯一模型请求全部transport complete；已记录输入5,571,915、输出462,041 tokens，6次请求无usage，最大单次请求692,297字符（failure arbitration）。运行后236/236受控源码匹配。结果与用量见`workspace/traces/case8_sys031_acceptance_20261129/{run_manifest.json,execution_metrics.json,source_integrity_after_run.json}`；执行范围不同，不与SYS-030宣称效率改善。
- SYS-031确实走通了此前阻断点：primary与pharmacy rev1均真实提交并通过submitted review，11个源修订任务全部resolved，报告三次请求最终complete且transport retry=0，JSON/Markdown/HTML研究报告均保存。但`final_artifact_status=unresolved`、`clinical_approval=false`、Gate 1=false，Gate 2/3=null且未执行；退出码0和报告存在不等于临床批准或稳定验收通过。
- 最终Gate 1外部EGR 43/43、SCR 77/81均过线，患者记录溯源27/38未过线；1条独立安全veto及3条major clinical findings仍存。4条derived失败中，`cl_d982e8807bb2fd97`是`patient_applicability=not_applicable`，其余3条为support/semantic失败，完整supported谓词无计算错误。11条未溯源患者事实中10条引句实际不唯一/非连续原文，另1条虽引句有效但源等级仍为`unknown`；未伪造引句、未把unknown启发式改判N/A、未调整阈值。
- 只读`get_state_history`时间线证明首轮7条typed findings及veto的描述和repair均逐字进入第3次报告请求，无反馈漏投/截断。SCR由22条失败降至4条，说明修订有效；但首轮审核和仲裁明确把“2–4周内再评估”作为修复，终稿照做后被下一轮审核判为重大局部治疗延误，属于反馈链临床自相矛盾。仲裁还要求报告修改`source_core_summary/citation_type`及unknown→N/A，而`_restore_citation_provenance`会从源SA覆盖这些字段并禁止该等级改写，故这部分报告修订指令在契约下不可执行。详见`report_revision_timeline.json`、`report_revision_arbitration_delivery.json`及`report_clinical_field_changes.json`。

### SYS-032 审核/仲裁权限与紧急局部治疗提示（架构审查快照，未冻结）

- 本轮针对SYS-031已证实的两类反馈链错误，不改Gate公式、阈值、修订预算、claim身份、hydration、citation binding或终稿准入。`holistic_audit_system_prompt`要求clinical finding由named owner可执行、violation remediation由orchestrator凭现有SA证据可执行；报告层不得修改SA所有的`source_core_summary/citation_type/claim_type/verified/replay metadata`，不得把源`unknown`改成`N/A`，不得制造患者引句、标签、IB、审批或患者数据。
- 症状性脑转移伴严重水肿、脑室受压/中线移位或局灶神经缺损时，常规2–4周再评估和“恶化再处理”不是充分修复；需当前urgent放疗科与神经外科评估、抗水肿计划和及时局部治疗或有依据的例外。若SA没有抗水肿方案或局部操作，安全fallback是urgent评估、明确源证据缺口和执行前提，并另发major source finding；禁止编造剂量/操作。failure arbitration Skill与报告Skill采用同一约束，必要withdraw不得为保留claim/REF ID而阻止。
- `Apply this arbitration decision exactly`已改为仅在报告/schema权限和安全规则内执行；stable-freeze附加提示与Skill统一为：只有源SA再生成才能修复时明确stop，不购买不可闭合的`revise_report`。第二轮审计发现持久pending/unresolved source task若允许warning，会在下一轮被预算强制stop；现新增确定性兜底：仅在源修订预算耗尽且仍有源修复请求时，把warning决策改为stop，路由层对旧持久化warning同样END。预算仍有剩余时保留原返源修复路径，未增加预算或新增admitted-limitation状态。
- 首轮独立对抗审计agent-19发现3项中危和1项低危：stable提示仍强制stop、无owner的violation在缺SA治疗依据时不可闭合、非项目根目录会静默丢失两份Skill、来源owner可能靠猜。第二轮确认紧急治疗fallback闭合，但继续发现持久任务warning和`owner=python`无消费者两项中危。最终方案是：缺映射时不猜SA、不使用无消费者的python owner，只允许orchestrator撤回无依据报告claim及依赖正文/option并披露限制；撤回会使报告不安全/无意义时交bounded stop。有映射时仍定向真实源SA。
- `_required_skill_content`以`__file__`锚定项目根并对缺失/空Skill显式失败，failure arbitration、universal report及preflight三处使用；三个真实node均有跨目录prompt回归。holistic projection新增有界`active_claim_id→source_agent`映射，输入测试覆盖映射且不泄露source text。最终独立复核结果待补记。
- 使用SYS-031第三次报告请求前的真实checkpoint做零模型回放，当前`node_orchestrator_review`实际组装请求并由捕获器终止，0次provider请求。11项检查全通过：旧请求的无限权仲裁、源溯源修改和2–4周等待均被识别，新权限和urgent约束均进入真实system/human prompt；数据库SHA-256前后均为`7777e5425adae9cddc1642bf6a29a1a92f6872a9ad1f32877488fc8896172cb0`。见`workspace/traces/case8_sys031_acceptance_20261129/sys032_prompt_contract_zero_model_replay.json`；该回放不预测模型临床质量，也不是Gate通过。
- 聚焦回归**537 passed, 1 skipped**；最终标准套件**2134 passed, 2 skipped in 98.38s**，另证据可靠性、formatter和prognosis **201 passed in 1.46s**，同SYS-031扩展口径合计**2335 passed, 2 skipped**。`py_compile`、改动文件`git diff --check`及SYS-031 manifest/回放JSON解析通过。尚未执行新的真实Case8，不得据此宣称稳定验收或临床批准。
- 第三轮独立审计发现1项中危：旧`sa_revision_requests`会污染新增warning guard与Gate 1的预算判断，使base额度仍在时也可能提前stop。新增`_source_repair_budget_allows`仅在存在历史请求时改用本次source requests授权；无历史请求时保留原函数语义，避免把stable pharmacy单次特例误算成通用base耗尽。提交后审核的deferred reviewed路径不改。新回归覆盖旧preflight请求+base 0/2时继续、base耗尽时停止，以及真实aggregate join。聚焦结果更新为**538 passed, 1 skipped in 57.85s**，最后收窄后的5项定向回归通过；最终全量复跑因用户要求先推送审查快照而中断，不能记为通过。
- 独立复核确认上述中危主修复闭合、stable freeze未放松、submitted-review语义保留，无新增高/中危阻断。仍有1项低危legacy-only边界：非默认legacy citation merge会把holistic报告撤回所省略的源claim补回；默认handoff v1不受影响。SYS-032因此仍未做候选归档冻结，也未重跑真实Case8。
- **当前推送定位是架构审查快照，不是稳定验收版本。** 多轮局部修复仍未证明真实Case8质量门通过，且请求体积、修订轮数与反馈权限耦合仍是主要成本；应在更大范围简化/转向审查结论明确后再投入新的长病例运行。

## 后续排查与边界

| 项目 | 状态 | 下一步与关闭条件 |
| --- | --- | --- |
| 批处理重试依赖全文关键词，如裸 `429`、`timeout` | 已修复SYS-007 | 真实本地LangGraph尾注及历史错误反例已覆盖；多行/未知终止错误采取不自动重跑。 |
| 批处理取消时子进程生命周期 | 已修复SYS-008 | 已覆盖SIGTERM和同进程组后代；SIGKILL无法捕获，脱离进程组的后代不在本轮保证内。 |
| 协议默认输入目录与工作树不一致 | 已确认，待对齐 | 两个 demo 默认目录缺失；真实病例重新启用前应明确映射或恢复输入目录，避免将 Set-1/Set-2 静默当作相同评估集。 |
| R1外部证据依赖失败 | 已确认，待排查部署 | OncoKB鉴权与其他站点SSL/连接问题需独立修复；不得通过禁用TLS验证绕过。模型连通不等于证据源齐备。 |
| R1重复检索与结构化完成失败 | SYS-013离线修复，真实效果待验证 | R2药学20次、输入1,695,464 tokens；R3同口径49次、4,436,267 tokens。已禁止stable修订历史回读、收回义务ID并减少审核复述；R3真实patch身份恢复零模型通过，但尚无新整病例请求/用量数据。 |
| 引用回放与审计边界 | SYS-012已实施并完成保存报告真实审核 | 当前仅v1，citation verify读取执行期保存的receipt，不实时重跑外部API；无handle参数恢复和摘要fallback已删除。保留执行回执绑定、来源hash和语义支持审核。真实新审核105→23次请求、输入下降87.5%，但EGR/SCR仍未通过。 |
| SA控制台用量与失败标志歧义 | 已确认，待精确改进 | 最后一条usage不能充当阶段累计；节点结束提示不等于结构化Output有效。逐请求ledger与checkpoint状态是本轮工程结论依据。 |
| 同 scope 跨 store/进程工具去重 | 已知边界 | SYS-001不提供跨实例锁。本轮批目录锁只防同一批目录多写者，不等同于所有 graph 入口的全局任务锁。 |
| 断电持久性与网络文件系统 | 未验证 | 原子替换和进程中断恢复已覆盖；未声称目录元数据断电同步或远端文件锁保证。 |
| boyue/provider 恢复后的病例与耗时验证 | R1/R2/R3均完成，均未quality pass | R1暴露药学绑定停止，R2保存研究报告但Gate 2/3未执行且override budget exhausted。R3在药学结构化恢复失败后停止，未进入SYS-012审核路径；同口径药学49次、443.63万输入tokens较R2的20次、169.55万回升。保存R2报告的独立真实新审核已证明105→23次请求，但Gate 1仍失败，不能据此宣称整病例通过。 |
| 报告级审核文字与结构化结论不一致 | SYS-013已改，真实新审核待复验 | 模型不再输出整体summary，Python按有效findings/violations生成摘要；任何有效clinical_findings使`auditor_passed/passed=false`并进入既有Gate 1失败/修订路径。旧R2结果保留，需用同一保存报告复验，不能用离线反例冒充真实输出。 |
