"""
core/sa_configs.py — V9 SubAgent Configuration Registry

All specialist agent configurations for the V9 LangGraph orchestrator.
Completely decoupled from interactive_main.py (v7.1/v8.5 legacy entry point).

Each config is a dict compatible with deepagents.create_deep_agent(**config).
The orchestrator graph imports these configs directly; no legacy side-effects.
"""

import os
from typing import Dict, Any, List

from langchain_core.tools import tool as lc_tool
from utils.llm_factory import get_subagent_client_langchain
from core.tool_dedup_guard import dedup

# Skills directories live at skills/_agent_sources/<sa_name>/ relative to project root
_SKILLS_BASE = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../skills/_agent_sources")
)

# Workspace sandbox: where NCCN_CNS.md and other guideline files live.
# SAs with FilesystemBackend can grep/read these files deterministically.
_SANDBOX_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../workspace/sandbox")
)

def _make_filesystem_backend():
    """Return a FilesystemBackend scoped to workspace/sandbox.

    Grants SA read access to local guideline files (NCCN_CNS.md, etc.)
    while blocking access outside the sandbox. Raises gracefully if
    deepagents.backends is unavailable.
    """
    try:
        from deepagents.backends import FilesystemBackend
        return FilesystemBackend(root_dir=_SANDBOX_ROOT, virtual_mode=True)
    except Exception:
        return None
from core.schema_utils import make_tool_strategy
from skills.clinical_evidence_retrieval import (
    make_fetch_evidence_passage_tool,
    make_list_evidence_corpora_tool,
    make_search_evidence_tool,
)
from skills.molecular_evidence_tools import (
    clinical_trials_search_skill,
    cns_drug_db_skill,
    drug_label_lookup_skill,
    oncokb_query_skill,
    pubmed_search_skill,
)
from skills.perioperative_safety_skill import perioperative_safety_skill
from skills.drug_interaction_skill import drug_interaction_skill

# Per-SA scope bindings — closed over at registration time so the LLM-facing
# tool signature stays (query, tumor_context, intent, max_results) regardless
# of which SA called it. Scope enforcement is DETERMINISTIC: if an SA passes
# a tumor_context outside its bound scope, the tool returns an out_of_scope
# StopSignal without touching the corpus. This replaces the prior split of
# _NCCN_TOOLS / _TUMOR_GUIDELINE_TOOLS / _AUDITOR_TOOLS — all three collapse
# into a single tool with per-SA scope.
#
# Design rule (from user, 2026-05-15):
#   - primary-oncology MUST NOT query NCCN_CNS (cns_general). Its lane is
#     primary-tumor systemic therapy via ESMO tumour-specific guidelines.
#   - radiation/neurosurgery MUST NOT query primary-tumor ESMO guidelines.
#     Their lane is CNS-scoped (NCCN_CNS, EANO-ESMO BM, ASCO/SNO BM, etc.).
#   - auditor sees everything for citation replay/log-inspection.
_PRIMARY_ONCOLOGY_SCOPE: Dict[str, bool] = {
    "nsclc_oncogene": True, "nsclc_non_og": True,
    "melanoma": True, "breast": True, "colorectal": True,
    "ovarian": True, "gastric": True,
    # cns_general intentionally OMITTED — primary-oncology must not stray into
    # NCCN_CNS / EANO-ESMO BM territory. Those belong to radiation/neurosurgery.
}
_MOLECULAR_SCOPE: Dict[str, bool] = dict(_PRIMARY_ONCOLOGY_SCOPE)
_RADIATION_SCOPE:    Dict[str, bool] = {"cns_general": True}
_NEUROSURGERY_SCOPE: Dict[str, bool] = {"cns_general": True}
_AUDITOR_SCOPE:      Dict[str, bool] = {
    "nsclc_oncogene": True, "nsclc_non_og": True,
    "melanoma": True, "breast": True, "colorectal": True,
    "ovarian": True, "gastric": True, "cns_general": True,
}

