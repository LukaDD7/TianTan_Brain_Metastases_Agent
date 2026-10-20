"""Conservative identity reconciliation; never selects a treatment or dose."""
import re

ROUTES = {'iv': 'intravenous', 'intravenous': 'intravenous', '静脉': 'intravenous',
          '静脉输注': 'intravenous', '静脉注射': 'intravenous', 'po': 'oral', 'oral': 'oral',
          '口服': 'oral', 'it': 'intrathecal', 'intrathecal': 'intrathecal', '鞘内': 'intrathecal'}
SECTION_ALIASES = {'dosage_and_administration': 'dosage_administration',
                   'warnings_and_precautions': 'warnings_precautions',
                   'use_in_specific_populations': 'special_populations',
                   'use_in_specific_population': 'special_populations'}


def route_key(value):
    value = str(value or '').strip().casefold()
    return ROUTES.get(value, value)


def drug_key(value):
    from skills.molecular_evidence_tools.scripts.api_tools import normalize_drug_name_skill
    import json
    value = re.sub(r'\s+', ' ', str(value or '')).strip()
    result = json.loads(normalize_drug_name_skill(value))
    if result.get('normalization_status') == 'matched_alias':
        return str(result['canonical_drug_name']).casefold(), True
    # Remove only an explicitly recognized route suffix, never arbitrary drug words.
    for suffix in sorted(ROUTES, key=len, reverse=True):
        if value.casefold().endswith(suffix) and len(value) > len(suffix):
            base = value[:-len(suffix)].strip(' ()（）-')
            result = json.loads(normalize_drug_name_skill(base))
            if result.get('normalization_status') == 'matched_alias':
                return str(result['canonical_drug_name']).casefold(), True
    return value.casefold(), False


def reconcile_drug(target: str, result: dict, expected_route: str = '') -> dict:
    identity = result.get('identity') or {}; wanted, known = drug_key(target)
    active = identity.get('active_ingredients') or []
    # Real ingredient declarations take precedence over the query-derived name.
    candidates = [drug_key(x) for x in active] if active else [drug_key(identity.get('canonical_name',''))]
    candidates = [(name,recognized) for name,recognized in candidates if name]
    matched = (len(candidates) == 1 and candidates[0][0] == wanted and known and candidates[0][1])
    basis = 'declared_active_ingredients' if active else 'canonical_name_and_product_title'
    if not active:
        matched = matched and wanted in str(identity.get('product') or '').casefold()
    actual_route = identity.get('route') or next(iter(identity.get('routes') or []), '')
    route_match = not expected_route or (bool(actual_route) and route_key(expected_route) == route_key(actual_route))
    return {'status': 'matched' if matched and route_match else 'mismatch' if known and candidates and all(k for _, k in candidates) else 'needs_identity_review',
            'target_canonical': wanted, 'actual_route': route_key(actual_route),
            'route_matches': route_match, 'jurisdiction': identity.get('jurisdiction'),
            'source_version': identity.get('source_version'), 'identity_basis':basis, 'clinical_approval': False}
