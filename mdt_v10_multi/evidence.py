from __future__ import annotations

import hashlib

import json
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from calendar import month_abbr
from itertools import count
from pathlib import Path
from typing import Literal, get_args

from pydantic import Field

from mdt_v10 import http
from mdt_v10.dates import latest_date
from mdt_v10.evidence import EvidenceRegistry as BaselineRegistry
from mdt_v10.llm import BudgetExhausted, OutputValidationError
from mdt_v10.models import EvidenceCandidate, LabelDrug, StrictModel
from mdt_v10.retrieval import LiveEvidenceProvider

from .models import ClinicalRole, ERef, EvidenceTask, PRef, PublicPaper
from . import transport
from .validation import INLINE_REF, LocalError, is_verbatim_patient_statement, task_problems

LOGGER = logging.getLogger(__name__)

DEFAULT_QUERIES = {
    'shared': 'brain metastases treatment multidisciplinary recommendations',
    'imaging': 'brain metastases MRI imaging comparison leptomeningeal',
    'primary_oncology': 'brain metastases systemic therapy intracranial response disease progression',
    'molecular_pathology': 'brain metastases molecular testing actionable biomarkers',
    'neurosurgery': 'brain metastases surgery mass effect tissue diagnosis symptomatic',
    'radiation': 'brain metastases stereotactic radiotherapy fractionation prior irradiation',
    'oncology_pharmacy': 'brain metastases supportive care drug interaction perioperative bleeding',
}
LABEL_DRUGS = frozenset(get_args(LabelDrug)) | {
    'paclitaxel', 'docetaxel', 'pemetrexed', 'carboplatin', 'cisplatin', 'gemcitabine',
    'methotrexate', 'cytarabine', 'topotecan', 'irinotecan', 'entrectinib', 'repotrectinib',
    'tarlatamab', 'brigatinib', 'ceritinib', 'durvalumab', 'atezolizumab', 'temozolomide',
    'apatinib', 'anlotinib', 'furmonertinib', 'aumolertinib', 'enoxaparin', 'heparin',
    'apixaban', 'rivaroxaban', 'warfarin', 'aspirin', 'clopidogrel', 'valproic acid',
    'mannitol', 'etoposide', 'prednisone', 'pantoprazole', 'folic acid',
    'fluorouracil', 'oxaliplatin', 'leucovorin calcium', 'cetuximab', 'panitumumab', 'regorafenib', 'fruquintinib',
    'paclitaxel albumin-bound', 'tislelizumab-jsgr',
}
# Match verified generic names. Product brands and biosimilar suffixes keep
# their own identities and do not fall back to a reference-product label.
LABEL_ALIASES = {
    '卡培他滨': 'capecitabine', '贝伐珠单抗': 'bevacizumab', '伊立替康': 'irinotecan',
    '盐酸伊立替康': 'irinotecan', 'irinotecan hydrochloride': 'irinotecan',
    '奥沙利铂': 'oxaliplatin', '氟尿嘧啶': 'fluorouracil', '5-fluorouracil': 'fluorouracil',
    '5-fu': 'fluorouracil', '亚叶酸钙': 'leucovorin calcium', 'calcium folinate': 'leucovorin calcium',
    '西妥昔单抗': 'cetuximab', '帕尼单抗': 'panitumumab', '瑞戈非尼': 'regorafenib',
    '呋喹替尼': 'fruquintinib', '左乙拉西坦': 'levetiracetam', '地塞米松': 'dexamethasone',
    '甘露醇': 'mannitol', '叶酸': 'folic acid',
    'nab-paclitaxel': 'paclitaxel albumin-bound',
    '白蛋白紫杉醇': 'paclitaxel albumin-bound', '白蛋白结合型紫杉醇': 'paclitaxel albumin-bound',
}
LABEL_GENERIC_NAMES = {'irinotecan': ('irinotecan', 'irinotecan hydrochloride'),
                       'paclitaxel albumin-bound': ('paclitaxel',)}
