"""
core/schema_utils.py — v8.5 WP-A · Schema 容错工具

为 SA 出口与 Aggregator 提供共享的 Pydantic 容错验证：
- safe_validate(): 缺字段不抛异常,用 default 补齐 + 记录 warning
- attach_warnings(): 把对象 dump 为 dict 并附加 _schema_warnings 列表
- make_tool_strategy(): 统一构造 LangChain ToolStrategy (供 WP-B H1.a 使用)

设计原则: 永不静默吞字段。任何降级都通过 _schema_warnings 暴露给下游 / 审计。
"""

from __future__ import annotations

from typing import Any, Type

from pydantic import BaseModel, ValidationError

__all__ = [
    "safe_validate",
    "attach_warnings",
    "make_tool_strategy",
]


def _default_for_field(field_info: Any) -> Any:
    """根据 Pydantic FieldInfo 推断一个合理的 default 值。

    优先级:
      1. 字段已定义 default (非 PydanticUndefined) → 使用之
      2. 字段已定义 default_factory → 调用之
      3. 字段类型是 list/List → []
      4. 字段类型是 dict/Dict → {}
      5. Optional[X] / X | None → None
      6. 其它 → None (并由调用方记 warning)
    """
    from pydantic_core import PydanticUndefined

    # 已显式定义 default
    default = getattr(field_info, "default", PydanticUndefined)
    if default is not PydanticUndefined:
        return default

    factory = getattr(field_info, "default_factory", None)
    if factory is not None:
        try:
            return factory()
        except Exception:
            pass

    annotation = getattr(field_info, "annotation", None)
    origin = getattr(annotation, "__origin__", None)
    if origin in (list, tuple, set, frozenset):
        return [] if origin is list else origin()
    if origin is dict:
        return {}

    # Optional / Union 含 None → 用 None
    args = getattr(annotation, "__args__", ())
    if type(None) in args:
        return None

    return None


def safe_validate(
    model_cls: Type[BaseModel],
    raw: dict | None,
    *,
    source: str = "unknown",
) -> tuple[BaseModel, list[str]]:
    """容错验证 raw dict 为 model_cls 实例。

    Args:
        model_cls: Pydantic BaseModel 子类
        raw: 待验证的 dict (允许 None,会被当作 {} 处理)
        source: 数据来源标识 (写入 warnings,便于审计)

    Returns:
        (validated_obj, warnings)
        - validated_obj: model_cls 实例,缺字段已用 default 补齐
        - warnings: 字符串列表,每条记录一个降级动作 (空列表表示无降级)
    """
    warnings: list[str] = []

    if raw is None:
        warnings.append(f"[{source}] raw input is None, treated as empty dict")
        raw = {}
    elif not isinstance(raw, dict):
        warnings.append(
            f"[{source}] raw input is {type(raw).__name__}, expected dict; coerced to empty dict"
        )
        raw = {}

    # 第一次尝试: 直接验证
    try:
        return model_cls.model_validate(raw), warnings
    except ValidationError as e:
        # 失败 → 进入降级模式: 给每个出错的字段补 default
        patched = dict(raw)
        for err in e.errors():
            loc = err.get("loc", ())
            etype = err.get("type", "unknown")
            if not loc:
                continue
            top_field = loc[0]
            # 仅处理顶层字段缺失/类型错误; 嵌套结构错误也归到顶层 default
            if top_field in model_cls.model_fields:
                fi = model_cls.model_fields[top_field]
                default_val = _default_for_field(fi)
                patched[top_field] = default_val
                warnings.append(
                    f"[{source}] field '{top_field}' invalid ({etype}); "
                    f"replaced with default={default_val!r}"
                )
            else:
                # 未知字段: 直接丢弃
                if top_field in patched:
                    patched.pop(top_field, None)
                    warnings.append(
                        f"[{source}] unknown field '{top_field}' dropped"
                    )

    # 第二次尝试: 用补齐后的 dict 再验证
    try:
        return model_cls.model_validate(patched), warnings
    except ValidationError as e2:
        # 仍然失败 → 暴力构造空实例 (所有字段 default)
        warnings.append(
            f"[{source}] second-pass validation still failed: {e2.error_count()} errors; "
            f"falling back to empty model"
        )
        empty: dict[str, Any] = {}
        for fname, fi in model_cls.model_fields.items():
            empty[fname] = _default_for_field(fi)
        try:
            return model_cls.model_validate(empty), warnings
        except ValidationError:
            # 真到这一步意味着 schema 本身有不可满足的必填项;
            # 返回 model_construct 跳过校验,确保不抛异常
            warnings.append(
                f"[{source}] model has unsatisfiable required fields; using model_construct"
            )
            return model_cls.model_construct(**empty), warnings


def attach_warnings(obj: BaseModel, warnings: list[str]) -> dict:
    """把 Pydantic 对象 dump 为 dict 并挂上 _schema_warnings 列表."""
    d = obj.model_dump()
    d["_schema_warnings"] = list(warnings)
    return d


def make_tool_strategy(schema_cls: Type[BaseModel]):
    """统一构造 LangChain ToolStrategy,确保所有 SA 走 tool_calls 路径。

    用于 v8.5 WP-B H1.a: 显式包装 response_format,避免 AutoStrategy 在
    DeepSeek/Qwen 等 provider 上回退到不可靠的 JSON 模式.

    若 langchain.agents.structured_output 不可用 (老版本 langchain),
    则透明回退为返回原 schema_cls,保留 AutoStrategy 行为.
    """
    try:
        from langchain.agents.structured_output import ToolStrategy
    except ImportError:
        return schema_cls
    return ToolStrategy(schema_cls)
