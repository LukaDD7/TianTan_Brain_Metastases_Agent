from __future__ import annotations

import time
import logging
import json
from itertools import count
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
    """Reference or shape failure at the structured intake boundary."""


class BudgetExhausted(LLMCallError):
    pass


class ReceiptWriteError(OSError):
    """A dispatch cannot proceed without its execution ledger."""


def _invalid_fields(problems):
    fields = set()
    for issue in problems:
        paths = [(*issue.path, row) for row in issue.dependent_rows] if issue.dependent_rows else issue.fields
        fields.update(paths)
    return frozenset(fields)


def validation_feedback(error):
    if isinstance(error, ValidationError):
        return "; ".join(
            f"{'.'.join(map(str, issue['loc'])) or 'output'}: {issue['msg']}"
            for issue in error.errors(include_input=False, include_url=False, include_context=False)[:8]
        )
    return str(error)


def regeneration_prompt(prompt, feedback):
    return (
        f"{prompt}\n\n上一次输出未完成：{feedback}。"
        "只返回符合指定 schema 的完整结果，不要解释错误。"
    )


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
        self.revalidation_candidate = None

    def generate(self, *, stage: str, response_model: type[T], prompt: str, validate_output=None, recovery=None,
                 allow_structure_retry: bool = True, recover_while_progressing: bool = False, refresh_prompt=None):
        self.revalidation_candidate = None
        validator = getattr(self.provider, "validate_configuration", None)
        if validator:
            validator()
        prepare_request_prompt = getattr(self.provider, "prepare_request_prompt", None)
        validation_error = None
        progressive = recover_while_progressing and allow_structure_retry
        diagnosed = set()
        attempts = count() if progressive else range(2 if allow_structure_retry else 1)
        for attempt in attempts:
            repair = recovery.repair if recovery is not None and attempt else None
            request_model = repair.schema if repair else response_model
            current_prompt = refresh_prompt() if refresh_prompt is not None else prompt
            if repair:
                current_prompt = repair.prompt(current_prompt)
            elif validation_error is not None:
                current_prompt = regeneration_prompt(current_prompt, validation_error)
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
                    validated = recovery.submit(response.value, repair=repair, last=not progressive and attempt == 1)
                    if recovery.isolated:
                        candidate_record["isolated_locations"] = [item.location for item in recovery.isolated]
            except (BudgetExhausted, ReceiptWriteError):
                raise
            except (ValidationError, OutputValidationError) as exc:
                if candidate_record is not None:
                    candidate_record["error"] = str(exc)
                problems = getattr(exc, 'problems', ())
                if problems and recovery is not None and recovery.merged is not None:
                    self.revalidation_candidate = candidate_record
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
                if not progressive and attempt == 1:
                    raise LLMCallError(f"structured output invalid after one retry: {exc}") from exc
                validation_error = validation_feedback(exc)
                if progressive:
                    if response and (response.stop_recovery or response.finish_reason == 'content_filter'):
                        raise LLMCallError(f'structured recovery stopped: {validation_error}') from exc
                    if repair and response and response.malformed_tool_name:
                        signature = ('malformed_tool_name', _invalid_fields(repair.issues))
                        if signature not in diagnosed:
                            try:
                                recovery.check_unusable_patch_boundary(response.unusable_patch_arguments)
                            except OutputValidationError as conflict:
                                raise LLMCallError(f'unusable patch violates its request boundary: {conflict}') from conflict
                            diagnosed.add(signature)
                            candidate_record['retry_decision'] = 'resubmit_repair'
                            continue
                    if problems:
                        # A different error at the same field leaves that field invalid.
                        signature = _invalid_fields(problems)
                        removed = repair and _invalid_fields(repair.issues) - signature
                        advancing = signature not in diagnosed and (not repair or bool(removed and repair.applied_fields))
                    else:
                        last = recovery.attempts[-1] if recovery and recovery.attempts else {}
                        # A finite source view expansion is genuine progress. Other full
                        # regens stop when they repeat the same failure mechanism.
                        context = tuple(last.get('added_context', ())) if last.get('mode') == 'context_expansion' else ()
                        if not response or response.invalid_reason:
                            context = ()
                        failure = (response.invalid_kind or response.finish_reason
                                   if response and response.invalid_reason else type(exc))
                        signature = ('submission', failure, context, bool(response and response.invalid_reason))
                        advancing = signature not in diagnosed and not repair
                    if not advancing:
                        retained = recovery.retain_valid_candidate('no_progress') if recovery and problems else None
                        if retained is not None:
                            candidate_record.update(status='partial', accepted_after='structure_no_progress',
                                                    isolated_locations=[item.location for item in recovery.isolated])
                            return retained
                        raise LLMCallError(f'structured recovery made no progress: {validation_error}') from exc
                    diagnosed.add(signature)
                    if not problems and recovery is not None:
                        recovery.repair = None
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
                    candidate_record.update(status="rejected", error=patch_error,
                                            retained_from_attempt=self.revalidation_candidate['attempt'],
                                            applied_fields=repair.applied_fields)
                else:
                    candidate_record["status"] = "partial" if recovery is not None and recovery.isolated else "accepted"
                return validated
        raise AssertionError("unreachable")