ROUTES = {
    'oral': 'ORAL', 'po': 'ORAL', '口服': 'ORAL', 'intravenous': 'INTRAVENOUS', 'iv': 'INTRAVENOUS',
    '静脉': 'INTRAVENOUS', '静滴': 'INTRAVENOUS', '静脉输注': 'INTRAVENOUS', '静脉注射': 'INTRAVENOUS',
    'subcutaneous': 'SUBCUTANEOUS', 'sc': 'SUBCUTANEOUS', '皮下': 'SUBCUTANEOUS',
    'intrathecal': 'INTRATHECAL', '鞘内': 'INTRATHECAL', '鞘注': 'INTRATHECAL',
}
FORMULATION_ALIASES = {
    '片剂': 'tablet', '片': 'tablet', '口服片剂': 'tablet', 'tablets': 'tablet',
    '胶囊': 'capsule', '胶囊剂': 'capsule', '口服胶囊': 'capsule', 'capsules': 'capsule',
    '注射液': 'solution for injection', '注射剂': 'injection',
}
TUMOR_IDENTITIES = {
    'Non-Small Cell Lung Cancer': ('non-small cell lung cancer', 'nsclc', 'luad', 'lusc', 'lung adenocarcinoma', '非小细胞肺癌', '肺腺癌', '肺鳞癌'),
    'Breast Cancer': ('breast cancer', 'breast carcinoma', 'brca', '乳腺癌'),
    'Melanoma': ('melanoma', 'mel', '黑色素瘤'),
    'Colorectal Cancer': ('colorectal cancer', 'colorectal adenocarcinoma', 'colon cancer', 'coad', 'read', 'coadread', '结直肠癌', '结肠癌', '直肠癌'),
}
VARIANT_NEGATION = re.compile(r'阴性|未(?:检出|见|检测)|无(?:明确)?(?:变异|突变|融合|扩增)|待检|negative|not detected|not tested|wild.type|pending', re.I)
LABEL_SECTIONS = ('contraindications', 'drug_interactions', 'warnings_and_cautions',
                  'dosage_and_administration', 'use_in_specific_populations', 'indications_and_usage')


class EvidenceAccess(StrictModel):
    role: ClinicalRole | Literal['shared', 'orchestrator', 'evidence_auditor']
    provider: str
    query: str
    outcome: Literal['read', 'reused', 'search_hit_only', 'empty', 'not_applicable', 'read_failed', 'auth_failed', 'missing', 'not_attempted']
    search_terms: list[str] = Field(default_factory=list)
    detail: str | None = None
    e_refs: list[ERef] = Field(default_factory=list)
    tool_indices: list[int] = Field(default_factory=list)
    p_refs: list[PRef] = Field(default_factory=list)
    phase: str | None = Field(default=None, exclude_if=lambda value: value is None)


class EvidenceRegistry(BaselineRegistry):
    def __init__(self):
        super().__init__()
        self.frozen = False

    @property
    def items(self):
        return [item.model_copy(deep=True) for item in super().items]

    def register(self, candidate):
        if self.frozen:
            raise RuntimeError('evidence registry is frozen')
        return super().register(candidate).model_copy(deep=True)

    def freeze(self):
        self.frozen = True
        return self.items

    def _next_id(self):
        return f'E{int(self._items[-1].id[1:]) + 1:04d}' if self._items else super()._next_id()

    def restore(self, items):
        if self.frozen or self._items:
            raise RuntimeError('evidence can only be restored to an empty registry')
        previous = 0
        keys = set()
        restored = []
        for item in items:
            number = int(item.id[1:])
            key = (item.source_type, item.locator.strip(), item.content_sha256)
            if (number <= previous or key in keys
                    or hashlib.sha256(item.excerpt.encode()).hexdigest() != item.content_sha256):
                raise ValueError('archived evidence has inconsistent identifiers or content fingerprints')
            keys.add(key)
            restored.append(item.model_copy(deep=True))
            previous = number
        self._items = restored
        self._keys = keys


def _publication_date(article):
    dates = []
    for node in [*article.findall('ArticleDate'), *article.findall('Journal/JournalIssue/PubDate')]:
        year = node.findtext('Year', '').strip()
        if not re.fullmatch(r'[0-9]{4}', year):
            continue
        parts = [year]
        month = node.findtext('Month', '').strip()
        if month:
            if not month.isdecimal():
                names = {name.lower(): i for i, name in enumerate(month_abbr) if name}
                if month[:3].lower() not in names:
                    continue
                month = str(names[month[:3].lower()])
            if not re.fullmatch(r'[0-9]{1,2}', month):
                continue
            parts.append(month.zfill(2))
            day = node.findtext('Day', '').strip()
            if day:
                if not re.fullmatch(r'[0-9]{1,2}', day):
                    continue
                parts.append(day.zfill(2))
        value = '-'.join(parts)
        bound = latest_date(value)
        if bound:
            dates.append((bound, value))
    return min(dates)[1] if dates else None


