"""
core/sa_configs.py — V9 SubAgent Configuration Registry

All specialist agent configurations for the V9 LangGraph orchestrator.
Completely decoupled from interactive_main.py (v7.1/v8.5 legacy entry point).

Each config supplies the scoped clinical-agent factory parameters.
The orchestrator graph imports these configs directly; no legacy side-effects.
"""

import os
import json
from typing import Annotated, Dict, Any, List

from langchain_core.tools import tool as lc_tool
from pydantic import Field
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

def _make_filesystem_backend(skills_path=None):
    """Return sandbox storage with an optional read-only virtual Skills route."""
    try:
        from deepagents.backends import CompositeBackend, FilesystemBackend
        sandbox = FilesystemBackend(root_dir=_SANDBOX_ROOT, virtual_mode=True)
        if skills_path is None:
            return sandbox
        skills = FilesystemBackend(root_dir=skills_path, virtual_mode=True)
        return CompositeBackend(default=sandbox, routes={"/skills/": skills})
    except Exception:
        return None
from core.schema_utils import make_tool_strategy
from skills.clinical_evidence_retrieval import (
    make_fetch_evidence_passage_tool,
    make_list_evidence_corpora_tool,
    make_search_evidence_tool,
)
from skills.clinical_evidence_retrieval.scripts.full_pdf_tools import read_evidence_page, view_evidence_page, bind_page_scope
from skills.molecular_evidence_tools import (
    clinical_trials_search_skill,
    cns_drug_db_skill,
    drug_label_lookup_skill,
    normalize_drug_name_skill,
    oncokb_query_skill,
    pubmed_fetch_pmids_skill,
    pubmed_search_skill,
)
from skills.perioperative_safety_skill import perioperative_safety_skill
from skills.drug_interaction_skill import drug_interaction_skill


def _agent_drug_interaction(
    drug_a: Annotated[str, Field(description='First generic medication name, for example "osimertinib".')],
    drug_b: Annotated[str, Field(description='Second generic medication name, for example "dexamethasone".')],
) -> str:
    """Check one medication pair through NLM RxNav and return auditable JSON.

    Args:
        drug_a: First generic medication name, for example "osimertinib".
        drug_b: Second generic medication name, for example "dexamethasone".

    A completed lookup with interaction_found=false means only that RxNav did not
    report this pair; it does not prove that co-administration is safe. An error
    is a lookup limitation, not evidence of either presence or absence.
    """
    return drug_interaction_skill(drug_a=drug_a, drug_b=drug_b)


def _agent_perioperative_safety(
    drug_name: Annotated[str, Field(description='One generic medication name, for example "bevacizumab".')],
    procedure_type: Annotated[str, Field(description='Planned procedure context; normally "craniotomy".')] = "craniotomy",
) -> str:
    """Look up holding guidance for one medication in the local periop database.

    Args:
        drug_name: One generic medication name, for example "bevacizumab".
        procedure_type: Planned procedure context; normally "craniotomy".

    no_hits means this local database has no entry. Do not invent a holding
    window; use an applicable drug label or pharmacist review instead.
    """
    return perioperative_safety_skill(drug_name=drug_name, procedure_type=procedure_type)


def _agent_oncokb_query(
    gene: Annotated[str, Field(description='HUGO gene symbol, for example "EGFR" (the API hugoSymbol).')],
    alteration: Annotated[str, Field(description='Biomarker wording from the patient record, for example "L858R" or "amplification".')],
    tumor_type: Annotated[str, Field(description='Patient clinical tumor type or OncoTree code/name/main type (the API tumorType), not a local corpus id.')],
) -> str:
    """Query OncoKB for one patient biomarker with deterministic alias routing.

    Args:
        gene: HUGO gene symbol, for example "EGFR" (the API's hugoSymbol).
        alteration: Biomarker wording from the record, for example "L858R",
            "exon 19 deletion", "CD74-ROS1 fusion", or "amplification".
        tumor_type: Patient's clinical tumor type or OncoTree code/name/main
            type (the API's tumorType), not a local retrieval corpus id.

    No therapy options means no options in this response, not proof that no
    evidence exists. Inspect attempted_queries and make at most one clearer
    patient-specific query; endpoint and common alias fallbacks stay internal.
    """
    return oncokb_query_skill(gene=gene, alteration=alteration, tumor_type=tumor_type)


