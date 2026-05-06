"""
scripts/render_research_problem_diagram.py
科学发现智能体核心科学问题 · PPT 配图

输出: docs/research_problem_diagram.png + .pdf

叙事:
  应用场景 (长程科学发现任务)
        ↓
  现有 LLM Agent 范式的四重壁垒
    ① 通-专认知双重壁垒
    ② 显式推演效能瓶颈
    ③ 跨工具协同轨迹灾难
    ④ 隐式耦合理论缺陷
        ↓
  ★ 核心科学问题 ★
        ↓
  突破方向: 通-专结合  ⊕  隐变量耦合
"""

import os
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch, Circle

# ================== 字体 ==================
plt.rcParams["font.sans-serif"] = [
    "PingFang SC", "Hiragino Sans GB", "STHeiti",
    "Microsoft YaHei", "SimHei", "Noto Sans CJK SC",
    "Arial Unicode MS", "sans-serif",
]
plt.rcParams["axes.unicode_minus"] = False

# ================== 配色 (PPT 友好,对比适中) ==================
C = {
    "bg":           "#FAFBFC",
    "scenario":     "#CFD8DC",
    "scenario_dk":  "#37474F",

    "barrier_bg":   "#FFEBEE",
    "barrier_dk":   "#C62828",
    "barrier_acc":  "#EF5350",

    "problem":      "#FFF3B0",
    "problem_dk":   "#E65100",

    "solution":     "#E0F2F1",
    "solution_dk":  "#00695C",
    "solution_acc": "#26A69A",
    "highlight":    "#1565C0",

    "arrow":        "#37474F",
    "frame":        "#37474F",
    "text":         "#212121",
    "text_light":   "#546E7A",
    "white":        "#FFFFFF",
}

# ================== 画布 ==================
W, H = 20, 13
fig, ax = plt.subplots(figsize=(W, H), dpi=150)
ax.set_xlim(0, W)
ax.set_ylim(0, H)
ax.axis("off")
fig.patch.set_facecolor(C["bg"])


# ================== 工具函数 ==================
def box(x, y, w, h, color, *, edge=None, lw=1.6, dashed=False):
    rect = FancyBboxPatch(
        (x, y), w, h,
        boxstyle="round,pad=0.05,rounding_size=0.18",
        linewidth=lw,
        edgecolor=edge or C["frame"],
        facecolor=color,
        linestyle="--" if dashed else "-",
        zorder=2,
    )
    ax.add_patch(rect)


def varrow(x, y_from, y_to, color=None, lw=3.0, mut=25):
    a = FancyArrowPatch(
        (x, y_from), (x, y_to),
        arrowstyle="-|>", mutation_scale=mut,
        color=color or C["arrow"], linewidth=lw, zorder=1,
    )
    ax.add_patch(a)


# ================== 标题 ==================
ax.text(W / 2, 12.45, "科学发现智能体  ·  核心科学问题",
        ha="center", va="center", fontsize=22, fontweight="bold",
        color=C["text"])
ax.text(W / 2, 11.95, "通-专结合 × 隐变量耦合 的高效长程学习与推理机制",
        ha="center", va="center", fontsize=13,
        color=C["text_light"], style="italic")

# ================== Layer 1: 应用场景 ==================
sc_top, sc_bot = 11.50, 10.40
box(1.5, sc_bot, W - 3, sc_top - sc_bot,
    C["scenario"], edge=C["scenario_dk"], lw=2.0)
ax.text(W / 2, sc_top - 0.32,
        "应用场景  |  科学发现智能体的长程复杂任务",
        ha="center", va="center", fontsize=13, fontweight="bold",
        color=C["scenario_dk"])
ax.text(W / 2, sc_bot + 0.32,
        "复杂工具协同   ·   多步骤跨学科推理   ·   长链路决策   ·   持续累积式学习",
        ha="center", va="center", fontsize=11, color=C["scenario_dk"])

varrow(W / 2, sc_bot, 10.10)

# ================== Layer 2: 四壁垒 ==================
ax.text(W / 2, 9.95, "现有 LLM Agent 范式  →  四重壁垒",
        ha="center", va="center", fontsize=14, fontweight="bold",
        color=C["barrier_dk"])

