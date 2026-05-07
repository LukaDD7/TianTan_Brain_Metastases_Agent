import os
import sys
# 引入 LangChain 的封装，因为 DeepAgents 需要 LangChain 对象，而不是纯 OpenAI client
from langchain_openai import ChatOpenAI, AzureChatOpenAI
from openai import OpenAI, AzureOpenAI # 保留原生 Client 给 VLM 用

# 动态加载根目录 config
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
import config
import httpx

from langchain_core.callbacks import BaseCallbackHandler

class RetryMonitorCallback(BaseCallbackHandler):
    def __init__(self):
        self.retry_count = 0

    def on_chat_model_start(self, serialized, messages, **kwargs):
        try:
            if not messages or not messages[0]: return
            last_msg = messages[0][-1]
            content = getattr(last_msg, 'content', str(last_msg))
            # 捕获常见的 JSON/Pydantic 解析报错关键字
            if isinstance(content, str) and ('Failed to parse' in content or 'OutputParserException' in content or 'ValidationError' in content or 'valid json' in content.lower() or 'json decode error' in content.lower()):
                self.retry_count += 1
                if self.retry_count >= 3:
                    print(f"\n{'🔥'*20}", flush=True)
                    print(f"🚨 严重警告: 大模型陷入 JSON 格式解析死循环！(连续重试 {self.retry_count} 次)", flush=True)
                    print(f"🚨 正在无意义地极速消耗 Token，请立即按下 Ctrl+C 强行终止！", flush=True)
                    print(f"{'🔥'*20}\n", flush=True)
            else:
                self.retry_count = 0
        except Exception:
            pass

_retry_monitor = RetryMonitorCallback()

# 创建统一的底层 HTTP 客户端以增强稳定性
_shared_client = httpx.Client(
    http2=False,
    timeout=httpx.Timeout(
        1800.0,     # 总超时 (Azure: up to 29 mins for reasoning models)
        connect=30.0, # 建立连接超时
        read=1800.0,  # 读取响应超时
        pool=10.0     # 连接池等待超时
    ),
    limits=httpx.Limits(max_connections=20, max_keepalive_connections=5),
    verify=True,
    trust_env=True, 
)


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
        request_timeout=1800, # Azure requirement for DeepSeek-V4-Flash reasoning
        max_retries=3,        # 增加重试次数，应对网络波动
        http_client=_shared_client,
    )
    # 阿里云百炼无论是 Qwen 还是 DeepSeek 都使用相同的参数开启思考
    if "dashscope" in config.BRAIN_BASE_URL:
        kwargs["extra_body"] = {"enable_thinking": True}
    elif "azure.com" in config.BRAIN_BASE_URL:
        kwargs["default_query"] = {"api-version": "2024-05-01-preview"}

    return ChatOpenAI(**kwargs)


def get_subagent_client_langchain():
    """
    [SubAgent] SubAgent 专用 LangChain 对象
    - 如果是 gpt-4o-mini，走 Azure 原生接口
    - 如果是 DeepSeek，走 Serverless 接口
    """
    model_name = config.SUBAGENT_MODEL_NAME

    # 如果配置为 gpt-4o-mini，切换到 Azure 原生接口，速度极快且不卡顿
    if model_name == "gpt-4o-mini":
        return AzureChatOpenAI(
            azure_deployment=model_name,
            api_version=os.getenv("AZURE_OPENAI_API_VERSION", "2024-12-01-preview"),
            azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT"),
            api_key=os.getenv("AZURE_OPENAI_API_KEY"),
            temperature=0.3,
            request_timeout=60,  # 普通模型不需要长前摇
            max_retries=3,
            http_client=_shared_client,
            callbacks=[_retry_monitor],
        )

    if not config.BRAIN_API_KEY:
        raise ValueError("❌ MISSING: DASHSCOPE_API_KEY in env.")

    kwargs = dict(
        model=model_name,
        api_key=config.BRAIN_API_KEY,
        base_url=config.BRAIN_BASE_URL,
        temperature=0.3,
        request_timeout=1800,
        max_retries=3,
        http_client=_shared_client,
        callbacks=[_retry_monitor],
    )
    if "dashscope" in config.BRAIN_BASE_URL:
        kwargs["extra_body"] = {"enable_thinking": False}
    elif "azure.com" in config.BRAIN_BASE_URL:
        kwargs["default_query"] = {"api-version": "2024-05-01-preview"}

    return ChatOpenAI(**kwargs)


def get_vlm_client():
    """
    [Vision Tool] 获取 VLM 原生 Client (用于 analyze_image 工具)

    支持模型后端切换（通过 config.VLM_MODEL_NAME）：
    - Azure "gpt-4o-mini"
    - DashScope "qwen-vl-flash"
    """
    model_name = config.VLM_MODEL_NAME

    if "azure.com" in config.VLM_BASE_URL:
        return AzureOpenAI(
            api_version=getattr(config, "VLM_API_VERSION", "2024-12-01-preview"),
            azure_endpoint=config.VLM_BASE_URL,
            api_key=config.VLM_API_KEY,
        )

    # 默认 fallback 到兼容模式
    if "dashscope" in config.VLM_BASE_URL or not config.VLM_API_KEY:
        key = config.VLM_API_KEY or os.getenv("DASHSCOPE_API_KEY")
        if not key:
            raise ValueError("❌ MISSING: DASHSCOPE_API_KEY (for VLM).")
        return OpenAI(api_key=key, base_url=config.VLM_BASE_URL)

    return OpenAI(
        api_key=config.VLM_API_KEY,
        base_url=config.VLM_BASE_URL,
    )