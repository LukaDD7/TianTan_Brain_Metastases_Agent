"""
scripts/render_architecture_diagram.py
v7.0 — TiantanBM MDT Agent 架构图渲染脚本

输出: docs/architecture_diagram.png + .pdf  (200 dpi, 适合 PPT / 论文 Figure)

运行:
    conda activate tiantanBM_agent
    python3 scripts/render_architecture_diagram.py

依赖: matplotlib (>=3.5)
"""

import os
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch
from matplotlib.lines import Line2D

# ================================================================
# 中文字体 (macOS / Windows / Linux 通用回退)
# ================================================================
plt.rcParams["font.sans-serif"] = [
    "PingFang SC", "Hiragino Sans GB", "STHeiti",
    "Microsoft YaHei", "SimHei", "Noto Sans CJK SC",
    "Arial Unicode MS", "sans-serif",
]
plt.rcParams["axes.unicode_minus"] = False

# ================================================================
# 调色板 (柔和 / 学术风)
# ================================================================
P = {
    "input":    "#E3F2FD",
    "triage":   "#90CAF9",
    "sa":       "#FFE0B2",
    "validate": "#E1BEE7",
    "debate":   "#F8BBD0",
    "audit":    "#C8E6C9",
    "gate":     "#FFF59D",
    "output":   "#A5D6A7",
    "evolve":   "#B2DFDB",
    "memory":   "#B3E5FC",
    "frame":    "#37474F",
    "arrow":    "#455A64",
    "arrow2":   "#90A4AE",   # 浅灰 (并联 / 条件)
    "evo_arr":  "#00897B",   # 进化注入箭头
    "block":    "#D32F2F",   # 阻断 / 递归
    "side_bg":  "#F5F5F5",   # 侧栏底色
}

# ================================================================
# 画布
# ================================================================
fig, ax = plt.subplots(figsize=(22, 14), dpi=150)
ax.set_xlim(0, 22)
ax.set_ylim(0, 14)
ax.axis("off")

# 标题
fig.text(
    0.5, 0.965,
    "TiantanBM MDT Agent v7.0 — 系统架构图",
    ha="center", va="center", fontsize=22, fontweight="bold",
)
fig.text(
    0.5, 0.935,
    "自适应路由 · 统计冲突量化 · 形式化安全保障 · 三要素自进化",
    ha="center", va="center", fontsize=13, color="#546E7A", style="italic",
)

# ================================================================
# 辅助函数
# ================================================================
def box(x, y, w, h, text, color, *, fontsize=10, weight="normal",
        dashed=False, edge=None, text_color="#212121"):
    rect = FancyBboxPatch(
        (x, y), w, h,
        boxstyle="round,pad=0.04,rounding_size=0.18",
        linewidth=1.6,
        edgecolor=edge or P["frame"],
        facecolor=color,
        linestyle="--" if dashed else "-",
        zorder=2,
    )
    ax.add_patch(rect)
    ax.text(x + w / 2, y + h / 2, text,
            ha="center", va="center", fontsize=fontsize,
            fontweight=weight, color=text_color, zorder=3)


def arrow(x1, y1, x2, y2, *, color=None, dashed=False, lw=1.8, mut=14):
    a = FancyArrowPatch(
        (x1, y1), (x2, y2),
        arrowstyle="-|>", mutation_scale=mut,
        color=color or P["arrow"], linewidth=lw,
        linestyle="--" if dashed else "-",
        zorder=1,
    )
    ax.add_patch(a)


def vline(x, y1, y2, color=None, lw=1.8, dashed=False):
    ax.plot([x, x], [y1, y2],
            color=color or P["arrow"], linewidth=lw,
            linestyle="--" if dashed else "-", zorder=1)


def hline(x1, x2, y, color=None, lw=2.0):
    ax.plot([x1, x2], [y, y],
            color=color or P["arrow"], linewidth=lw, zorder=1)


def phase_tag(y, text):
    """左侧 Phase 标签"""
    ax.text(0.15, y, text,
            ha="left", va="center",
            fontsize=10.5, fontweight="bold",
            color="#37474F", style="italic")


