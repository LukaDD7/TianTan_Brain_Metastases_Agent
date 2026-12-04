"""Reproduce the seven-call Chair historical field audit from frozen artifacts."""
import argparse
import csv
import hashlib
import inspect
import json
from collections import Counter
from pathlib import Path
import sys

from jsonschema import Draft202012Validator


def read(path):
    return json.loads(path.read_bytes())


def bytes_hash(value):
    return hashlib.sha256(value).hexdigest()


def stable_hash(value):
    return bytes_hash(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                 separators=(',', ':')).encode())


def only(path, pattern):
    (receipt,) = path.glob(pattern)
    return read(receipt)


def leaf_strings(value, path=()):
    if isinstance(value, dict):
        for key, child in value.items():
            yield from leaf_strings(child, (*path, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from leaf_strings(child, (*path, index))
    elif isinstance(value, str):
        yield path, value


def schema_leaf(root, path):
    node = root
    owner = root.get('title', 'ChairSynthesis')
    for part in (*path, None):
        while '$ref' in node or 'anyOf' in node:
            if '$ref' in node:
                reference = node['$ref'].removeprefix('#/').split('/')
                owner = reference[-1]
                node = root
                for segment in reference:
                    node = node[segment]
                continue
            branches = [b for b in node['anyOf'] if b.get('type') != 'null']
            (node,) = branches
        if part is None:
            break
        node = node['items'] if type(part) is int else node['properties'][part]
    return owner, node


def python_annotation(modules, owner, path):
    field_name = path[-2] if type(path[-1]) is int else path[-1]
    model = next(getattr(module, owner) for module in modules if hasattr(module, owner))
    declaring_class = next(cls for cls in model.__mro__ if field_name in cls.__dict__.get('__annotations__', {}))
    annotation = inspect.get_annotations(declaring_class)[field_name]
    if type(path[-1]) is int:
        assert annotation == 'list[str]'
        annotation = 'str (item of list[str])'
    return f'{declaring_class.__name__}.{field_name}: {annotation}'


def pointer(path):
    return '/'.join(map(str, path))


def field_pattern(path):
    return '.'.join('[]' if type(part) is int else part for part in path).replace('.[]', '[]')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('history', type=Path)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    args.history = args.history.resolve()
    args.out = args.out.resolve()
    if args.out == args.history or args.history in args.out.parents or args.out.exists():
        parser.error('output must be a new directory outside the historical experiment')
    campaign = args.history / 'campaign'
    manifest = read(campaign / 'freeze_manifest.json')
    frozen = args.history / 'frozen-source'
    for name in ('models', 'chair_schema', 'semantic', 'content'):
        path = f'mdt_v10_multi/{name}.py'
        assert bytes_hash((frozen / path).read_bytes()) == manifest['source_files'][path]
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(frozen))
    from mdt_v10_multi import chair_schema, models, semantic

    plan_path = campaign / 'experiment_plan.json'
    assert bytes_hash(plan_path.read_bytes()) == manifest['artifacts']['experiment_plan.json']
    plan = read(plan_path)
    assert plan['fixture'] == 'SYNTHETIC_MDT_CASE_001'
    rows = []
    invocations = []
    field_totals = Counter()
    for slot in plan['execution_order']:
        entry = plan['invocations'][slot]
        folder = campaign / 'invocations' / slot
        metadata = read(folder / 'provider_response.json')
        raw_response = (folder / 'provider_response.body').read_bytes()
        assert len(raw_response) == metadata['bytes']
        assert bytes_hash(raw_response) == metadata['body_sha256']
        assert entry['body_sha256'] == metadata['request_sha256']
        assert entry['logical_request_id'] == metadata['logical_request_id']
        assert slot == metadata['experiment_invocation_id']
        body = entry['body']
        schema = body['tools'][0]['function']['parameters']
        (request_receipt,) = only(folder, '*/roles/orchestrator/provider_requests.json')
        assert body == request_receipt['body']
        assert request_receipt['request_sha256'] == metadata['request_sha256']
        assert request_receipt['logical_request_id'] == metadata['logical_request_id']
        assert stable_hash(body) == entry['body_sha256']
        assert stable_hash(schema) == entry['schema_sha256']
        assert bytes_hash(body['messages'][0]['content'].encode()) == entry['system_prompt_sha256']
        assert bytes_hash(body['messages'][1]['content'].encode()) == entry['input_sha256']
        if metadata['http_status'] != 200:
            assert slot == 'flash-b2' and metadata['http_status'] == 408
            invocations.append({'slot': slot, 'http_status': metadata['http_status'],
                                'request_sha256': entry['body_sha256'],
                                'raw_response_sha256': metadata['body_sha256']})
            continue
        provider = json.loads(raw_response)
        assert provider['model'] == entry['model'] == body['model']
        (choice,) = provider['choices']
        (call,) = choice['message']['tool_calls']
        assert choice['finish_reason'] == 'tool_calls'
        assert call['function']['name'] == body['tool_choice']['function']['name'] == 'ChairSynthesis'
        arguments = call['function']['arguments']
        output_receipt = only(folder, '*/roles/orchestrator/provider_outputs.json')[0]
        assert arguments == output_receipt['wire_arguments']
        assert output_receipt['logical_request_id'] == metadata['logical_request_id']
        raw = json.loads(arguments)
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema).validate(raw)
        recovery = only(folder, '*/roles/orchestrator/recovery.json')
        (attempt,) = recovery['validation_attempts']
        result = semantic.validate_semantics(raw, schema=schema)
        assert attempt['semantic_validation'] == result
        assert recovery['final_status'] == 'failed' and attempt['mode'] == 'submission'
        slot_counts = Counter()
        for path, value in leaf_strings(raw):
            pattern = field_pattern(path)
            field_totals[pattern] += 1
            if len(value) != 1:
                continue
            owner, field = schema_leaf(schema, path)
            constraints = {key: keyword for key, keyword in field.items()
                           if key in {'type', 'minLength', 'maxLength', 'pattern', 'format', 'enum', 'const'}}
            location = pointer(path)
            direct = [f for f in result['findings'] if f['path'] == location]
            parents = [f for f in result['findings'] if location.startswith(f['path'] + '/')]
            annotation = python_annotation((chair_schema, models), owner, path)
            if path[-1] not in semantic.SCALAR_NARRATIVE_FIELDS and type(path[-1]) is not int:
                coverage = 'NOT CHECKED'
            elif type(path[-1]) is int:
                first = raw
                for part in path[:-1]:
                    first = first[part]
                earlier = first[:path[-1]]
                coverage = 'LIST SKIPPED' if value in earlier or len(set(earlier)) >= 64 else 'CHECKED'
            else:
                coverage = 'CHECKED'
            rows.append(dict(slot=slot, path=location, pattern=pattern, annotation=annotation,
                             schema=constraints, raw=value, field_coverage=coverage,
                             field_findings=direct, ancestor_findings=parents,
                             candidate_semantic_status=result['status'], candidate_disposition=recovery['final_status']))
            slot_counts[pattern] += 1
        invocations.append(dict(slot=slot, http_status=200, raw_response_sha256=metadata['body_sha256'],
                                request_sha256=entry['body_sha256'], system_prompt_sha256=entry['system_prompt_sha256'],
                                input_sha256=entry['input_sha256'], schema_sha256=entry['schema_sha256'],
                                model=provider['model'], no_action_reason=raw.get('no_action_reason'),
                                usage=provider['usage'], reasoning_chars=len(choice['message'].get('reasoning_content') or ''),
                                raw_arguments_chars=len(arguments), field_counts=slot_counts,
                                finish_reason=choice['finish_reason'], semantic_status=result['status']))
    counts = Counter(row['pattern'] for row in rows)
    constrained = sum(row['schema'].get('minLength') == 1 and row['schema'].get('pattern') == r'\S' for row in rows)
    args.out.mkdir(parents=True, mode=0o700)
    (args.out / 'field_crosswalk.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2) + '\n')
    with (args.out / 'field_crosswalk.tsv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), delimiter='\t')
        writer.writeheader()
        for row in rows:
            writer.writerow({key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
                             for key, value in row.items()})
    summary = dict(campaign=plan['campaign_id'], one_character_values=len(rows), constrained=constrained,
                   unconstrained=len(rows)-constrained, field_counts=counts, invocations=invocations,
                   field_totals=field_totals,
                   field_level_findings=Counter(row['pattern'] for row in rows if row['field_findings']))
    (args.out / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({key: value for key, value in summary.items() if key != 'invocations'}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