class PublicSource(LiveEvidenceProvider):
    """Use the run's counted HTTP adapter and preserve the identity of the indexed article."""

    def __init__(self, manifest, *, external_tools):
        super().__init__(manifest, external_tools=external_tools)
        self.failed_requests = {}

    def _public_get(self, operation, url, params, budget, headers=None):
        key = (url, json.dumps(params, sort_keys=True))
        if key in self.failed_requests:
            raise self.failed_requests[key]
        try:
            response = super()._public_get(operation, url, params, budget, headers)
        except BudgetExhausted:
            # The HTTP action has not been issued when this stage exhausts its allowance.
            self.seen_public_requests.discard(json.dumps([url, params], sort_keys=True))
            raise
        except (http.HTTPRequestError, TimeoutError) as exc:
            if budget.retryable_failure:
                self.seen_public_requests.discard(json.dumps([url, params], sort_keys=True))
            else:
                self.failed_requests[key] = exc
            raise
        return response

    def read_pubmed(self, terms, budget, cutoff):
        base = 'https://eutils.ncbi.nlm.nih.gov/entrez/eutils/'
        controlled = sorted(set(terms))
        exact = [term.removeprefix('PMID:') for term in controlled if term in get_args(PublicPaper)]
        phrases = [f'"{term}"' for term in controlled if term not in get_args(PublicPaper)]
        if exact:
            uid = ' OR '.join(f'{pmid}[uid]' for pmid in exact)
            phrases.insert(0, f'({uid})' if len(exact) > 1 else uid)
        if cutoff:
            phrases.append(f'("1800/01/01"[Date - Publication] : "{cutoff:%Y/%m/%d}"[Date - Publication])')
        common = {'db': 'pubmed'}
        if key := os.environ.get('NCBI_API_KEY'):
            common['api_key'] = key
        response = self._public_get('pubmed_search', base + 'esearch.fcgi',
            {**common, 'term': ' AND '.join(phrases), 'retmode': 'json', 'retmax': max(2, len(exact))}, budget)
        if response is None:
            raise ValueError('PubMed search response unavailable')
        search = response.json()
        result = search['esearchresult']
        if search.get('error') or result.get('ERROR'):
            raise ValueError('PubMed search returned an API error')
        ids = result['idlist']
        if not isinstance(ids, list) or any(not isinstance(i, str) or not re.fullmatch(r'[0-9]+', i) for i in ids):
            raise ValueError('PubMed search returned an invalid identifier list')
        if exact and not set(ids) <= set(exact):
            raise ValueError('PubMed exact lookup returned an unexpected identifier')
        if not ids:
            return [], []
        response = self._public_get('pubmed_abstract_read', base + 'efetch.fcgi',
                                    {**common, 'id': ','.join(ids), 'retmode': 'xml'}, budget)
        if response is None:
            return ids, []
        items = []
        for citation in ET.fromstring(response.content).findall('./PubmedArticle/MedlineCitation'):
            pmid = citation.findtext('PMID')
            article = citation.find('Article')
            if pmid not in ids or article is None:
                continue
            title_node = article.find('ArticleTitle')
            title = ''.join(title_node.itertext()).strip() if title_node is not None else ''
            sections = []
            for node in article.findall('Abstract/AbstractText'):
                body = ''.join(node.itertext()).strip()
                if body:
                    sections.append(f"{node.get('Label')}: {body}" if node.get('Label') else body)
            if title and sections:
                items.append(EvidenceCandidate(source_type='paper', title=title, locator=f'PMID:{pmid}#abstract',
                    excerpt='\n'.join(sections), publication_date=_publication_date(article)))
        return ids, items


