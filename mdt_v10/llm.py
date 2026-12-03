from __future__ import annotations

import time
import logging
import json
from typing import Generic, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from .models import ModelCallRecord, ProviderResponse, RunConfig, ToolCallRecord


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


class OutputValidationError(ValueError):
    """Reference/shape failure eligible for the one shared structure retry."""


class BudgetExhausted(LLMCallError):
    pass


class ReceiptWriteError(OSError):
    """A dispatch cannot proceed without its execution ledger."""


class RequestBudget:
    def __init__(self, config: RunConfig):
        self.config = config
        self.started = time.monotonic()
        self.deadline = self.started + config.wall_time_seconds
        self.calls: list[ModelCallRecord] = []
        self.tool_operations: list[ToolCallRecord] = []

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

    def check_input_usage(self):
        if self.input_tokens > self.config.max_input_tokens:
            raise BudgetExhausted("provider usage exceeded the input token budget")

    def run_tool(self, operation: str, function):
        if len(self.tool_operations) >= self.config.max_tool_calls:
            raise BudgetExhausted("tool call budget exhausted")
        timeout = min(self.config.tool_timeout_seconds, self.remaining_seconds())
        if timeout <= 0:
            raise BudgetExhausted("wall clock budget exhausted before tool call")
        started = time.monotonic()
        record = ToolCallRecord(operation=operation, status="completed", elapsed_seconds=0)
        self.tool_operations.append(record)
        try:
            result = function(timeout)
            if time.monotonic() - started > timeout:
                raise TimeoutError("evidence provider returned after its deadline")
            return result
        except Exception as exc:
            record.status = "failed"
            record.error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            record.elapsed_seconds = time.monotonic() - started

    def before_request(self, prompt: str, estimated: int) -> tuple[int, float]:
        if len(self.calls) >= self.config.max_model_requests:
            raise BudgetExhausted("model request budget exhausted")
        input_limit = min(
            self.config.max_request_input_tokens,
            self.config.context_window_tokens - self.config.max_output_tokens,
        )
        if estimated > input_limit:
            raise BudgetExhausted("input token bound exceeds safe model context")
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
        model_name: str | None = None,
        finish_reason: str | None = None,
    ):
        self.calls.append(
            ModelCallRecord(
                stage=stage,
                status="failed" if error else "completed",
                estimated_input_tokens=estimated,
                input_tokens=usage.input_tokens if usage else None,
                output_tokens=usage.output_tokens if usage else None,
                reasoning_tokens=usage.reasoning_tokens if usage else None,
                text_tokens=usage.text_tokens if usage else None,
                finish_reason=finish_reason,
                elapsed_seconds=max(0.0, time.monotonic() - started),
                error=error,
                model_name=model_name,
            )
        )


