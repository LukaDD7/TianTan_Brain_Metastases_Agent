"""Minimal wire-versus-runtime counterexamples found in the stability audit."""
import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from mdt_v10.llm import OutputValidationError
from mdt_v10_multi.budget import MultiConfig, StageBoyue
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import AuditorOutput, ChairDraft, MDTDraft, OncologyAssessment
from mdt_v10_multi.recovery import CandidateRecovery, LocalError


def payload():
    return {'patient_spans': [{'id': 'P0001'}], 'evidence': [{'id': 'E0001'}]}


def test_assessment_wire_schema_requires_structured_p_or_e_source():
    rec = CandidateRecovery('orchestrator', ChairDraft, LocalReferences(), payload())
    schema = rec.contract.schema.model_json_schema()
    validator = Draft202012Validator(schema)
    def candidate(status):
        return {'current_status': [status], 'actions': [], 'no_action_reason': 'Synthetic no-action reason'}
    assert validator.is_valid(candidate({'statement': 'Synthetic', 'p_refs': ['P0001']}))
    assert not validator.is_valid(candidate({'statement': 'Synthetic', 'e_refs': ['E0001']}))
    assert not validator.is_valid(candidate({'statement': 'Synthetic', 'p_refs': [], 'e_refs': []}))
    assert not validator.is_valid(candidate({'statement': 'Synthetic'}))


def oncology_boundary(evidence=()):
    return CandidateRecovery('primary_oncology', OncologyAssessment, LocalReferences(), {
        'patient_spans': [
            {'id': 'P0001', 'text': 'FixtureA plus FixtureB started as the protocol regimen.'},
            {'id': 'P0002', 'text': 'Local irradiation was performed. FixtureC was used separately.'},
            {'id': 'P0003', 'text': 'Chest lesion smaller on interval imaging.'},
            {'id': 'P0004', 'text': 'FixtureA and FixtureC were given in separate courses.'},
            {'id': 'P0005', 'text': '未记录用药成分。'},
            {'id': 'P0006', 'text': 'FixtureA was stopped, and FixtureC was administered plus supportive therapy.'},
            {'id': 'P0007', 'text': 'FixtureA was discussed and was never used.'},
            {'id': 'P0008', 'text': '试验甲片（FixtureA，口服片剂）联合试验乙片（FixtureB）启动。'},
            {'id': 'P0009', 'text': 'FixtureA plus FixtureB was not administered.'},
            {'id': 'P0010', 'text': 'FixtureA plus FixtureB was planned but deferred.'},
            {'id': 'P0011', 'text': 'FixtureA was not yet administered.'},
        ],
        'evidence': [{'id': ref} for ref in evidence],
    })


def oncology_answer(*episodes):
    return {'applicability': 'applicable', 'specialty_details': {'episodes': list(episodes)}}


def provider_parameters(recovery):
    provider = StageBoyue(MultiConfig(), api_key='offline-test')
    provider.stage = recovery.stage
    return provider._body(recovery.contract.schema, 'Fixture')['tools'][0]['function']['parameters']


def test_treatment_episode_wire_is_flat_and_each_level_owns_its_source():
    rec = oncology_boundary()
    schema = provider_parameters(rec)
    episode = schema['$defs']['TreatmentEpisode']
    assert 'anyOf' not in episode and 'oneOf' not in episode
    assert episode['required'] == ['p_refs']
    assert next(iter(episode['properties'])) == 'p_refs'
    assert set(episode['properties']) == {'p_refs', 'components', 'responses', 'treatment_line',
                                         'administration_dates_as_reported', 'stop_reason'}
    assert episode['properties']['components']['items']['$ref'] == '#/$defs/EpisodeComponent'
    assert 'as written in the cited record' in schema['$defs']['EpisodeComponent']['properties']['name']['description']
    assert 'English generic ingredient' in schema['$defs']['DrugComponent']['properties']['name']['description']
    validator = Draft202012Validator(schema)
    item = {'components': [{'name': 'FixtureA'}, {'name': 'FixtureB'}], 'p_refs': ['P0001']}
    response = {'statement': 'Chest lesion smaller on interval imaging.', 'p_refs': ['P0003']}
    for bad in ({'components': item['components']}, {**item, 'p_refs': []},
                {**item, 'responses': [{'statement': response['statement']}]},
                {**item, 'responses': [{**response, 'p_refs': []}]}):
        raw = oncology_answer(bad)
        assert not validator.is_valid(raw)
        with pytest.raises(OutputValidationError, match='required source is missing'):
            rec.submit(raw, last=True)
        assert rec.submitted == raw and rec.accepted_input is None and rec.repair is None
    raw = oncology_answer(item | {'responses': [response]})
    assert validator.is_valid(raw)
    [accepted] = rec.submit(raw).specialty_details.episodes
    assert accepted.p_refs == ['P0001'] and accepted.responses[0].p_refs == ['P0003']