# Pre-built bound tools, one set per SA. The factories close over scope,
# so the LLM never sees the scope argument. These are narrow, audit-friendly
# equivalents of `ls`, `grep`, and `sed -n` over the guideline corpus.
def _make_evidence_tools(scope: Dict[str, bool], sa_name: str) -> List[Any]:
    return [
        lc_tool(dedup(make_list_evidence_corpora_tool(scope, sa_name=sa_name))),
        lc_tool(dedup(make_search_evidence_tool(scope, sa_name=sa_name))),
        lc_tool(dedup(make_fetch_evidence_passage_tool(scope, sa_name=sa_name))),
    ]


_PRIMARY_ONCOLOGY_TOOLS = _make_evidence_tools(
    _PRIMARY_ONCOLOGY_SCOPE, "primary-oncology-specialist")
_MOLECULAR_GUIDELINE_TOOLS = _make_evidence_tools(
    _MOLECULAR_SCOPE, "molecular-pathology-specialist")
_RADIATION_TOOLS = _make_evidence_tools(
    _RADIATION_SCOPE, "radiation-oncology-specialist")
_NEUROSURGERY_TOOLS = _make_evidence_tools(
    _NEUROSURGERY_SCOPE, "neurosurgery-specialist")
_NEUROSURGERY_SAFETY_TOOLS = [
    lc_tool(dedup(perioperative_safety_skill)),
    lc_tool(dedup(drug_interaction_skill)),
]
_AUDITOR_TOOLS = _make_evidence_tools(
    _AUDITOR_SCOPE, "evidence-auditor")
_MOLECULAR_EVIDENCE_TOOLS = [
    *_MOLECULAR_GUIDELINE_TOOLS,
    lc_tool(dedup(oncokb_query_skill)),
    lc_tool(dedup(drug_label_lookup_skill)),
    lc_tool(dedup(clinical_trials_search_skill)),
    lc_tool(dedup(pubmed_search_skill)),
]
_SYSTEMIC_ONCOLOGY_TOOLS = [
    *_PRIMARY_ONCOLOGY_TOOLS,
    lc_tool(dedup(oncokb_query_skill)),
    lc_tool(dedup(cns_drug_db_skill)),
    lc_tool(dedup(drug_label_lookup_skill)),
    lc_tool(dedup(clinical_trials_search_skill)),
    lc_tool(dedup(pubmed_search_skill)),
]
from schemas.v6_expert_schemas import (
    ImagingOutput,
    PrimaryOncologyOutput,
    NeurosurgeryOutput,
    RadiationOutput,
    MolecularOutput,
    AuditorOutput,
)


def _load_skill_md_prompt(skills_sa_subdir: str) -> str:
    """Read system prompt from skills_sa/<subdir>/SKILL.md, stripping YAML frontmatter.

    Falls back to empty string if file not found (logs a warning).
    The SKILL.md body (after the --- frontmatter block) IS the system prompt.
    """
    skill_path = os.path.join(
        os.path.dirname(__file__), "..", "skills_sa", skills_sa_subdir, "SKILL.md"
    )
    skill_path = os.path.abspath(skill_path)
    if not os.path.exists(skill_path):
        print(f"WARNING: SKILL.md not found at {skill_path}, using empty prompt")
        return ""
    content = open(skill_path, encoding="utf-8").read()
    # Strip YAML frontmatter (--- ... ---)
    if content.startswith("---"):
        end = content.find("---", 3)
        if end != -1:
            content = content[end + 3:].lstrip("\n")
    return content