# ================================================================
# 左侧主流程 (x: 1.5 ~ 13.5)
# ================================================================
MAIN_LEFT, MAIN_RIGHT = 1.5, 13.5
MAIN_CX = (MAIN_LEFT + MAIN_RIGHT) / 2  # 7.5

# ---- 0. 输入 ----
box(MAIN_CX - 2.4, 12.45, 4.8, 0.75,
    "患者输入  (病历 / 影像报告 / PDF)",
    P["input"], fontsize=11, weight="bold")

# ---- Phase 0: Triage ----
phase_tag(11.55, "Phase 0\n分诊路由")
box(MAIN_CX - 3.3, 11.15, 6.6, 0.85,
    "triage-gate  SA\ncomplexity / required_subagents / activate_debate / emergency_flag",
    P["triage"], fontsize=10, weight="bold")

# ---- Phase 1: 5 SAs (横向 5 列) ----
phase_tag(10.15, "Phase 1\n动态委派")
sa_y, sa_h, sa_w = 9.30, 0.85, 2.10
sa_gap = (MAIN_RIGHT - MAIN_LEFT - 5 * sa_w) / 4  # 列间距
sa_xs = [MAIN_LEFT + i * (sa_w + sa_gap) for i in range(5)]
sa_names = [
    "imaging\nspecialist",
    "primary-onc\nspecialist",
    "neurosurgery\nspecialist",
    "radiation\nspecialist",
    "molecular\npathology",
]
for x, name in zip(sa_xs, sa_names):
    box(x, sa_y, sa_w, sa_h, name, P["sa"], fontsize=9.5, weight="bold")

# Triage → bus → 5 SAs (fan-out)
fan_out_y = 10.40
arrow(MAIN_CX, 11.15, MAIN_CX, fan_out_y + 0.05)            # 主干
hline(sa_xs[0] + sa_w / 2, sa_xs[-1] + sa_w / 2, fan_out_y) # 横向 bus
for x in sa_xs:
    arrow(x + sa_w / 2, fan_out_y, x + sa_w / 2, sa_y + sa_h, mut=10)

# ---- Phase 1.5: Validator + Calculator ----
phase_tag(8.10, "Phase 1.5\n横向一致 + 冲突量化")
box(MAIN_LEFT + 0.3, 7.40, 5.2, 0.85,
    "cross_agent_validator\n5 条横向规则  CR-001 ~ CR-005",
    P["validate"], fontsize=9.5)
box(MAIN_LEFT + 6.5, 7.40, 5.2, 0.85,
    "conflict_calculator\nCohen's κ  +  Kendall's W (近似)",
    P["validate"], fontsize=9.5)

# 5 SAs → bus → Validator/Calculator (fan-in)
fan_in_y = 8.45
hline(sa_xs[0] + sa_w / 2, sa_xs[-1] + sa_w / 2, fan_in_y)
for x in sa_xs:
    vline(x + sa_w / 2, sa_y, fan_in_y)
# bus → 两个工具
arrow(MAIN_LEFT + 0.3 + 5.2 / 2, fan_in_y, MAIN_LEFT + 0.3 + 5.2 / 2, 8.25, mut=10)
arrow(MAIN_LEFT + 6.5 + 5.2 / 2, fan_in_y, MAIN_LEFT + 6.5 + 5.2 / 2, 8.25, mut=10)

# ---- Phase 1.6: Debate (条件) ----
phase_tag(6.45, "Phase 1.6\n结构化辩论 (条件)")
box(MAIN_LEFT + 1.5, 5.75, 8.8, 0.80,
    "Structured Debate   (≤ 2 轮 Round-Robin)\n仅当 complex 病例 ∧ 检测到冲突时触发",
    P["debate"], fontsize=9.5, dashed=True)

# Validator + Calculator → Debate (虚线表示条件)
arrow(MAIN_LEFT + 0.3 + 5.2 / 2, 7.40, MAIN_LEFT + 1.5 + 8.8 / 2 - 1, 6.55,
      dashed=True, color=P["arrow2"])
