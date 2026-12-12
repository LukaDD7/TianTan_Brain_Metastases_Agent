"""Small Boyue function-calling adapter. Never imports a V9 factory or agent loop."""
from __future__ import annotations

import json
import os
from urllib.parse import urlsplit

from . import http
from .models import ProviderResponse, RunConfig, TokenUsage
from .llm import LLMCallError


class BoyueProvider:
    def __init__(self, config: RunConfig, *, api_key: str | None = None):
        self.config = config
        self.api_key = api_key or os.environ.get("BOYU_API_KEY")
        base = config.api_base or os.environ.get("BOYU_API_BASE", "")
        self.configuration_error = None
        self.url = ""
        self.responses = []
        try:
            parsed = urlsplit(base)
        except ValueError:
            self.configuration_error = "Boyue base URL is invalid; no request was sent"
            return
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
            self.configuration_error = "Boyue requires a credential-free HTTPS BOYU_API_BASE"
        elif not self.api_key:
            self.configuration_error = "BOYU_API_KEY is missing; no request was sent"
        self.url = base.rstrip("/") + "/chat/completions"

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
        body = {
            "model": self.config.model_name,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_output_tokens,
            "stream": False,
            "messages": [{"role": "user", "content": prompt}],
            "tools": [{"type": "function", "function": {
                "name": response_model.__name__,
                "description": "Return the complete structured result for this stage.",
                "parameters": self._parameters(response_model),
            }}],
            "tool_choice": {"type": "function", "function": {"name": response_model.__name__}},
        }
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
            headers={"Authorization": f"Bearer {self.api_key}"},
            json=self._body(response_model, prompt),
        ).json()
        self.responses.append({"stage": stage, "response": response})
        raw_usage = response.get("usage") or {}
        usage = None
        input_tokens = raw_usage.get("prompt_tokens")
        output_tokens = raw_usage.get("completion_tokens")
        input_tokens = input_tokens if type(input_tokens) is int and input_tokens >= 0 else None
        output_tokens = output_tokens if type(output_tokens) is int and output_tokens >= 0 else None
        if input_tokens is not None or output_tokens is not None:
            details = raw_usage.get("completion_tokens_details") or {}
            usage = TokenUsage(
                input_tokens=input_tokens, output_tokens=output_tokens,
                reasoning_tokens=details.get("reasoning_tokens"), text_tokens=details.get("text_tokens"),
            )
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
