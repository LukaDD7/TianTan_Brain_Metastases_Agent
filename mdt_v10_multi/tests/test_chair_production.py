import json

from mdt_v10_multi.chair_schema import ChairSynthesis
from mdt_v10_multi.pipeline import run_mdt
from test_execution import PATIENT, ScriptedProvider, config, read


class SemanticChairProvider(ScriptedProvider):
    def reply(self, stage, context):
        if stage == 'imaging':
            result = super().reply(stage, context)
            result['patient_findings'] = [self.fact()]
            return result
        if stage != 'orchestrator':
            return super().reply(stage, context)
        judgments = context['independent_judgments']
        basis = judgments[0]['source_ref']
        return {
            'overall_assessment': {'statement': None, 'basis_refs': [basis]},
            'specialist_dispositions': [
                {'judgment_key': row['judgment_key'], 'disposition': 'adopt',
                 'rationale': f"Adopt the completed {row['role']} synthetic judgment."}
                for row in judgments
            ],
            'actions': [{
                'action_key': 'review',
                'action': 'Review the synthetic source record',
                'rationale': 'The completed synthetic judgment supports source review',
                'kind': 'testing', 'intent': 'consider', 'priority': 'preferred',
                'basis_refs': [basis],
            }],
            'unresolved_issues': [],
            'no_action_reason': None,
        }


def test_semantic_chair_is_default_and_preserves_audit_and_readiness(tmp_path):
    provider = SemanticChairProvider()
    result = run_mdt(PATIENT, config(chair_interface='semantic'), output_root=tmp_path, provider=provider)

    stage, instruction, context, schema = next(row for row in provider.requests if row[0] == 'orchestrator')
    assert schema is not ChairSynthesis
    assert set(schema.model_fields) == set(ChairSynthesis.model_fields)
    assert context['independent_judgments']
    assert 'p_refs' not in instruction and 'e_refs' not in instruction and 'current_status' not in instruction
    timeline = read(result, 'roles/orchestrator/output.json')['timeline']
    assert timeline[0]['observation_date'] == '2026-01-03'
    assert timeline[0]['date_precision'] == 'day'
    assert result.report.last_observation_date == '2026-01-03'
    recovery = read(result, 'roles/orchestrator/recovery.json')
    assert recovery['action_bindings'] == {'review': 'A1'}
    assert recovery['provenance']['actions/0'] == 'unresolved'
    assert read(result, 'chair_handoff_audit.json')['retention_invariants']['passed']
    assert read(result, 'drafts/initial_review.json')['draft_sha256'] == result.report.selected_draft_sha256
    assert result.report.decision is not None and not result.report.clinical_approval


def test_unprojected_and_projected_semantic_conditions_share_prompt_and_schema(tmp_path):
    runs = []
    for projected in (False, True):
        provider = SemanticChairProvider()
        result = run_mdt(PATIENT, config(chair_interface='semantic', chair_projection=projected),
                         output_root=tmp_path / str(projected), provider=provider)
        request = next(row for row in provider.requests if row[0] == 'orchestrator')
        runs.append((request, read(result, 'roles/orchestrator/output.json')))
    (first, first_output), (second, second_output) = runs
    assert first[1] == second[1]
    assert first[3].model_json_schema() == second[3].model_json_schema()
    assert first_output == second_output
    assert first[2]['independent_judgments'] == second[2]['independent_judgments']


def test_legacy_condition_keeps_original_prompt_and_schema(tmp_path):
    provider = ScriptedProvider()
    result = run_mdt(PATIENT, config(chair_interface='legacy'), output_root=tmp_path, provider=provider)
    stage, instruction, context, schema = next(row for row in provider.requests if row[0] == 'orchestrator')
    assert 'current_status' in schema.model_fields
    assert 'independent_judgments' not in context
    assert 'current_status' in instruction
    assert read(result, 'roles/orchestrator/output.json')['current_status']
