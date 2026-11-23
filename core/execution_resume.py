"""Narrow checkpoint admission for reviewed execution-only repairs.

This module never supplies clinical content or loosens a clinical contract. The
saved fingerprint remains in state for synthesis and provenance.
"""
from pathlib import Path
import hashlib
import subprocess


# These files may be refreshed only by an explicitly reviewed, committed
# execution-only repair. Schema, prompts, evidence and all other clinical source
# hashes must still exactly match the checkpoint. revision_tracking.py contains
# mechanical task identities and acceptance checks, not clinical verdicts: an
# independent reviewer remains the sole authority for clinical closure. Its
# exact old/new bytes are still reviewed and pinned below; this is not a general
# exemption for every module that participates in the evidence fingerprint.
EXECUTION_ONLY_RESUME_SOURCES = frozenset({
    "core/v9_orchestrator_graph.py",
    "core/revision_tracking.py",
    "core/revision_review.py",
    "core/evidence_receipts.py",
    "core/run_artifacts.py",
    "core/clinical_sa_middleware.py",
    "core/schema_repair.py", "core/schema_recovery.py",
    "core/audit_reuse.py", "core/harness_observability.py",
    "core/sa_configs.py",
    "utils/llm_factory.py",
})


def execution_compatible_resume_context(existing: dict, requested: dict,
                                       repair_commit: str | None) -> dict | None:
    """Return a compatible run context, preserving the saved source fingerprint.

    An uncommitted worktree is never an allowed resume repair. Both current
    execution source files must match the same reviewed commit exactly.
    """
    existing = dict(existing or {})
    requested = dict(requested or {})
    requested_result = dict(requested)
    for context in (existing, requested):
        if context.get("pharmacy_review_v1"):
            context.setdefault("pharmacy_execution_mode", "legacy")
    if existing == requested:
        return requested_result
    if not repair_commit:
        return None
    existing_hashes = existing.pop("source_hashes", None)
    requested_hashes = requested.pop("source_hashes", None)
    # Older checkpoints explicitly persisted null temporal dates. Current CLI
    # validation omits these absent optional values; this representation-only
    # normalization must not be mistaken for selecting a clinical date.
    for context in (existing, requested):
        for optional_date in ("clinical_as_of", "knowledge_cutoff"):
            if context.get(optional_date) is None:
                context.pop(optional_date, None)
    if existing != requested or not isinstance(existing_hashes, dict) or not isinstance(requested_hashes, dict):
        return None
    # Every pinned source is checked, so adding or removing a file is a contract
    # change, not merely a change to the allowlisted execution modules.
    changed = {name for name in set(existing_hashes) | set(requested_hashes)
               if existing_hashes.get(name) != requested_hashes.get(name)}
    if not changed or not changed <= EXECUTION_ONLY_RESUME_SOURCES:
        return None
    try:
        root = Path(__file__).resolve().parents[1]
        # Even an unchanged allowlisted file must match the reviewed commit;
        # otherwise an uncommitted transport edit could ride along with a
        # graph-only repair. Do not require both files to have changed.
        reviewed_hashes = {
            name: hashlib.sha256(subprocess.run(
                ["git", "show", f"{repair_commit}:{name}"], cwd=root,
                check=True, capture_output=True).stdout).hexdigest()
            for name in EXECUTION_ONLY_RESUME_SOURCES & requested_hashes.keys()
        }
    except (OSError, ValueError, subprocess.CalledProcessError):
        return None
    if any(requested_hashes.get(name) != digest
           for name, digest in reviewed_hashes.items()):
        return None
    # Do not persist the override into clinical synthesis/provenance; this is
    # only a runtime admission decision for the existing saved state.
    return {**requested_result, "source_hashes": existing_hashes}