class StructuredLLM(Generic[T]):
    def __init__(self, provider: LLMProvider, config: RunConfig):
        self.provider = provider
        self.budget = RequestBudget(config)
        self.config = config
        self.candidates = []

    def generate(self, *, stage: str, response_model: type[T], prompt: str, validate_output=None, recovery=None,
                 allow_structure_retry: bool = True):
        validator = getattr(self.provider, "validate_configuration", None)
        if validator:
            validator()
        prepare_request_prompt = getattr(self.provider, "prepare_request_prompt", None)
        validation_error = None
        for attempt in range(2 if allow_structure_retry else 1):
            repair = recovery.repair if recovery is not None and attempt else None
            request_model = repair.schema if repair else response_model
            current_prompt = prompt
            if repair:
                current_prompt = repair.prompt(prompt)
            elif validation_error is not None:
                current_prompt = (
                    f"{prompt}\n\n上一次输出未通过结构校验：{validation_error}。"
                    "只返回符合指定 schema 的完整结果，不要解释错误。"
                )
            if prepare_request_prompt is not None:
                current_prompt = prepare_request_prompt(current_prompt)
            if recovery is not None and recovery.before_request is not None:
                recovery.before_request(request_model, current_prompt)
            estimator = getattr(self.provider, "estimate_input_tokens", None)
            estimated = (
                estimator(response_model=request_model, prompt=current_prompt)
                if estimator else len(current_prompt.encode("utf-8")) + len(json.dumps(request_model.model_json_schema(), ensure_ascii=False).encode("utf-8")) + 512
            )
            request_number = len(self.budget.calls) + 1
            estimated, timeout = self.budget.before_request(current_prompt, estimated)
            started = time.monotonic()
            response: ProviderResponse | None = None
            candidate_record = None
            try:
                logging.getLogger(__name__).info("model request %s %s attempt=%s", request_number, stage, attempt + 1)
                response = self.provider.complete(
                    stage=stage,
                    response_model=request_model,
                    prompt=current_prompt,
                    timeout_seconds=timeout,
                )
                candidate_record = {"stage": stage, "attempt": attempt + 1,
                                    "value": response.value.model_dump(mode="json") if isinstance(response.value, BaseModel) else response.value,
                                    "status": "rejected", "error": None}
                self.candidates.append(candidate_record)
                if recovery is not None:
                    candidate_record["mode"] = "field_repair" if repair else "regenerate" if attempt else "initial"
                    if repair:
                        candidate_record["allowed_fields"] = [list(issue.path) for issue in repair.issues]
                elapsed = time.monotonic() - started
                if elapsed > timeout and not getattr(self.provider, 'enforces_transport_deadline', False):
                    raise TimeoutError(
                        f"provider returned after {timeout:.3f}s request deadline"
                    )
                if response.invalid_reason:
                    raise OutputValidationError(response.invalid_reason)
                if recovery is None:
                    validated = (response_model.model_validate_json(response.value)
                                 if isinstance(response.value, str) else response_model.model_validate(response.value))
                    if validate_output is not None:
                        validated = validate_output(validated)
                else:
                    validated = recovery.submit(response.value, repair=repair, last=attempt == 1)
                    if recovery.isolated:
                        candidate_record["isolated_locations"] = [item.location for item in recovery.isolated]
            except (BudgetExhausted, ReceiptWriteError):
                raise
            except (ValidationError, OutputValidationError) as exc:
                if candidate_record is not None:
                    candidate_record["error"] = str(exc)
                self.budget.record(
                    stage=stage,
                    estimated=estimated,
                    started=started,
                    usage=response.usage if response is not None else None,
                    error=f"invalid structured output: {exc}",
                    model_name=response.model_name if response else None,
                    finish_reason=response.finish_reason if response else None,
                )
                if not allow_structure_retry:
                    raise LLMCallError("structured output invalid on single submission") from exc
                if attempt == 1:
                    raise LLMCallError(f"structured output invalid after one retry: {exc}") from exc
                if isinstance(exc, ValidationError):
                    validation_error = "; ".join(
                        f"{'.'.join(map(str, issue['loc'])) or 'output'}: {issue['msg']}"
                        for issue in exc.errors(include_input=False, include_url=False, include_context=False)[:8]
                    )
                else:
                    validation_error = str(exc)
            except Exception as exc:
                if candidate_record is not None:
                    candidate_record["error"] = f"{type(exc).__name__}: {exc}"
                self.budget.record(
                    stage=stage,
                    estimated=estimated,
                    started=started,
                    error=f"{type(exc).__name__}: {exc}",
                    usage=response.usage if response else None,
                    model_name=response.model_name if response else None,
                    finish_reason=response.finish_reason if response else None,
                )
                if isinstance(exc, LLMCallError):
                    raise
                raise LLMCallError(f"{type(exc).__name__}: {exc}") from exc
            else:
                patch_error = recovery.patch_error if recovery is not None else None
                self.budget.record(
                    stage=stage,
                    estimated=estimated,
                    started=started,
                    usage=response.usage,
                    model_name=response.model_name,
                    finish_reason=response.finish_reason,
                    error=patch_error,
                )
                self.budget.check_input_usage()
                if patch_error:
                    candidate_record.update(status="rejected", error=patch_error, retained_from_attempt=1,
                                            applied_fields=repair.applied_fields)
                else:
                    candidate_record["status"] = "partial" if recovery is not None and recovery.isolated else "accepted"
                return validated
        raise AssertionError("unreachable")
