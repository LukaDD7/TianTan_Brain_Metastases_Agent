"""Conservative identity reconciliation; never selects a treatment or dose."""
import re

ROUTES = {'iv': 'intravenous', 'intravenous': 'intravenous', '静脉': 'intravenous',
          '静脉输注': 'intravenous', '静脉注射': 'intravenous', 'po': 'oral', 'oral': 'oral',
          '口服': 'oral', 'it': 'intrathecal', 'intrathecal': 'intrathecal', '鞘内': 'intrathecal'}
SECTION_ALIASES = {'dosage_and_administration': 'dosage_administration',
                   'warnings_and_precautions': 'warnings_precautions',
                   'use_in_specific_populations': 'special_populations',
                   'use_in_specific_population': 'special_populations'}
FORMULATION_TERMS = {
    'for', 'injection', 'infusion', 'intravenous', 'iv', 'powder', 'lyophilized',
    'solution', 'concentrate', 'vial', 'vials', 'tablet', 'tablets', 'capsule',
    'capsules', 'oral', 'mg', 'g', 'mcg', 'ml', 'l', 'dose', 'single', 'multi',
    'reconstitution', 'use', 'ready', 'to', 'prefilled', 'syringe', 'syringes',
    'film', 'coated',
}


def route_key(value):
    value = str(value or '').strip().casefold()
    if value in ROUTES:
        return ROUTES[value]
    base = re.sub(
        r'[（(]\s*\d+(?:\.\d+)?\s*(?:分钟|小时|min(?:ute)?s?|h(?:ou)?rs?)\s*[）)]',
        '', value).strip()
    return ROUTES.get(base, value)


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
    qualifiers = re.findall(r'[（(]([^()（）]*)[）)]', value)
    base = re.sub(r'\s*[（(][^()（）]*[）)]', '', value).strip()
    if qualifiers and base:
        base_key, base_recognized = drug_key(base)
        if base_key:
            for qualifier in qualifiers:
                qualifier = qualifier.strip()
                qualifier_key, qualifier_recognized = drug_key(qualifier)
                if qualifier_recognized:
                    if qualifier_key != base_key:
                        return value.casefold(), False
                    continue
                if re.fullmatch(r'[a-zA-Z]+', qualifier):
                    return value.casefold(), False
                terms = re.findall(r'[^\W_]+', qualifier, flags=re.UNICODE)
                recognized_terms = []
                for term in terms:
                    candidates = {
                        term,
                        re.sub(r'(?:注射液|注射剂|片|胶囊|颗粒)$', '', term),
                        re.sub(r'\d+(?:\.\d+)?(?:mg|mcg|g|ml|l)$', '', term.casefold()),
                    }
                    identities = [drug_key(candidate) for candidate in candidates if candidate]
                    recognized_terms.append((term, identities))
                    if any(recognized and key != base_key for key, recognized in identities):
                        return value.casefold(), False
                formulation_present = any(
                    term.casefold() in FORMULATION_TERMS
                    or re.search(r'(?:注射液|注射剂|片|胶囊|颗粒)$', term)
                    or re.search(r'\d+(?:\.\d+)?(?:mg|mcg|g|ml|l)$', term.casefold())
                    for term in terms)
                meaningful = [
                    (term, identities) for term, identities in recognized_terms
                    if term.casefold() not in FORMULATION_TERMS
                    and not re.fullmatch(r'[0-9]+', term)
                    and not re.fullmatch(r'\d+(?:\.\d+)?(?:mg|mcg|g|ml|l)', term.casefold())
                    and not re.fullmatch(r'(?:注射液|注射剂|片|胶囊|颗粒)', term)
                ]
                if formulation_present and any(
                        not any(recognized and key == base_key for key, recognized in identities)
                        for _, identities in meaningful):
                    return value.casefold(), False
            return base_key, base_recognized
    return value.casefold(), False


def _identity_name_key(value):
    key, recognized = drug_key(value)
    if recognized:
        return key, True
    text = re.sub(r'\s+', ' ', str(value or '')).strip()
    for suffix in sorted(ROUTES, key=len, reverse=True):
        if text.casefold().endswith(suffix) and len(text) > len(suffix):
            base = text[:-len(suffix)].strip(' ()（）-')
            base_key, base_recognized = drug_key(base)
            return (base_key if base_recognized else base.casefold()), base_recognized
    return key, False


