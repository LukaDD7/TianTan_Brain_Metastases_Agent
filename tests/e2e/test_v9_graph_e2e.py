"""
tests/e2e/test_v9_graph_e2e.py — Full V9 LangGraph E2E test

Replaces the old interactive terminal session with automated, phase-by-phase
assertions. Uses graph.stream() for per-node visibility and state inspection.

Why this is better than the v8.5 interactive main:
  - No manual Ctrl+C for JSON parse failures (deepagents tool budget enforced)
  - Per-node state is inspectable via graph.get_state()
  - Deterministic routing is verified, not just observed
  - All 3 Phase 3 gates are asserted, not trusted on sight

Usage:
    PYTHONPATH=. pytest tests/e2e/test_v9_graph_e2e.py -v -s
    PYTHONPATH=. pytest tests/e2e/test_v9_graph_e2e.py -v -s -k E2E001
"""

import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from langchain_core.messages import HumanMessage

from core.v9_orchestrator_graph import build_v9_mdt_graph
from core.trace_recorder import TraceRecorder
from tests.e2e.canonical_cases import CASE_NSCLC_EGFR_SIMPLE, CASE_MELANOMA_MASS_EFFECT

TRACE_DIR = str(Path(__file__).resolve().parents[2] / "workspace" / "traces")


# ── Timeouts ────────────────────────────────────────────────────────────────
# Each SA deep-agent call can take up to 3 min. With 5 SAs + orchestrator:
STREAM_TIMEOUT_SECONDS = 1200  # 20 min hard cap — SAs with guideline tool loops can take 8-10 min each

# ── Helpers ─────────────────────────────────────────────────────────────────

def _build_initial_state(case: Dict) -> Dict:
    return {
        "messages": [HumanMessage(content=f"[E2E {case['case_id']}] {case['description']}")],
        "patient_input": case["patient_input"],
        "sa_outputs": [],
    }


class E2ETranscript:
    """Collects per-node events and produces a structured report."""

    def __init__(self, case_id: str):
        self.case_id = case_id
        self.events: list = []
        self.start_time = time.time()

    def record(self, node_name: str, update: Optional[Dict]):
        elapsed = round(time.time() - self.start_time, 1)
        if update is None:
            self.events.append({"node": node_name, "elapsed_s": elapsed, "keys_updated": [], "summary": {}})
            print(f"  [{elapsed:>6.1f}s] ▶ {node_name} (join/aggregate)")
            return
        summary = {k: v for k, v in update.items() if k != "messages"}
        self.events.append({
            "node": node_name,
            "elapsed_s": elapsed,
            "keys_updated": list(summary.keys()),
            "summary": _truncate_values(summary),
        })
        # Live output so Claude Code / terminal can monitor without waiting
        sa_line = ""
        if "sa_outputs" in summary:
            n = len(summary["sa_outputs"])
            sa_line = f" (+{n} SA output{'s' if n != 1 else ''})"
        print(f"  [{elapsed:>6.1f}s] ▶ {node_name}{sa_line}")
        for k, v in _truncate_values(summary).items():
            if k not in ("sa_outputs", "messages"):
                print(f"              {k}: {v}")

    def final_state_report(self, state: Dict) -> str:
        lines = [f"\n{'='*60}", f"  E2E TRANSCRIPT — {self.case_id}",
                 f"  Duration: {round(time.time() - self.start_time, 1)}s",
                 f"{'='*60}"]
        for ev in self.events:
            lines.append(f"  {ev['elapsed_s']:>6.1f}s  {ev['node']}")
        lines += [
            "",
            f"  triage_flags      : {state.get('triage_flags')}",
            f"  stage_1_agents    : {state.get('stage_1_agents')}",
            f"  stage_2_agents    : {state.get('stage_2_agents')}",
            f"  sa_outputs count  : {len(state.get('sa_outputs', []))}",
            f"  conflicts_detected: {state.get('conflicts_detected')}",
            f"  kendall_w_approx  : {state.get('kendall_w_approx')}",
            f"  pairwise_kappa    : {state.get('pairwise_kappa')}",
            f"  egr_score         : {state.get('egr_score')}",
            f"  audit_passed      : {state.get('audit_passed')}",
            f"  gate_1_passed     : {state.get('gate_1_passed')}",
            f"  gate_2_passed     : {state.get('gate_2_passed')}",
            f"  gate_3_passed     : {state.get('gate_3_passed')}",
            f"  critical_violations: {state.get('gate_3_critical_violations')}",
        ]
        if state.get("final_report"):
            try:
                report = json.loads(state["final_report"])
                lines.append(f"\n  FINAL REPORT (9-module):")
                ps = report.get("patient_summary") or {}
                lines.append(f"    M1 patient_summary      : {str(ps.get('primary_diagnosis', ''))[:100]}")
                ia = report.get("imaging_assessment") or {}
                lines.append(f"    M2 imaging_assessment   : lesions={ia.get('lesion_count')} max_diam={ia.get('max_diameter_cm')}cm mass_effect={ia.get('mass_effect')}")
                lines.append(f"    M3 primary_tumor        : {str(report.get('primary_tumor_assessment', ''))[:100]}...")
                lines.append(f"    M4 molecular_profile    : {str(report.get('molecular_profile', ''))[:100]}...")
                lines.append(f"    M5 surgical_assessment  : {str(report.get('surgical_assessment', ''))[:100]}...")
                lines.append(f"    M6 radiation_plan       : {str(report.get('radiation_plan', ''))[:100]}...")
                lines.append(f"    M7 systemic_therapy     : {str(report.get('systemic_therapy_recommendation', ''))[:100]}...")
                lines.append(f"    M8 mdt_consensus        : {str(report.get('mdt_consensus', ''))[:100]}...")
                lines.append(f"    M8 dissenting_opinions  : {str(report.get('dissenting_opinions', 'null'))[:80]}")
                lines.append(f"    M9 follow_up_protocol   : {str(report.get('follow_up_protocol', ''))[:100]}...")
                lines.append(f"    overall_confidence      : {str(report.get('overall_confidence', ''))[:80]}")
                lines.append(f"    claim_citations count   : {len(report.get('claim_citations', []))}")
            except Exception:
                lines.append(f"  final_report (raw): {str(state.get('final_report', ''))[:200]}")
        lines.append(f"{'='*60}")
        return "\n".join(lines)