class HTTPBudget:
    def __init__(self, ledger, phase):
        self.ledger = ledger
        self.phase = phase
        self.retryable_failure = False

    def run_tool(self, operation, function):
        self.retryable_failure = False
        if self.ledger.config.budget_mode != 'observe':
            return self.ledger.tool(self.phase, operation, function, network=True)
        progress = transport.RetryProgress()
        last_error = None
        for number in count(1):
            if last_error is not None and progress.remaining() <= 0:
                attempt.retry_decision = 'no_transport_progress'
                self.ledger.checkpoint()
                raise last_error
            attempt = transport.TransportAttempt(number=number, timeouts=http.timeout_settings(
                self.ledger.config.tool_timeout_seconds), duplicate_possible=number > 1)
            failure = None

            def read(timeout):
                nonlocal failure
                started = time.monotonic()
                token = http.observation.set((attempt, None, None, None))
                idle_token = http.inactivity.set(progress)
                try:
                    result = function(timeout)
                    attempt.response_received, attempt.outcome_unknown = True, False
                    attempt.mark('RESPONSE_BODY_RECEIVED')
                    attempt.status = 'COMPLETED'
                    return result
                except (http.HTTPRequestError, OSError) as exc:
                    failure = transport.classify(exc, attempt)
                    attempt.failure_kind, attempt.outcome_unknown = failure.kind, failure.unknown
                    attempt.status = 'OUTCOME_UNKNOWN' if failure.unknown else 'TRANSPORT_FAILED'
                    raise
                except KeyboardInterrupt:
                    attempt.status, attempt.retry_decision = 'OUTCOME_UNKNOWN', 'interrupted'
                    raise
                finally:
                    http.inactivity.reset(idle_token)
                    http.observation.reset(token)
                    attempt.elapsed_ms = round((time.monotonic() - started) * 1000, 3)

            try:
                return self.ledger.tool(self.phase, operation, read, network=True, transport_attempt=attempt)
            except (http.HTTPRequestError, OSError) as exc:
                if failure is None:
                    raise
                last_error = exc
                retryable = failure.retries or failure.kind == 'total_timeout'
                self.retryable_failure = bool(retryable or failure.kind == 'transport_inactivity')
                limit = self.ledger.config.max_transport_retries
                delay = progress.pause(attempt) if retryable else None
                if retryable and limit is not None and number > limit:
                    attempt.retry_decision = 'request_retry_limit'
                    delay = None
                else:
                    attempt.retry_decision = 'retry' if delay is not None else (
                        'no_transport_progress' if retryable or failure.kind == 'transport_inactivity' else 'non_retryable')
                attempt.retry_delay = delay or 0
                self.ledger.checkpoint()
                if delay is None:
                    raise
                try:
                    time.sleep(delay)
                except KeyboardInterrupt:
                    attempt.retry_decision = 'backoff_interrupted'
                    self.ledger.checkpoint()
                    raise


def normalized(text):
    return ' '.join((text or '').casefold().split())


def contains_exact_term(text, term):
    return re.search(r'(?<![a-z0-9])' + re.escape(term) + r'(?![a-z0-9])', text) is not None


def label_identity(component):
    raw_name = normalized(component.name)
    route = ROUTES.get(normalized(component.route))
    form = normalized(component.formulation)
    if route is not None and ROUTES.get(form) == route:
        form = ''
    return LABEL_ALIASES.get(raw_name, raw_name), route, FORMULATION_ALIASES.get(form, form)


def matches_label_form(form, text):
    if not form:
        return True
    text = normalized(text)
    if form == 'solution for injection':
        return contains_exact_term(text, 'solution') and not re.search(
            r'\b(?:powder|lyophiliz\w*|suspension|emulsion|liposom\w*)\b', text,
        )
    if form in {'tablet', 'capsule'}:
        text = re.sub(r'\b(?:tablet|capsule)[ -]shaped\b', '', text)
    variants = (form, form + 's') if form in {'tablet', 'capsule'} else (form,)
    return any(contains_exact_term(text, term) for term in variants)


def _compact_excerpt(excerpt, limit):
    if len(excerpt) <= limit:
        return excerpt
    prefix = excerpt[:limit]
    # Retain exact bytes and stop at a paragraph, sentence or line boundary where possible.
    stops = list(re.finditer(r'[。！？]|[.!?](?=\s)|\n', prefix))
    return prefix[:stops[-1].end()] if stops and stops[-1].end() > limit // 2 else prefix


def _as_window(candidate, limit):
    excerpt = _compact_excerpt(candidate.excerpt, limit)
    if excerpt == candidate.excerpt:
        return candidate
    return candidate.model_copy(update={
        'excerpt': excerpt, 'locator': f'{candidate.locator};excerpt_chars=0:{len(excerpt)}/{len(candidate.excerpt)}',
    })


