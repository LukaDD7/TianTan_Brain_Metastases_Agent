"""Replay the fixed synthetic Radiation and Chair submissions without provider calls."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path

from mdt_v10_multi.budget import INPUT_SEPARATOR
from mdt_v10_multi.chair_assembly import chair_binding
from mdt_v10_multi.content import specialist_content_problems
from mdt_v10_multi.models import SPECIALTY_MODELS
from mdt_v10_multi.pipeline import digest
from mdt_v10_multi.safety import assess_chair_readiness
from scripts import v10_1_chair_interface_model_matrix as archive


FOUNDATION = ('imaging', 'primary_oncology', 'molecular_pathology')


def radiation(run, prepared):
    source = next(item for item in run.specialists if item.record.role == 'radiation')
    historical = archive.read(archive.RUN2 / 'roles/radiation/candidates.json')
    [candidate] = [row['value'] for row in historical if row['status'] == 'accepted']
    context = archive.capture(run, lambda: run.specialist(
        'radiation', prepared, tuple(item for item in run.specialists if item.record.role in FOUNDATION)))
    recovery = context['recovery']
    original_sha = digest(source.opinion)
    accepted = recovery.submit(candidate, last=True)
    isolated = recovery.isolated
    assert {item.location for item in isolated} == {
        'patient_findings/0', 'specialty_details/prior_irradiation/0'}
    assert accepted.patient_findings == source.opinion.patient_findings[1:]
    assert accepted.specialty_details.prior_irradiation == source.opinion.specialty_details.prior_irradiation[1:]
    assert digest(source.opinion) == original_sha
    assert not specialist_content_problems(accepted, 'radiation')
    record = source.record.model_copy(update={'isolated_items': isolated,
                                              'candidate_integrity': 'partial',
                                              'output_sha256': digest(accepted)})
    return source.model_copy(update={'record': record, 'opinion': accepted}), recovery


def capture_chair(run, prepared):
    return archive.capture(run, lambda: run.chair(prepared, synthesis_mode='provisional'))


def replay(history, output, repaired=None):
    output.mkdir(parents=True, exist_ok=False)
    archived = archive.read(history / 'plan.json')['slots']['flash']
    envelope_path = history / 'invocations/flash/provider_response.body'
    receipt = archive.read(history / 'invocations/flash/provider_response.json')
    assert sha256(envelope_path.read_bytes()).hexdigest() == receipt['body_sha256']
    assert digest(archived['body']) == receipt['request_sha256'] == archived['body_sha256']
    envelope = archive.read(envelope_path)
    [choice] = envelope['choices']
    [call] = choice['message']['tool_calls']
    assert call['function']['name'] == archived['body']['tool_choice']['function']['name']
    raw = json.loads(call['function']['arguments'])

    run, prepared = archive.restore(archive.RUN2, archive.FIXTURE.read_bytes(), output / 'history')
    run.config = run.config.model_copy(update={'chair_interface': 'semantic', 'chair_projection': False})
    before = capture_chair(run, prepared)
    assert before['prompt'].split(INPUT_SEPARATOR, 1) == [
        message['content'] for message in archived['body']['messages']]
    old_objects, old_judgments = chair_binding(before['recovery'].binding)
    assert old_objects['S049']['p_refs'] == ['P0005']

    fixed, recovery = radiation(run, prepared)
    mode = 'r1'
    if repaired is not None:
        settlement = archive.read(repaired / 'settlement.json')
        assert settlement['status'] == 'accepted' and settlement['physical_attempts'] == 1
        assert settlement['preserved_all_unedited_fields'] and settlement['radiation_plans_preserved']
        directory = repaired / settlement['run_id'] / 'roles/radiation'
        repaired_output = archive.read(directory / 'output.json')
        repair_receipt = archive.read(directory / 'recovery.json')
        assert digest(repaired_output) == repair_receipt['accepted_canonical_sha256']
        assert not repair_receipt['retained_isolated_items']
        opinion = SPECIALTY_MODELS['radiation'].model_validate(repaired_output)
        assert not specialist_content_problems(opinion, 'radiation')
        original = run.specialists[next(i for i, item in enumerate(run.specialists)
                                        if item.record.role == 'radiation')]
        record = original.record.model_copy(update={'output_sha256': digest(opinion)})
        fixed = original.model_copy(update={'record': record, 'opinion': opinion})
        mode = 'r2'
    index = next(i for i, item in enumerate(run.specialists) if item.record.role == 'radiation')
    run.specialists[index] = fixed
    run.config = run.config.model_copy(update={'chair_projection': True})
    after = capture_chair(run, prepared)
    new_objects, new_judgments = chair_binding(after['recovery'].binding)
    # Local labels may shift. Verify every clinical judgment by canonical path
    # and full value before replaying historical judgment keys.
    assert old_judgments.keys() == new_judgments.keys()
    for key, old in old_judgments.items():
        current = new_judgments[key]
        assert (old['role'], old['path']) == (current['role'], current['path']), key
        old_value = {k: v for k, v in old_objects[old['source_ref']].items() if k != 'source_id'}
        new_value = {k: v for k, v in new_objects[current['source_ref']].items() if k != 'source_id'}
        assert old_value == new_value, key

    assert old_objects['S049'] not in new_objects.values()
    draft = after['recovery'].submit(raw, last=True)
    assert len(draft.actions) == len(raw['actions']) == 10
    assert all(row.statement != old_objects['S049']['statement'] for row in draft.timeline)
    assert any('P0005' in row.p_refs for row in draft.timeline)
    targets, checks = run.pharmacy_coverage()
    gate = assess_chair_readiness(run.specialists, targets, checks)
    assert not gate.final_ready
    run.write(f'replay_{mode}_draft.json', draft)
    run.write(f'replay_{mode}_readiness.json', gate)
    if mode == 'r1':
        run.write('replay_r1_radiation.json', {
            'origin': 'offline replay of archived Provider reply',
            'source_output_sha256': fixed.record.output_sha256,
            'raw_submitted_candidate_sha256': digest(recovery.submitted),
            'validation_attempts': recovery.attempts,
            'isolated_items': fixed.record.isolated_items,
            'accepted_handoff': fixed.opinion,
        })
    audit_payload, _audit_refs, _check = run.audit_inputs(draft)
    run.write(f'replay_{mode}_auditor_context.json', audit_payload)
    archive.write(output / f'{mode}.json', {
        'origin': 'offline replay of archived Provider reply',
        'radiation_handoff_origin': 'one live scoped repair' if repaired else 'offline isolation',
        'radiation_handoff_sha256': fixed.record.output_sha256,
        'request_sha256': receipt['request_sha256'], 'response_sha256': receipt['body_sha256'],
        'candidate_sha256': digest(raw), 'draft_sha256': digest(draft), 'judgments_verified': len(new_judgments),
        'actions': len(draft.actions), 'timeline': len(draft.timeline),
        'dispositions': len(draft.specialist_dispositions), 'issues': len(draft.decision_gaps),
        'readiness': gate, 'explicit_isolated_judgment_dependencies': [],
        'dependency_review': 'The two source fields are outside the submitted judgment keys. P0004 and P0005 remain. Reassess material reliance against the new audit input.',
        'clinical_correctness': 'REQUIRES CLINICAL REVIEW', 'run_dir': str(run.run_dir),
    })


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--history', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--repaired', type=Path)
    args = parser.parse_args()
    replay(args.history, args.out, args.repaired)


if __name__ == '__main__':
    main()
