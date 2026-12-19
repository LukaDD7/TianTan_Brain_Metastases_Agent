import os

import argparse
from typing import Optional, Tuple
from urllib.parse import parse_qs, urlparse

# 自动加载 .env 文件（如果存在）
try:
    from dotenv import load_dotenv
    _env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
    if os.path.exists(_env_path):
        load_dotenv(_env_path)
except ImportError:
    pass

# =============================================================================
# 平台模型抽象 (Platform-Model Abstraction)
# =============================================================================

# 解析命令行参数获取 provider 和 具体模型
_parser = argparse.ArgumentParser(add_help=False)
_parser.add_argument(
    "--brain-model",
    type=str,
    default="boyue/deepseek-v4-pro",
    help="Boyue provider/model_name; legacy BRAIN_MODEL_NAME is no longer a hidden runtime override",
)
_parser.add_argument(
    "--sa-model",
    type=str,
    default="boyue/deepseek-v4-pro",
    help="Boyue provider/model_name; legacy SUBAGENT_MODEL_NAME is no longer a hidden runtime override",
)
_parser.add_argument(
    "--vlm-model",
    type=str,
    default=os.getenv("VLM_MODEL_NAME", "azure/gpt-4o-mini"),
    help="格式: provider/model_name",
)
_args, _ = _parser.parse_known_args()

def parse_model_string(model_str: str):
    if "/" not in model_str:
        provider = "azure"
        model_name = model_str
    else:
        provider, model_name = model_str.split("/", 1)
        provider = provider.lower()
        
    api_key = None
    base_url = None
    api_version = None
    
    if provider == "azure":
        # Azure 的 deployment 名字严格区分大小写，且经常有大写，所以不作处理
        # gpt- 前缀 → Azure OpenAI 原生端点 (cognitiveservices.azure.com)
        # 其他 (DeepSeek 等) → Azure MaaS Serverless 端点 (services.ai.azure.com/models)
        if model_name.lower().startswith("gpt5.4-"):
            model_name = "gpt-5.4-" + model_name.split("gpt5.4-", 1)[1]
        if "gpt-" in model_name.lower():
            is_gpt54 = model_name.lower().startswith("gpt-5.4")
            api_key = (
                os.getenv("AZURE_GPT54_API_KEY")
                or os.getenv("AZURE_OPENAI_API_KEY")
            )
            if is_gpt54:
                raw_endpoint = (
                    os.getenv("AZURE_GPT54_RESPONSES_URL")
                    or os.getenv("AZURE_OPENAI_RESPONSES_URL")
                    or os.getenv("AZURE_OPENAI_ENDPOINT")
                )
            else:
                raw_endpoint = (
                    os.getenv("AZURE_OPENAI_RESPONSES_URL")
                    or os.getenv("AZURE_OPENAI_ENDPOINT")
                )
            base_url, url_api_version = _normalize_azure_endpoint(raw_endpoint)
            api_version = (
                url_api_version
                or (os.getenv("AZURE_GPT54_API_VERSION") if is_gpt54 else None)
                or os.getenv("AZURE_OPENAI_API_VERSION")
                or ("2025-04-01-preview" if is_gpt54 else "2025-01-01-preview")
            )
        else:
            api_key = os.getenv("OPENAI_API_KEY")
            base_url = os.getenv("OPENAI_API_BASE", "https://zzzj.services.ai.azure.com/models")
    elif provider in {"boyue", "boyu"}:
        # Same OpenAI-compatible gateway as VWF-ETHos; keep the provider root.
        model_name = model_name.strip()
        api_key = os.getenv("BOYU_API_KEY")
        base_url = os.getenv("BOYU_API_BASE", "").rstrip("/")
        if not base_url:
            raise ValueError("Boyue requires BOYU_API_BASE; no network request was made")
    elif provider == "keystar":
        model_name = model_name.strip()
        base_url = os.getenv("KEYSTAR_API_BASE", "").rstrip("/")
        if not base_url:
            raise ValueError("Keystar requires KEYSTAR_API_BASE; no network request was made")
        if "minimax" in model_name.lower():
            api_key = os.getenv("KEYSTAR_MINIMAX_API_KEY")
        else:
            api_key = os.getenv("KEYSTAR_GENERAL_API_KEY")
    elif provider in ["dashscope", "bailian", "qwen", "aliyun"]:
        # 百炼/DashScope/Qwen 的模型名称官方规范全为小写
        model_name = model_name.lower()
        api_key = os.getenv("DASHSCOPE_API_KEY")
        base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    elif provider == "deepseek":
        # DeepSeek 官方模型全为小写
        model_name = model_name.lower()
        api_key = os.getenv("DEEPSEEK_API_KEY")
        base_url = "https://api.deepseek.com"
    else:
        raise ValueError(f"Unknown provider: {provider} (Supported: azure, boyue, boyu, keystar, dashscope, bailian, deepseek, qwen)")
        
    return model_name, api_key, base_url, api_version


def _normalize_azure_endpoint(raw_endpoint: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """Accept either an Azure resource root or a full Responses API URL.

    Examples:
      https://xxx.cognitiveservices.azure.com
      https://xxx.cognitiveservices.azure.com/openai/responses?api-version=2025-04-01-preview

    LangChain's AzureChatOpenAI still wants the resource root as
    azure_endpoint. The api-version is returned separately.
    """
    if not raw_endpoint:
        return raw_endpoint, None
    parsed = urlparse(raw_endpoint)
    if parsed.scheme and parsed.netloc and "/openai/" in parsed.path:
        api_version = parse_qs(parsed.query).get("api-version", [None])[0]
        return f"{parsed.scheme}://{parsed.netloc}", api_version
    return raw_endpoint.rstrip("/"), None

# --- 1. THE BRAIN (Orchestrator 主推理模型) ---
BRAIN_MODEL_NAME, BRAIN_API_KEY, BRAIN_BASE_URL, BRAIN_API_VERSION = parse_model_string(_args.brain_model)

# --- 2. THE SUBAGENTS (专科推理模型) ---
SUBAGENT_MODEL_NAME, SUBAGENT_API_KEY, SUBAGENT_BASE_URL, SUBAGENT_API_VERSION = parse_model_string(_args.sa_model)

# --- 3. THE EYES (VLM 视觉模型) ---
VLM_MODEL_NAME, VLM_API_KEY, VLM_BASE_URL, VLM_API_VERSION = parse_model_string(_args.vlm_model)

# Auditor 通过阈值（EGR: Evidence Grounding Rate）
AUDITOR_EGR_THRESHOLD = 0.85
AUDITOR_MAX_RETRY = 2  # 审计不通过允许的最大修正轮次

# --- 3. 环境路径 ---
# 优先从环境变量获取，fallback 到服务器路径
MEDICAL_PYTHON_PATH = os.getenv("MEDICAL_PYTHON_PATH", "/Users/lucachangretta/anaconda3/envs/tiantan_mac/bin/python")

# --- 5. 其他配置 ---
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DASHSCOPE_API_KEY = os.getenv("DASHSCOPE_API_KEY", "")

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
    "molecular-pathology-specialist": 8,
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
