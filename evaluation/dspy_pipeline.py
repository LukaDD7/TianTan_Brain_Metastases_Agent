"""
evaluation/dspy_pipeline.py — WP-8 · DSPy Offline Self-Evolution Pipeline

OFFLINE ONLY — never imported by interactive_main.py or any online runtime.

Pipeline stages:
  1. compile()   — run DSPy optimizer on a golden set subset
  2. evaluate()  — score candidate against full golden set
  3. promote()   — if promotion gate passes, write candidate to workspace/evolution/candidates/

Promotion gate (all must pass):
  - No Critical safety regression
  - No EGR regression beyond configured tolerance
  - Improvement on at least one target metric
  - Clinical owner approval required (manual flag)

Usage:
    python -m evaluation.dspy_pipeline --target triage --optimize
"""
from __future__ import annotations

import json
import os
import sys
import time
import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

__all__ = [
    "OptimizationTarget",
    "CandidateResult",
    "PromotionGate",
    "DSPyPipeline",
    "OPTIMIZATION_TARGETS",
]

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_EVOLUTION_DIR = _PROJECT_ROOT / "workspace" / "evolution"
_CANDIDATES_DIR = _EVOLUTION_DIR / "candidates"


# ---------------------------------------------------------------------------
# Optimization targets
# ---------------------------------------------------------------------------

OPTIMIZATION_TARGETS = [
    "triage_classification_accuracy",
    "sa_schema_completeness",
    "evidence_grounding_rate",
    "safety_invariant_pass_rate",
    "final_mdt_judge_score",
]


@dataclass
class OptimizationTarget:
    name: str
    metric_fn: Callable[[Any, Any], float]
    weight: float = 1.0
    higher_is_better: bool = True


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------

@dataclass
class CandidateResult:
    target: str
    timestamp: str
    candidate_id: str
    metric_scores: dict[str, float] = field(default_factory=dict)
    baseline_scores: dict[str, float] = field(default_factory=dict)
    safety_regression: bool = False
    egr_regression: bool = False
    improved_metrics: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    approved_by: str | None = None  # clinical owner approval

    @property
    def passes_gate(self) -> bool:
        return (
            not self.safety_regression
            and not self.egr_regression
            and len(self.improved_metrics) >= 1
            and self.approved_by is not None
        )


@dataclass
class PromotionGate:
    safety_regression_allowed: bool = False
    egr_tolerance: float = 0.02     # max allowed EGR drop
    min_improvements: int = 1       # must improve at least N metrics
    require_approval: bool = True   # clinical owner must approve


# ---------------------------------------------------------------------------
# DSPy Pipeline
# ---------------------------------------------------------------------------