def _build_sa_config(
    name: str,
    description: str,
    system_prompt: str,
    response_schema,
    skills_subdir: str,
    needs_nccn: bool = False,
    needs_filesystem: bool = False,
) -> Dict[str, Any]:
    """Build a standard SA configuration dict.

    skills_subdir maps to skills/_agent_sources/<skills_subdir>/ — the
    directory containing only the skills this SA is allowed to invoke.
    Passing a per-SA directory enforces skill-lane discipline: each SA sees
    only its own tools and cannot drift into another specialist's skills.

    needs_filesystem=True only for SAs that do PDF inspection (imaging-specialist).
    SAs with registered Python tool wrappers (guideline_tools) must NOT receive
    FilesystemBackend — it exposes edit_file/glob which the model will misuse
    instead of calling the correct Python tools.
    """
    skills_path = os.path.join(_SKILLS_BASE, skills_subdir)
    config: Dict[str, Any] = {
        "name": name,
        "description": description,
        "system_prompt": system_prompt,
        "response_format": make_tool_strategy(response_schema),
        "model": get_subagent_client_langchain(),
        "skills": [skills_path],
        "debug": True,  # enables per-step tool call logging in deepagents
    }

    # Unified retrieval skill: one tool, per-SA scope. SA model generates a
    # tool_call(query, tumor_context, intent, max_results); the bound tool
    # rejects out-of-scope tumor_context deterministically without an LLM
    # round-trip. The five legacy guideline tools (search_nccn,
    # extract_nccn_section, list_nccn_sections, search_guideline,
    # list_guidelines) are retired.
    if needs_nccn:
        if name == "primary-oncology-specialist":
            config["tools"] = _SYSTEMIC_ONCOLOGY_TOOLS
        elif name == "radiation-oncology-specialist":
            config["tools"] = _RADIATION_TOOLS
        elif name == "neurosurgery-specialist":
            config["tools"] = [*_NEUROSURGERY_TOOLS, *_NEUROSURGERY_SAFETY_TOOLS]
        else:
            # Auditor handled separately via post-registration override below.
            config["tools"] = _AUDITOR_TOOLS

    # FilesystemBackend: only for SAs that need direct file access (PDF inspection).
    # Do NOT attach to SAs that have Python tool wrappers — the model will call
    # edit_file/glob instead of the registered Python tools.
    if needs_filesystem:
        backend = _make_filesystem_backend()
        if backend is not None:
            config["backend"] = backend
    return config


# ── SA Config Registry ──────────────────────────────────────────────────────

SA_CONFIGS: Dict[str, Dict[str, Any]] = {}