@pytest.mark.parametrize(('names', 'refs'), [
    (['FixtureA', 'FixtureC'], ['P0001', 'P0002']),
    (['FixtureA', 'FixtureC'], ['P0004']),
    (['FixtureA', 'FixtureC'], ['P0006']),
    (['FixtureA'], ['P0007']),
    (['FixtureA', 'FixtureB'], ['P0009']),
    (['FixtureA', 'FixtureB'], ['P0010']),
    (['FixtureA'], ['P0011']),
    (['FixtureA', 'Local irradiation'], ['P0001', 'P0002']),
    (['FixtureA'], ['P0002']),
    (['未记录'], ['P0005']),
])
def test_unbound_or_unrelated_episode_requires_its_own_correction(names, refs):
    rec = oncology_boundary()
    good = {'components': [{'name': 'FixtureC'}], 'p_refs': ['P0002']}
    bad = {'components': [{'name': name} for name in names], 'p_refs': refs}
    raw = oncology_answer(good, bad)
    assert Draft202012Validator(provider_parameters(rec)).is_valid(raw)
    with pytest.raises(LocalError):
        rec.submit(raw)
    [problem] = rec.repair.issues
    assert problem.path == ('specialty_details', 'episodes', 1)
    assert rec.submitted == raw and rec.accepted_input is None and not rec.isolated
    with pytest.raises(LocalError):
        rec.submit(raw, last=True)


def test_documented_combination_preserves_reported_component_names_and_aliases():
    rec = oncology_boundary()
    names = ['试验乙片', '试验甲片（FixtureA）']
    raw = oncology_answer({'components': [{'name': name} for name in names], 'p_refs': ['P0008']})
    [episode] = rec.submit(raw).specialty_details.episodes
    assert [component.name for component in episode.components] == names


@pytest.mark.parametrize('values', [
    {'administration_dates_as_reported': ['未记录']},
    {'treatment_line': '未记载', 'stop_reason': 'Not documented'},
])
def test_source_reference_and_missing_value_text_do_not_establish_an_episode(values):
    rec = oncology_boundary()
    raw = oncology_answer({'p_refs': ['P0005'], **values})
    assert Draft202012Validator(provider_parameters(rec)).is_valid(raw)
    with pytest.raises(LocalError):
        rec.submit(raw)
    assert rec.accepted_input is None and rec.submitted == raw


def test_episode_repair_reuses_the_frozen_vocabulary_and_preserves_the_other_episode():
    rec = oncology_boundary()
    preserved = {'components': [{'name': 'FixtureC'}], 'p_refs': ['P0002']}
    bad = {'components': [{'name': 'FixtureA'}, {'name': 'FixtureC'}], 'p_refs': ['P0004']}
    raw = oncology_answer(preserved, bad)
    with pytest.raises(LocalError):
        rec.submit(raw)
    repair = rec.repair
    parameters = StageBoyue(MultiConfig(), api_key='offline-test')._parameters(repair.schema)
    validator = Draft202012Validator(parameters)
    valid = {'components': [{'name': 'FixtureA'}], 'p_refs': ['P0001']}
    assert not validator.is_valid({'edit_1': valid | {'p_refs': ['P9999']}})
    assert validator.is_valid({'edit_1': valid})
    with pytest.raises(OutputValidationError, match='does not belong'):
        oncology_boundary().submit({'edit_1': valid}, repair=repair, last=True)
    accepted = rec.submit({'edit_1': valid}, repair=repair, last=True)
    assert [x.model_dump(exclude_defaults=True) for x in accepted.specialty_details.episodes] == [preserved, valid]
    assert rec.submitted == raw


def test_missing_source_in_scoped_replacement_preserves_a_valid_sibling_edit():
    rec = CandidateRecovery('primary_oncology', OncologyAssessment, LocalReferences(), {
        'patient_spans': [{'id': 'P0001', 'text': 'FixtureA was administered.'},
                          {'id': 'P0002', 'text': 'FixtureB was administered.'}],
        'evidence': [],
    }, focused=True)
    preserved = {'components': [{'name': 'FixtureA'}], 'p_refs': ['P0001']}
    unrelated = {'components': [{'name': 'FixtureB'}], 'p_refs': ['P0001']}
    assessment = {'statement': 'FixtureA was administered in a documented course.', 'p_refs': ['P0001']}
    raw = oncology_answer(preserved, unrelated, unrelated) | {'assessment': [assessment]}
    with pytest.raises(LocalError):
        rec.submit(raw)
    repair = rec.repair
    valid = {'components': [{'name': 'FixtureB'}], 'p_refs': ['P0002']}
    patch = {'edit_1': valid, 'edit_2': {}}
    validator = Draft202012Validator(StageBoyue(MultiConfig(), api_key='offline-test')._parameters(repair.schema))
    assert not validator.is_valid(patch)
    assert validator.is_valid({'edit_1': valid, 'edit_2': preserved})
    for bad, message in (
        (patch | {'edit_3': preserved}, 'outside its authorized scope'),
        (patch | {'edit_2': preserved | {'components': [{'unknown': 'FixtureA'}]}}, 'unexpected object or fields'),
        (patch | {'edit_2': preserved | {'responses': {'statement': 'Reported response.'}}}, 'unexpected object or fields'),
        (patch | {'edit_2': {'p_refs': ['P9999']}}, 'outside the visible source view'),
    ):
        with pytest.raises(OutputValidationError, match=message):
            rec.submit(bad, repair=repair, last=True)
        assert not rec.attempts[-1]['applied_fields']

    accepted = rec.submit(patch, repair=repair, last=True)
    assert [row.model_dump(exclude_defaults=True) for row in accepted.specialty_details.episodes] == [preserved, valid]
    assert accepted.assessment[0].model_dump(exclude_defaults=True) == assessment
    assert rec.attempts[-1]['applied_fields'] == [['specialty_details', 'episodes', 1]]
    assert rec.submitted == raw
    assert [item.location for item in rec.isolated] == ['specialty_details/episodes/2']


