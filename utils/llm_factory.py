import os
import sys
# 引入 LangChain 的封装，因为 DeepAgents 需要 LangChain 对象，而不是纯 OpenAI client
from langchain_openai import ChatOpenAI
from openai import OpenAI # 保留原生 Client 给 VLM 用

# 动态加载根目录 config
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
import config


def get_brain_client_langchain():
    """
    [Orchestrator] 获取支持思考模式的 LangChain 对象
    用于复杂推理任务（仲裁、报告合成、多阶段规划）
    """
    if not config.BRAIN_API_KEY:
        raise ValueError(f"❌ MISSING: API key for model '{config.BRAIN_MODEL_NAME}'.")

    kwargs = dict(
        model=config.BRAIN_MODEL_NAME,
        api_key=config.BRAIN_API_KEY,
        base_url=config.BRAIN_BASE_URL,
        temperature=0.6,
        request_timeout=120,  # v8.3: 防止 API 响应慢时无限期挂起
    )
    if config.BRAIN_MODEL_NAME.startswith("deepseek"):
        # DeepSeek 默认开启 thinking mode，LangChain 不支持 reasoning_content 回传，必须关闭
        kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
    else:
        # DashScope/Qwen 支持 enable_thinking
        kwargs["extra_body"] = {"enable_thinking": True}

    return ChatOpenAI(**kwargs)


def get_subagent_client_langchain():
    """
    [SubAgent] SubAgent 专用 LangChain 对象（关闭思考模式）

    支持模型后端切换（通过 config.SUBAGENT_MODEL_NAME）：
    - "qwen3.6-plus" → DashScope (enable_thinking=False)
    - "deepseek-v4-flash" → DeepSeek API
    - "deepseek-v4-pro" → DeepSeek API
    """
    model_name = config.SUBAGENT_MODEL_NAME

    # DeepSeek V4 后端
    if model_name.startswith("deepseek"):
        if not config.DEEPSEEK_API_KEY:
            raise ValueError("❌ MISSING: DEEPSEEK_API_KEY in env for DeepSeek models.")
        return ChatOpenAI(
            model=model_name,
            api_key=config.DEEPSEEK_API_KEY,
            base_url=config.DEEPSEEK_BASE_URL,
            temperature=0.3,
            max_tokens=8000,
            request_timeout=120,  # v8.3: 防止 DeepSeek 响应慢时无限期挂起
            extra_body={"thinking": {"type": "disabled"}},
        )

    # DashScope/Qwen 后端（默认）
    if not config.BRAIN_API_KEY:
        raise ValueError("❌ MISSING: DASHSCOPE_API_KEY in env.")

    return ChatOpenAI(
        model=model_name,
        api_key=config.BRAIN_API_KEY,
        base_url=config.BRAIN_BASE_URL,
        temperature=0.3,
        extra_body={
            "enable_thinking": False,  # 必须显式关闭，DashScope 结构化输出要求
        },
    )


def get_vlm_client():
    """
    [Vision Tool] 获取 VLM 原生 Client (用于 analyze_image 工具)

    支持模型后端切换（通过 config.VLM_MODEL_NAME）：
    - "qwen-vl-flash" → DashScope (开发阶段，低成本)
    - "qwen3.6-plus" → DashScope (生产环境，高质量)
    """
    model_name = config.VLM_MODEL_NAME

    # 开发阶段: Qwen-VL-Flash (DashScope)
    if "dashscope" in config.VLM_BASE_URL or not config.VLM_API_KEY:
        key = config.VLM_API_KEY or os.getenv("DASHSCOPE_API_KEY")
        if not key:
            raise ValueError("❌ MISSING: DASHSCOPE_API_KEY (for VLM).")
        return OpenAI(api_key=key, base_url=config.VLM_BASE_URL)

    return OpenAI(
        api_key=config.VLM_API_KEY,
        base_url=config.VLM_BASE_URL,
    )