def _truncate_values(d: Dict, max_len: int = 120) -> Dict:
    result = {}
    for k, v in d.items():
        if isinstance(v, list):
            result[k] = f"[{len(v)} items]"
        elif isinstance(v, str) and len(v) > max_len:
            result[k] = v[:max_len] + "..."
        elif isinstance(v, dict) and len(str(v)) > max_len:
            result[k] = str(v)[:max_len] + "..."
        else:
            result[k] = v
    return result


def _stream_with_timeout(app, initial_state: Dict, config: Dict, timeout: int,
                         recorder: Optional["TraceRecorder"] = None):
    """Stream graph with debug mode for full per-node tracing.

    Uses stream_mode='debug' which emits one event per node start (task)
    and one per node completion (task_result) — O(N) events, each containing
    only the delta output, not the full accumulated state.
    """
    import threading

    events = []
    error: list = []

    def run():
        try:
            for ev in app.stream(initial_state, config=config, stream_mode="debug"):
                events.append(ev)
                if recorder:
                    recorder.record(ev)
        except Exception as e:
            error.append(e)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout=timeout)

    if t.is_alive():
        raise TimeoutError(f"Graph did not complete within {timeout}s")
    if error:
        raise error[0]
    return events


# ── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def graph():
    try:
        import os
        db_path = os.path.join(TRACE_DIR, "mdt_sessions.db")
        os.makedirs(TRACE_DIR, exist_ok=True)
        return build_v9_mdt_graph(db_path=db_path)
    except Exception as e:
        pytest.skip(f"Graph build failed: {e}")


# ── Phase assertions (shared across cases) ───────────────────────────────────

def _assert_phase_0(state: Dict, case: Dict):
    """Triage must extract flags and produce agent lists."""
    assert state.get("triage_flags"), "Phase 0: triage_flags not set"
    flags = state["triage_flags"]
    assert isinstance(flags, dict), "triage_flags must be dict"
    assert "has_cns_metastases" in flags, "triage_flags missing has_cns_metastases"
    assert flags.get("has_cns_metastases") is True, "E2E cases should have CNS metastases"

    stage_1 = state.get("stage_1_agents", [])
    assert len(stage_1) >= case.get("min_stage_1_agents", 1), (
        f"Phase 0: expected ≥{case['min_stage_1_agents']} Stage 1 agents, got {stage_1}"
    )


