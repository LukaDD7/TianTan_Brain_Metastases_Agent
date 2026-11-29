from __future__ import annotations

import math
import time
from typing import Generic, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from .models import ModelCallRecord, ProviderResponse, RunConfig


T = TypeVar("T", bound=BaseModel)


class LLMProvider(Protocol):
    def complete(
        self,
        *,
        stage: str,
        response_model: type[T],
        prompt: str,
        timeout_seconds: float,
    ) -> ProviderResponse: ...


class LLMCallError(RuntimeError):
    pass


class BudgetExhausted(LLMCallError):
    pass


class RequestBudget:
    def __init__(self, config: RunConfig):
        self.config = config
        self.started = time.monotonic()
        self.deadline = self.started + config.wall_time_seconds
        self.calls: list[ModelCallRecord] = []

    @property
    def input_tokens(self) -> int:
        return sum(
            call.input_tokens
            if call.input_tokens is not None
            else call.estimated_input_tokens
            for call in self.calls
        )

    def remaining_seconds(self) -> float:
        return max(
            0.0,
            self.deadline - time.monotonic() - self.config.finalize_reserve_seconds,
        )

    def can_afford_calls(self, count: int) -> bool:
        return (
            len(self.calls) + count <= self.config.max_model_requests
            and self.remaining_seconds() > 0
            and self.input_tokens < self.config.max_input_tokens
        )

    def before_request(self, prompt: str) -> tuple[int, float]:
        estimated = max(1, math.ceil(len(prompt) / 4))
        if len(self.calls) >= self.config.max_model_requests:
            raise BudgetExhausted("model request budget exhausted")
        if self.input_tokens + estimated > self.config.max_input_tokens:
            raise BudgetExhausted("input token budget exhausted before provider request")
        if len(prompt) > self.config.max_prompt_chars:
            raise BudgetExhausted(
                f"prompt exceeds configured {self.config.max_prompt_chars} character limit"
            )
        remaining = self.remaining_seconds()
        if remaining <= 0:
            raise BudgetExhausted("wall clock budget exhausted")
        return estimated, min(self.config.request_timeout_seconds, remaining)

    def record(
        self,
        *,
        stage: str,
        estimated: int,
        started: float,
        usage=None,
        error: str | None = None,
    ):
        self.calls.append(
            ModelCallRecord(
                stage=stage,
                status="failed" if error else "completed",
                estimated_input_tokens=estimated,
                input_tokens=usage.input_tokens if usage else None,
                output_tokens=usage.output_tokens if usage else None,
                elapsed_seconds=max(0.0, time.monotonic() - started),
                error=error,
            )
        )


class StructuredLLM(Generic[T]):
    def __init__(self, provider: LLMProvider, config: RunConfig):
        self.provider = provider
        self.budget = RequestBudget(config)
        self.config = config

    def generate(self, *, stage: str, response_model: type[T], prompt: str) -> T:
        retry_prompt = prompt
        validation_error: ValidationError | None = None
        for attempt in range(2):
            current_prompt = retry_prompt
            if validation_error is not None:
                current_prompt = (
                    f"{prompt}\n\n上一次输出未通过结构校验：{validation_error}。"
                    "只返回符合指定 schema 的完整结果，不要解释错误。"
                )
            estimated, timeout = self.budget.before_request(current_prompt)
            started = time.monotonic()
            response: ProviderResponse | None = None
            try:
                response = self.provider.complete(
                    stage=stage,
                    response_model=response_model,
                    prompt=current_prompt,
                    timeout_seconds=timeout,
                )
                elapsed = time.monotonic() - started
                if elapsed > timeout:
                    raise TimeoutError(
                        f"provider returned after {timeout:.3f}s request deadline"
                    )
                validated = response_model.model_validate(response.value)
                self.budget.record(
                    stage=stage,
                    estimated=estimated,
                    started=started,
                    usage=response.usage,
                )
                if self.budget.input_tokens > self.config.max_input_tokens:
                    raise BudgetExhausted("provider usage exceeded the input token budget")
                return validated
            except BudgetExhausted:
                raise
            except ValidationError as exc:
                self.budget.record(
                    stage=stage,
                    estimated=estimated,
                    started=started,
                    usage=response.usage if response is not None else None,
                    error=f"invalid structured output: {exc}",
                )
                if attempt == 1:
                    raise LLMCallError("structured output invalid after one retry") from exc
                validation_error = exc
            except Exception as exc:
                self.budget.record(
                    stage=stage,
                    estimated=estimated,
                    started=started,
                    error=f"{type(exc).__name__}: {exc}",
                )
                if isinstance(exc, LLMCallError):
                    raise
                raise LLMCallError(f"{type(exc).__name__}: {exc}") from exc
        raise AssertionError("unreachable")
