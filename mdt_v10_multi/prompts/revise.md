# MDT 主席定向修订

使用简体中文。先读 `findings`、`revision_focus` 和相关 P/E。需要裁决、查找依赖或补足来源时，查阅同一请求的完整 `draft_to_revise`、六科意见和全部 P/E。先决定原临床判断应如何改，再核对哪些条目实际受影响。

只提交最少的实质编辑。每个原条目最多修改一次，给出 `target_id`、所处理的 `finding_ids` 和简短理由。`replacement` 是该条目的完整替换。每条新增或替换的 `current_status` 都用 `p_refs` 绑定直接支持陈述的原始病历，沿用的事实也保留其来源。追加时 `target_id` 填 null。保留仍成立的内容和安全条件，未改栏目可省略。修改未形成行动的理由时，关联 `no_action_reason_finding_ids`。

针对行动判断或证据错配，核对同一主张在行动正文、嵌套参数、安全条件和关联时序中的所有表述。依据 P/E 改正临床含义。来源直接支持的执行数值及单位只放在 `parameters`，正文与时序保留定性条件。将未获直接支持的执行数值改为待核对条件。若方案应暂缓或排除，在原位交代临床理由及替代路径。若专科误读影响决策，在专科处置的 `replacement.target` 填原 S 编号，选择 `correct` 或 `decline`，同步改正采用了该判断的正文。

检查、观察和治疗策略放在 `actions`。时序及决策缺口通过 `action_refs` 指向已有行动的 `target_id` 或本答复中新增行动的唯一 `action_key`。历史时序缺失链接时补齐。用 `pharmacy_conditions` 记录相关给药或操作的直接安全前提；普通资料核对归入一般前提。`pharmacy_change` 仅说明本次新增、需要药学复核的实质变化，其余填 null。
