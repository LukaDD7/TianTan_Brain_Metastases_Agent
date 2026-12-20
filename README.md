# TianTan Brain Metastases MDT Agent

> **V10.3 研究总方案与文档索引**：完整四支柱顶刊协议、防泄漏队列重构、6 大临床安全桶、开发线启动清单及临床 Reader Study SOP 均已归档索引于 [`docs/INDEX.md`](docs/INDEX.md)。

> **V10 minimal rebuild (M0):** the current branch provides `mdt_v10/`, an
> independent sequential reference pipeline. It is tested only with synthetic
> inputs and fake providers; no live model, real retrieval, or clinical validation
> is claimed. The V9 material below is retained as a historical baseline, not as
> a V10 runtime dependency. See `TTBM_V10_MINIMAL_REBUILD_CONTRACT.md` and
> `docs/v10/IMPLEMENTATION_RECEIPT.md`.

```bash
PYTHONPATH=. python -m mdt_v10.cli \
  -f mdt_v10/tests/fixtures/synthetic_case.txt --out /tmp/mdt-v10-runs
PYTHONPATH=. python -m pytest -q mdt_v10/tests
```

Open-source clinical multi-agent framework for evidence-traceable brain
metastases MDT decision support.

> Research preview. This repository is not a medical device and must not be used
> as a substitute for clinician judgment.

## What It Is

TianTan Brain Metastases MDT Agent is a LangGraph-based multi-agent system for
brain metastases multidisciplinary decision support. It coordinates specialist
agents for triage, imaging, primary oncology, molecular pathology, radiation
oncology, neurosurgery, evidence audit, and final MDT synthesis.

The V9 architecture is built around a core principle:

**Clinical reasoning belongs to specialist agents; replayable evidence,
structure, citation provenance, and safety gates belong to deterministic
Python.**

## Why It Matters

Brain metastases decisions require coordinated reasoning across tumor biology,
CNS imaging, systemic therapy, local therapy, molecular evidence, safety
constraints, and guideline interpretation. A useful clinical agent cannot only
produce fluent prose; it must expose how each claim was grounded.

This project focuses on:

- Evidence-traceable recommendations with replayable tool calls.
- Specialist-agent workflows rather than a single monolithic prompt.
- Structured JSON outputs that can be audited and rendered into clinician-facing
  reports.
- Safety invariants for high-risk claims such as dose, surgery indication,
  contraindications, monitoring, and molecular treatment support.
- Failure arbitration that routes fixable gaps back to agents instead of
  treating every issue as a hard crash.

## Architecture

The current V9 runtime is a LangGraph state machine:

```text
patient input
  -> deterministic triage extraction
  -> specialist agents
  -> conflict calculation and cross-validation
  -> orchestrator preflight review
  -> MDT chair synthesis
  -> citation verification and inline citation audit
  -> evidence audit and safety gates
  -> structured JSON + Markdown report
```

Core components:

- `core/v9_orchestrator_graph.py` — main LangGraph runtime.
- `core/v9_state.py` — shared MDT state and reducers.
- `skills_sa/` — specialist-agent operating playbooks.
- `skills/clinical_evidence_retrieval/` — local guideline list/search/fetch
  ACI with physical line provenance.
- `skills/molecular_evidence_tools/` — deterministic wrappers for OncoKB,
  drug labels, ClinicalTrials.gov, PubMed, CNS drug data, and drug-name
  normalization.
- `nodes/` — independently testable graph nodes and gates.
- `schemas/` — Pydantic schemas for specialist and final reports.

## Safety And Traceability

The system separates:

- **Latent clinical judgment**: case interpretation, option comparison,
  conflict synthesis, and final clinical framing.
- **Deterministic execution**: API calls, local guideline retrieval, citation
  replay, structured validation, safety invariants, and report rendering.

Examples of audit mechanisms:

- `CitedClaim` provenance for guideline, PubMed, OncoKB, drug-label, and patient
  record facts.
- `[REF-X]` citation mapping and deterministic post-processing.
- Inline citation audit to ensure visible report citations map back to
  upstream verified claims.
- Evidence grounding and support consistency gates.
- Deterministic safety checks for high-risk output fields.

## Quick Start

Use the V9 runtime from the repository root:

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python \
  core/v9_orchestrator_graph.py \
  -f patient_input/demo_set_a/<patient_input>.txt
```

Run the focused regression suite:

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q \
  tests/unit \
  nodes/*/tests/unit \
  skills_sa/*/tests/unit \
  skills_orchestrator/triage_skill/tests/unit
```

Inspect a saved session state:

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python \
  scripts/query_session_state.py --session <session_id>
```

## Example Output

Each completed run writes:

```text
workspace/traces/mdt_session_<id>/report.json
workspace/traces/mdt_session_<id>/report.md
```

`report.json` is the authoritative structured output. `report.md` is a
deterministic rendering for clinical review.

## Data And Privacy

This repository is designed for de-identified or local-only clinical research
workflows. Raw patient spreadsheets, trace outputs, and local evaluation
artifacts must not be committed. The repository `.gitignore` excludes local
workspace traces and patient folders by default.

## Roadmap

- Public reproducible demo cases using de-identified or synthetic data.
- Expanded unit tests for citation verification and safety invariants.
- External contributor documentation for adding new specialist agents.
- Benchmark scripts for public/de-identified brain metastases cases.
- Stronger PubMed query planning and deterministic literature triage.
- Report-quality evaluation with clinician review rubrics.

## Contributing

The project uses a `Thin Harness, Fat Skills` standard:

- Runtime code should route, validate, merge, audit, and guard.
- Skill files should teach the agent how to work as a competent specialist:
  workflow, tools, examples, anti-examples, failure recovery, and completion
  criteria.

Before submitting changes, run the relevant unit tests and document changes in
`CHANGELOG.md`.

## Citation

If you use this repository in research, cite the repository URL and the exact
release or commit hash. A formal citation file will be added once the research
preview stabilizes.