def _assert_phase_1(state: Dict):
    """SAs must produce at least one output."""
    outputs = state.get("sa_outputs", [])
    assert len(outputs) > 0, "Phase 1: no SA outputs produced"
    for o in outputs:
        assert "agent" in o and "output" in o, f"Malformed sa_output entry: {o}"
        assert not o["output"].get("_error"), (
            f"SA {o['agent']} returned error: {o['output'].get('_error')}"
        )


def _assert_phase_1_5(state: Dict):
    """Cross-validation and conflict calculator must run."""
    assert state.get("conflicts_detected") is not None, "node_cross_validate did not run"
    assert state.get("kendall_w_approx") is not None, "node_conflict_calculate did not run"
    w = state["kendall_w_approx"]
    assert 0.0 <= w <= 1.0, f"kendall_w_approx out of range: {w}"


def _assert_phase_2(state: Dict):
    """Evidence audit must run and return a score."""
    assert state.get("egr_score") is not None, "node_evidence_audit did not run"
    egr = state["egr_score"]
    assert 0.0 <= egr <= 1.0, f"egr_score out of range: {egr}"


def _assert_phase_3(state: Dict, expect_pass: bool):
    """Gate 1 always runs after evidence audit. Gates 2+3 only run if previous passed (fail-fast)."""
    assert state.get("gate_1_passed") is not None, "Phase 3: gate_1 did not run"

    if state.get("gate_1_passed"):
        assert state.get("gate_2_passed") is not None, "Phase 3: gate_2 did not run (gate_1 passed)"
    if state.get("gate_2_passed"):
        assert state.get("gate_3_passed") is not None, "Phase 3: gate_3 did not run (gate_2 passed)"
        assert state.get("safety_audit_json"), "Phase 3: safety_audit_json not set"

    if expect_pass:
        assert state.get("gate_1_passed"), (
            f"Gate 1 (EGR={state.get('egr_score'):.3f}) failed. "
            "Hint: EGR=0 means no PMID citations in the report — citation infrastructure needed."
        )
        assert state.get("gate_2_passed"), "Gate 2 (structure) failed unexpectedly"
        assert state.get("gate_3_passed"), (
            f"Gate 3 (safety) failed. Critical violations: {state.get('gate_3_critical_violations')}"
        )


_REQUIRED_REPORT_FIELDS = (
    # Module 1
    "patient_summary",
    # Module 2
    "imaging_assessment",
    # Module 3
    "primary_tumor_assessment",
    # Module 4
    "molecular_profile",
    # Module 5
    "surgical_assessment",
    # Module 6
    "radiation_plan",
    # Module 7
    "systemic_therapy_recommendation",
    # Module 8a
    "mdt_consensus",
    # Module 9
    "follow_up_protocol",
    # Cross-cutting
    "overall_confidence",
)

# Module 1 sub-fields that must be present inside patient_summary
_REQUIRED_PATIENT_SUMMARY_FIELDS = ("patient_demographics", "primary_diagnosis")

# Module 2 sub-fields that must be present inside imaging_assessment
_REQUIRED_IMAGING_FIELDS = ("mass_effect", "key_imaging_findings")