class RunEvidence:
    def __init__(self, config, budget, *, knowledge_cutoff, clinical_as_of, spans, save):
        self.config, self.budget = config, budget
        self.source = PublicSource(Path(config.guideline_manifest), external_tools=config.external_tools)
        self.knowledge_cutoff = latest_date(knowledge_cutoff)
        self.clinical_as_of = latest_date(clinical_as_of)
        self.patient_sources = {span.id: span.text for span in spans}
        self.save = save
        self.registry = EvidenceRegistry()
        self.records: list[EvidenceAccess] = []
        self.query_cache = {}
        self.passage_cache = {}
        self.catalog = []
        self.frozen = False

    def load_catalog(self):
        try:
            self.catalog = self.budget.tool('prepare', 'local_guideline_catalog',
                                            lambda timeout: self.source.catalog(timeout_seconds=timeout))
        except (OSError, ValueError, KeyError, TypeError, BudgetExhausted, TimeoutError) as exc:
            self._append(EvidenceAccess(role='shared', provider='guideline', query='本地指南目录',
                                        outcome='not_attempted' if isinstance(exc, BudgetExhausted) else 'read_failed', phase='prepare',
                                        detail=type(exc).__name__))
        return self.catalog

    def validate_preparation(self, preparation, *, visible_catalog):
        if not (preparation.patient_findings or preparation.actual_medications or preparation.evidence_tasks
                or preparation.decision_gaps or preparation.limitations):
            raise OutputValidationError('preparation requires a sourced finding, evidence plan, or explicit limitation')
        self.validate_queries(preparation.evidence_tasks, visible_catalog, field='evidence_tasks')
        return preparation

    def validate_queries(self, queries, catalog, *, field='queries'):
        known_ids = {item['corpus_id'] for item in catalog}
        problems = [issue for i, task in enumerate(queries)
                    for issue in task_problems(task.model_dump(), (field, i), known_ids)]
        if problems:
            raise LocalError(*problems)

    def _append(self, record):
        self.records.append(record)
        self.save('sources/retrieval.json', self.records)
        LOGGER.info('evidence %s %s %s sources=%s operations=%s', record.role, record.provider,
                    record.outcome, len(record.e_refs), len(record.tool_indices))

    def _record(self, role, provider, query, phase, operation, *, params, p_refs=(), search_terms=()):
        if self.frozen:
            raise RuntimeError('retrieval after the evidence snapshot was frozen')
        key = (provider, json.dumps(params, sort_keys=True), self.clinical_as_of, self.knowledge_cutoff)
        start = len(self.budget.tool_operations)
        detail = None
        ids = []
        new_source = False
        cacheable = True
        if key in self.query_cache:
            prior = self.query_cache[key]
            ids, detail = prior.e_refs, prior.detail
            outcome = 'reused' if ids else prior.outcome
            if prior.outcome == 'auth_failed':
                outcome, detail = 'not_attempted', '本次运行已有 OncoKB 鉴权失败记录。'
        else:
            try:
                candidates, outcome, detail = operation()
                for candidate in candidates:
                    published = latest_date(candidate.publication_date)
                    if self.knowledge_cutoff and (published is None or published > self.knowledge_cutoff):
                        detail = '来源日期未知或晚于本次知识截止。'
                        continue
                    previous_duplicates = self.registry.duplicated_sources
                    identifier = self.registry.register(candidate).id
                    new_source = new_source or previous_duplicates == self.registry.duplicated_sources
                    if identifier not in ids:
                        ids.append(identifier)
                if ids:
                    outcome = 'read' if new_source else 'reused'
                elif candidates:
                    outcome = 'not_applicable'
            except BudgetExhausted:
                cacheable = False
                outcome = 'search_hit_only' if len(self.budget.tool_operations) > start else 'not_attempted'
                detail = '本阶段证据配额已用尽。'
            except http.HTTPRequestError as exc:
                if provider == 'oncokb' and exc.status_code in {401, 403}:
                    outcome, detail = 'auth_failed', f'OncoKB HTTP {exc.status_code}，本次鉴权未通过。'
                else:
                    outcome, detail = 'read_failed', str(exc)
                    cacheable = self.config.budget_mode != 'observe' or exc.status_code in (401, 403, 404)
            except (OSError, ValueError, LookupError, TypeError, AttributeError, TimeoutError, ET.ParseError) as exc:
                outcome, detail = 'read_failed', type(exc).__name__
                cacheable = self.config.budget_mode != 'observe' or not isinstance(exc, OSError)
        row = EvidenceAccess(role=role, provider=provider, query=query, outcome=outcome, detail=detail, e_refs=ids,
                             tool_indices=list(range(start + 1, len(self.budget.tool_operations) + 1)), p_refs=list(p_refs),
                             search_terms=list(search_terms), phase=phase)
        if new_source:
            self.save('sources/evidence.json', self.registry.items)
        if cacheable and key not in self.query_cache and outcome != 'not_attempted':
            self.query_cache[key] = row
        self._append(row)
        return row

    def _local(self, task, phase):
        if not self.catalog:
            return [], 'missing', '本地目录没有可用原文。'
        hits = self.budget.tool(phase, 'local_guideline_search', lambda timeout: self.source.local.search(
            task.query, timeout_seconds=timeout, corpus_ids=task.corpus_ids))
        if not hits:
            return [], 'empty', None
        for hit in hits:
            key = (hit.corpus_id, *self.source.local.passage_key(hit), hit.paragraph_start, hit.paragraph_end, 1800)
            if key not in self.passage_cache:
                candidate = self.budget.tool(phase, 'local_guideline_read',
                                             lambda timeout: self.source.local.read(hit, timeout_seconds=timeout))
                # The match can lie near the end of a long context window. Keep its
                # beginning in the excerpt and record the exact range read for E.
                matched = hit.paragraph_start - hit.start
                left = max(0, matched - 350)
                if left:
                    excerpt = _compact_excerpt(candidate.excerpt[left:], 1800)
                    candidate = candidate.model_copy(update={
                        'excerpt': excerpt, 'locator': f'{candidate.locator};excerpt_chars={left}:{left + len(excerpt)}/{len(candidate.excerpt)}',
                    })
                else:
                    candidate = _as_window(candidate, 1800)
                self.passage_cache[key] = candidate
            candidate = self.passage_cache[key]
            published = latest_date(candidate.publication_date)
            if self.knowledge_cutoff and (published is None or published > self.knowledge_cutoff):
                continue
            return [candidate], 'read', None
        return [], 'not_applicable', '命中文献日期未知或晚于本次知识截止。'

    def _pubmed(self, task, phase):
        if 'pubmed' not in self.source.external_tools:
            return [], 'not_attempted', 'PubMed 未在本次运行配置启用。'
        candidates = []
        excluded = False
        ids, rows = self.source.read_pubmed(task.external_terms, HTTPBudget(self.budget, phase), self.knowledge_cutoff)
        for row in rows:
            content = re.sub(r'(?m)^\s*[^:\n]{1,60}:\s*$', '', row.excerpt).strip()
            if not re.search(r'\w', content):
                continue
            published = latest_date(row.publication_date)
            if self.knowledge_cutoff and (published is None or published > self.knowledge_cutoff):
                excluded = True
                continue
            candidates.append(row)
        if excluded and not candidates:
            return [], 'not_applicable', '摘要日期未知或晚于本次知识截止。'
        outcome = 'search_hit_only' if ids else 'empty'
        return candidates, outcome, None

    def _oncokb(self, task, phase):
        if any(row.provider == 'oncokb' and row.outcome == 'auth_failed' for row in self.records):
            return [], 'not_attempted', '本次运行已有 OncoKB 鉴权失败记录。'
        if 'oncokb' not in self.source.external_tools or not os.environ.get('ONCOKB_API_KEY'):
            return [], 'not_attempted', 'OncoKB 未启用或授权凭据不可用。'
        if self.knowledge_cutoff:
            return [], 'not_applicable', '在线介面未提供可锁定到知识截止的快照。'
        fields = task.molecular
        if fields is None or not task.p_refs:
            return [], 'missing', '缺少有患者来源的明确变异。'
        source_text = normalized(' '.join(self.patient_sources[ref] for ref in task.p_refs))
        gene_pattern = r'(?<![a-z0-9])' + re.escape(fields.gene.casefold()) + r'(?![a-z0-9])'
        alteration_tokens = {
            'exon 19 deletion': ('exon 19 deletion', '19del', '19外显子缺失', '19号外显子缺失'),
            'exon 14 skipping': ('exon 14 skipping', '14跳跃', '14外显子跳跃'),
            'fusion': ('fusion', '融合'), 'amplification': ('amplification', '扩增'),
        }
        if not any(re.search(r'(?<![a-z0-9])' + re.escape(alias) + r'(?![a-z0-9])', source_text)
                   for alias in TUMOR_IDENTITIES[fields.tumor_type] if alias not in {'read', 'mel'}):
            return [], 'not_applicable', '指定 P 中未核对到匹配的癌种。'
        tokens = alteration_tokens.get(fields.alteration, (fields.alteration.casefold(),))
        segments = [segment for ref in task.p_refs for segment in re.split(r'[，。；;]', normalized(self.patient_sources[ref]))]
        valid_segments = [segment for segment in segments if re.search(gene_pattern, segment)
                          and any(contains_exact_term(segment, token) for token in tokens)
                          and not VARIANT_NEGATION.search(segment)]
        if not valid_segments:
            return [], 'missing', '指定 P 中没有可核对的明确阳性变异。'
        base = 'https://www.oncokb.org/api/v1/annotate/'
        params = {'hugoSymbol': fields.gene, 'tumorType': fields.tumor_type}
        if fields.alteration == 'amplification':
            path = 'copyNumberAlterations'
            params['copyNameAlterationType'] = 'AMPLIFICATION'
        elif fields.alteration == 'fusion':
            if not fields.partner or not any(re.search(r'(?<![a-z0-9])' + re.escape(fields.partner.casefold()) + r'(?![a-z0-9])', segment) for segment in valid_segments):
                return [], 'missing', '融合注解需要明确的融合伴侣及已确认的来源。'
            path = 'structuralVariants'
            params = {'hugoSymbolA': fields.partner, 'hugoSymbolB': fields.gene,
                      'structuralVariantType': 'FUSION', 'isFunctionalFusion': 'true', 'tumorType': fields.tumor_type}
        else:
            path = 'mutations/byProteinChange'
            params['alteration'] = fields.alteration
        response = self.source._public_get('oncokb_annotate', base + path, params, HTTPBudget(self.budget, phase),
                                          headers={'Authorization': 'Bearer ' + os.environ['ONCOKB_API_KEY']})
        if response is None:
            return [], 'empty', None
        record = response.json()
        if not record.get('geneExist') or not record.get('variantExist'):
            return [], 'empty', '未取得该基因与变异的肯定注解。'
        echo = record.get('query') or {}
        genelike = [('hugoSymbolA', 'geneA', fields.partner), ('hugoSymbolB', 'geneB', fields.gene)] if fields.alteration == 'fusion' else [('hugoSymbol', 'gene', fields.gene)]
        for key, nested, expected in genelike:
            value = echo.get(key) or (echo.get(nested) or {}).get('hugoSymbol')
            if normalized(value) != normalized(expected):
                return [], 'not_applicable', '返回注解未核对到请求的基因身份。'
        tumor = normalized(echo.get('tumorType'))
        alteration = normalized(echo.get('alteration') or echo.get('copyNameAlterationType') or
                                echo.get('structuralVariantType')).removeprefix('p.')
        if tumor not in TUMOR_IDENTITIES[fields.tumor_type] or alteration not in tokens:
            return [], 'not_applicable', '返回注解未核对到请求的变异或肿瘤范围。'
        details = {key: record[key] for key in ('query', 'dataVersion', 'lastUpdate', 'oncogenic', 'mutationEffect',
                   'highestSensitiveLevel', 'treatments', 'geneSummary', 'variantSummary') if record.get(key)}
        locator = ':'.join(('OncoKB', fields.gene, fields.partner or '', fields.alteration, fields.tumor_type,
                            str(record.get('dataVersion') or 'version-unreported')))
        if not (details.keys() - {'query', 'dataVersion', 'lastUpdate'}):
            return [], 'empty', '注解记录缺少可引用内容。'
        return [EvidenceCandidate(source_type='database', title='OncoKB variant annotation', locator=locator,
                                  excerpt=json.dumps(details, ensure_ascii=False, separators=(',', ':')))], 'read', None

    def _task(self, task, phase, *, role=None):
        if task.provider == 'guideline':
            params = [normalized(task.query), sorted(task.corpus_ids), 1800]
            operation = self._local
        elif task.provider == 'pubmed':
            params = [sorted(set(task.external_terms)), 'abstract']
            operation = self._pubmed
        else:
            params = [task.molecular.model_dump(mode='json') if task.molecular else None, sorted(task.p_refs)]
            operation = self._oncokb
        role = role or task.role
        row = self._record(role, task.provider, task.query, phase, lambda: operation(task, phase),
                           params=params, p_refs=task.p_refs, search_terms=task.external_terms if task.provider == 'pubmed' else ())
        if (task.provider == 'pubmed' and row.outcome == 'empty' and task.fallback_terms
                and set(task.fallback_terms) != set(task.external_terms)):
            alternate = task.model_copy(update={'external_terms': task.fallback_terms, 'fallback_terms': [],
                                                'query': task.fallback_purpose or task.query, 'fallback_purpose': None})
            return self._task(alternate, phase, role=role)
        return row

    def supplement(self, role, phase, plan):
        return {ref for query in plan.queries for ref in self._task(query, phase, role=role).e_refs}

    def retrieve(self, phase, roles, tasks):
        # Give each role one first read before supplementary tasks use phase capacity.
        by_role = {role: [task for task in tasks if task.role == role] for role in roles}
        for role, queue in by_role.items():
            local = next((task for task in queue if task.provider == 'guideline'), None)
            if local is None:
                local = EvidenceTask(role=role, query=DEFAULT_QUERIES[role], provider='guideline')
            else:
                queue.remove(local)
            self._task(local, phase)
        while any(by_role.values()):
            for queue in by_role.values():
                if queue:
                    self._task(queue.pop(0), phase)

    def _label(self, component, phase):
        drug, route, formulation = label_identity(component)
        if drug not in LABEL_DRUGS:
            return [], 'missing', '缺少受控通用名或本地适用说明书。'
        if route is None:
            return [], 'missing', '给药途径未确认或未匹配受控词表。'
        if 'label' not in self.source.external_tools:
            return [], 'not_attempted', 'openFDA 未在本次运行配置启用。'
        names_allowed = LABEL_GENERIC_NAMES.get(drug, (drug,))
        names_query = ' OR '.join(f'openfda.generic_name.exact:"{name.upper()}"' for name in names_allowed)
        params = {'search': f'({names_query}) AND openfda.route.exact:"{route}"',
                  'limit': 12, 'sort': 'effective_time:desc'}
        if drug == 'paclitaxel albumin-bound':
            params['search'] += ' AND dosage_forms_and_strengths:"albumin-bound"'
        if self.knowledge_cutoff:
            end = self.knowledge_cutoff.strftime('%Y%m%d')
            params['search'] += f' AND effective_time:[19000101 TO {end}]'
        try:
            response = self.source._public_get('openfda_label_read', 'https://api.fda.gov/drug/label.json', params,
                                              HTTPBudget(self.budget, phase))
        except http.HTTPRequestError as exc:
            if exc.status_code == 404:
                return [], 'empty', 'openFDA 没有匹配命中。'
            raise
        if response is None:
            return [], 'empty', None
        labels = response.json().get('results', [])
        for label in labels:
            identity = label.get('openfda') or {}
            names = {normalized(name) for name in identity.get('generic_name', [])}
            routes = {name.upper() for name in identity.get('route', [])}
            products = identity.get('brand_name', [])
            effective = str(label.get('effective_time', ''))
            published = f'{effective[:4]}-{effective[4:6]}-{effective[6:]}' if re.fullmatch(r'\d{8}', effective) else None
            version = latest_date(published)
            if (not names or not names <= set(names_allowed) or routes != {route} or not label.get('set_id') or version is None
                    or self.knowledge_cutoff and (version is None or version > self.knowledge_cutoff)):
                continue
            label_form = label.get('dosage_forms_and_strengths', [])
            form_text = ' '.join(label_form)
            if drug in {'paclitaxel', 'paclitaxel albumin-bound'}:
                albumin_bound = 'albumin-bound' in normalized(form_text)
                if albumin_bound != (drug == 'paclitaxel albumin-bound') or not form_text.strip():
                    continue
            if not matches_label_form(formulation, form_text):
                continue
            sections = []
            windows = []
            for section in LABEL_SECTIONS:
                original = '\n'.join(label.get(section, []))
                if original.strip():
                    excerpt = _compact_excerpt(original, 450)
                    sections.append(f'{section}\n{excerpt}')
                    windows.append(f'{section}:0:{len(excerpt)}/{len(original)}')
            if not sections:
                continue
            identity_line = f'generic_name={drug}; brand_name={", ".join(products)}; route={", ".join(sorted(routes))}'
            if form_text:
                sections.insert(0, f'dosage_forms_and_strengths\n{form_text}')
                windows.insert(0, f'dosage_forms_and_strengths:0:{len(form_text)}/{len(form_text)}')
            return [EvidenceCandidate(source_type='label', title=f'{drug} FDA label (US, selected windows)',
                                      locator=f'openFDA:set_id={label["set_id"]};version={effective}#' + ';'.join(windows),
                                      excerpt=identity_line + '\n\n' + '\n\n'.join(sections), publication_date=published)], 'read', None
        return [], 'not_applicable' if labels else 'empty', '未读到匹配成分、途径、制剂和时间范围的适用版本。'

    def labels(self, targets, *, phase='oncology_pharmacy'):
        seen = set()
        for target in targets:
            for component in target.components:
                key = label_identity(component)
                scope = (*key, normalized(component.route) if not key[1] else '', tuple(sorted(target.p_refs)))
                if scope in seen:
                    continue
                seen.add(scope)
                self._record('oncology_pharmacy', 'openfda', component.name, phase,
                             lambda: self._label(component, phase),
                             params=[*scope[:-1], 'US label', LABEL_SECTIONS, 450], p_refs=target.p_refs)

    def view(self, role, upstream=()):
        # The handoff catalog also names pharmacy types, which depend on evidence retrieval.
        from .fields import handoff_dump

        def references(node):
            if isinstance(node, dict):
                for field, child in node.items():
                    if field != 'statement' or not is_verbatim_patient_statement(node, self.patient_sources):
                        yield from references(child)
            elif isinstance(node, list):
                for child in node:
                    yield from references(child)
            elif isinstance(node, str):
                yield from INLINE_REF.findall(node)

        identifiers = {ref for row in self.records if row.role in {'shared', role} for ref in row.e_refs}
        for item in upstream:
            if item.opinion is not None:
                visible = handoff_dump(item.opinion, exclude_none=True, exclude_defaults=True)
                identifiers.update(set(item.record.e_refs).intersection(references(visible)))
        return [item for item in self.registry.items if item.id in identifiers]

    def coverage(self, role=None):
        return [row.model_dump(mode='json', include={'role', 'provider', 'query', 'outcome', 'search_terms', 'detail', 'e_refs'}, exclude_none=True) for row in self.records
                if role is None or row.role in {'shared', role}]

    def freeze(self):
        self.frozen = True
        return self.registry.freeze()
