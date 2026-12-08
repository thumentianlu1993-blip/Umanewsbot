"""合成展示合同的显式版本派生；不导入 observer，不从渲染结果生成真值。"""
from copy import deepcopy
from functools import lru_cache
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'fixtures'
V1 = 'o03.result-template-body.v1'
V2 = 'o03.result-template-body.v2'


def raw_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def sha(value):
    return hashlib.sha256(raw_json(value)).hexdigest()


def replace_exact(value, substitutions):
    if isinstance(value, dict):
        return {substitutions.get(k, k): replace_exact(v, substitutions) for k, v in value.items()}
    if isinstance(value, list):
        return [replace_exact(v, substitutions) for v in value]
    return substitutions.get(value, value) if isinstance(value, str) else value


def version_of(case):
    version = case['profile']['body_contract_version']
    if version not in {V1, V2}:
        raise ValueError('unknown synthetic body version')
    return {V1: 6, V2: 7}[version]


def contracts(version):
    root = ROOT / f'public_probe_template_v{version}'
    return (root / 'envelope.json').read_bytes(), (root / 'contract.json').read_bytes()


@lru_cache(maxsize=1)
def _current():
    old = json.loads((ROOT / 'public_probe_template_v6/golden-derived.json').read_bytes())
    root = ROOT / 'public_probe_template_v7'
    manifest = json.loads((root / 'manifest.json').read_bytes())
    envelope_raw, schema_raw = contracts(7)
    for filename, raw in [('envelope.json', envelope_raw), ('contract.json', schema_raw)]:
        assert hashlib.sha256(raw).hexdigest() == manifest['sha256'][filename]
    evidence_raw = (root / 'evidence-contract.json').read_bytes()
    assert hashlib.sha256(evidence_raw).hexdigest() == manifest['sha256']['evidence-contract.json']
    envelope = json.loads(envelope_raw)
    # 唯一新增字段真值由手写 delta 给出：旧 DTO 全部无负重，legacy '-'、strict '—'。
    delta_raw = (root / 'display-delta.json').read_bytes()
    assert hashlib.sha256(delta_raw).hexdigest() == manifest['sha256']['display-delta.json']
    for name, expected in manifest['legacy_sha256'].items():
        assert hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == expected
    delta = json.loads(delta_raw)
    document = replace_exact(old, {V1: V2, 'o03.django-template-envelope.v2': 'o03.django-template-envelope.v3'})
    for mapping in document['display_mappings'].values():
        for row in mapping['ordered_rows']:
            row['cells']['weight'] = delta['missing_weight'][mapping['presentation_mode']]
            mapping['known_missing'][row['participant_ref']].append('weight')
    descriptor = deepcopy(next(iter(document['private_inputs'].values()))['candidate_descriptor'])
    descriptor['contract_sha256'] = hashlib.sha256(schema_raw).hexdigest()
    descriptor['envelope_sha256'] = hashlib.sha256(envelope_raw).hexdigest()
    # descriptor 标注此派生的固定输入；实现文件版本由 git/CI 另行绑定，不伪造旧实现摘要。
    descriptor['evidence_contract_version'] = 'o03.template-evidence.v2'
    descriptor['evidence_contract_sha256'] = manifest['sha256']['evidence-contract.json']
    descriptor['adapter_implementation'] = manifest['adapter_implementation']
    descriptor['sources'] = manifest['sources']
    descriptor['injected_templates'] = manifest['injected_templates']
    candidate = sha(descriptor)
    document = replace_exact(document, {old['candidate_sha']: candidate})
    document['candidate_sha'] = candidate
    for case in document['positive_and_missing_cases']:
        private = document['private_inputs'][case['case_id']]
        private['candidate_descriptor'] = deepcopy(descriptor)
        private['css_sha256'] = envelope['css']['source']['sha256']
        private['css_url'] = envelope['css']['url']
        if case['private_tuple'] is None:
            continue
        mapping = document['display_mappings'][case['private_tuple']['display_mapping_ref']]
        case['private_tuple']['display_mapping_sha256'] = sha(mapping)
        old_revision = next(iter(private['revision_token_index']))
        old_permission = next(iter(private['permission_token_index']))
        old_tuple_hash = old_revision.removeprefix('pv2:')
        tuple_hash = sha(case['private_tuple'])
        substitutions = {old_revision: 'pv2:' + tuple_hash,
                         old_permission: 'pp2:' + sha({'tuple_sha256': tuple_hash, 'permission_sha256': case['private_tuple']['permission_sha256']}),
                         old_tuple_hash: tuple_hash}
        for token, row in case['row_bindings'].items():
            changed = replace_exact(row, {old_tuple_hash: tuple_hash})
            substitutions[token] = token[:4] + sha(changed)
        case = replace_exact(case, substitutions)
        private = replace_exact(private, substitutions)
        private['revision_token_index'] = {substitutions[old_revision]: [deepcopy(case['private_tuple'])]}
        private['permission_token_index'] = {substitutions[old_permission]: [deepcopy(case['private_tuple'])]}
        for role in case['expected_body']['roles']:
            if role['role'] == 'detail.result.table':
                role['columns'].insert(5, deepcopy(delta['column']))
                for row in role['rows']:
                    row['cells']['weight'] = delta['missing_weight'][case['mode']]
        for row in case['template_context'].get('results', []):
            assert row['carried_weight'] == ''
            assert row['public_display']['weight']['text'] == '—'
            assert row['public_display']['weight']['state'] == 'missing'
        case['expected_body_sha256'] = sha(case['expected_body'])
        case['expected']['content_digest'] = case['expected_body_sha256']
        case['projection']['marker']['content_digest'] = case['expected_body_sha256']
        case['anchor']['expectation_sha'] = sha(case['expected'])
        index = next(i for i, value in enumerate(document['positive_and_missing_cases']) if value['case_id'] == case['case_id'])
        document['positive_and_missing_cases'][index] = case
        document['private_inputs'][case['case_id']] = private
    return document


def approved_version(version):
    if version == 6:
        return json.loads((ROOT / 'public_probe_template_v6/golden-derived.json').read_bytes())
    if version != 7:
        raise ValueError('unknown synthetic fixture version')
    return deepcopy(_current())
