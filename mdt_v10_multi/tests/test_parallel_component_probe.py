import json

import pytest

from mdt_v10_multi.models import RoleExecutionRecord
from scripts import v10_1_parallel_component_probe as probe


def test_required_role_rejects_missing_or_partial_archive_output():
    record = RoleExecutionRecord(
        role='prepare', stage='prepare', execution_status='completed', elapsed_seconds=1,
        output_sha256='a' * 64, candidate_integrity='full',
    )

    class Archive:
        def __init__(self, output, saved_record):
            self.output = output
            self.saved_record = saved_record

        def role(self, _stage, _schema):
            return self.output, self.saved_record

    with pytest.raises(ValueError, match='output is missing'):
        probe._required_role(Archive(None, record), 'prepare', object)

    partial = record.model_copy(update={'candidate_integrity': 'partial'})
    with pytest.raises(ValueError, match='not fully accepted'):
        probe._required_role(Archive({}, partial), 'prepare', object)


def test_role_status_requires_full_candidate_integrity_for_completion():
    from mdt_v10_multi.models import RoleExecutionRecord

    complete = RoleExecutionRecord(
        role='imaging', stage='imaging', execution_status='completed', elapsed_seconds=1,
        candidate_integrity='full',
    )
    partial = complete.model_copy(update={'candidate_integrity': 'partial'})
    failed = complete.model_copy(update={'execution_status': 'failed', 'candidate_integrity': None})

    assert probe._accepted_status(complete) == ('completed', True)
    assert probe._accepted_status(partial) == ('partial', False)
    assert probe._accepted_status(failed) == ('failed', False)


def test_parallel_probe_writes_summary_after_worker_failure(tmp_path, monkeypatch):
    class Archive:
        execution = {
            'run_id': 'fixed-source', 'input_sha256': 'b' * 64, 'commit': 'source-commit',
            'configuration': {},
        }

    monkeypatch.setattr(probe, '_load_snapshot', lambda _source: (Archive(), b'', None, [], [], []))
    monkeypatch.setattr(probe, 'StageBoyue', lambda _config: object())

    def run_role(_source, role_output, _config, _snapshot, role, *, group):
        assert role_output.name == role
        assert group == 'foundation'
        if role == 'primary_oncology':
            raise RuntimeError('patient detail must not enter the summary')
        return {
            'role': role, 'status': 'completed', 'run_dir': str(role_output), 'record': None,
            'provider_calls': [{'input_tokens': 10, 'output_tokens': 2}], 'manifest': {}, 'accepted': True,
        }

    monkeypatch.setattr(probe, '_role_task', run_role)
    output = tmp_path / 'parallel'
    summary = probe.run_group(
        tmp_path / 'source', output, group='foundation', mode='parallel', concurrency=2,
    )

    saved = json.loads((output / 'component_summary.json').read_text(encoding='utf-8'))
    assert summary == saved
    assert summary['status'] == 'partial'
    assert summary['role_count'] == 3
    assert summary['completed_roles'] == 2
    assert summary['accepted_roles'] == 2
    assert summary['failed_roles'] == 1
    assert summary['provider_requests'] == 2
    assert summary['reported_input_tokens'] == 20
    failed = next(row for row in summary['results'] if row['role'] == 'primary_oncology')
    assert failed['error'] == {'type': 'RuntimeError'}
    assert 'patient detail' not in (output / 'component_summary.json').read_text(encoding='utf-8')


def test_parallel_probe_marks_returned_role_failure_as_partial(tmp_path, monkeypatch):
    class Archive:
        execution = {'run_id': 'fixed-source', 'input_sha256': 'b' * 64, 'commit': 'source-commit',
                     'configuration': {}}

    monkeypatch.setattr(probe, '_load_snapshot', lambda _source: (Archive(), b'', None, [], [], []))
    monkeypatch.setattr(probe, 'StageBoyue', lambda _config: object())

    def run_role(_source, role_output, _config, _snapshot, role, *, group):
        failed = role == 'primary_oncology'
        return {
            'role': role, 'status': 'failed' if failed else 'completed', 'run_dir': str(role_output),
            'record': {'execution_status': 'failed' if failed else 'completed'},
            'provider_calls': [], 'manifest': {}, 'accepted': not failed,
        }

    monkeypatch.setattr(probe, '_role_task', run_role)
    output = tmp_path / 'sequential'
    summary = probe.run_group(
        tmp_path / 'source', output, group='foundation', mode='sequential', concurrency=2,
    )

    assert summary['status'] == 'partial'
    assert summary['completed_roles'] == 2
    assert summary['failed_roles'] == 1
    assert summary['accepted_roles'] == 2


def test_snapshot_failure_summary_omits_exception_text(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, '_load_snapshot', lambda _source: (_ for _ in ()).throw(
        ValueError('patient narrative must not enter the summary')))
    output = tmp_path / 'invalid-source'
    summary = probe.run_group(
        tmp_path / 'source', output, group='foundation', mode='sequential', concurrency=2,
    )

    saved = (output / 'component_summary.json').read_text(encoding='utf-8')
    assert summary['status'] == 'failed'
    assert summary['snapshot_error'] == {'type': 'ValueError'}
    assert 'patient narrative' not in saved


def test_failed_archive_capture_rejects_wrong_role_identity(tmp_path):
    run_dir = tmp_path / 'output' / 'imaging' / 'source-run'
    (run_dir / 'roles' / 'imaging').mkdir(parents=True)
    record = RoleExecutionRecord(
        role='radiation', stage='imaging', execution_status='failed', elapsed_seconds=1,
    ).model_dump(mode='json')
    (run_dir / 'execution.json').write_text(json.dumps({'stages': [record], 'model_calls': []}), encoding='utf-8')
    (run_dir / 'roles' / 'imaging' / 'record.json').write_text(json.dumps(record), encoding='utf-8')

    result = probe._failed_role_result(tmp_path / 'output', 'imaging', RuntimeError('private detail'))

    assert result['record'] is None
    assert result['partial_capture_error'] == 'ValueError'
    assert result['error'] == {'type': 'RuntimeError'}


def test_parallel_probe_rejects_concurrency_above_two(tmp_path):
    with pytest.raises(ValueError, match='fixes the maximum parallelism at 2'):
        probe.run_group(tmp_path / 'source', tmp_path / 'parallel', group='foundation',
                        mode='parallel', concurrency=3)
