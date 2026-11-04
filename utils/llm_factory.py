import os
import sys
import math
import hashlib
# 引入 LangChain 的封装，因为 DeepAgents 需要 LangChain 对象，而不是纯 OpenAI client
from langchain_openai import ChatOpenAI, AzureChatOpenAI
from openai import OpenAI, AzureOpenAI # 保留原生 Client 给 VLM 用

# 动态加载根目录 config
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
import config
import httpx

import threading
from functools import lru_cache
from langchain_core.callbacks import BaseCallbackHandler

class BoyueChatOpenAI(ChatOpenAI):
    """Boyue supports function tools, not OpenAI json_schema response_format.

    DeepAgents uses function tools directly. This class makes the independent
    ``with_structured_output`` calls use the same compatible transport instead
    of sending the provider's unsupported response_format payload.
    """
    def with_structured_output(self, schema=None, *, method="function_calling", **kwargs):
        if method != "function_calling":
            raise ValueError("Boyue structured output supports function_calling only")
        return super().with_structured_output(schema, method=method, **kwargs)


class RetryMonitorCallback(BaseCallbackHandler):
    """v8.5.3 (R6): 仅在真正的 LLM 错误事件触发，并发安全。

    旧实现挂在 on_chat_model_start 上检查用户/系统 prompt 字面，每次模型调用都做一次 O(L)
    字符串扫描，且 retry_count 在多 SA 并行时被互相覆盖。新实现只看 on_llm_error。"""

    _PARSE_KEYWORDS = (
        "Failed to parse",
        "OutputParserException",
        "ValidationError",
        "valid json",
        "json decode error",
    )

    def __init__(self):
        self._lock = threading.Lock()
        self._retry_count_by_agent: dict[str, int] = {}

    @staticmethod
    def _agent_name_from_kwargs(kwargs) -> str:
        metadata = kwargs.get("metadata") or {}
        if isinstance(metadata, dict):
            for key in ("agent_name", "langgraph_node", "run_name"):
                value = metadata.get(key)
                if value:
                    return str(value)
        return "unknown"

    def on_llm_error(self, error, **kwargs):
        try:
            msg = str(error)
            low = msg.lower()
            if not any(kw.lower() in low for kw in self._PARSE_KEYWORDS):
                return
            agent = self._agent_name_from_kwargs(kwargs)
            with self._lock:
                n = self._retry_count_by_agent.get(agent, 0) + 1
                self._retry_count_by_agent[agent] = n
            if n >= 3:
                print(
                    f"\n🚨 [{agent}] LLM 解析重试 {n} 次（疑似 JSON 死循环）；"
                    f"请查看 LangGraph trace/checkpointer 记录，可 Ctrl+C 终止。",
                    flush=True,
                )
        except Exception:
            pass

    def on_llm_end(self, response, **kwargs):
        try:
            agent = self._agent_name_from_kwargs(kwargs)
            with self._lock:
                self._retry_count_by_agent.pop(agent, None)
        except Exception:
            pass

_retry_monitor = RetryMonitorCallback()


def _is_azure_openai(base_url: str) -> bool:
    """cognitiveservices.azure.com = Azure OpenAI 原生端点，需用 AzureChatOpenAI。
    services.ai.azure.com = Azure MaaS Serverless，用 ChatOpenAI + base_url 即可。"""
    return bool(base_url and "cognitiveservices.azure.com" in base_url)


def _bounded_http_client(read_timeout):
    """Keep the injected SDK client and LangChain timeout on the same bound."""
    return httpx.Client(
        http2=False,
        timeout=httpx.Timeout(read_timeout, connect=30.0, read=read_timeout, pool=10.0),
        limits=httpx.Limits(max_connections=20, max_keepalive_connections=5),
        verify=True,
        trust_env=True,
    )


@lru_cache(maxsize=8)
def _shared_client_for_timeout(read_timeout):
    return _bounded_http_client(read_timeout)


# Brain traffic preserves its long read allowance. Specialist traffic gets a
# separate bounded client; a shared 1800s client must not override SDK settings.
_shared_client = _shared_client_for_timeout(1800.0)


