from __future__ import annotations

import argparse
import json
from pathlib import Path

from jsonschema import Draft202012Validator

from mdt_v10_multi.chair_assembly import assemble_chair_draft, dependency_isolation_closure
from mdt_v10_multi.chair_schema import ChairSynthesis
from mdt_v10_multi.projection import project_chair_context
from mdt_v10_multi.semantic import validate_semantics
from mdt_v10_multi.safety import validate_draft_structure
from mdt_v10_multi.validation import validate_refs

RUNS = {
    'B1': '20261203T201954_8364f6b53a1e',
    'D1': '20261203T202039_29019e6fffcb',
    'D2': '20261203T202339_0166d5cfda1a',
    'B2': '20261203T202916_1b4b39de347b',
}
ROOT = Path('workspace/traces/v10_1_chair_semantic_reliability_20261204/frozen_9cf6cd0/controlled_experiment')


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    context = json.loads((ROOT / 'revised_context.json').read_text())
    old_schema = json.loads((ROOT / 'revised_schema.json').read_text())
    projection = project_chair_context(context)
    projected = projection['context']
    write(args.out / 'input_projection.json', projected)
    write(args.out / 'retention_matrix.json', projection['retention_ledger'])

    report = {'experiment_type': 'OFFLINE_REPLAY_NOT_PROVIDER', 'R0': {}, 'R1': {}, 'R2': {}, 'R3': {}, 'R4': {}}
    for label, invocation in RUNS.items():
        output = json.loads((ROOT / 'invocations' / invocation / 'provider_outputs.json').read_text())[0]
        arguments = json.loads(output['wire_arguments'])
        errors = list(Draft202012Validator(old_schema).iter_errors(arguments))
        semantic = validate_semantics(arguments, schema=old_schema)
        report['R0'][label] = {
            'schema_errors': len(errors),
            'required_errors': sum(error.validator == 'required' for error in errors),
            'semantic_status': semantic['status'],
            'semantic_findings': semantic['findings'],
            'original_preserved': True,
        }
        report['R2'][label] = semantic
        report['R1'][label] = {
            'status': 'UNMAPPABLE_WITHOUT_CLINICAL_REGENERATION' if errors else 'STRUCTURALLY_MAPPABLE',
            'reason': 'Missing judgment, disposition, action, or coordination semantics cannot be recovered from P/E references.',
            'new_provider_call_claimed': False,
        }

    primary = next(row for row in projected['upstream_opinions'] if row['role'] == 'primary_oncology')
    original_primary = next(row for row in context['upstream_opinions'] if row['role'] == 'primary_oncology')
    report['R3'] = {
        'original_characters': len(json.dumps(context, ensure_ascii=False, separators=(',', ':'))),
        'projected_characters': len(json.dumps(projected, ensure_ascii=False, separators=(',', ':'))),
        'episodes_before': len(original_primary['opinion']['specialty_details']['episodes']),
        'episodes_after': len(primary['opinion']['specialty_details']['episodes']),
        'retention_passed': projection['retention_invariants']['passed'],
        'judgments': projected['independent_judgments'],
        'missing_opinions': projected['missing_opinions'],
    }

    constructed = {
        'overall_assessment': {
            'statement': '构造校正：当前综合仅用于离线 Binding 验证，保留照射关系未定和手功能偏好。',
            'basis_refs': ['S008'],
        },
        'specialist_dispositions': [
            {'judgment_key': row['judgment_key'], 'disposition': 'conditional',
             'rationale': '构造校正：仅在来源和执行前提经独立核对后采用该判断。'}
            for row in projected['independent_judgments']
        ],
        'actions': [{
            'action_key': 'review', 'action': '构造校正：复阅既往照射野图与当前影像',
            'rationale': '构造校正：明确解剖对应关系后再比较后续路径。',
            'kind': 'testing', 'intent': 'conditional', 'priority': 'preferred', 'basis_refs': ['S056'],
            'depends_on': [], 'prerequisites': ['取得既往照射野图'], 'risks': [], 'alternatives': [],
        }],
        'unresolved_issues': [{
            'missing_information': '既往照射野图和剂量分次', 'why_it_matters': '决定既往区域对应关系',
            'how_to_obtain': '调取原始放疗记录', 'responsible_specialty': '放疗',
            'decision_branch': '资料齐备后再评估局部方案', 'action_keys': ['review'],
        }],
        'no_action_reason': None,
    }
    synthesis = ChairSynthesis.model_validate(constructed)
    assembled = assemble_chair_draft(synthesis, projected)
    validate_draft_structure(assembled.draft)
    validate_refs(assembled.draft.model_dump(mode='json'),
                  {row['id'] for row in projected['patient_spans']},
                  {row['id'] for row in projected['evidence']})
    report['R4'] = {
        'input_status': 'CONSTRUCTED_CORRECTION_NOT_HISTORICAL_MODEL_OUTPUT',
        'pydantic_assembly': 'PASS',
        'structure_validation': 'PASS',
        'source_validation': 'PASS',
        'action_mapping': assembled.action_mapping,
        'provenance': assembled.provenance,
        'semantic': validate_semantics(synthesis, schema=ChairSynthesis.model_json_schema()),
        'dependency_isolation_closure': sorted(dependency_isolation_closure(synthesis.actions, ['review'])),
        'auditor_input': 'canonical MDTDraft with unresolved provenance; no automatic confirmation',
        'final_readiness': 'NOT_RUN_PROVISIONAL_MISSING_SPECIALTIES',
    }
    report['new_schema'] = {
        'top_level_fields': list(ChairSynthesis.model_fields),
        'provider_schema': ChairSynthesis.model_json_schema(),
        'contains_p_refs': 'p_refs' in json.dumps(ChairSynthesis.model_json_schema()),
        'contains_e_refs': 'e_refs' in json.dumps(ChairSynthesis.model_json_schema()),
    }
    write(args.out / 'offline_r0_r4.json', report)
    print(json.dumps({key: value if key in {'R3', 'R4'} else None for key, value in report.items()},
                     ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