_agent_drug_interaction.__name__ = drug_interaction_skill.__name__
_agent_perioperative_safety.__name__ = perioperative_safety_skill.__name__
_agent_oncokb_query.__name__ = oncokb_query_skill.__name__

# Guideline retrieval scope bindings — closed over at registration time.
#
# Earlier V9 builds hard-filtered corpora by tumour_context per SA. That was
# too brittle: new guideline files required code edits, and the tool was making
# clinical relevance decisions that should be left to the specialist prompt.
# The current evidence ACI exposes all catalogued/auto-discovered local
# guideline corpora to clinical SAs. Skill SOPs still define each SA's lane, but
# Python no longer blocks a clinically reasonable cross-guideline lookup.
_ALL_GUIDELINE_SCOPE: Dict[str, bool] = {"*": True}
_PRIMARY_ONCOLOGY_SCOPE: Dict[str, bool] = dict(_ALL_GUIDELINE_SCOPE)
_MOLECULAR_SCOPE: Dict[str, bool] = dict(_ALL_GUIDELINE_SCOPE)
_RADIATION_SCOPE: Dict[str, bool] = dict(_ALL_GUIDELINE_SCOPE)
_NEUROSURGERY_SCOPE: Dict[str, bool] = dict(_ALL_GUIDELINE_SCOPE)
_AUDITOR_SCOPE: Dict[str, bool] = dict(_ALL_GUIDELINE_SCOPE)

# Pre-built bound tools, one set per SA. The factories close over visibility,
# so the LLM never sees a filesystem path argument. These are narrow,
# audit-friendly equivalents of `ls`, `grep`, and `sed -n` over the guideline
# corpus.
def _make_evidence_tools(scope: Dict[str, bool], sa_name: str) -> List[Any]:
    return [
        lc_tool(dedup(make_list_evidence_corpora_tool(scope, sa_name=sa_name))),
        lc_tool(dedup(make_search_evidence_tool(scope, sa_name=sa_name))),
        lc_tool(dedup(make_fetch_evidence_passage_tool(scope, sa_name=sa_name))),
        lc_tool(bind_page_scope(read_evidence_page,scope)),
        lc_tool(response_format='content_and_artifact')(bind_page_scope(view_evidence_page,scope)),
    ]


_PRIMARY_ONCOLOGY_TOOLS = _make_evidence_tools(
    _PRIMARY_ONCOLOGY_SCOPE, "primary-oncology-specialist")
_MOLECULAR_GUIDELINE_TOOLS = _make_evidence_tools(
    _MOLECULAR_SCOPE, "molecular-pathology-specialist")
_RADIATION_TOOLS = _make_evidence_tools(
    _RADIATION_SCOPE, "radiation-oncology-specialist")
_RADIATION_PUBMED_TOOLS = [
    lc_tool(dedup(pubmed_search_skill)),
]
_NEUROSURGERY_TOOLS = _make_evidence_tools(
    _NEUROSURGERY_SCOPE, "neurosurgery-specialist")
_NEUROSURGERY_SAFETY_TOOLS = [
    lc_tool(dedup(_agent_perioperative_safety)),
    lc_tool(dedup(_agent_drug_interaction)),
]
_AUDITOR_TOOLS = _make_evidence_tools(
    _AUDITOR_SCOPE, "evidence-auditor")
