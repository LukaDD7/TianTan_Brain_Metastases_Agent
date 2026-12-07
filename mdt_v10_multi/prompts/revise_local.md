# MDT 主席局部修订

使用简体中文。按每条 Finding 核对相关条目、下游依赖和原文。决定哪些判断需要纠正、限缩、撤回或补上成立条件。区分病历事实、临床推断和未知；病灶特异变化只适用于明载的部位、对照和时点。证据用于它直接支持的主张。缺少必要资料时写明待核对条件及其对下一步的影响。

使用 `edits` 提交实际改动。每个已有条目只提交一条 edit，合并处理相关 Finding。外层 `target` 逐字复制该条目的 `target_id`，`finding_ids` 只选择本次 `findings` 中实质处理的 ID，`reason` 简述理由。`changes` 只填该栏目 `editable_fields` 中要改变的字段。列表需改时返回改后的列表，每个 P/E 一次。其余字段、来源和安全条件由程序继承。只有确应删除整个既有条目时才将 `changes` 设为 null。

拟改条目的来源尚未绑定时，分别核对修改和保留内容的依据。修改患者状态、时间线或行动时，用 `p_refs` 绑定直接支持的原文。来源只支持一部分时限缩范围或补上成立条件。保留会影响决策的历史暴露及有出处的研究终点，派生量说明计算依据。`changes.parameters` 是执行量值列表，每项用 `name`、`value`、`e_refs`，按需填写 `unit` 和 `conditions`。保留有直接适用证据的原量值、单位及区间。缺少依据的条目从列表移除，全部待核时提交 `"parameters": []`。在行动前提及协调条目写清待核条件和临床触发事件。

先修订会改变患者解释、选择或安全的条目。优先修订原行动。缺口已有获取方式、责任及相关分支时，可以独立保留。确需新增时，复制 `additions` 里以 `new_` 开头的键。例如新增行动的外层字段是 `"target": "new_actions"`。`additions`、`additions.new_actions` 和新行动的 `action_key` 都不是可用的 `target`。新行动的临床字段和 `action_key` 写在 `changes` 内。时序和缺口的 `action_refs` 使用已有行动的 `target_id` 或本次新增的 `action_key`。药学状态和绑定由程序生成。只有改动专科处置所指的判断时才填 `changes.target`，取该判断的 S 引用。

当可见条目或来源不足以裁决时，先用 `context_request` 选取所需的 `available_context`，此时将 `edits` 留空。收到补充后再提交改动。