bar_top, bar_bot = 9.65, 6.55
bar_h = bar_top - bar_bot   # 3.10
n = 4
inner_left, inner_right = 0.8, 19.2
inner_w = inner_right - inner_left
gap = 0.30
card_w = (inner_w - (n - 1) * gap) / n  # ≈ 4.37
xs = [inner_left + i * (card_w + gap) for i in range(n)]

barriers = [
    {"id": "①", "title": "通-专认知双重壁垒", "icon": "circle_pair",
     "lines": ["通用基座 : 泛化广,缺专业深度",
               "专用基座 : 深度高,丧失泛化性",
               "—— 协同进化机理空白"]},
    {"id": "②", "title": "显式推演效能瓶颈", "icon": "expand",
     "lines": ["长链推理  →  轨迹膨胀",
               "重复中间  →  推理冗余",
               "符号空间  →  语义漂移"]},
    {"id": "③", "title": "跨工具协同轨迹灾难", "icon": "tangle",
     "lines": ["显式语言空间追踪意图",
               "状态迁移  →  开销爆炸",
               "复杂规划  →  控制失效"]},
    {"id": "④", "title": "隐式耦合理论缺陷", "icon": "puzzle",
     "lines": ["推理轨迹建模  ?",
               "工具调用约束  ?",
               "潜状态压缩    ?",
               "—— 缺统一耦合框架"]},
]

for x, b in zip(xs, barriers):
    # 卡片底
    box(x, bar_bot, card_w, bar_h, C["barrier_bg"],
        edge=C["barrier_dk"], lw=1.8)

    # 编号 (大字, 半透明, 左上角)
    ax.text(x + 0.30, bar_top - 0.20, b["id"],
            ha="left", va="top", fontsize=24, fontweight="bold",
            color=C["barrier_dk"], alpha=0.55)

    # 标题
    ax.text(x + card_w / 2, bar_top - 0.50, b["title"],
            ha="center", va="top", fontsize=12, fontweight="bold",
            color=C["barrier_dk"])

    # 图标
    icon_y = bar_top - 1.55
    icon_cx = x + card_w / 2

    if b["icon"] == "circle_pair":
        # ① 通用 vs 专用 — 两个不交圆 + ✕
        ax.add_patch(Circle((icon_cx - 0.45, icon_y), 0.32,
                            facecolor=C["white"], edgecolor=C["barrier_acc"],
                            lw=2, zorder=3))
        ax.add_patch(Circle((icon_cx + 0.45, icon_y), 0.32,
                            facecolor=C["white"], edgecolor=C["barrier_acc"],
                            lw=2, zorder=3))
        ax.text(icon_cx - 0.45, icon_y, "通", ha="center", va="center",
                fontsize=11, color=C["barrier_dk"], fontweight="bold", zorder=4)
        ax.text(icon_cx + 0.45, icon_y, "专", ha="center", va="center",
                fontsize=11, color=C["barrier_dk"], fontweight="bold", zorder=4)
        ax.text(icon_cx, icon_y, "×", ha="center", va="center",
                fontsize=22, color=C["barrier_dk"], fontweight="bold", zorder=5)

    elif b["icon"] == "expand":
        # ② 链条不断膨胀
        for i, sz in enumerate([0.10, 0.14, 0.20, 0.28]):
            ax.add_patch(Circle((icon_cx - 0.55 + i * 0.36, icon_y), sz,
                                facecolor=C["barrier_acc"], alpha=0.78,
                                edgecolor=C["barrier_dk"], lw=0.8, zorder=3))
        ax.annotate("", xy=(icon_cx + 0.92, icon_y),
                    xytext=(icon_cx + 0.55, icon_y),
                    arrowprops=dict(arrowstyle="->",
                                    color=C["barrier_dk"], lw=1.6))

    elif b["icon"] == "tangle":
        # ③ 乱麻箭头 (3 条交叉)
        edges = [
            ((-0.65, -0.25), ( 0.55,  0.25)),
            ((-0.55,  0.30), ( 0.65, -0.20)),
            ((-0.50,  0.10), ( 0.50,  0.05)),
        ]
        for (dx1, dy1), (dx2, dy2) in edges:
            ax.annotate("", xy=(icon_cx + dx2, icon_y + dy2),
                        xytext=(icon_cx + dx1, icon_y + dy1),
                        arrowprops=dict(
                            arrowstyle="->",
                            color=C["barrier_acc"], lw=1.7, alpha=0.85,
                            connectionstyle="arc3,rad=0.40"))

    elif b["icon"] == "puzzle":
        # ④ 三块拼图 + 缺失 ?
        positions = [(-0.85, C["barrier_acc"], False),
                     (-0.30, C["barrier_acc"], False),
                     ( 0.25, C["white"],       True)]
        for px, fc, dashed in positions:
            ax.add_patch(FancyBboxPatch(
                (icon_cx + px, icon_y - 0.22), 0.42, 0.42,
                boxstyle="round,pad=0.01,rounding_size=0.05",
                facecolor=fc, edgecolor=C["barrier_dk"], lw=1.5,
                linestyle="--" if dashed else "-", zorder=3,
            ))
        ax.text(icon_cx + 0.46, icon_y, "?",
                ha="center", va="center", fontsize=16,
                color=C["barrier_dk"], fontweight="bold", zorder=4)

    # 描述文字 (从 icon 下方开始)
    desc_top = bar_bot + 1.05
    line_step = 0.27
    for i, line in enumerate(b["lines"]):
        ax.text(x + card_w / 2, desc_top - i * line_step, line,
                ha="center", va="center", fontsize=9.5,
                color=C["text"])