_MOLECULAR_EVIDENCE_TOOLS = [
    *_MOLECULAR_GUIDELINE_TOOLS,
    lc_tool(dedup(normalize_drug_name_skill)),
    lc_tool(dedup(_agent_oncokb_query)),
    lc_tool(dedup(drug_label_lookup_skill)),
    lc_tool(dedup(clinical_trials_search_skill)),
    lc_tool(dedup(pubmed_fetch_pmids_skill)),
    lc_tool(dedup(pubmed_search_skill)),
]
_SYSTEMIC_ONCOLOGY_TOOLS = [
    *_PRIMARY_ONCOLOGY_TOOLS,
    lc_tool(dedup(normalize_drug_name_skill)),
    lc_tool(dedup(_agent_oncokb_query)),
    lc_tool(dedup(cns_drug_db_skill)),
    lc_tool(dedup(drug_label_lookup_skill)),
    lc_tool(dedup(clinical_trials_search_skill)),
    lc_tool(dedup(pubmed_fetch_pmids_skill)),
    lc_tool(dedup(pubmed_search_skill)),
]
from core.evidence_policy import current_context, bind_evidence_tool, make_evidence_middleware, temporal_context
from schemas.v6_expert_schemas import PrimaryOncologyOutputV2
from schemas.v6_expert_schemas import OncologyPharmacyOutput, ClinicalAuditorOutput
from core.evidence_receipts import list_run_receipts, scoped_receipt_reader
from skills_sa.oncology_pharmacy_sa.scripts.review_contract import pharmacy_label_lookup

_PHARMACY_TOOLS = [
    *_make_evidence_tools(_ALL_GUIDELINE_SCOPE, "oncology-pharmacy-specialist"),
    lc_tool(dedup(normalize_drug_name_skill)), lc_tool(dedup(pharmacy_label_lookup)),
    lc_tool(dedup(_agent_drug_interaction)), lc_tool(dedup(_agent_perioperative_safety)),
    lc_tool(dedup(pubmed_search_skill)), lc_tool(dedup(pubmed_fetch_pmids_skill)),
    lc_tool(dedup(cns_drug_db_skill)),
]