@pytest.mark.parametrize('evidence', [(), ('E0001', 'E0007')])
def test_wire_and_runtime_agree_on_empty_and_populated_evidence_domains(evidence):
    rec = oncology_boundary(evidence)
    schema = provider_parameters(rec)
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    domain = schema['$defs']['ExternalSource']
    assert not {'minLength', 'maxLength'} & domain.keys()
    if evidence:
        assert domain['enum'] == list(evidence)
    patient_claim = {'statement': 'Review the recorded synthetic course.', 'p_refs': ['P0001']}
    for assessment in (patient_claim, patient_claim | {'e_refs': []}):
        raw = oncology_answer() | {'assessment': [assessment]}
        assert validator.is_valid(raw) and rec.submit(raw).assessment[0].e_refs == []
    for source in ('E0001', 'E0007', 'E9999', 'P0001'):
        raw = oncology_answer() | {'assessment': [patient_claim | {'e_refs': [source]}]}
        evidence_use = oncology_answer() | {'evidence_uses': [
            {'claim': 'Synthetic evidence claim.', 'e_refs': [source], 'population_match': 'Fixture population.'}]}
        assert validator.is_valid(raw) == validator.is_valid(evidence_use) == (source in evidence)
        for candidate in (raw, evidence_use):
            if source in evidence:
                assert rec.submit(candidate)
            else:
                with pytest.raises(OutputValidationError, match='outside the visible source view'):
                    rec.submit(candidate, last=True)
    empty_use = oncology_answer() | {'evidence_uses': [{'claim': 'Fixture', 'population_match': 'Fixture', 'e_refs': []}]}
    assert not validator.is_valid(empty_use)
    with pytest.raises(OutputValidationError, match='required source is missing'):
        rec.submit(empty_use, last=True)


def test_reference_only_episode_gets_one_item_repair_and_preserves_valid_assessment():
    rec = CandidateRecovery('primary_oncology', OncologyAssessment, LocalReferences(), payload())
    raw = {'applicability': 'applicable',
           'assessment': [{'statement': 'Preserve valid synthetic assessment', 'p_refs': ['P0001']}],
           'specialty_details': {'episodes': [{'p_refs': ['P0001']}]}}
    with pytest.raises(LocalError):
        rec.submit(raw)
    assert [problem.path for problem in rec.repair.issues] == [('specialty_details', 'episodes', 0)]
    out = rec.submit({'edit_1': {'treatment_line': 'Synthetic first line', 'p_refs': ['P0001']}},
                     repair=rec.repair, last=True)
    assert out.assessment[0].statement == 'Preserve valid synthetic assessment'
    assert out.specialty_details.episodes[0].treatment_line == 'Synthetic first line'
    assert rec.submitted == raw


def test_auditor_action_vocabulary_is_the_eligible_set_not_all_actions():
    draft = MDTDraft.model_validate({
        'current_status': [{'statement': 'Synthetic', 'p_refs': ['P0001']}],
        'actions': [
            {'action_id': 'A1', 'action': 'First', 'rationale': 'Synthetic clinical rationale', 'kind': 'testing',
             'intent': 'consider', 'p_refs': ['P0001']},
            {'action_id': 'A2', 'action': 'Second', 'rationale': 'Synthetic clinical rationale', 'kind': 'testing',
             'intent': 'consider', 'p_refs': ['P0001']},
        ],
    })
    refs = LocalReferences(draft=draft)
    view = refs.draft_view(draft)
    rec = CandidateRecovery('evidence_auditor', AuditorOutput, refs,
                            {**payload(), 'draft': view, 'eligible_pharmacy_action_ids': ['A2']})
    assert rec.contract.schema.model_validate({'findings': [], 'confirmed_pharmacy_actions': ['A2']})
    with pytest.raises(ValidationError):
        rec.contract.schema.model_validate({'findings': [], 'confirmed_pharmacy_actions': ['A1']})