class DSPyPipeline:
    """
    Offline self-evolution pipeline using DSPy GEPA/MIPRO optimizers.

    If DSPy is not installed, compile() raises ImportError.
    evaluate() and promote() work without DSPy.
    """

    def __init__(
        self,
        gate: PromotionGate | None = None,
        egr_tolerance: float = 0.02,
    ) -> None:
        self._gate = gate or PromotionGate(egr_tolerance=egr_tolerance)
        _CANDIDATES_DIR.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Stage 1: Compile
    # ------------------------------------------------------------------

    def compile(
        self,
        *,
        target_name: str,
        program: Any,
        training_cases: list[dict],
        metric_fn: Callable[[Any, Any], float],
        optimizer_cls: Any | None = None,
        max_rounds: int = 3,
    ) -> Any:
        """
        Run DSPy optimizer to produce a candidate program.

        Args:
            target_name  : one of OPTIMIZATION_TARGETS
            program      : DSPy Module (e.g. dspy.ChainOfThought)
            training_cases: list of golden-set case dicts
            metric_fn    : (prediction, expected) -> float
            optimizer_cls: DSPy optimizer class (default: GEPA if available, else MIPRO)
            max_rounds   : optimization rounds

        Returns:
            compiled DSPy program (candidate)

        Raises:
            ImportError if dspy is not installed
        """
        try:
            import dspy  # noqa: F401
        except ImportError:
            raise ImportError(
                "DSPy is not installed. Install it with: pip install dspy-ai\n"
                "DSPy optimization is an OFFLINE-ONLY operation."
            )

        if optimizer_cls is None:
            try:
                from dspy.teleprompt import GEPA as optimizer_cls
            except ImportError:
                from dspy.teleprompt import MIPROv2 as optimizer_cls

        teleprompter = optimizer_cls(metric=metric_fn, max_rounds=max_rounds)
        compiled = teleprompter.compile(program, trainset=training_cases)
        return compiled

    # ------------------------------------------------------------------
    # Stage 2: Evaluate
    # ------------------------------------------------------------------

    def evaluate(
        self,
        candidate: Any,
        golden_cases: list[dict],
        targets: list[OptimizationTarget],
        baseline: dict[str, float] | None = None,
    ) -> CandidateResult:
        """
        Score a compiled candidate against the golden set.

        Args:
            candidate    : compiled DSPy program or prompt dict
            golden_cases : list of golden-set evaluation cases
            targets      : OptimizationTarget list with metric_fns
            baseline     : previous best scores (for delta comparison)

        Returns:
            CandidateResult with scores and regression flags
        """
        ts = time.strftime("%Y%m%dT%H%M%S")
        cid = hashlib.sha256(json.dumps(str(candidate), sort_keys=True).encode()).hexdigest()[:8]

        metric_scores: dict[str, float] = {}
        for tgt in targets:
            try:
                scores = [tgt.metric_fn(candidate, case) for case in golden_cases]
                metric_scores[tgt.name] = round(sum(scores) / len(scores), 4) if scores else 0.0
            except Exception as exc:
                metric_scores[tgt.name] = 0.0

        baseline = baseline or {}
        improved: list[str] = []
        safety_regression = False
        egr_regression = False
        warnings: list[str] = []

        for tgt in targets:
            new_score = metric_scores.get(tgt.name, 0.0)
            old_score = baseline.get(tgt.name, 0.0)
            delta = new_score - old_score if tgt.higher_is_better else old_score - new_score

            if tgt.name == "safety_invariant_pass_rate" and delta < 0:
                safety_regression = True
                warnings.append(
                    f"SAFETY REGRESSION: {tgt.name} {old_score:.3f} → {new_score:.3f}"
                )
            elif tgt.name == "evidence_grounding_rate" and delta < -self._gate.egr_tolerance:
                egr_regression = True
                warnings.append(
                    f"EGR REGRESSION: {tgt.name} {old_score:.3f} → {new_score:.3f} "
                    f"(tolerance={self._gate.egr_tolerance})"
                )
            elif delta > 0:
                improved.append(tgt.name)

        return CandidateResult(
            target=targets[0].name if targets else "unknown",
            timestamp=ts,
            candidate_id=cid,
            metric_scores=metric_scores,
            baseline_scores=baseline,
            safety_regression=safety_regression,
            egr_regression=egr_regression,
            improved_metrics=improved,
            warnings=warnings,
        )

    # ------------------------------------------------------------------
    # Stage 3: Promote
    # ------------------------------------------------------------------

    def promote(
        self,
        candidate: Any,
        result: CandidateResult,
        *,
        approved_by: str,
        dry_run: bool = False,
    ) -> Path | None:
        """
        Write candidate to workspace/evolution/candidates/<timestamp>/ if gate passes.

        Args:
            candidate  : compiled program or prompt dict
            result     : CandidateResult from evaluate()
            approved_by: clinical owner identifier (required)
            dry_run    : if True, check gate but do not write files

        Returns:
            Path to candidate directory if promoted, else None
        """
        result.approved_by = approved_by

        if not result.passes_gate:
            reasons = []
            if result.safety_regression:
                reasons.append("safety_regression")
            if result.egr_regression:
                reasons.append("egr_regression")
            if not result.improved_metrics:
                reasons.append("no_metric_improvement")
            if result.approved_by is None:
                reasons.append("no_approval")
            return None

        if dry_run:
            return _CANDIDATES_DIR / result.timestamp

        dest = _CANDIDATES_DIR / result.timestamp
        dest.mkdir(parents=True, exist_ok=True)

        # Write metadata
        meta = {
            "candidate_id": result.candidate_id,
            "timestamp": result.timestamp,
            "target": result.target,
            "metric_scores": result.metric_scores,
            "baseline_scores": result.baseline_scores,
            "improved_metrics": result.improved_metrics,
            "approved_by": approved_by,
            "warnings": result.warnings,
        }
        (dest / "promotion_meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # Write candidate (dict/str representation — actual DSPy save depends on type)
        try:
            candidate_repr = (
                candidate.dump_state() if hasattr(candidate, "dump_state")
                else {"repr": str(candidate)}
            )
        except Exception:
            candidate_repr = {"repr": str(candidate)}

        (dest / "candidate.json").write_text(
            json.dumps(candidate_repr, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # Append to registry
        registry_path = _EVOLUTION_DIR / "promotion_log.jsonl"
        with open(registry_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(meta, ensure_ascii=False) + "\n")

        return dest