from schemas.v6_expert_schemas import (
    ImagingOutput,
    PrimaryOncologyOutput,
    NeurosurgeryOutput,
    RadiationOutput,
    MolecularOutput,
    AuditorOutput,
    specialist_output_draft_schema,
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
    if name in {
            "imaging-specialist", "primary-oncology-specialist",
            "neurosurgery-specialist", "radiation-oncology-specialist",
            "molecular-pathology-specialist"}:
        response_schema = specialist_output_draft_schema(response_schema)
    config: Dict[str, Any] = {
        "name": name,
        "description": description,
        "system_prompt": system_prompt,
        "response_format": make_tool_strategy(response_schema),
        "skills": [skills_path],
        # SQLite traces and execution receipts preserve auditability without
        # dumping every clinical/tool payload into the console log by default.
        "debug": os.environ.get("TIANTAN_SA_DEBUG", "0") == "1",
    }

    # Unified retrieval skill: one tool, per-SA scope. SA model generates a
    # tool_call(query, corpus_id, max_results); the bound tool gives the agent
    # an LM-friendly list/search/fetch interface with deterministic line-range
    # provenance. The five legacy guideline tools (search_nccn,
    # extract_nccn_section, list_nccn_sections, search_guideline,
    # list_guidelines) are retired.
    if needs_nccn:
        if name == "primary-oncology-specialist":
            config["tools"] = _SYSTEMIC_ONCOLOGY_TOOLS
        elif name == "radiation-oncology-specialist":
            config["tools"] = [*_RADIATION_TOOLS, *_RADIATION_PUBMED_TOOLS]
        elif name == "neurosurgery-specialist":
            config["tools"] = [*_NEUROSURGERY_TOOLS, *_NEUROSURGERY_SAFETY_TOOLS]
        else:
            # Auditor handled separately via post-registration override below.
            config["tools"] = _AUDITOR_TOOLS

    # FilesystemBackend: only for SAs that need direct file access (PDF inspection).
    # Do NOT attach to SAs that have Python tool wrappers — the model will call
    # edit_file/glob instead of the registered Python tools.
    if needs_filesystem:
        backend = _make_filesystem_backend(skills_path)
        if backend is not None:
            config["backend"] = backend
            config["skills"] = ["/skills/"]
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
                "and CNS drug penetrance. MUST call list_evidence_corpora(), choose "
                "the relevant guideline corpus_id, then call search_evidence(query, "
                "corpus_id, max_results). MUST output PrimaryOncologyOutput JSON."
            ),
            _load_skill_md_prompt("primary_oncology_sa"),
            PrimaryOncologyOutput,
            "primary-oncology",
            True,    # bound guideline ACI tools
            False,   # Python guideline tools only — FilesystemBackend would expose edit_file
        ),
        (
            "neurosurgery-specialist",
            (
                "Neurosurgery specialist. Evaluates surgical indication and risk. "
                "MUST call list_evidence_corpora(), choose a CNS guideline/review "
                "corpus_id, then call search_evidence(query, corpus_id, max_results) "
                "for surgical indication thresholds. "
                "MUST call perioperative_safety_skill for every medication. "
                "MUST output NeurosurgeryOutput JSON."
            ),
            _load_skill_md_prompt("neurosurgery_sa"),
            NeurosurgeryOutput,
            "neurosurgery",
            True,    # bound guideline ACI tools
            False,   # Python NCCN tools only
        ),
        (
            "radiation-oncology-specialist",
            (
                "Radiation oncology specialist. SRS vs WBRT decision maker. "
                "MUST call list_evidence_corpora(), choose a CNS guideline/review "
                "corpus_id, then call search_evidence(query, corpus_id, max_results) "
                "before specifying any Gy value. "
                "MUST output RadiationOutput JSON."
            ),
            _load_skill_md_prompt("radiation_sa"),
            RadiationOutput,
            "radiation-oncology",
            True,    # bound guideline ACI tools for dose tables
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
                "results to spot-check. Returns per-claim judgments; Python computes EGR/SCR."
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
    SA_CONFIGS['imaging-specialist']['tools'] = [*SA_CONFIGS['imaging-specialist'].get('tools',[]), *_make_evidence_tools(_ALL_GUIDELINE_SCOPE,'imaging-specialist')]
    SA_CONFIGS["oncology-pharmacy-specialist"] = _build_sa_config(
        "oncology-pharmacy-specialist", "Independently review latest clinical options for medication reconciliation, implementation conditions, support and monitoring; never replace tumor strategy or final audit.",
        _load_skill_md_prompt("oncology_pharmacy_sa"), OncologyPharmacyOutput, "oncology-pharmacy")
    SA_CONFIGS["oncology-pharmacy-specialist"]["tools"] = _PHARMACY_TOOLS
    # The full prompt is loaded above. No host skill directory is needed.
    SA_CONFIGS["oncology-pharmacy-specialist"].pop("skills", None)


_register_all()


def get_sa_config(agent_name: str, *, resolve_model: bool = False) -> Dict[str, Any]:
    """Return a copy of the SA config for the given agent name.

    Set resolve_model=True when executing; inspection needs no credentials.
    Raises KeyError if the agent is not registered.
    """
    if agent_name not in SA_CONFIGS:
        raise KeyError(
            f"Unknown SA '{agent_name}'. Registered: {sorted(SA_CONFIGS.keys())}"
        )
    config = dict(SA_CONFIGS[agent_name])
    config["debug"] = os.environ.get("TIANTAN_SA_DEBUG", "0") == "1"
    # Resolve credentials only when executing an SA. Schema inspection and
    # offline replay must remain available without a model API key.
    if resolve_model:
        config["model"] = get_subagent_client_langchain()
    context = current_context()
    if agent_name == "evidence-auditor":
        safety_path = os.path.join(os.path.dirname(__file__), "..", "skills", "safety_invariants_audit_skill", "SKILL.md")
        with open(safety_path, encoding="utf-8") as safety_file:
            config["system_prompt"] += (
                "\n=== Registered safety_invariants_audit_skill (provided by runtime) ===\n"
                + safety_file.read()
                + "\n=== End registered safety skill ===\n"
                "Use the complete rules above; no read_file or host filesystem access is needed."
            )
    if context.get("pharmacy_review_v1"):
        if agent_name == "evidence-auditor":
            config["response_format"] = make_tool_strategy(ClinicalAuditorOutput)
        config["system_prompt"] += (
            "\nExecution receipts are authoritative. Copy the tool-returned evidence_handle "
            "to each external CitedClaim. Read existing run receipts with fetch_evidence_receipt "
            "and continuation_offset; do not invent receipt IDs or self-verify execution. "
            "Exact read windows are cached. After the first window, use only the disclosed next_read; "
            "overlapping offsets return non_contiguous_receipt_read. The evidence workset preserves "
            "actual citation handles, so do not reread a window just to assemble a citation. "
            "Submitted coverage is not independent validation. Clinical audit is separate."
        )
    if context.get("pharmacy_review_v1") or context.get("_receipt_store") is not None:
        config["tools"] = [
            *config.get("tools", []), lc_tool(dedup(scoped_receipt_reader)),
        ]
    if context.get("evidence_handoff_version") or context.get("_receipt_store") is not None:
        config["tools"] = [*config.get("tools", []), lc_tool(list_run_receipts)]
    if context.get("systemic_contract_v2") and agent_name == "primary-oncology-specialist":
        config["response_format"] = make_tool_strategy(
            specialist_output_draft_schema(PrimaryOncologyOutputV2))
        config["system_prompt"] = _load_skill_md_prompt("primary_oncology_sa/v2")
        config["description"] = "Evaluate complete systemic regimens, prior failures, conditional options, implementation safety and reassessment with auditable evidence."
        if context.get("pharmacy_review_v1"):
            config["system_prompt"] += (
                "\nAn independent oncology-pharmacy SA will review your latest options after all clinical SAs. "
                "You remain responsible for disease strategy, prior failures and comparative benefit. "
                "Provide complete candidate options, record facts and evidence; implementation conditions "
                "are proposals pending pharmacy review, not an independent pharmacy clearance. "
                "Preserve the exact execution-returned evidence_handle on every external claim."
            )
    if context or context.get("_receipt_store") is not None:
        from langchain_core.tools import StructuredTool
        tools = []
        for tool in config.get("tools", []):
            func = getattr(tool, "func", None)
            if func is not None:
                original = getattr(func, "_dedup_original", None)
                bound = bind_evidence_tool(original or func, context)
                if original is not None:
                    bound = dedup(bound, name=tool.name)
                tools.append(StructuredTool.from_function(
                    func=bound, name=tool.name,
                    description=tool.description, args_schema=tool.args_schema,
                    response_format=getattr(tool,'response_format','content')))
            else:
                raise ValueError(f"Tool {getattr(tool, 'name', '?')} has no policy-bindable executor")
        config["tools"] = tools
        if context.get("evidence_policy", "standard") != "standard" or agent_name != "imaging-specialist":
            if context.get("evidence_policy", "standard") != "standard":
                config.pop("backend", None)
                config.pop("skills", None)
            config["middleware"] = [make_evidence_middleware(context, {t.name for t in tools})]
        config["system_prompt"] += "\nRun evidence context (authoritative tool enforcement): " + json.dumps(
            {key: context.get(key) for key in ("evidence_policy", "clinical_as_of", "knowledge_cutoff", "allowed_manifest_ids")},
            ensure_ascii=False)
    if context.get("systemic_contract_v2") and agent_name == "primary-oncology-specialist":
        config["system_prompt"] += (
            "\nV2 ENABLED: output PrimaryOncologyOutputV2, payload_version=2.0.0. "
            "Complete systemic_assessment (assessment_version=1.0.0), all seven coverage slots and "
            "cns_exposure_assessment. Unknown exposure requires null category, NEVER none. "
            "Legacy cns_penetrance_level must be null. Every conditional/unresolved slot needs an actionable decision_gap. "
            "Use actual patient dates, never claim historical CBC is current. "
            "Use stable claim_id values and exact evidence_handle values; Python restores source_provenance."
        )
    config["system_prompt"] += "\n" + temporal_context(context)
    return config