def _is_boyue(base_url: str) -> bool:
    return "boyuerichdata.com" in (base_url or "")


def brain_transport_settings():
    """Non-secret effective settings; long structured reports may exceed 120s."""
    default_timeout = 600 if _is_azure_openai(config.BRAIN_BASE_URL) else 1800
    try:
        timeout = float(os.getenv("BRAIN_REQUEST_TIMEOUT_SECONDS", str(default_timeout)))
    except ValueError:
        raise ValueError("BRAIN_REQUEST_TIMEOUT_SECONDS must be a finite positive number") from None
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("BRAIN_REQUEST_TIMEOUT_SECONDS must be a finite positive number")
    try:
        retries = int(os.getenv("BRAIN_MAX_RETRIES", "3"))
    except ValueError:
        raise ValueError("BRAIN_MAX_RETRIES must be a non-negative integer") from None
    if retries < 0:
        raise ValueError("BRAIN_MAX_RETRIES must be a non-negative integer")
    return {"request_timeout_seconds": timeout, "sdk_max_retries": retries}


def subagent_transport_settings():
    """Bound specialist transport; do not inherit the shared 1800s HTTP read."""
    default_timeout = 300 if _is_azure_openai(config.SUBAGENT_BASE_URL) else 1800
    try:
        timeout = float(os.getenv("SUBAGENT_REQUEST_TIMEOUT_SECONDS", str(default_timeout)))
    except ValueError:
        raise ValueError("SUBAGENT_REQUEST_TIMEOUT_SECONDS must be a finite positive number") from None
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("SUBAGENT_REQUEST_TIMEOUT_SECONDS must be a finite positive number")
    try:
        retries = int(os.getenv("SUBAGENT_MAX_RETRIES", "2"))
    except ValueError:
        raise ValueError("SUBAGENT_MAX_RETRIES must be a non-negative integer") from None
    if retries < 0:
        raise ValueError("SUBAGENT_MAX_RETRIES must be a non-negative integer")
    return {"request_timeout_seconds": timeout, "sdk_max_retries": retries}


def chat_model_compatibility(model_name: str) -> dict:
    """Sol/Luna Chat Completions function tools require reasoning disabled.

    Preserve existing settings for other models; never silently change API or model.
    """
    if any(model_name == name or model_name.startswith(name + "-")
           for name in ("gpt-6-sol", "gpt-6-luna")):
        return {"reasoning_effort": "none"}
    return {}


def model_route_snapshot() -> dict:
    """Non-secret effective routes used to reject cross-model checkpoint resumes."""
    routes = {}
    for role, prefix in (("brain", "BRAIN"), ("subagent", "SUBAGENT"), ("vlm", "VLM")):
        model = getattr(config, prefix + "_MODEL_NAME")
        endpoint = getattr(config, prefix + "_BASE_URL") or ""
        routes[role] = {
            "model": model,
            "endpoint_sha256": hashlib.sha256(endpoint.encode()).hexdigest(),
            "api_version": getattr(config, prefix + "_API_VERSION", None),
            "compatibility": chat_model_compatibility(model) if role != "vlm" else {},
        }
    return routes