arrow(MAIN_LEFT + 6.5 + 5.2 / 2, 7.40, MAIN_LEFT + 1.5 + 8.8 / 2 + 1, 6.55,
      dashed=True, color=P["arrow2"])

# Calculator → Audit (无冲突直接走)
arrow(MAIN_LEFT + 6.5 + 5.2 / 2, 7.40, MAIN_CX, 4.65, color=P["arrow"])

# ---- Phase 2: Auditor ----
phase_tag(4.45, "Phase 2\n证据审计")
box(MAIN_LEFT + 0.5, 3.70, 11.5, 0.95,
    "evidence-auditor  SA\n①  物理溯源        ②  支撑一致性        ③  EBM 等级校验        (EGR ≥ 0.85)",
    P["audit"], fontsize=10, weight="bold")

# Debate → Audit
arrow(MAIN_CX, 5.75, MAIN_CX, 4.65, dashed=True, color=P["arrow2"])

# ---- Phase 3: 三重提交关卡 ----
phase_tag(2.65, "Phase 3\n三重关卡提交")
gate_y, gate_h, gate_w = 1.85, 0.95, 3.7
gate_gap = (MAIN_RIGHT - MAIN_LEFT - 3 * gate_w) / 2
gate_xs = [MAIN_LEFT + i * (gate_w + gate_gap) for i in range(3)]
box(gate_xs[0], gate_y, gate_w, gate_h,
    "Gate 1\nAudit Marker\n(EGR ≥ 0.85)", P["gate"], fontsize=9.5)
box(gate_xs[1], gate_y, gate_w, gate_h,
    "Gate 2\nStructure\n(9 Modules 完整)", P["gate"], fontsize=9.5)
box(gate_xs[2], gate_y, gate_w, gate_h,
    "Gate 3\n15 Safety Invariants\n(6 Critical 一票否决)",
    P["gate"], fontsize=9.5, weight="bold")

# Audit → 3 Gates
for gx in gate_xs:
    arrow(gx + gate_w / 2, 3.70, gx + gate_w / 2, gate_y + gate_h, mut=10)

# 3 Gates → Output
out_y = 0.35
box(MAIN_CX - 3.0, out_y, 6.0, 0.85,
    "MDT Report.md  +  safety_audit.json",
    P["output"], fontsize=11, weight="bold")
for gx in gate_xs:
    arrow(gx + gate_w / 2, gate_y, MAIN_CX, out_y + 0.85, mut=10, color=P["arrow2"])

# ---- Audit 失败 → 递归回 SA ----
arrow(MAIN_LEFT + 0.5, 4.20, MAIN_LEFT - 0.6, 9.55,
      dashed=True, color=P["block"], lw=1.6)
ax.text(MAIN_LEFT - 0.55, 6.85,
        "Auditor\n失败递归\n(≤ MAX_RETRY)",
        fontsize=8.5, color=P["block"], ha="center", va="center",
        fontweight="bold",
        bbox=dict(boxstyle="round,pad=0.25", facecolor="white",
                  edgecolor=P["block"], linewidth=1.0))

# ---- Critical Safety 阻断 ----
arrow(gate_xs[2] + gate_w / 2, gate_y, gate_xs[2] + gate_w + 0.4, 0.85,
      dashed=True, color=P["block"], lw=1.6)
ax.text(gate_xs[2] + gate_w + 0.55, 0.55,
        "Critical 违规 →\nSUBMISSION BLOCKED",
        fontsize=8.5, color=P["block"], ha="left", va="center",
        fontweight="bold")

# ================================================================
# 右侧面板:进化 & 记忆 (x: 14.5 ~ 21.5)
# ================================================================
SIDE_LEFT, SIDE_RIGHT = 14.50, 21.50
SIDE_W = SIDE_RIGHT - SIDE_LEFT

# 侧栏底色
ax.add_patch(FancyBboxPatch(
    (SIDE_LEFT - 0.10, 0.20), SIDE_W + 0.20, 12.85,
    boxstyle="round,pad=0.05,rounding_size=0.20",
    facecolor=P["side_bg"], edgecolor="#CFD8DC", linewidth=0.8, zorder=0,
))

