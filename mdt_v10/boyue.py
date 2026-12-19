"""Small multi-channel function-calling adapter (Azure Responses, Boyu, Keystar). Never imports a V9 factory or agent loop."""
from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from . import http
from .models import ProviderResponse, RunConfig, TokenUsage
from .llm import LLMCallError

LIVE_PROVIDERS = frozenset({"azure", "boyu", "boyue", "keystar"})
DEFAULT_LIVE_PROVIDER = "azure"


def is_minimax_model(model_name: str | None) -> bool:
    return "minimax" in (model_name or "").lower()


def load_local_env(env_path: Path | None = None, *, override: bool = True) -> Path | None:
    """Load local git-ignored .env key bindings. Defaults to override=True so project .env wins over stale shell exports."""
    target = Path(env_path) if env_path is not None else Path(__file__).resolve().parent.parent / ".env"
    if not target.is_file():
        return None
    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        if value:
            if override:
                os.environ[key] = value
            else:
                os.environ.setdefault(key, value)
    return target


def _azure_chat_completions_url(base: str) -> str:
    parsed = urlsplit(base)
    path = parsed.path.rstrip("/")
    if path.endswith("/responses"):
        path = path[: -len("/responses")] + "/chat/completions"
    elif not path.endswith("/chat/completions"):
        path = f"{path}/chat/completions"
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, ""))


def _chat_completions_url(base: str) -> str:
    stripped = base.rstrip("/")
    if stripped.endswith("/chat/completions"):
        return stripped
    return stripped + "/chat/completions"


