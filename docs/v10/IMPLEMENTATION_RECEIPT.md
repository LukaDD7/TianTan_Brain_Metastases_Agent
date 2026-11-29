# V10 M0 Implementation Receipt

## 基线与提交

- 审查/分支基准：`f1d54a03ed6dccfa29a3add768b2640eca3569a3`。
- 分支：`v10-minimal-mdt`。
- 实际提交：本文件随 M0 commit 入库；完整 commit SHA 在 milestone 交付消息与分支 tip 中提供（文件无法在自身首次提交前包含该提交的最终 SHA）。
- 契约：`TTBM_V10_MINIMAL_REBUILD_CONTRACT.md`，已从用户指定本地文件原样复制。

## 实际运行链路

`load → prepare → retrieve → synthesize → review → [optional revise + re-review once] → finalize`

实现为普通 Python 函数，无 LangGraph、全局消息状态、reducer、checkpoint、仲裁或专科返源。唯一 V10 CLI 为 `python -m mdt_v10.cli`。

- `mdt_v10/models.py`：严格 Pydantic 数据对象；十个固定章节；P/F/E/A ID 分离；执行与审阅状态独立；`clinical_approval` 固定为 `false`。
- `mdt_v10/pipeline.py`：单次运行、一次可选修订、原文镜像受限报告、原子落盘与 CLI 状态映射。
- `mdt_v10/llm.py`：provider 协议、统一请求预算、超时记录、真实 usage 接口和一次结构校验重试。
- `mdt_v10/evidence.py`：最多五条准备 query、20 次工具硬上限、query/source 去重、真实读取段落的 Evidence Registry 接口。
- `mdt_v10/review.py`：结构/引用/参数检查与独立 reviewer findings；无总分、无 Gate。
- `mdt_v10/render.py`：同一最终 `Report` 渲染 JSON/Markdown/HTML，不生成临床内容。
- `mdt_v10/prompts/`：prepare、synthesize、review、revise 四份新 prompt；包含比较影像与获益时长要求，不含旧引用配额或治疗方案数量要求。
- `mdt_v10/fakes.py`：只用于 M0 合成工程验证，不是临床模型。

## 依赖和旧链路退出

M0 新运行依赖仅 `pydantic==2.12.5`；测试依赖 `pytest==9.0.3`，见 `mdt_v10/requirements*.txt`。沿用环境中已安装版本，没有新增第三方包。

V10 生产模块没有 import `core`、`nodes`、`schemas`、`skills*` 或 V9 provider factory。静态 import 测试覆盖该边界。V9 文件未物理删除，继续作为历史代码；以下功能没有接入 V10：graph/state、revision tracking/review、pharmacy hydration/ledger、audit identity/reuse、checkpoint/resume、conflict/cross-validation/debate、phase gates、claim lineage、KDP/Kendall/Kappa、旧 safety invariants 和 evidence reliability report。

对基线执行了全仓 `git grep -in -E '\\bECR\\b|evidence_coverage_rate|evidence_coverage_ratio' <baseline>`，未发现历史定义、公式或使用者。没有据此创建 ECR，也没有将 EGR/SCR/ECR 或 CPI 接入 V10 路由。

## 测试与实际结果

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q mdt_v10/tests
# 44 passed；退出码 0

PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m mdt_v10.cli \
  -f mdt_v10/tests/fixtures/synthetic_case.txt --out <temporary-directory>
# 合成正常路径：退出码 0；completed / reviewed_no_material_findings
```

44 项测试覆盖正常端到端、CLI 0/1、受限路径退出码 2、provider timeout、空证据、连续错误结构、审核失败、持续写盘失败、错误/游离 source ID、模型与工具预算耗尽、缺失 usage、共享检索 deadline、prompt 读取失败、一次修订与重审、unchanged/仅说明变更/action 重编号绕过、重审失败拒绝新稿、时间适用性、危险提示安全过滤、原文 offset、证据 hash/去重、HTML escape、显示标签和旧 runtime import 禁令。

正常合成路径实际发生 3 次 fake 模型请求和 1 次 fake 检索；实际变更且重审的修订路径 5 次 fake 模型请求。fake usage 仅为测试值，不是真实 token 成本。最终测试套件实测约 1.6 秒。所有运行均为本地临时目录；没有运行真实病例、真实模型或联网检索，没有患者产物进入 Git。

## 独立对抗式审计

由独立上下文 subagent 进行了四轮只读审计/复核，先假设实现错误并用 synthetic 复现。主实现逐项修复了：无实质目标变更却清除 finding、action 重编号绕过、游离/错误引用、自由文本参数绕过、reviewer 指令回显、缺失 usage 记零、工具 deadline/预算状态、持续写盘留下旧成功状态、prompt 读取逃逸、section-only 晚近证据、危险提示及 draft 缺口丢失。

最终复核确认上述 M0 阻断均已闭合，44 项测试通过；没有把 subagent 结论当作真实病例或临床通过。真实 SDK retry/usage、同步请求强制中断、外部检索隐私和 reviewer 临床漏检仍属于 M1–M3 风险。

## 已知限制与未实现事项

- M1 真实 provider、模型 structured output、本地指南与外部检索 adapter 尚未实现；M2 代表病例和重复运行尚未执行；M3 医生盲审尚未执行。
- fake 报告中的占位内容只证明状态、引用和渲染链路，不证明临床质量、临床安全性或事实正确性。
- 超长 prompt 会在 provider 请求前被拒绝并进入受限/降级路径；M0 不做可能丢失关键事实的截断。
- 同步 provider/工具必须自行遵守传入 deadline；M0 记录超时并拒绝迟到响应，但不能强制终止已经阻塞的第三方同步调用。
- 旧 15 项安全规则未被机械搬入。M0 只实现可确定校验的结构、来源、参数与适用条件检查；复杂临床语义由 reviewer findings 筛查，仍需真实医生确认规则范围。
- 没有以合成零错误宣称临床安全，没有用旧 Gate 分数或旧测试数量作为 V10 成功标准。