# 侧栏标题
ax.text(SIDE_LEFT + SIDE_W / 2, 12.65,
        "进化  &  记忆", ha="center", va="center",
        fontsize=14, fontweight="bold", color="#00695C")

# --- 评估 ---
ax.text(SIDE_LEFT + 0.20, 12.05,
        "▌ 评估管线  (WS-3)",
        ha="left", va="center", fontsize=10.5,
        fontweight="bold", color="#00695C")
box(SIDE_LEFT + 0.2, 11.20, SIDE_W - 0.4, 0.70,
    "LLM-as-Judge   8 维 / 40 分制\nD1~D8  →  ESR_total  +  进化信号",
    P["evolve"], fontsize=9.5, weight="bold")

# --- 进化要素 ---
ax.text(SIDE_LEFT + 0.20, 10.65,
        "▌ 自进化三要素  (WS-7)",
        ha="left", va="center", fontsize=10.5,
        fontweight="bold", color="#00695C")
box(SIDE_LEFT + 0.2,  9.85, SIDE_W - 0.4, 0.65,
    "①  Prompt Refinement\n   修改 *_prompt.py  +  git tag",
    P["evolve"], fontsize=9)
box(SIDE_LEFT + 0.2,  9.05, SIDE_W - 0.4, 0.65,
    "②  Experience Library\n   workspace/evolution/*.jsonl  +  Distilled Insights",
    P["evolve"], fontsize=9)
box(SIDE_LEFT + 0.2,  8.25, SIDE_W - 0.4, 0.65,
    "③  Arbitration Weights\n   JSON  ·  EBM × Priority  ·  阻尼 5%",
    P["evolve"], fontsize=9)

# --- 记忆三层 ---
ax.text(SIDE_LEFT + 0.20, 7.70,
        "▌ 三层记忆架构",
        ha="left", va="center", fontsize=10.5,
        fontweight="bold", color="#00695C")
box(SIDE_LEFT + 0.2, 6.90, SIDE_W - 0.4, 0.65,
    "Working Memory  (单会话)\nInMemoryStore  +  SkillContext",
    P["memory"], fontsize=9)
box(SIDE_LEFT + 0.2, 6.10, SIDE_W - 0.4, 0.65,
    "Episodic Memory  (跨会话)\nSQLite FTS5  ·  3D 分类索引",
    P["memory"], fontsize=9)
box(SIDE_LEFT + 0.2, 5.30, SIDE_W - 0.4, 0.65,
    "Semantic Memory  (持久知识)\ndistilled_insights.json",
    P["memory"], fontsize=9)

# --- 进化轮次 (Incremental Ablation) ---
ax.text(SIDE_LEFT + 0.20, 4.75,
        "▌ 进化轮次  (Incremental Ablation)",
        ha="left", va="center", fontsize=10.5,
        fontweight="bold", color="#00695C")
box(SIDE_LEFT + 0.2, 3.40, SIDE_W - 0.4, 1.20,
    "R0   baseline\n"
    "R1   +  Prompt Refinement\n"
    "R2   +  Experience Library\n"
    "R3   +  Arbitration Weight Tuning",
    "#E0F2F1", fontsize=9)

# --- 三重独立护栏说明 ---
ax.text(SIDE_LEFT + 0.20, 2.85,
        "▌ 三重独立护栏",
        ha="left", va="center", fontsize=10.5,
        fontweight="bold", color="#B71C1C")
box(SIDE_LEFT + 0.2, 0.45, SIDE_W - 0.4, 2.25,
    "①  Cross-Agent Validator\n"
    "     横向一致性  (CR-001~005)\n\n"
    "②  Evidence Auditor\n"
    "     纵向引用真伪  (EGR / SCR)\n\n"
    "③  Safety Invariants\n"
    "     形式化临床红线  (15 条)\n\n"
    "→  互为备份, 可单独消融",
    "#FFEBEE", fontsize=9)

