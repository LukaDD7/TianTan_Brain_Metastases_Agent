from __future__ import annotations

from ..budget import EXPECTED_INPUT, EXPECTED_OUTPUT, EXPECTED_SECONDS, INITIAL_STAGES, MINIMAX_M4, MINIMAX_M4_TEMPERATURE
from .schema import MEMORY_ROLES

ARMS = ('single_llm', 'unaudited_mdt', 'audited_mdt_no_memory', 'audited_mdt_naive_rag',
        'audited_mdt_audit_memory')
# Unmeasured M4 stages. Existing MDT estimates come from the historical stage profile.
ADDITIONAL = {
    'single_llm': (18_000, 14_000, 150),
    'blind_audit': (30_000, 7_000, 100),
    'distill': (12_000, 2_000, 90),
}
COLUMNS = ('calls', 'input_tokens', 'output_tokens', 'serial_seconds')


def amount(stage, mode):
    if stage in ADDITIONAL:
        return ADDITIONAL[stage]
    extra = 0
    if stage in MEMORY_ROLES:
        extra = {'audit_memory': 1_000, 'naive_case_rag': 3_600}.get(mode, 0)
    elif mode == 'audit_memory' and stage in {'evidence_auditor', 're_review'}:
        extra = 1_200
    return EXPECTED_INPUT[stage] + extra, EXPECTED_OUTPUT[stage], EXPECTED_SECONDS[stage]


def estimate(stages, count, mode):
    amounts = [amount(stage, mode) for stage in stages]
    return dict(zip(COLUMNS, [len(stages) * count, *(count * sum(column) for column in zip(*amounts))],
                    strict=True))


def planned_row(name, cases, *, workflow_audit=True, blind=False, mode='none', single=False, distiller=False):
    if distiller:
        initial = planning = ('distill',)
    elif single:
        initial = planning = ('single_llm', 'blind_audit')
    else:
        core = INITIAL_STAGES if workflow_audit else INITIAL_STAGES[:-1]
        initial = (*core, 'blind_audit') if blind else core
        planning = (*initial, 'pharmacy_delta')
        if workflow_audit:
            planning += ('revise', 'pharmacy_delta', 're_review')
    return {'phase': name, 'cases_or_clusters': cases, 'first_submissions': estimate(initial, cases, mode),
            'planning_scenario': estimate(planning, cases, mode)}


def dry_budget(dev=20, val=15, test=15, clusters=8, *, include_evolution=True):
    rows = []
    if include_evolution:
        rows.extend([
            planned_row('DEV_EVOLUTION baseline', dev),
            planned_row('VAL_GATE baseline', val),
            planned_row('MiniMax-M4 distiller', clusters, distiller=True),
            planned_row('VAL_GATE candidate replay', val, mode='audit_memory'),
        ])
    rows.extend(planned_row(name, test, workflow_audit=index >= 2, blind=True, single=index == 0,
                            mode={3: 'naive_case_rag', 4: 'audit_memory'}.get(index, 'none'))
                for index, name in enumerate(ARMS))
    return {
        'dry_run': True, 'api_calls_made': 0, 'model_name': MINIMAX_M4,
        'temperature': MINIMAX_M4_TEMPERATURE, 'rows': rows,
        'totals': {scenario: {metric: sum(row[scenario][metric] for row in rows) for metric in COLUMNS}
                   for scenario in ('first_submissions', 'planning_scenario')},
        'assumptions': {
            'source': 'historical MDT stage estimates and explicit unmeasured single, blind and distiller estimates',
            'planning_scenario': 'one initial pharmacy delta per MDT; one revision, delta and re-review per audited MDT',
            'retries': 'structural recovery, repeated revisions and service delays are additional',
            'audit_memory': '1000 input tokens per role and 1200 per in-workflow audit for checklist and metadata',
            'case_rag': '3600 extra input tokens per eligible role for up to three passages',
            'max_output_tokens_per_request': 32768,
            'currency_cost': 'unknown',
        },
    }