def _assert_final_report(state: Dict):
    """Final report must be parseable JSON with all 9-module required fields."""
    raw = state.get("final_report")
    assert raw, "final_report is empty"
    try:
        report = json.loads(raw)
    except json.JSONDecodeError as e:
        pytest.fail(f"final_report is not valid JSON: {e}\n{raw[:500]}")

    # Top-level module presence
    for field in _REQUIRED_REPORT_FIELDS:
        assert report.get(field), (
            f"final_report missing or empty required module '{field}'"
        )

    # Module 1 sub-fields
    patient_summary = report.get("patient_summary", {})
    assert isinstance(patient_summary, dict), "patient_summary must be a dict"
    for sub in _REQUIRED_PATIENT_SUMMARY_FIELDS:
        assert patient_summary.get(sub), (
            f"patient_summary missing sub-field '{sub}'"
        )

    # Module 2 sub-fields
    imaging = report.get("imaging_assessment", {})
    assert isinstance(imaging, dict), "imaging_assessment must be a dict"
    for sub in _REQUIRED_IMAGING_FIELDS:
        assert imaging.get(sub) is not None, (
            f"imaging_assessment missing sub-field '{sub}'"
        )

    # Module 8b: dissenting_opinions presence logic
    # If present it must be a non-empty string (null is valid when no escalated conflicts)
    dissenting = report.get("dissenting_opinions")
    assert dissenting is None or isinstance(dissenting, str), (
        "dissenting_opinions must be null or a string"
    )

    # claim_citations must be a list (can be empty if no SA citations were produced)
    assert isinstance(report.get("claim_citations", []), list), (
        "claim_citations must be a list"
    )


# ── Test cases ────────────────────────────────────────────────────────────────

class TestE2E001NSCLCSimple:
    """E2E-001: NSCLC EGFR+ single brain met — standard flow, no debate expected."""

    CASE = CASE_NSCLC_EGFR_SIMPLE

    def test_full_graph_run(self, graph):
        case = self.CASE
        # Include timestamp so each test run starts from a clean graph state.
        # Without this, MDTState.sa_outputs (operator.add) accumulates across runs
        # because the SqliteSaver replays the prior checkpoint for the same thread_id.
        import time as _time
        run_thread_id = f"{case['case_id']}-{int(_time.time())}"
        config = {
            "configurable": {
                "thread_id": run_thread_id,
                "trace_run_dir": TRACE_DIR,  # enables SA-level deepagents checkpointing
            }
        }
        initial = _build_initial_state(case)

        print(f"\n{'─'*60}")
        print(f"  Starting {case['case_id']}: {case['description']}")
        print(f"  Graph trace → {TRACE_DIR}/{case['case_id']}_trace.jsonl")
        print(f"  SA traces   → {TRACE_DIR}/sa_traces/<agent>.db")
        print(f"{'─'*60}")

        with TraceRecorder(case["case_id"], run_dir=TRACE_DIR) as recorder:
            try:
                _stream_with_timeout(
                    graph, initial, config, STREAM_TIMEOUT_SECONDS,
                    recorder=recorder,
                )
            except TimeoutError as e:
                pytest.fail(str(e))

            final = graph.get_state(config).values
            recorder.save_summary(final)

        _assert_phase_0(final, case)
        _assert_phase_1(final)
        _assert_phase_1_5(final)
        _assert_phase_2(final)
        _assert_phase_3(final, expect_pass=case["expect_gate_pass"])
        _assert_final_report(final)


class TestE2E002MelanomaComplex:
    """E2E-002: Melanoma BRAF+ multi-lesion with mass effect — potential debate."""

    CASE = CASE_MELANOMA_MASS_EFFECT

    def test_full_graph_run(self, graph):
        case = self.CASE
        import time as _time
        run_thread_id = f"{case['case_id']}-{int(_time.time())}"
        config = {
            "configurable": {
                "thread_id": run_thread_id,
                "trace_run_dir": TRACE_DIR,
            }
        }
        initial = _build_initial_state(case)

        print(f"\n{'─'*60}")
        print(f"  Starting {case['case_id']}: {case['description']}")
        print(f"  Graph trace → {TRACE_DIR}/{case['case_id']}_trace.jsonl")
        print(f"  SA traces   → {TRACE_DIR}/sa_traces/<agent>.db")
        print(f"{'─'*60}")

        with TraceRecorder(case["case_id"], run_dir=TRACE_DIR) as recorder:
            try:
                _stream_with_timeout(
                    graph, initial, config, STREAM_TIMEOUT_SECONDS,
                    recorder=recorder,
                )
            except TimeoutError as e:
                pytest.fail(str(e))

            final = graph.get_state(config).values
            recorder.save_summary(final)

        _assert_phase_0(final, case)
        _assert_phase_1(final)
        _assert_phase_1_5(final)
        _assert_phase_2(final)
        _assert_phase_3(final, expect_pass=case["expect_gate_pass"])
        _assert_final_report(final)