def get_brain_client_langchain():
    """
    [Orchestrator] 获取支持思考模式的 LangChain 对象
    用于复杂推理任务（仲裁、报告合成、多阶段规划）

    路由规则:
    - Azure OpenAI (cognitiveservices.azure.com) → AzureChatOpenAI, default timeout=600s
    - Azure MaaS / DashScope → ChatOpenAI, timeout=1800s (DeepSeek silent buffering)
    """
    if not config.BRAIN_API_KEY:
        raise ValueError(f"❌ MISSING: API key for model '{config.BRAIN_MODEL_NAME}'.")
    transport = brain_transport_settings()

    if _is_azure_openai(config.BRAIN_BASE_URL):
        return AzureChatOpenAI(
            azure_deployment=config.BRAIN_MODEL_NAME,
            azure_endpoint=config.BRAIN_BASE_URL,
            api_version=getattr(config, "BRAIN_API_VERSION", None) or os.getenv("AZURE_OPENAI_API_VERSION", "2025-01-01-preview"),
            api_key=config.BRAIN_API_KEY,
            temperature=0.6,
            request_timeout=transport["request_timeout_seconds"],
            max_retries=transport["sdk_max_retries"],
            http_client=_shared_client,
            callbacks=[_retry_monitor],
            **chat_model_compatibility(config.BRAIN_MODEL_NAME),
        )

    kwargs = dict(
        model=config.BRAIN_MODEL_NAME,
        api_key=config.BRAIN_API_KEY,
        base_url=config.BRAIN_BASE_URL,
        temperature=0.6,
        request_timeout=transport["request_timeout_seconds"],
        max_retries=transport["sdk_max_retries"],
        http_client=_shared_client,
        **chat_model_compatibility(config.BRAIN_MODEL_NAME),
    )
    if "dashscope" in config.BRAIN_BASE_URL:
        kwargs["extra_body"] = {"enable_thinking": True}
    elif "azure.com" in config.BRAIN_BASE_URL:
        kwargs["default_query"] = {"api-version": "2024-05-01-preview"}

    model_class = BoyueChatOpenAI if _is_boyue(config.BRAIN_BASE_URL) else ChatOpenAI
    return model_class(**kwargs)


def get_subagent_client_langchain():
    """
    [SubAgent] SubAgent 专用 LangChain 对象

    路由规则:
    - Azure OpenAI (cognitiveservices.azure.com) → AzureChatOpenAI, default timeout=300s
    - Azure MaaS / DashScope → ChatOpenAI, default timeout=1800s
    Both paths use an HTTP client with the same effective read bound.
    """
    # v8.5.3 (F1, R1): SA 默认 streaming=False。LangChain AIMessageChunk 合并对带
    # tool_calls 的结构化输出是 O(N²) (参见 docs/ROOT_CAUSE_HANG_AND_CPU.md §R1)。
    # 调试需要时设 MDT_SA_STREAMING=1 临时打开。
    _sa_streaming = os.environ.get("MDT_SA_STREAMING", "0") == "1"

    transport = subagent_transport_settings()
    subagent_http_client = _shared_client_for_timeout(transport["request_timeout_seconds"])
    if _is_azure_openai(config.SUBAGENT_BASE_URL):
        return AzureChatOpenAI(
            azure_deployment=config.SUBAGENT_MODEL_NAME,
            azure_endpoint=config.SUBAGENT_BASE_URL,
            api_version=getattr(config, "SUBAGENT_API_VERSION", None) or os.getenv("AZURE_OPENAI_API_VERSION", "2025-01-01-preview"),
            api_key=config.SUBAGENT_API_KEY,
            temperature=0.3,
            streaming=_sa_streaming,
            request_timeout=transport["request_timeout_seconds"],
            max_retries=transport["sdk_max_retries"],
            http_client=subagent_http_client,
            callbacks=[_retry_monitor],
            **chat_model_compatibility(config.SUBAGENT_MODEL_NAME),
        )

    if not config.SUBAGENT_API_KEY:
        raise ValueError("❌ MISSING: API KEY for SubAgent")

    kwargs = dict(
        model=config.SUBAGENT_MODEL_NAME,
        api_key=config.SUBAGENT_API_KEY,
        base_url=config.SUBAGENT_BASE_URL,
        temperature=0.3,
        streaming=_sa_streaming,  # v8.5.3 (F1): 默认 False，避免 R1 O(N²) 合并
        request_timeout=transport["request_timeout_seconds"],
        max_retries=transport["sdk_max_retries"],
        http_client=subagent_http_client,
        callbacks=[_retry_monitor],
        **chat_model_compatibility(config.SUBAGENT_MODEL_NAME),
    )
    if "dashscope" in config.SUBAGENT_BASE_URL:
        kwargs["extra_body"] = {"enable_thinking": True}
    elif "azure.com" in config.SUBAGENT_BASE_URL:
        kwargs["default_query"] = {"api-version": "2024-05-01-preview"}

    model_class = BoyueChatOpenAI if _is_boyue(config.SUBAGENT_BASE_URL) else ChatOpenAI
    return model_class(**kwargs)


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
