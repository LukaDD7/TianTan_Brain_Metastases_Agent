from __future__ import annotations

from mdt_v10_multi.memory.cohort import CohortCase, CohortManifest, sealed, verify_seal
from mdt_v10_multi.memory.evolution import apply_consolidation
from mdt_v10_multi.memory.schema import AuditMemoryEntry
from mdt_v10_multi.models import AuditFinding, BM_CLINICAL_SAFETY_DOMAINS


def _sample_finding(**overrides):
    base = dict(
        severity='major',
        category='clinical_safety',
        target='actions/0',
        description='未核查既往全脑放疗累计剂量即建议同部位再程立体定向放疗。',
        p_refs=['P0001'],
        e_refs=['E0001'],
        required_change='补核既往放疗剂量史并评估脑干危及器官限量后再决定再程放疗。',
        repairable_with_current_sources=True,
    )
    base.update(overrides)
    return AuditFinding(**base)


def test_audit_finding_safety_domain_default_and_explicit():
    default_f = _sample_finding()
    assert default_f.clinical_safety_domain == 'general_integrity'
    for domain in BM_CLINICAL_SAFETY_DOMAINS:
        tagged = _sample_finding(clinical_safety_domain=domain)
        assert tagged.clinical_safety_domain == domain


def test_consolidation_aggregates_clinical_safety_domains():
    f1 = _sample_finding(clinical_safety_domain='reirradiation_dosimetry')
    f2 = _sample_finding(clinical_safety_domain='cross_modality_toxicity')
    clusters = {
        ('radiation', 'clinical_safety'): [
            {'finding': f1.model_dump(mode='json'), 'run_hash': 'a' * 64},
            {'finding': f2.model_dump(mode='json'), 'run_hash': 'b' * 64},
        ]
    }
    raw = [{
        'target_role': 'radiation',
        'audit_error_category': 'clinical_safety',
        'candidate': {
            'trigger_pattern': {'clinical_tags': ['prior_cns_radiation'], 'keywords_any': ['放疗'], 'min_tag_matches': 1},
            'check_directive': '核查本例原始病历既往颅脑放疗时间、靶区及累计剂量，确认再程放疗前是否已评估危及器官限量与放射性坏死风险。',
            'evidence_requirement': '检索并核验权威放疗指南中关于脑转移再程放疗危及器官剂量约束及联合全身治疗毒性间隔的原文依据。',
        },
    }]
    entries, added, merged, rejected = apply_consolidation(raw, clusters, [])
    assert not rejected
    assert len(entries) == 1 and len(added) == 1 and not merged
    assert isinstance(entries[0], AuditMemoryEntry)
    assert entries[0].clinical_safety_domains == ['cross_modality_toxicity', 'reirradiation_dosimetry']


def test_cohort_manifest_supports_test_temporal_split():
    cases = [
        CohortCase(
            case_id=f'CASE-{i}',
            source=f'CASE-{i}.txt',
            input_sha256=f'{i:064x}',
            patient_sha256=f'{i + 100:064x}',
            primary_cancer='lung',
            complexity='high',
            split=split,
        )
        for i, split in enumerate(('DEV_EVOLUTION', 'VAL_GATE', 'TEST_HELD_OUT', 'TEST_TEMPORAL'), 1)
    ]
    manifest = sealed(CohortManifest, 'manifest_sha256', seed=42, cases=cases)
    verify_seal(manifest, 'manifest_sha256')
    assert len(manifest.select('TEST_TEMPORAL')) == 1
