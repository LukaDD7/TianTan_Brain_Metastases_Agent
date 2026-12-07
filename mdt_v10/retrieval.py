"""Real source adapters: local text first, then explicitly planned public lookups."""
from __future__ import annotations

import hashlib
import math
from collections import Counter
from dataclasses import dataclass
import json
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from . import http
from .llm import BudgetExhausted, RequestBudget
from .models import EvidenceCandidate, RetrievalBatch, RetrievalFailure, RetrievalQuery, RetrievalStep


@dataclass(frozen=True)
class LocalPassage:
    corpus_id: str
    start: int
    end: int
    heading: str
    paragraph_start: int
    paragraph_end: int
    source_paragraph_start: int
    source_paragraph_end: int


def _terms(text: str) -> list[str]:
    words = re.findall(r"[a-z][a-z0-9]*|[\u4e00-\u9fff]{2,}", text.casefold())
    stop = {"a", "an", "the", "and", "or", "for", "with", "of", "in", "on", "to",
            "is", "are", "be", "by", "as", "from", "after", "versus", "guideline", "guidelines"}
    return [word for word in words if word not in stop]


def _paragraphs(text: str):
    """Parse physical Markdown blocks without rewriting source text."""
    paragraphs = []
    heading = ""
    bibliography = False
    start = None
    offset = 0
    for line in [*text.splitlines(keepends=True), ""]:
        header = re.match(r"^#{1,6}\s+(.+?)\s*#*\s*$", line.strip())
        if not line.strip() or header:
            if start is not None:
                end = offset
                while end > start and text[end - 1].isspace():
                    end -= 1
                if not bibliography:
                    paragraphs.append((start, end, heading))
                start = None
            if header:
                heading = header.group(1)
                bibliography = heading.casefold().strip(" .:：") in {
                    "references", "bibliography", "参考文献", "参考资料",
                }
        elif start is None:
            start = offset
        offset += len(line)
    return paragraphs


