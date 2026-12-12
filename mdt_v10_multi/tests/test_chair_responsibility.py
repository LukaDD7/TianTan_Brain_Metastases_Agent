"""Production Chair request and evidence boundary."""
from mdt_v10_multi.budget import MultiConfig, StageBoyue
from mdt_v10_multi.chair_schema import ChairSynthesis
from mdt_v10_multi.contract import RequestContract
from mdt_v10_multi.interface import LocalReferences


def test_actual_chair_tool_parameters_bound_overview_sources_and_exclude_action_execution_fields():
    payload = {'patient_spans': [{'id': 'P0001'}], 'evidence': [{'id': 'E0001'}],
               'independent_judgments': [{'judgment_key': 'J001'}]}
    provider = StageBoyue(MultiConfig(), api_key='fixture')
    provider.execution_id = 'fixed'
    provider.stage = 'orchestrator'
    contract = RequestContract('orchestrator', ChairSynthesis, LocalReferences(), payload)
    body = provider._body(contract.schema, 'Synthetic Chair request')
    schema = body['tools'][0]['function']['parameters']
    overview = schema['$defs']['OverallAssessment']['properties']
    assert overview['p_refs']['items']['$ref'] == '#/$defs/PatientSource'
    assert overview['e_refs']['items']['$ref'] == '#/$defs/ExternalSource'
    assert schema['$defs']['PatientSource']['const'] == 'P0001'
    assert schema['$defs']['ExternalSource']['const'] == 'E0001'
    assert {'p_refs', 'e_refs'} <= schema['$defs']['ChairAction']['properties'].keys()
    properties = set()
    stack = [schema]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            properties.update(node.get('properties', {}))
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    assert not properties & {
        'coordination', 'coordination_evidence', 'depends_on', 'basis_refs', 'pharmacy_conditions', 'pharmacy_change',
        'pharmacy_risk', 'pharmacy_match', 'pharmacy_review_status', 'parameters', 'action_id',
    }
    assert {'statement', 'judgment_key', 'action_key', 'dependency', 'after', 'condition', 'procedure', 'components'} <= properties