def reconcile_drug(target: str, result: dict, expected_route: str = '') -> dict:
    identity = result.get('identity') or {}; wanted, known = _identity_name_key(target)
    active = identity.get('active_ingredients') or []
    generic_names = identity.get('generic_names') or []
    if isinstance(generic_names, str):
        generic_names = [generic_names]
    # A single source-declared ingredient is independent identity evidence even
    # when the local alias table does not contain that International Nonproprietary Name.
    declared_names = active or generic_names
    candidates = ([_identity_name_key(x) for x in declared_names] if declared_names
                  else [drug_key(identity.get('canonical_name', ''))])
    candidates = [(name,recognized) for name,recognized in candidates if name]
    canonical_name = identity.get('canonical_name') or ''
    canonical_consistent = not canonical_name or drug_key(canonical_name)[0] == wanted
    active_consistent = not active or (
        len(active) == 1 and _identity_name_key(active[0])[0] == wanted)
    generic_consistent = not generic_names or (
        len(generic_names) == 1 and _identity_name_key(generic_names[0])[0] == wanted)
    matched = (bool(wanted) and len(candidates) == 1 and candidates[0][0] == wanted
               and canonical_consistent and active_consistent and generic_consistent)
    basis = 'declared_active_ingredients' if active else 'canonical_name_and_product_title'
    generic_match = len(generic_names) == 1 and _identity_name_key(generic_names[0])[0] == wanted
    raw_product = re.sub(r'\s+', ' ', str(identity.get('product') or '')).strip().casefold()
    combination_or_negation = re.search(
        r'[/+;]|\b(?:and|plus|with|combination|combo|not|no|without)\b|联合|不含|不是', raw_product)
    manufacturer = re.search(
        r'\s*\[([^\[\]]*\b(?:pharmaceuticals?|pharma|laboratories|laboratory|llc)\b[^\[\]]*)\]\s*$',
        raw_product)
    manufacturer_conflict = False
    product = raw_product
    if manufacturer:
        company_terms = {
            'pharmaceutical', 'pharmaceuticals', 'pharma', 'laboratories', 'laboratory',
            'inc', 'ltd', 'limited', 'corp', 'corporation', 'company', 'co', 'llc', 'lp',
            'biotech', 'biotechnology', 'biosciences', 'therapeutics', 'healthcare',
            'holdings', 'group',
        }
        company_name = ' '.join(
            term for term in re.findall(r'[^\W_]+', manufacturer.group(1), flags=re.UNICODE)
            if term not in company_terms)
        known_manufacturers = {
            'sagent', 'astrazeneca', 'merck sharp dohme', 'genentech', 'pfizer',
            'hospira', 'bristol myers squibb', 'novartis', 'sandoz', 'fresenius kabi',
            'baxter', 'amgen', 'janssen', 'accord', 'teva', 'mylan', 'viatris',
        }
        manufacturer_conflict = company_name not in known_manufacturers
        product = raw_product[:manufacturer.start()]
    product_name_match = re.search(
        r'(?<![a-z0-9])' + re.escape(wanted) + r'(?![a-z0-9])', product) if wanted else None
    outside_target = (product[:product_name_match.start()] + ' ' + product[product_name_match.end():]
                      if product_name_match else product)
    outside_target = re.sub(
        r'\(\s*' + re.escape(wanted) + r'\s+disodium\s*\)', ' ', outside_target)
    def unsupported_terms(text):
        return [term for term in re.findall(r'[^\W_]+', text, flags=re.UNICODE)
                if not re.fullmatch(r'[0-9]+', term) and term not in FORMULATION_TERMS]
    unsupported_title_terms = unsupported_terms(outside_target)
    brand_group = re.compile(
        r'(?<![a-z0-9])([a-z][a-z0-9]*)\s*\(\s*' + re.escape(wanted)
        + r'(?:\s+disodium)?\s*\)(?![a-z0-9])')
    brand_matches = list(brand_group.finditer(product)) if active or generic_match else []
    brand_conflict = any(
        not recognized or key != wanted
        for key, recognized in map(_identity_name_key, (m.group(1) for m in brand_matches)))
    if (brand_matches and len({m.group(1) for m in brand_matches}) == 1
            and not brand_conflict):
        outside_target = brand_group.sub(' ', product)
        unsupported_title_terms = unsupported_terms(outside_target)
    unresolved_title_terms = []
    for term in unsupported_title_terms:
        key, recognized = _identity_name_key(term)
        if recognized and key == wanted:
            continue
        unresolved_title_terms.append(term)
    product_consistent = not any((
        combination_or_negation, manufacturer_conflict, unresolved_title_terms,
    ))
    product_match = bool(product_name_match and not generic_names and product_consistent)
    # canonical_name may echo the query; require a single-product source declaration.
    matched = matched and product_consistent and (bool(active) or generic_match or product_match)
    if not active and generic_match:
        basis = 'canonical_name_and_generic_names'
    route_values = identity.get('routes') or []
    if isinstance(route_values, str):
        route_values = [route_values]
    if identity.get('route'):
        route_values = [identity['route'], *route_values]
    actual_route = next(iter(route_values), '')
    route_match = not expected_route or any(
        route_key(expected_route) == route_key(route) for route in route_values if route)
    return {'status': 'matched' if matched and route_match else 'mismatch' if known and candidates and all(k for _, k in candidates) else 'needs_identity_review',
            'target_canonical': wanted, 'actual_route': route_key(actual_route),
            'route_matches': route_match, 'jurisdiction': identity.get('jurisdiction'),
            'source_version': identity.get('source_version'), 'identity_basis':basis, 'clinical_approval': False}