class LocalGuidelines:
    def __init__(self, manifest: Path):
        self.manifest = manifest
        self._documents = None
        self._passages: list[LocalPassage] = []

    def _load(self):
        documents = {}
        manifests = [self.manifest]
        initial = json.loads(self.manifest.read_text(encoding="utf-8"))
        manifests.extend((self.manifest.parent / name).resolve() for name in initial.get("include_manifests", []))
        for manifest in manifests:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            for entry in data["corpora"]:
                if entry.get("tier") != "practice":
                    continue
                path = (manifest.parent / entry["text_path"]).resolve()
                raw = path.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                if entry.get("text_sha256") and entry["text_sha256"] != digest:
                    raise ValueError("local guideline text hash mismatch: " + entry["corpus_id"])
                metadata = {**entry, "path": str(path), "text_sha256": digest}
                documents[entry["corpus_id"]] = (metadata, raw.decode("utf-8"))
        passages = []
        for corpus_id, (_, text) in documents.items():
            paragraphs = _paragraphs(text)
            for index, (start, end, heading) in enumerate(paragraphs):
                # Large physical paragraphs are split at textual boundaries. Every
                # selected window retains exact offsets and is disclosed as partial.
                cursor = start
                while cursor < end:
                    right = min(end, cursor + 4500)
                    if right < end:
                        boundaries = list(re.finditer(r"[.!?。！？;；](?:\s+|$)|\n", text[cursor:right]))
                        right = cursor + boundaries[-1].end() if boundaries else right
                    left_context, right_context = cursor, right
                    # Retain the adjacent sentences across a split so a qualifier
                    # is not lost just because it lacks the query terms.
                    if cursor > start:
                        lower = max(start, cursor - 1000)
                        preceding = list(re.finditer(r"[.!?。！？;；](?:\s+|$)", text[lower:cursor]))
                        left_context = lower + preceding[-2].end() if len(preceding) >= 2 else lower
                    if right < end:
                        upper = min(end, right + 1000)
                        following_sentence = re.search(r"[.!?。！？;；](?:\s+|$)", text[right:upper])
                        right_context = right + following_sentence.end() if following_sentence else upper
                    if cursor == start and index > 0:
                        previous = paragraphs[index - 1]
                        if previous[2] == heading and right_context - previous[0] <= 6500:
                            left_context = previous[0]
                    if right == end and index + 1 < len(paragraphs):
                        following = paragraphs[index + 1]
                        if following[2] == heading and following[1] - left_context <= 6500:
                            right_context = following[1]
                    passages.append(LocalPassage(corpus_id, left_context, right_context, heading, cursor, right, start, end))
                    cursor = right
        self._documents, self._passages = documents, passages

    def catalog(self, *, timeout_seconds: float):
        if self._documents is None:
            self._load()
        return [{
            "corpus_id": corpus_id, "title": metadata.get("title") or corpus_id,
            "tumor_scope": metadata.get("tumor_scope", []),
            "publication_date": metadata.get("published_at"),
        } for corpus_id, (metadata, _) in self._documents.items()]

    def search(self, query: str, *, timeout_seconds: float, corpus_ids=None):
        if self._documents is None:
            self._load()
        if corpus_ids and set(corpus_ids) - self._documents.keys():
            raise ValueError("unknown requested local corpus IDs")
        passages = [p for p in self._passages if not corpus_ids or p.corpus_id in corpus_ids]
        query_terms = set(_terms(query))
        if not query_terms:
            return []
        counts = [Counter(_terms(self._documents[p.corpus_id][1][p.paragraph_start:p.paragraph_end])) for p in passages]
        document_frequency = Counter(term for count in counts for term in count)
        average_length = sum(sum(count.values()) for count in counts) / max(1, len(counts))
        ranked = []
        for passage, count in zip(passages, counts):
            matched = query_terms & count.keys()
            if not matched:
                continue
            length = sum(count.values())
            score = sum(
                math.log(1 + (len(counts) - document_frequency[term] + 0.5) / (document_frequency[term] + 0.5))
                * count[term] * 2.2 / (count[term] + 1.2 * (0.25 + 0.75 * length / max(1, average_length)))
                for term in matched
            )
            body = self._documents[passage.corpus_id][1][passage.paragraph_start:passage.paragraph_end].strip()
            # These are document-layout hints only, never clinical validation.
            if body.endswith("?") or re.match(r"(?i)^(?:figure|table|abbreviations)\s*[\d.:]", body):
                score *= 0.25
            if re.match(r"(?i)^recommendations?\b", body):
                score *= 1.5
            ranked.append((score, passage))
        ranked.sort(key=lambda row: (-row[0], row[1].corpus_id, row[1].start))
        selected = []
        for _, passage in ranked:
            if any(p.corpus_id == passage.corpus_id and max(p.start, passage.start) < min(p.end, passage.end) for p in selected):
                continue
            selected.append(passage)
            if len(selected) == 3:
                break
        return selected

    def read(self, hit: LocalPassage, *, timeout_seconds: float):
        metadata, _ = self._documents[hit.corpus_id]
        raw = Path(metadata["path"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != metadata["text_sha256"]:
            raise ValueError("guideline changed between search and read")
        text = raw.decode("utf-8")
        start_line = text.count("\n", 0, hit.start) + 1
        end_line = text.count("\n", 0, max(hit.start, hit.end - 1)) + 1
        coverage = "complete" if hit.start <= hit.source_paragraph_start and hit.end >= hit.source_paragraph_end else "partial"
        pdf_page = f';pdf_page={metadata["pdf_page"]}' if metadata.get("pdf_page") else ""
        return EvidenceCandidate(
            source_type="guideline", title=(metadata.get("title") or hit.corpus_id) + " — " + hit.heading,
            locator=f'{metadata["path"]}#L{start_line}-L{end_line};chars={hit.start}:{hit.end};matched_chars={hit.paragraph_start}:{hit.paragraph_end};paragraph_chars={hit.source_paragraph_start}:{hit.source_paragraph_end};paragraph_coverage={coverage}{pdf_page}',
            excerpt=text[hit.start:hit.end], publication_date=metadata.get("published_at"),
        )

    def passage_key(self, hit: LocalPassage):
        metadata, _ = self._documents[hit.corpus_id]
        return metadata["text_sha256"], hit.start, hit.end


class LiveEvidenceProvider:
    def __init__(self, manifest: Path, *, external_tools=()):
        self.local = LocalGuidelines(manifest)
        self.external_tools = set(external_tools)
        self.seen_public_requests: set[str] = set()
        self.public_responses = {}
        self.deduplicated_reads = 0

    def catalog(self, *, timeout_seconds: float):
        return self.local.catalog(timeout_seconds=timeout_seconds)

    @staticmethod
    def _attempt(query, name, function):
        result = RetrievalBatch()
        try:
            result.candidates.extend(function())
            if not result.candidates:
                result.failures.append(RetrievalFailure(query=query.query, kind="no_results", error=f"{name}: no readable evidence"))
        except Exception as exc:
            kind = "source_error"
            if isinstance(exc, BudgetExhausted):
                kind = "budget_exhausted"
            elif isinstance(exc, TimeoutError):
                kind = "timeout"
            elif isinstance(exc, http.HTTPRequestError):
                kind = "no_results" if name == "label" and exc.status_code == 404 else "network_error"
            elif isinstance(exc, PermissionError):
                kind = "privacy_denied"
            result.failures.append(RetrievalFailure(query=query.query, kind=kind, error=f"{name}: {type(exc).__name__}: {exc}"))
        return result

    def retrieve_scheduled(self, queries, *, budget, clinical_as_of=None, knowledge_cutoff=None):
        """One base read per question, then planned external work, then spare reads.

        The fixed ordering reserves external capacity without fixed per-service
        quotas. Empty/disabled/cached operations automatically leave it for later
        tasks. All real operations still use the same RequestBudget.
        """
        self.seen_public_requests.clear()
        self.public_responses.clear()
        self.deduplicated_reads = 0
        hits_by_query, read_cache, external_cache = {}, {}, {}

        def read(hit):
            key = self.local.passage_key(hit)
            if key not in read_cache:
                read_cache[key] = budget.run_tool("local_guideline_read", lambda timeout: self.local.read(hit, timeout_seconds=timeout))
            else:
                self.deduplicated_reads += 1
            return read_cache[key]

        def baseline(index, query):
            hits = budget.run_tool("local_guideline_search", lambda timeout: self.local.search(query.query, timeout_seconds=timeout, corpus_ids=query.corpus_ids))
            hits_by_query[index] = hits
            if hits:
                yield read(hits[0])

        def step(query, source_type, phase, planned_calls, function):
            start = len(budget.tool_operations)
            batch = function()
            indices = list(range(start, len(budget.tool_operations)))
            reason = "; ".join(f.error for f in batch.failures) or None
            if phase == "supplement" and batch.failures and all(f.kind == "budget_exhausted" for f in batch.failures):
                # Optional extra reads do not imply the base question failed.
                batch.failures = []
                status = "skipped"
            elif batch.candidates:
                status = "partial" if batch.failures else "completed" if indices else "reused"
            elif any(f.kind != "no_results" for f in batch.failures):
                status = "failed" if indices else "skipped"
            else:
                status = "no_results"
            if status == "reused":
                reason = "already read in this run; no additional tool operation"
            return RetrievalStep(query=query.query, source_type=source_type, phase=phase,
                                 planned_tool_calls=planned_calls, status=status, reason=reason,
                                 tool_operation_indices=indices), batch

        local_queries = [(i, q) for i, q in enumerate(queries) if "guideline" in q.source_types]
        for index, query in local_queries:
            yield step(query, "guideline", "baseline", 2,
                       lambda index=index, query=query: self._attempt(query, "local", lambda: baseline(index, query)))

        for query in queries:
            for source_type in ("paper", "label", "database"):
                if source_type not in query.source_types:
                    continue
                planned = query.model_copy(update={"source_types": [source_type]})
                parameters = (sorted(set(query.external_terms)) if source_type == "paper" else query.label_drug
                              if source_type == "label" else query.molecular.model_dump() if query.molecular else None)
                key = json.dumps([source_type, parameters, knowledge_cutoff], sort_keys=True)

                def external(planned=planned, key=key):
                    if key not in external_cache:
                        external_cache[key] = self.retrieve(planned, budget=budget, clinical_as_of=clinical_as_of, knowledge_cutoff=knowledge_cutoff)
                    batch = external_cache[key].model_copy(deep=True)
                    for failure in batch.failures:
                        failure.query = planned.query
                    return batch

                yield step(query, source_type, "external", 2 if source_type == "paper" else 1, external)

        # Round-robin supplementary reads: one question cannot consume every spare.
        for rank in (1, 2):
            for index, query in local_queries:
                hits = hits_by_query.get(index, [])
                if len(hits) > rank:
                    yield step(query, "guideline", "supplement", 1,
                               lambda query=query, hit=hits[rank]: self._attempt(query, "local", lambda: [read(hit)]))

    def retrieve(self, query: RetrievalQuery, *, budget: RequestBudget,
                 clinical_as_of=None, knowledge_cutoff=None) -> RetrievalBatch:
        result = RetrievalBatch()
        routes = [("guideline", "local", self._local), ("paper", "pubmed", self._pubmed),
                  ("label", "label", self._label), ("database", "oncokb", self._oncokb)]
        for source_type, name, adapter in routes:
            if source_type not in query.source_types:
                continue
            if name != "local" and name not in self.external_tools:
                result.failures.append(RetrievalFailure(query=query.query, kind="unavailable", error=f"{name} not enabled"))
                continue
            if name == "oncokb" and not os.environ.get("ONCOKB_API_KEY"):
                result.failures.append(RetrievalFailure(query=query.query, kind="unavailable", error="OncoKB credential unavailable; no request sent"))
                continue
            batch = self._attempt(query, name, lambda: adapter(query, budget, knowledge_cutoff))
            result.candidates.extend(batch.candidates)
            result.failures.extend(batch.failures)
        return result

    def _local(self, query, budget, cutoff):
        hits = budget.run_tool("local_guideline_search", lambda timeout: self.local.search(query.query, timeout_seconds=timeout, corpus_ids=query.corpus_ids))
        for hit in hits:
            yield budget.run_tool("local_guideline_read", lambda timeout, hit=hit: self.local.read(hit, timeout_seconds=timeout))

    def _public_get(self, operation, url, params, budget, headers=None):
        key = json.dumps([url, params], sort_keys=True)
        if key in self.public_responses:
            if operation in {"pubmed_abstract_read", "openfda_label_read", "oncokb_annotate"}:
                self.deduplicated_reads += 1
            return self.public_responses[key]
        if key in self.seen_public_requests:
            return None
        self.seen_public_requests.add(key)
        is_ncbi = url.startswith("https://eutils.ncbi.nlm.nih.gov/")
        response = budget.run_tool(operation, lambda timeout: http.request(
            "POST" if is_ncbi else "GET", url,
            **({"data": params} if is_ncbi else {"params": params}),
            headers=headers, timeout_seconds=timeout,
        ))
        self.public_responses[key] = response
        return response

    def _pubmed(self, query, budget, cutoff):
        # These terms are closed schema enums, never patient strings or the free query.
        if not query.external_terms:
            raise PermissionError("PubMed requires controlled external_terms")
        term = " AND ".join(f'"{term}"' for term in query.external_terms)
        if cutoff:
            term += f' AND ("1800/01/01"[Date - Publication] : "{cutoff.replace("-", "/")}"[Date - Publication])'
        common = {"db": "pubmed"}
        if os.environ.get("NCBI_API_KEY"):
            common["api_key"] = os.environ["NCBI_API_KEY"]
        base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
        response = self._public_get("pubmed_search", base + "esearch.fcgi", {**common, "term": term, "retmode": "json", "retmax": 2}, budget)
        if response is None:
            return []
        search = response.json()
        if search.get("error") or search.get("esearchresult", {}).get("ERROR"):
            raise ValueError("PubMed search returned an API error")
        ids = search.get("esearchresult", {}).get("idlist", [])
        if not ids:
            return []
        if any(not str(item).isdigit() for item in ids):
            raise ValueError("PubMed returned invalid PMID")
        response = self._public_get("pubmed_abstract_read", base + "efetch.fcgi", {**common, "id": ",".join(ids), "retmode": "xml"}, budget)
        if response is None:
            return []
        items = []
        for article in ET.fromstring(response.content).findall(".//PubmedArticle"):
            abstract = "\n".join((node.get("Label", "") + ": " if node.get("Label") else "") + "".join(node.itertext()) for node in article.findall(".//Abstract/AbstractText"))
            if not abstract.strip():
                continue
            title = "".join(article.find(".//ArticleTitle").itertext())
            pmid = article.findtext(".//PMID")
            node = article.find(".//ArticleDate")
            published = None
            if node is not None:
                values = [node.findtext(key) for key in ["Year", "Month", "Day"]]
                if all(values):
                    published = "-".join(value.zfill(2) for value in values)
            items.append(EvidenceCandidate(source_type="paper", title=title, locator=f"PMID:{pmid}#abstract", excerpt=abstract, publication_date=published))
        return items

    def _label(self, query, budget, cutoff):
        if not query.label_drug:
            raise PermissionError("label lookup requires a controlled label_drug")
        response = self._public_get("openfda_label_read", "https://api.fda.gov/drug/label.json", {"search": f'openfda.generic_name:"{query.label_drug}"', "limit": 1}, budget)
        if response is None:
            return []
        items = []
        for label in response.json().get("results", []):
            paragraphs = []
            windows = []
            for field in ["dosage_and_administration", "contraindications", "warnings_and_cautions", "drug_interactions", "use_in_specific_populations"]:
                for paragraph in label.get(field, []):
                    paragraphs.append(field + ":\n" + paragraph[:6000])
                    windows.append(f"{field}:chars=0:{min(6000, len(paragraph))}/{len(paragraph)}")
            if not paragraphs:
                continue
            effective = label.get("effective_time", "")
            published = f"{effective[:4]}-{effective[4:6]}-{effective[6:8]}" if len(effective) == 8 else None
            items.append(EvidenceCandidate(source_type="label", title=query.label_drug + " — FDA label (selected sections, up to 6000 chars each)", locator="openFDA:set_id=" + str(label.get("set_id", label.get("id"))) + "#" + ";".join(windows), excerpt="\n\n".join(paragraphs), publication_date=published))
        return items

    def _oncokb(self, query, budget, cutoff):
        if not query.molecular:
            raise PermissionError("OncoKB requires controlled molecular fields")
        key = os.environ.get("ONCOKB_API_KEY")
        if not key:
            raise ValueError("ONCOKB_API_KEY unavailable")
        fields = query.molecular
        response = self._public_get("oncokb_annotate", "https://www.oncokb.org/api/v1/annotate/mutations/byProteinChange", {"hugoSymbol": fields.gene, "alteration": fields.alteration, "tumorType": fields.tumor_type}, budget, headers={"Authorization": "Bearer " + key})
        if response is None:
            return []
        data = response.json()
        selected = {field: data[field] for field in ["query", "oncogenic", "mutationEffect", "highestSensitiveLevel", "treatments", "geneSummary", "variantSummary", "tumorTypeSummary"] if data.get(field)}
        if not data.get("geneExist") or not data.get("variantExist") or not selected:
            return []
        return [EvidenceCandidate(source_type="database", title=f"OncoKB {fields.gene} {fields.alteration}", locator=f"OncoKB:{fields.gene}:{fields.alteration}:{fields.tumor_type}", excerpt=json.dumps(selected, ensure_ascii=False), publication_date=None)]