# ================================================================
# 进化注入箭头 (右 → 主流程)
# ================================================================
# Judge → Triage 复杂度判定可参考历史
arrow(SIDE_LEFT, 11.55, MAIN_RIGHT - 0.3, 11.55,
      dashed=True, color=P["evo_arr"], lw=1.4)
ax.text(MAIN_RIGHT + 0.05, 11.85, "Judge 评分 → 进化信号",
        fontsize=8, color=P["evo_arr"], ha="left", va="center", style="italic")

# Experience Library → SA 委派 (注入 context)
arrow(SIDE_LEFT, 9.40, MAIN_RIGHT - 0.3, 9.85,
      dashed=True, color=P["evo_arr"], lw=1.4)
ax.text(MAIN_RIGHT + 0.05, 9.55, "Experience\n注入 context",
        fontsize=8, color=P["evo_arr"], ha="left", va="center", style="italic")

# Arbitration Weights → Conflict Calculator
arrow(SIDE_LEFT, 8.60, MAIN_RIGHT - 0.5, 7.85,
      dashed=True, color=P["evo_arr"], lw=1.4)
ax.text(MAIN_RIGHT + 0.05, 8.20, "权重\n实时读取",
        fontsize=8, color=P["evo_arr"], ha="left", va="center", style="italic")

# Output → Episodic Memory 写入
arrow(MAIN_CX + 3.0, 0.75, SIDE_LEFT + 0.1, 6.40,
      dashed=True, color=P["evo_arr"], lw=1.4)
ax.text(13.6, 3.0, "Case 完成\n写入 Episodic\n+ Experience",
        fontsize=8, color=P["evo_arr"], ha="left", va="center",
        style="italic", fontweight="bold",
        bbox=dict(boxstyle="round,pad=0.25", facecolor="white",
                  edgecolor=P["evo_arr"], linewidth=0.8))

# ================================================================
# 图例
# ================================================================
legend_handles = [
    mpatches.Patch(color=P["input"],    label="输入"),
    mpatches.Patch(color=P["triage"],   label="Triage 分诊"),
    mpatches.Patch(color=P["sa"],       label="Specialist Agent"),
    mpatches.Patch(color=P["validate"], label="一致性 / 冲突量化"),
    mpatches.Patch(color=P["debate"],   label="Debate (条件)"),
    mpatches.Patch(color=P["audit"],    label="证据审计"),
    mpatches.Patch(color=P["gate"],     label="提交关卡"),
    mpatches.Patch(color=P["output"],   label="最终报告"),
    mpatches.Patch(color=P["evolve"],   label="进化 / Judge"),
    mpatches.Patch(color=P["memory"],   label="记忆层"),
    Line2D([0], [0], color=P["arrow"],   linewidth=1.8, label="主流程"),
    Line2D([0], [0], color=P["arrow2"],  linewidth=1.8,
           linestyle="--", label="并联 / 条件"),
    Line2D([0], [0], color=P["evo_arr"], linewidth=1.6,
           linestyle="--", label="进化 / 记忆注入"),
    Line2D([0], [0], color=P["block"],   linewidth=1.6,
           linestyle="--", label="递归 / 阻断"),
]
ax.legend(handles=legend_handles,
          loc="lower center",
          bbox_to_anchor=(0.5, -0.045),
          ncol=7, fontsize=9, frameon=False,
          handlelength=1.5, columnspacing=1.0)

# ================================================================
# 保存
# ================================================================
out_dir = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "docs"
)
os.makedirs(out_dir, exist_ok=True)
png_path = os.path.join(out_dir, "architecture_diagram.png")
pdf_path = os.path.join(out_dir, "architecture_diagram.pdf")

plt.subplots_adjust(left=0.02, right=0.98, top=0.92, bottom=0.05)
plt.savefig(png_path, dpi=200, bbox_inches="tight", facecolor="white")
plt.savefig(pdf_path,             bbox_inches="tight", facecolor="white")

print(f"[OK]  PNG  →  {os.path.relpath(png_path)}")
print(f"[OK]  PDF  →  {os.path.relpath(pdf_path)}")