def _register_all() -> None:
    """Populate SA_CONFIGS.  Called once at module load.

    needs_nccn=True binds the unified `search_evidence` tool with this SA's
    scope (from _PRIMARY_ONCOLOGY_SCOPE / _RADIATION_SCOPE / _NEUROSURGERY_SCOPE
    / _AUDITOR_SCOPE). The tool is a single Python function, scope-enforced
    deterministically — no shell, no grep, no fragmented per-corpus tools.
    """
    # (name, description, system_prompt, response_schema, skills_subdir, needs_nccn)
    # (name, description, system_prompt, response_schema, skills_subdir, needs_nccn, needs_filesystem)
    specs: List[tuple] = [
        (
            "imaging-specialist",
            (
                "Neuroradiology specialist. EXTRACTS objective geometric parameters "
                "(diameter, shift, location). DOES NOT provide treatment advice. "
                "MUST output ImagingOutput JSON."
            ),
            _load_skill_md_prompt("imaging_sa"),
            ImagingOutput,
            "imaging",
            False,   # uses pdf-inspector only, no NCCN guideline needed
            True,    # needs FilesystemBackend for PDF inspection via pdf-inspector skill
        ),
        (
            "primary-oncology-specialist",
            (
                "Primary oncology specialist. Assesses primary tumor status, histology, "
                "and CNS drug penetrance. MUST call search_evidence(query, tumor_context, "
                "intent) — bound to primary-tumor ESMO guidelines only; cns_general is "
                "out-of-scope by design. MUST output PrimaryOncologyOutput JSON."
            ),
            _load_skill_md_prompt("primary_oncology_sa"),
            PrimaryOncologyOutput,
            "primary-oncology",
            True,    # bound search_evidence — tumor-specific ESMO scope only
            False,   # Python guideline tools only — FilesystemBackend would expose edit_file
        ),
        (
            "neurosurgery-specialist",
            (
                "Neurosurgery specialist. Evaluates surgical indication and risk. "
                "MUST call search_evidence(query, tumor_context='cns_general', "
                "intent='recommendation') for surgical indication thresholds. "
                "MUST call perioperative_safety_skill for every medication. "
                "MUST output NeurosurgeryOutput JSON."
            ),
            _load_skill_md_prompt("neurosurgery_sa"),
            NeurosurgeryOutput,
            "neurosurgery",
            True,    # bound search_evidence — cns_general scope
            False,   # Python NCCN tools only
        ),
        (
            "radiation-oncology-specialist",
            (
                "Radiation oncology specialist. SRS vs WBRT decision maker. "
                "MUST call search_evidence(query, tumor_context='cns_general', "
                "intent='dose') before specifying any Gy value. "
                "MUST output RadiationOutput JSON."
            ),
            _load_skill_md_prompt("radiation_sa"),
            RadiationOutput,
            "radiation-oncology",
            True,    # bound search_evidence — cns_general scope for dose tables
            False,   # Python NCCN tools only
        ),
        (
            "molecular-pathology-specialist",
            (
                "Molecular pathology specialist. Interprets NGS/IHC results via OncoKB. "
                "MUST call oncokb_query_skill per mutation, drug_label_lookup_skill per "
                "matched drug, and clinical_trials_search_skill for investigational options. "
                "MUST output MolecularOutput JSON."
            ),
            _load_skill_md_prompt("molecular_pathology_sa"),
            MolecularOutput,
            "molecular-pathology",
            False,   # uses molecular evidence tools — not CNS guideline search
            False,   # Python tools only
        ),
        (
            "evidence-auditor",
            (
                "Final evidence auditor. Physical traceability is LOG-INSPECTED by "
                "node_citation_verify (pure Python, deterministic) BEFORE this SA runs. "
                "This SA judges EBM level correctness and support consistency from the "
                "verified=True/False flags already set on each citation. Reads search_evidence "
                "results to spot-check. MUST compute EGR and output AuditorOutput JSON."
            ),
            _load_skill_md_prompt("evidence_auditor_sa"),
            AuditorOutput,
            "evidence-auditor",
            False,   # needs_nccn flag unused — tools set via _AUDITOR_TOOLS directly below
            False,   # no FilesystemBackend — uses Python guideline tools for verification
        ),
    ]
    for name, desc, prompt, schema, skills_subdir, needs_nccn, needs_filesystem in specs:
        SA_CONFIGS[name] = _build_sa_config(
            name, desc, prompt, schema, skills_subdir,
            needs_nccn=needs_nccn, needs_filesystem=needs_filesystem,
        )
        if name == "molecular-pathology-specialist":
            SA_CONFIGS[name]["tools"] = _MOLECULAR_EVIDENCE_TOOLS

    # evidence-auditor gets all guideline tools so it can physically verify any citation
    # that appears in the report (NCCN sections, ESMO guidelines, or local file refs).
    # Injected after build because it needs both _NCCN_TOOLS and _TUMOR_GUIDELINE_TOOLS.
    SA_CONFIGS["evidence-auditor"]["tools"] = _AUDITOR_TOOLS


_register_all()


def get_sa_config(agent_name: str) -> Dict[str, Any]:
    """Return a copy of the SA config for the given agent name.

    Raises KeyError if the agent is not registered.
    """
    if agent_name not in SA_CONFIGS:
        raise KeyError(
            f"Unknown SA '{agent_name}'. Registered: {sorted(SA_CONFIGS.keys())}"
        )
    return dict(SA_CONFIGS[agent_name])