class BoyueProvider:
    def __init__(self, config: RunConfig, *, api_key: str | None = None):
        self.config = config
        self.provider_name = config.provider
        # Azure /responses hard-clamps kimi-k3.1-pro at 4096 output tokens; route Azure through
        # streaming /chat/completions so full max_tokens (32768) is honored without idle disconnects.
        self.api_protocol = "chat_completions"
        self.stream_responses = config.provider in {"azure", "keystar"}
        self.configuration_error = None
        self.url = ""
        self.responses = []

        if config.provider == "azure":
            self.api_key = api_key or os.environ.get("AZURE_RESPONSES_API_KEY") or os.environ.get("AZURE_API_KEY")
            base = (
                config.api_base
                or os.environ.get("AZURE_RESPONSES_API_BASE")
                or os.environ.get("AZURE_RESPONSES_BASE_URL")
                or os.environ.get("AZURE_API_BASE")
                or ""
            )
            try:
                parsed = urlsplit(base)
            except ValueError:
                self.configuration_error = "Azure base URL is invalid; no request was sent"
                return
            if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.fragment:
                self.configuration_error = "Azure requires a credential-free HTTPS AZURE_RESPONSES_API_BASE"
            elif not self.api_key:
                self.configuration_error = "AZURE_RESPONSES_API_KEY is missing; no request was sent"
            else:
                self.url = _azure_chat_completions_url(base)
            return

        if config.provider == "keystar":
            base = config.api_base or os.environ.get("KEYSTAR_API_BASE", "")
            if api_key:
                self.api_key = api_key
                missing_key_error = None
            elif is_minimax_model(config.model_name):
                self.api_key = os.environ.get("KEYSTAR_MINIMAX_API_KEY")
                missing_key_error = "KEYSTAR_MINIMAX_API_KEY is missing for MiniMax model on keystar; no request was sent"
            else:
                self.api_key = os.environ.get("KEYSTAR_GENERAL_API_KEY")
                missing_key_error = "KEYSTAR_GENERAL_API_KEY is missing for non-MiniMax model on keystar; no request was sent"
            try:
                parsed = urlsplit(base)
            except ValueError:
                self.configuration_error = "Keystar base URL is invalid; no request was sent"
                return
            if (parsed.scheme not in {"https", "http"} or not parsed.netloc
                    or parsed.username or parsed.password or parsed.query or parsed.fragment):
                self.configuration_error = "Keystar requires a credential-free HTTP(S) KEYSTAR_API_BASE"
            elif not self.api_key:
                self.configuration_error = missing_key_error or "Keystar API key is missing; no request was sent"
            else:
                self.url = _chat_completions_url(base)
            return

        # Legacy Boyu / Boyue channel (also used by synthetic StageBoyue fixtures)
        self.api_key = api_key or os.environ.get("BOYU_API_KEY")
        base = config.api_base or os.environ.get("BOYU_API_BASE", "")
        try:
            parsed = urlsplit(base)
        except ValueError:
            self.configuration_error = "Boyue base URL is invalid; no request was sent"
            return
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
            self.configuration_error = "Boyue requires a credential-free HTTPS BOYU_API_BASE"
        elif not self.api_key:
            self.configuration_error = "BOYU_API_KEY is missing; no request was sent"
        self.url = _chat_completions_url(base)

    def auth_headers(self) -> dict[str, str]:
        if self.config.provider == "azure":
            return {"api-key": self.api_key or ""}
        return {"Authorization": f"Bearer {self.api_key or ''}"}

    def validate_configuration(self):
        if self.configuration_error:
            raise LLMCallError(self.configuration_error)

    def _parameters(self, response_model):
        schema = response_model.model_json_schema()
        def require_explicit_fields(node):
            if isinstance(node, dict):
                if "properties" in node:
                    node["required"] = list(node["properties"])
                node.pop("default", None)
                for child in node.values():
                    require_explicit_fields(child)
            elif isinstance(node, list):
                for child in node:
                    require_explicit_fields(child)
        require_explicit_fields(schema)
        return schema

    def _body(self, response_model, prompt):
        if self.api_protocol == "responses":
            body = {
                "model": self.config.model_name,
                "temperature": self.config.temperature,
                "max_output_tokens": self.config.max_output_tokens,
                "stream": False,
                "input": prompt,
                "tools": [{
                    "type": "function",
                    "name": response_model.__name__,
                    "description": "Return the complete structured result for this stage.",
                    "parameters": self._parameters(response_model),
                }],
                "tool_choice": {"type": "function", "name": response_model.__name__},
            }
            if self.config.reasoning_effort is not None:
                body["reasoning"] = {"effort": self.config.reasoning_effort}
            return body
        body = {
            "model": self.config.model_name,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_output_tokens,
            "stream": bool(self.stream_responses),
            "messages": [{"role": "user", "content": prompt}],
            "tools": [{"type": "function", "function": {
                "name": response_model.__name__,
                "description": "Return the complete structured result for this stage.",
                "parameters": self._parameters(response_model),
            }}],
            "tool_choice": {"type": "function", "function": {"name": response_model.__name__}},
        }
        if self.stream_responses:
            body["stream_options"] = {"include_usage": True}
        if self.config.reasoning_effort is not None:
            body["reasoning_effort"] = self.config.reasoning_effort
        return body

    def estimate_input_tokens(self, *, response_model, prompt):
        # No verified tokenizer for the gateway's exact model is installed. UTF-8 bytes
        # (including schema) bound byte-fallback tokenization conservatively; actual
        # provider usage replaces this reservation after each response.
        return len(json.dumps(self._body(response_model, prompt), ensure_ascii=False).encode("utf-8")) + 512

    def complete(self, *, stage, response_model, prompt, timeout_seconds):
        self.validate_configuration()
        response = http.request(
            "POST", self.url, timeout_seconds=timeout_seconds,
            headers=self.auth_headers(),
            json=self._body(response_model, prompt),
        ).json()
        self.responses.append({"stage": stage, "response": response})
        raw_usage = response.get("usage") or {}
        usage = None
        if self.api_protocol == "responses":
            input_tokens = raw_usage.get("input_tokens")
            output_tokens = raw_usage.get("output_tokens")
            input_details = raw_usage.get("input_tokens_details") or {}
            details = raw_usage.get("output_tokens_details") or {}
        else:
            input_tokens = raw_usage.get("prompt_tokens")
            output_tokens = raw_usage.get("completion_tokens")
            input_details = raw_usage.get("prompt_tokens_details") or {}
            details = raw_usage.get("completion_tokens_details") or {}
        input_tokens = input_tokens if type(input_tokens) is int and input_tokens >= 0 else None
        output_tokens = output_tokens if type(output_tokens) is int and output_tokens >= 0 else None
        cached_raw = input_details.get("cached_tokens") if isinstance(input_details, dict) else None
        cached_tokens = cached_raw if type(cached_raw) is int and cached_raw >= 0 else None
        if input_tokens is not None or output_tokens is not None:
            usage = TokenUsage(
                input_tokens=input_tokens, output_tokens=output_tokens,
                cached_tokens=cached_tokens,
                reasoning_tokens=details.get("reasoning_tokens"), text_tokens=details.get("text_tokens"),
            )
        if self.api_protocol == "responses":
            status = response.get("status")
            incomplete_reason = (response.get("incomplete_details") or {}).get("reason")
            finish_reason = "length" if status == "incomplete" and incomplete_reason == "max_output_tokens" else (
                "stop" if status == "completed" else status
            )
            calls = [item for item in (response.get("output") or [])
                     if isinstance(item, dict) and item.get("type") == "function_call"]
            value = None
            if finish_reason != "length" and len(calls) == 1 and calls[0].get("name") == response_model.__name__:
                value = calls[0].get("arguments")
            return ProviderResponse(value=value, usage=usage, model_name=response.get("model"),
                                    finish_reason=finish_reason)
        # Returning malformed values to the common validator preserves actual usage
        # and permits exactly one observable structure retry, never a model fallback.
        choices = response.get("choices") or []
        value = None
        if choices:
            message = choices[0].get("message") or {}
            tools = message.get("tool_calls") or []
            if choices[0].get("finish_reason") != "length" and len(tools) == 1 and tools[0].get("function", {}).get("name") == response_model.__name__:
                value = tools[0]["function"].get("arguments")
        return ProviderResponse(value=value, usage=usage, model_name=response.get("model"),
                                finish_reason=choices[0].get("finish_reason") if choices else None)
