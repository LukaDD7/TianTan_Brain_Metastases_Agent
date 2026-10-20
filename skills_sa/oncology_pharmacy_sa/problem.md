# Oncology pharmacy review

## Goal
Provide a separate clinical pharmacy responsibility after latest clinical plans,
with source-bound review, executable validation and independent clinical audit.

## Anti-goals
No automatic prescribing, clinical prioritization in Python, complete free-text
fact recall guarantee, or claim that an engineering pass is clinical acceptance.
No change to legacy workflow defaults or upload of private data.

## Upstream
Raw independent patient field packet, latest specialist structured outputs,
run evidence policy and execution-owned evidence receipts.

## Downstream
Workflow validation, chair preflight and revision, final versioned MDT report,
independent clinical auditor, deterministic safety and report renderer.

## Context Resolutions
Role boundaries: docs/v9/contracts/pharmacy_review_v1/ALGORITHM_CONTRACT.md.
HOPA 2026 scope: https://www.hoparx.org/documents/486/HOPA_Scope_of_the_Oncology_Pharmacy_Provider_2026_2.pdf
Existing DeepAgent, scalar evidence tools and SQLite contracts are in core/sa_configs.py,
core/v9_orchestrator_graph.py and core/trace_recorder.py; no new framework is required.
