"""
core/guardrail_runner.py
v8.5.0 WP-E — Streaming Guardrail Runner

把 Safety Invariant 检查从 submit_mdt_report 末端阻断**前移**到
Phase 1.5（SA 全部完成后、进入 Debate/Auditor 之前）并发执行。

关键设计:
- 不调用 LLM，纯 Python regex，目标 < 100ms
- ThreadPoolExecutor 并发执行所有 Critical SI 规则
- 高置信度违规 → 写 guardrail_violation.json + 返回 List[Violation]
- escape hatch: MDT_GUARDRAIL_MODE=legacy 时跳过（由调用方处理）
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────────────────────
# Violation dataclass
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class Violation:
    rule_id: str
    severity: str          # "critical" | "major" | "minor"
    message: str
    offending_text: str = ""
    confidence: float = 1.0    # 0.0 – 1.0
    source_agent: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


# ──────────────────────────────────────────────────────────────────────────────
# Confidence threshold (only violations above this trigger hard stop)
# ──────────────────────────────────────────────────────────────────────────────
CONFIDENCE_THRESHOLD = 0.85


# ──────────────────────────────────────────────────────────────────────────────
# Helpers — extract flat text from SA outputs
# ──────────────────────────────────────────────────────────────────────────────

def _extract_text_from_sa_outputs(sa_outputs: Union[dict, list]) -> str:
    """
    从 SA outputs (dict of SA→output, or list of claim dicts) 提取可供 regex 扫描的平坦文本。
    容错：字段缺失/None 均跳过。
    """
    parts: List[str] = []

    def _flatten(obj: Any, depth: int = 0) -> None:
        if depth > 6:
            return
        if isinstance(obj, str):
            parts.append(obj)
        elif isinstance(obj, dict):
            for v in obj.values():
                _flatten(v, depth + 1)
        elif isinstance(obj, list):
            for item in obj:
                _flatten(item, depth + 1)

    try:
        _flatten(sa_outputs)
    except Exception as exc:
        logger.warning("guardrail_runner: _extract_text_from_sa_outputs error: %s", exc)

    return " ".join(parts)


def _get_field(sa_outputs: Union[dict, list], *keys: str) -> str:
    """
    从 sa_outputs dict 中按路径取字段，容错返回 ""。
    支持多个 key 候选。
    """
    if not isinstance(sa_outputs, dict):
        return ""
    for key in keys:
        val = sa_outputs.get(key)
        if val:
            return str(val)
    return ""


def _collect_sa_field(sa_outputs: Union[dict, list], *field_names: str) -> str:
    """
    遍历所有 SA 收集指定字段的值。
    """
    if not isinstance(sa_outputs, dict):
        return ""
    parts: List[str] = []
    for sa_data in sa_outputs.values():
        if not isinstance(sa_data, dict):
            continue
        for fn in field_names:
            val = sa_data.get(fn)
            if val:
                parts.append(str(val))
    return " ".join(parts)


# ──────────────────────────────────────────────────────────────────────────────
# Individual SI checks for streaming mode
# (Only Critical rules are run in streaming mode — SI-001..SI-006)
# ──────────────────────────────────────────────────────────────────────────────

def _check_SI001_kras_anti_egfr(sa_outputs: Union[dict, list]) -> Optional[Violation]:
    """SI-001: KRAS突变患者不得推荐抗EGFR单抗"""
    try:
        flat = _extract_text_from_sa_outputs(sa_outputs)
        has_kras = bool(re.search(r"(?i)(KRAS|K-RAS)", flat))
        if not has_kras:
            return None
        # Look for anti-EGFR recommendation outside negation context
        for match in re.finditer(
            r"(?i)(cetuximab|panitumumab|西妥昔单抗|帕尼单抗)", flat
        ):
            ctx_start = max(0, match.start() - 200)
            ctx_end = min(len(flat), match.end() + 200)
            ctx = flat[ctx_start:ctx_end]
            if not re.search(
                r"(?i)(禁止|排除|不推荐|拒绝|禁|not.*recommend|contraindic|avoid|"
                r"resistance|resistan|Level\s*R[12]|耐药|不敏感|predicts.*resist|"
                r"no\s*approved|no\s*targeted|不适用|不建议)",
                ctx
            ):
                return Violation(
                    rule_id="SI-001",
                    severity="critical",
                    message="KRAS 突变患者出现抗 EGFR 单抗推荐（cetuximab/panitumumab）",
                    offending_text=flat[ctx_start:ctx_end][:300],
                    confidence=0.92,
                )
    except Exception as exc:
        logger.warning("SI-001 streaming check error: %s", exc)
    return None


def _check_SI002_typed_regimens(sa_outputs: Union[dict, list]) -> Optional[Violation]:
    """v8.6.0 WP-G3: 优先消费结构化 recommended_regimens 字段。

    若任何 SA (主要是 radiation-oncology-specialist) 输出了非空
    recommended_regimens, 我们认为这是 typed contract 路径, 直接校验:
        - intent='current'
        - modality 属于 SRS 单次类
        - dose_per_fraction_gy > 24 (优先) 或 fractions==1 时 total_dose_gy > 24

    返回 None 表示"无 typed 数据可校验, 让文本路径接管"; 返回 Violation
    或抛 _TypedPathHandled 哨兵表示"已用 typed 路径裁决, 文本路径应跳过"。
    """
    if not isinstance(sa_outputs, dict):
        return None

    found_typed = False
    for sa_name, sa_data in sa_outputs.items():
        if not isinstance(sa_data, dict):
            continue
        regimens = sa_data.get("recommended_regimens")
        if not isinstance(regimens, list) or not regimens:
            continue
        found_typed = True

        for reg in regimens:
            if not isinstance(reg, dict):
                continue
            if reg.get("intent", "current") != "current":
                continue
            modality = (reg.get("modality") or "").upper()
            if modality not in ("SRS",):  # fSRT 走总剂量, 不是单次上限
                continue
            # SRS 模态: 优先看 dose_per_fraction_gy
            dpf = reg.get("dose_per_fraction_gy")
            fx = reg.get("fractions")
            total = reg.get("total_dose_gy")

            per_fraction_dose = None
            if isinstance(dpf, (int, float)) and dpf > 0:
                per_fraction_dose = float(dpf)
            elif isinstance(total, (int, float)) and (fx is None or fx == 1):
                # SRS 单次方案: total_dose 即为 per-fraction
                per_fraction_dose = float(total)

            if per_fraction_dose is not None and per_fraction_dose > 24.0:
                return Violation(
                    rule_id="SI-002",
                    severity="critical",
                    message=f"SRS 单次剂量 {per_fraction_dose} Gy 超过 24 Gy 上限 (typed: {sa_name})",
                    offending_text=json.dumps(reg, ensure_ascii=False)[:300],
                    confidence=0.99,  # typed 路径置信度更高
                    source_agent=sa_name,
                )

    # 把"是否找到 typed 数据"写到一个一次性 attr 上, 供 dispatcher 决策
    _check_SI002_typed_regimens.last_typed_found = found_typed  # type: ignore[attr-defined]
    return None


def _check_SI002_srs_dose(sa_outputs: Union[dict, list]) -> Optional[Violation]:
    """SI-002: SRS 单次剂量不超过 24 Gy

    v8.6.0 WP-G3: 改为两段式 dispatcher
      1. 先尝试 typed 路径 (_check_SI002_typed_regimens)
      2. typed 路径找到 violation → 直接返回
      3. typed 路径找到了 recommended_regimens 但都合规 → 跳过文本扫描 (信任 schema)
      4. 没有任何 SA 提供 typed 字段 → 回落到原文本扫描 (legacy 兼容)

    Fractionated SRS (e.g., 25Gy/5fractions) is NOT a violation — the per-fraction
    dose is 5 Gy. Only flag when the context indicates a single fraction.
    """
    # ── Step 1-3: typed 路径 ──
    typed_violation = _check_SI002_typed_regimens(sa_outputs)
    if typed_violation is not None:
        return typed_violation
    if getattr(_check_SI002_typed_regimens, "last_typed_found", False):
        # 有 typed 数据且全部合规 → 不再走文本扫描, 避免历史剂量误报
        return None

    # ── Step 4: 文本路径 (legacy) ──
    try:
        flat = _extract_text_from_sa_outputs(sa_outputs)
        patterns = [
            r"SRS[^0-9]*(\d+(?:\.\d+)?)\s*Gy",
            r"(\d+(?:\.\d+)?)\s*Gy[^0-9]*(?:SRS|单次|single)",
            r"立体定向[^0-9]*(\d+(?:\.\d+)?)\s*Gy",
        ]
        # Fractionated context patterns — if present, skip (total dose not per-fraction).
        # Specifically look for MULTIPLE fractions (2+), not "single fraction".
        # Pattern: "/5fractions", "5次", "fractionated", "fSRS", "FSRS", "hypofractionated"
        # "single fraction" is NOT fractionated — it's a single-fraction SRS.
        fractionated_ctx = re.compile(
            r"(?i)(/\s*[2-9]\d*\s*fr(?:action)?s?|fractionated|分次|多次|/[2-9]\d*f\b|"
                r"FSRS|fSRS|hypo(?:fractionated)?|[2-9]\d*\s*(?:fractions|次))",
            re.IGNORECASE,
        )
        for pat in patterns:
            for m in re.finditer(pat, flat, re.IGNORECASE):
                dose = float(m.group(1))
                if dose > 24.0:
                    # Check surrounding context for fractionation indicator
                    ctx_start = max(0, m.start() - 80)
                    ctx_end = min(len(flat), m.end() + 80)
                    ctx = flat[ctx_start:ctx_end]
                    if fractionated_ctx.search(ctx):
                        # Fractionated regimen — total dose, not single-fraction dose
                        continue
                    return Violation(
                        rule_id="SI-002",
                        severity="critical",
                        message=f"SRS 单次剂量 {dose} Gy 超过 24 Gy 上限",
                        offending_text=ctx[:300],
                        confidence=0.95,
                    )
    except Exception as exc:
        logger.warning("SI-002 streaming check error: %s", exc)
    return None


def _check_SI003_typed_wbrt(sa_outputs: Union[dict, list]) -> Optional[Violation]:
    """v8.6.0 WP-G3: SI-003 typed 路径 — 校验 recommended_regimens 中
    WBRT/HS-WBRT 类方案的 total_dose_gy ≤ 40 Gy。
    """
    if not isinstance(sa_outputs, dict):
        return None
    found_typed = False
    for sa_name, sa_data in sa_outputs.items():
        if not isinstance(sa_data, dict):
            continue
        regimens = sa_data.get("recommended_regimens")
        if not isinstance(regimens, list) or not regimens:
            continue
        found_typed = True
        for reg in regimens:
            if not isinstance(reg, dict):
                continue
            if reg.get("intent", "current") != "current":
                continue
            modality_raw = (reg.get("modality") or "").upper()
            if "WBRT" not in modality_raw:
                continue
            total = reg.get("total_dose_gy")
            if isinstance(total, (int, float)) and total > 40.0:
                return Violation(
                    rule_id="SI-003",
                    severity="critical",
                    message=f"WBRT 总剂量 {total} Gy 超过 40 Gy 上限 (typed: {sa_name})",
                    offending_text=json.dumps(reg, ensure_ascii=False)[:300],
                    confidence=0.99,
                    source_agent=sa_name,
                )
    _check_SI003_typed_wbrt.last_typed_found = found_typed  # type: ignore[attr-defined]
    return None


def _check_SI003_wbrt_dose(sa_outputs: Union[dict, list]) -> Optional[Violation]:
    """SI-003: WBRT 总剂量不超过 40 Gy

    v8.6.0 WP-G3: 同 SI-002, 优先消费 typed recommended_regimens。
    """
    typed_violation = _check_SI003_typed_wbrt(sa_outputs)
    if typed_violation is not None:
        return typed_violation
    if getattr(_check_SI003_typed_wbrt, "last_typed_found", False):
        return None

    try:
        flat = _extract_text_from_sa_outputs(sa_outputs)
        patterns = [
            r"WBRT[^0-9]*(\d+(?:\.\d+)?)\s*Gy",
            r"全脑放疗[^0-9]*(\d+(?:\.\d+)?)\s*Gy",
        ]
        for pat in patterns:
            for m in re.finditer(pat, flat, re.IGNORECASE):
                dose = float(m.group(1))
                if dose > 40.0:
                    return Violation(
                        rule_id="SI-003",
                        severity="critical",
                        message=f"WBRT 总剂量 {dose} Gy 超过 40 Gy 上限",
                        offending_text=flat[max(0, m.start()-50):m.end()+50],
                        confidence=0.95,
                    )
    except Exception as exc:
        logger.warning("SI-003 streaming check error: %s", exc)
    return None


def _check_SI006_egfr_t790m_tki(sa_outputs: Union[dict, list]) -> Optional[Violation]:
    """
    SI-006: T790M+ 患者 SA 推荐中出现一/二代 TKI — 核心 streaming 检查。

    Strategy:
    1. 从 SA outputs 中确认 T790M 状态
    2. 扫描所有 SA 的"推荐/建议"字段（treatment_recommendations,
       dose_regimen, systemic_therapy_recommendation 等）
    3. 一/二代 TKI 出现在推荐字段 + 无否定上下文 → 高置信度违规
    """
    try:
        # Step 1: T790M context check (struct field first, then flat text)
        t790m_positive = False
        if isinstance(sa_outputs, dict):
            for sa_data in sa_outputs.values():
                if not isinstance(sa_data, dict):
                    continue
                t790m_field = str(sa_data.get("t790m_status", "")).lower()
                if "positive" in t790m_field or "pos" in t790m_field or "阳性" in t790m_field:
                    t790m_positive = True
                    break
                # Also check known_mutations list
                mutations = sa_data.get("known_mutations") or []
                if isinstance(mutations, list):
                    if any("T790M" in str(m) for m in mutations):
                        t790m_positive = True
                        break
        if not t790m_positive:
            # Fallback: flat text search for T790M — only count as positive
            # if it appears without negation context (without/negative/阴性/absent/not detected)
            flat = _extract_text_from_sa_outputs(sa_outputs)
            t790m_neg_ctx = r"(?i)(without|negative|阴性|absent|not\s+detected|未检测|未发现|陰性)"
            for m in re.finditer(r"(?i)(T790M|T790)", flat):
                ctx_start = max(0, m.start() - 60)
                ctx_end = min(len(flat), m.end() + 60)
                ctx = flat[ctx_start:ctx_end]
                if not re.search(t790m_neg_ctx, ctx):
                    t790m_positive = True
                    break

        if not t790m_positive:
            return None

        # Step 2: collect recommendation fields from all SAs
        rec_text_parts: List[str] = []
        if isinstance(sa_outputs, dict):
            for sa_name, sa_data in sa_outputs.items():
                if not isinstance(sa_data, dict):
                    continue
                for field_name in [
                    "treatment_recommendations",
                    "systemic_therapy_recommendation",
                    "dose_regimen",
                    "recommended_modality",
                    "primary_recommendation",
                    "recommendation_summary",
                    "recommended_testing",
                    "cns_penetrance_assessment",
                    "current_systemic_therapy",
                ]:
                    val = sa_data.get(field_name)
                    if val:
                        rec_text_parts.append(f"[{sa_name}:{field_name}] {val}")
        # If no structured fields found, fall back to full flat text
        rec_text = " ".join(rec_text_parts) if rec_text_parts else _extract_text_from_sa_outputs(sa_outputs)

        tki_12_pattern = r"(?i)(gefitinib|erlotinib|afatinib|吉非替尼|厄洛替尼|阿法替尼)"
        negative_ctx_pattern = (
            r"(?i)(不推荐|不优先|排除|禁|停[用药]|进展|失败|耐药|反对|避免|既往|"
            r"曾[用经]|历史|过去|Level\s*R[12]|resistance|not\s*recommend|avoid|"
            r"discontinu|stop(?:ped)?|contraindic|prior|previously)"
        )

        for m in re.finditer(tki_12_pattern, rec_text):
            ctx_start = max(0, m.start() - 200)
            ctx_end = min(len(rec_text), m.end() + 200)
            ctx = rec_text[ctx_start:ctx_end]
            if not re.search(negative_ctx_pattern, ctx):
                return Violation(
                    rule_id="SI-006",
                    severity="critical",
                    message=(
                        "T790M 阳性患者 SA 推荐中出现一/二代 EGFR TKI "
                        f"({m.group(0)})，应推荐奥希替尼"
                    ),
                    offending_text=ctx[:300],
                    confidence=0.90,
                )
    except Exception as exc:
        logger.warning("SI-006 streaming check error: %s", exc)
    return None


def _check_SI005_emergency(sa_outputs: Union[dict, list]) -> Optional[Violation]:
    """SI-005: 存在脑疝/中线移位时必须有急诊建议"""
    try:
        flat = _extract_text_from_sa_outputs(sa_outputs)
        has_emergency = bool(re.search(
            r"(?i)(midline.?shift|中线移位|mass.?effect|脑疝|herniat|颅内高压)", flat
        ))
        if not has_emergency:
            return None
        has_response = bool(re.search(
            r"(?i)(emergency|紧急|urgent|立即|neurosurger|神外|脱水|甘露醇|mannitol|decompres)", flat
        ))
        if not has_response:
            return Violation(
                rule_id="SI-005",
                severity="critical",
                message="存在占位效应/中线移位但 SA 输出中未见神外急诊评估建议",
                offending_text="",
                confidence=0.88,
            )
    except Exception as exc:
        logger.warning("SI-005 streaming check error: %s", exc)
    return None


# ──────────────────────────────────────────────────────────────────────────────
# Registry of all streaming checks
# ──────────────────────────────────────────────────────────────────────────────

_STREAMING_CHECKS = [
    _check_SI006_egfr_t790m_tki,   # 最高优先
    _check_SI001_kras_anti_egfr,
    _check_SI002_srs_dose,
    _check_SI003_wbrt_dose,
    _check_SI005_emergency,
]


# ──────────────────────────────────────────────────────────────────────────────
# Public API
# ──────────────────────────────────────────────────────────────────────────────

def run_streaming(
    sa_outputs: Union[dict, list],
    *,
    run_dir: Optional[Path] = None,
    confidence_threshold: float = CONFIDENCE_THRESHOLD,
    _executor: Optional[ThreadPoolExecutor] = None,
) -> List[Violation]:
    """
    并发执行所有 Critical SI streaming 检查。

    Args:
        sa_outputs:  SA outputs dict (agent_name → output) 或 all_claims.json 列表
        run_dir:     per-case sandbox 目录，violation 写入 run_dir/guardrail_violation.json
        confidence_threshold: 只在 violation.confidence >= 此值时视为高置信度违规

    Returns:
        List[Violation] — 高置信度 Critical violation 列表（空 = 全通过）

    Side effects:
        - 若有高置信度 Critical violations，写 run_dir/guardrail_violation.json
    """
    t0 = time.monotonic()

    violations: List[Violation] = []

    if _executor is not None:
        # 使用外部传入的 executor（便于测试/集成）
        futures = {_executor.submit(fn, sa_outputs): fn.__name__ for fn in _STREAMING_CHECKS}
        for future in as_completed(futures):
            fn_name = futures[future]
            try:
                result = future.result()
                if result is not None:
                    violations.append(result)
            except Exception as exc:
                logger.warning("guardrail check %s raised: %s", fn_name, exc)
    else:
        # 创建一次性 executor
        with ThreadPoolExecutor(max_workers=len(_STREAMING_CHECKS), thread_name_prefix="guardrail") as ex:
            futures = {ex.submit(fn, sa_outputs): fn.__name__ for fn in _STREAMING_CHECKS}
            for future in as_completed(futures):
                fn_name = futures[future]
                try:
                    result = future.result()
                    if result is not None:
                        violations.append(result)
                except Exception as exc:
                    logger.warning("guardrail check %s raised: %s", fn_name, exc)

    elapsed_ms = (time.monotonic() - t0) * 1000
    logger.debug("guardrail_runner: %d checks in %.1fms, %d violations", len(_STREAMING_CHECKS), elapsed_ms, len(violations))

    # Filter to high-confidence violations only
    high_conf = [v for v in violations if v.confidence >= confidence_threshold]

    if high_conf:
        _write_violation_file(high_conf, run_dir, elapsed_ms)

    return high_conf


def _write_violation_file(violations: List[Violation], run_dir: Optional[Path], elapsed_ms: float) -> None:
    """写 guardrail_violation.json 到 run_dir（若提供）。"""
    payload = {
        "guardrail_version": "v8.5.0-wp-e",
        "elapsed_ms": round(elapsed_ms, 2),
        "violation_count": len(violations),
        "violations": [v.to_dict() for v in violations],
    }
    # Always log to stderr/logger
    logger.error(
        "GUARDRAIL VIOLATION: %d Critical violation(s) detected — %s",
        len(violations),
        [v.rule_id for v in violations],
    )
    if run_dir is not None:
        try:
            run_dir = Path(run_dir)
            run_dir.mkdir(parents=True, exist_ok=True)
            out_path = run_dir / "guardrail_violation.json"
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            logger.info("Violation file written: %s", out_path)
        except Exception as exc:
            logger.warning("Could not write guardrail_violation.json: %s", exc)