varrow(W / 2, bar_bot, 6.20)

# ================== Layer 3: 核心科学问题 ==================
prob_top, prob_bot = 6.05, 4.65
box(1.5, prob_bot, W - 3, prob_top - prob_bot,
    C["problem"], edge=C["problem_dk"], lw=2.5)
ax.text(W / 2, prob_top - 0.30, "★  核心科学问题  ★",
        ha="center", va="center", fontsize=12, fontweight="bold",
        color=C["problem_dk"])
ax.text(W / 2, (prob_top + prob_bot) / 2 - 0.10,
        "如何在隐变量建模条件下,构建通-专结合的高效长程学习与推理机制?",
        ha="center", va="center", fontsize=14.5, fontweight="bold",
        color=C["text"])

varrow(W / 2, prob_bot, 4.30)

# ================== Layer 4: 突破方向 ==================
ax.text(W / 2, 4.15, "突破方向  |  通-专结合   ⊕   隐变量耦合",
        ha="center", va="center", fontsize=14, fontweight="bold",
        color=C["solution_dk"])

sol_top, sol_bot = 3.85, 0.30

# ---- 左卡: 通-专双基座 ----
left_x, left_w = 0.5, 9.0
box(left_x, sol_bot, left_w, sol_top - sol_bot,
    C["solution"], edge=C["solution_dk"], lw=2.0)
ax.text(left_x + left_w / 2, sol_top - 0.30,
        "通-专双基座协同进化",
        ha="center", va="top", fontsize=12, fontweight="bold",
        color=C["solution_dk"])

# 两个圆 (相离, 中间是协同进化重叠桥)
gen_cx = left_x + 2.25
spec_cx = left_x + left_w - 2.25
base_cy = 1.95
r = 1.05

ax.add_patch(Circle((gen_cx, base_cy), r,
                    facecolor=C["solution_acc"], alpha=0.45,
                    edgecolor=C["solution_dk"], lw=2, zorder=3))
ax.add_patch(Circle((spec_cx, base_cy), r,
                    facecolor=C["highlight"], alpha=0.40,
                    edgecolor=C["solution_dk"], lw=2, zorder=3))

ax.text(gen_cx, base_cy + 0.42, "通用基座",
        ha="center", va="center", fontsize=11.5, fontweight="bold",
        color=C["solution_dk"], zorder=4)
ax.text(gen_cx, base_cy - 0.05, "可迁移",
        ha="center", va="center", fontsize=9.5, color=C["text"], zorder=4)
ax.text(gen_cx, base_cy - 0.32, "基础认知",
        ha="center", va="center", fontsize=9.5, color=C["text"], zorder=4)

ax.text(spec_cx, base_cy + 0.42, "专用基座",
        ha="center", va="center", fontsize=11.5, fontweight="bold",
        color=C["solution_dk"], zorder=4)
ax.text(spec_cx, base_cy - 0.05, "长程",
        ha="center", va="center", fontsize=9.5, color=C["text"], zorder=4)
ax.text(spec_cx, base_cy - 0.32, "持续进化",
        ha="center", va="center", fontsize=9.5, color=C["text"], zorder=4)

