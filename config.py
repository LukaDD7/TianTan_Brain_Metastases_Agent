import os

# 自动加载 .env 文件（如果存在）
try:
    from dotenv import load_dotenv
    _env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
    if os.path.exists(_env_path):
        load_dotenv(_env_path)
except ImportError:
    pass

# --- 1. THE BRAIN (Orchestrator 主推理模型) ---
# 默认 deepseek-v4-pro，可通过环境变量 BRAIN_MODEL_NAME 切换
BRAIN_MODEL_NAME = os.getenv("BRAIN_MODEL_NAME", "deepseek-v4-flash")
# 根据模型名自动选择 API 端点（DeepSeek vs DashScope）
if BRAIN_MODEL_NAME.startswith("deepseek"):
    BRAIN_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
    BRAIN_BASE_URL = "https://api.deepseek.com"
else:
    BRAIN_API_KEY = os.getenv("DASHSCOPE_API_KEY")
    BRAIN_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"

# --- 2. THE EYES (VLM 视觉模型) ---
# 开发阶段使用 qwen3-vl-flash 降低成本，生产环境可切回 qwen3.6-plus
VLM_MODEL_NAME = os.getenv("VLM_MODEL_NAME", "qwen3-vl-flash")
VLM_API_KEY = os.getenv("DASHSCOPE_API_KEY")
VLM_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"

# --- 3. 环境路径 ---
# 优先从环境变量获取，fallback 到服务器路径
MEDICAL_PYTHON_PATH = os.getenv("MEDICAL_PYTHON_PATH", "/home/luzhenyang/anaconda3/envs/tiantanBM_agent/bin/python")

# --- 4. v7.1 架构常量 ---
# SubAgent 模型（统一，便于消融实验中替换对比）
# 可选: "qwen3.6-plus", "deepseek-v4-flash", "deepseek-v4-pro"
SUBAGENT_MODEL_NAME = os.getenv("SUBAGENT_MODEL_NAME", "deepseek-v4-flash")

# Auditor 通过阈值（EGR: Evidence Grounding Rate）
AUDITOR_EGR_THRESHOLD = 0.85
AUDITOR_MAX_RETRY = 2  # 审计不通过允许的最大修正轮次

# --- 5. DeepSeek V4 配置 (可选后端) ---
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = "https://api.deepseek.com"

# DeepSeek 模型 ID
DEEPSEEK_FLASH_MODEL = "deepseek-v4-flash"   # 13B active, 成本低，适合 SubAgent
DEEPSEEK_PRO_MODEL = "deepseek-v4-pro"       # 49B active, 适合 Orchestrator 复杂推理

# --- 6. v8.0 per-Agent 工具调用预算 ---
# 每个 SubAgent 单次委派的最大工具调用次数（防止冗长循环）
MAX_TOOL_CALLS_PER_AGENT = {
    "triage-gate": 20,
    "imaging-specialist": 40,
    "primary-oncology-specialist": 80,
    "neurosurgery-specialist": 50,
    "radiation-oncology-specialist": 60,
    "molecular-pathology-specialist": 80,
    "evidence-auditor": 80,
}
MAX_TOOL_CALLS_DEFAULT = 30  # 未列出的 agent 默认上限

# --- 7. v8.2 基于病例复杂度的动态预算乘数 ---
COMPLEXITY_BUDGET_MULTIPLIER = {
    "simple": 0.8,      # simple 病例减少 20% 预算（避免过度探索）
    "moderate": 1.0,    # moderate 保持默认
    "complex": 1.5,    # complex 病例增加 50% 预算
}
COMPLEXITY_BUDGET_DEFAULT = "moderate"  # 默认复杂度（用于 fallback）

# 每个 SubAgent 单次委派的最大图片分析次数
MAX_IMAGES_PER_AGENT = 3

# v7.0 WS-6: 结构化辩论最大轮次（硬约束，代码层面计数器强制执行）
MAX_DEBATE_ROUNDS = 2