# 中间协同进化标签
ax.text((gen_cx + spec_cx) / 2, base_cy + 0.05, "协同\n进化",
        ha="center", va="center", fontsize=10.5, fontweight="bold",
        color="#37474F", zorder=5,
        bbox=dict(boxstyle="round,pad=0.30",
                  facecolor=C["white"],
                  edgecolor=C["solution_dk"], linewidth=1.0))

# 双向箭头 (上下)
ax.annotate("", xy=(spec_cx - 0.95, base_cy + 1.20),
            xytext=(gen_cx + 0.95, base_cy + 1.20),
            arrowprops=dict(arrowstyle="<->", color=C["solution_dk"], lw=1.6))
ax.annotate("", xy=(spec_cx - 0.95, base_cy - 1.20),
            xytext=(gen_cx + 0.95, base_cy - 1.20),
            arrowprops=dict(arrowstyle="<->", color=C["solution_dk"], lw=1.6))

# 底注
ax.text(left_x + left_w / 2, sol_bot + 0.25,
        "通用基座提供基础认知 · 专用基座沉淀领域经验 · 双基座迭代协同",
        ha="center", va="center", fontsize=9.5,
        color=C["text_light"], style="italic")

# ---- 中间 ⊕ ----
ax.text(W / 2, 2.05, "⊕",
        ha="center", va="center", fontsize=32,
        color=C["solution_dk"], fontweight="bold",
        bbox=dict(boxstyle="circle,pad=0.30",
                  facecolor=C["white"],
                  edgecolor=C["solution_dk"], linewidth=2.5))

# ---- 右卡: 统一隐变量耦合空间 ----
right_x, right_w = 10.5, 9.0
box(right_x, sol_bot, right_w, sol_top - sol_bot,
    C["solution"], edge=C["solution_dk"], lw=2.0)
ax.text(right_x + right_w / 2, sol_top - 0.30,
        "统一隐变量耦合空间   z",
        ha="center", va="top", fontsize=12, fontweight="bold",
        color=C["solution_dk"])

submodules = [
    {"name": "z_traj",  "label": "推理轨迹\n建模",
     "desc": "紧凑表征\n推理路径"},
    {"name": "z_tool",  "label": "工具调用\n约束",
     "desc": "隐空间内\n约束意图"},
    {"name": "z_state", "label": "潜状态\n压缩",
     "desc": "关键状态\n低维编码"},
]
sub_top, sub_bot = sol_top - 0.65, sol_bot + 0.65
sub_h = sub_top - sub_bot  # ≈ 2.55
sub_inner = right_w - 0.6
sub_gap = 0.25
sub_w = (sub_inner - 2 * sub_gap) / 3
sub_x_start = right_x + 0.30

for i, m in enumerate(submodules):
    sx = sub_x_start + i * (sub_w + sub_gap)
    box(sx, sub_bot, sub_w, sub_h, C["white"],
        edge=C["solution_acc"], lw=1.8)
    # 变量名 (等宽字体强调)
    ax.text(sx + sub_w / 2, sub_top - 0.30, m["name"],
            ha="center", va="top", fontsize=12, fontweight="bold",
            color=C["highlight"], family="monospace")
    # 中文标签
    ax.text(sx + sub_w / 2, sub_top - 0.85, m["label"],
            ha="center", va="top", fontsize=10.5, fontweight="bold",
            color=C["solution_dk"])
    # 描述
    ax.text(sx + sub_w / 2, sub_bot + 0.55, m["desc"],
            ha="center", va="center", fontsize=9.5, color=C["text"])

ax.text(right_x + right_w / 2, sol_bot + 0.25,
        "三要素统一耦合  →  高效长程推理 · 稳定可控规划",
        ha="center", va="center", fontsize=9.5,
        color=C["text_light"], style="italic")

# ================== 保存 ==================
out_dir = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "docs"
)
os.makedirs(out_dir, exist_ok=True)
png_path = os.path.join(out_dir, "research_problem_diagram.png")
pdf_path = os.path.join(out_dir, "research_problem_diagram.pdf")

plt.subplots_adjust(left=0.01, right=0.99, top=0.98, bottom=0.01)
plt.savefig(png_path, dpi=200, bbox_inches="tight", facecolor=C["bg"])
plt.savefig(pdf_path,             bbox_inches="tight", facecolor=C["bg"])

print(f"[OK]  PNG  →  {os.path.relpath(png_path)}")
print(f"[OK]  PDF  →  {os.path.relpath(pdf_path)}")
