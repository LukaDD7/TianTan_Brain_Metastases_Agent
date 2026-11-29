"""Real source adapters: local text first, then explicitly planned public lookups."""
from __future__ import annotations

import hashlib
import json
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from . import http
from .llm import BudgetExhausted, RequestBudget
from .models import EvidenceCandidate, RetrievalBatch, RetrievalFailure, RetrievalQuery


class LocalGuidelines:
    def __init__(self, manifest: Path):
        self.manifest = manifest
        self._documents: dict[str, tuple[dict, list[str]]] | None = None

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
                documents[entry["corpus_id"]] = (metadata, raw.decode("utf-8").splitlines())
        self._documents = documents

    def search(self, query: str, *, timeout_seconds: float):
        if self._documents is None:
            self._load()
        tokens = set(re.findall(r"[a-z][a-z0-9-]+|[\u4e00-\u9fff]{2,}", query.casefold()))
        tokens -= {"the", "and", "for", "with", "of", "in", "or", "guideline", "guidelines"}
        if not tokens:
            return []
        hits = []
        for corpus_id, (_, lines) in self._documents.items():
            for start in range(0, len(lines), 12):
                end = min(len(lines), start + 36)
                text = "\n".join(lines[start:end]).casefold()
                score = sum(term in text for term in tokens)
                if score >= max(1, (len(tokens) + 1) // 2):
                    hits.append((score, corpus_id, start + 1, end))
        hits.sort(key=lambda hit: (-hit[0], hit[1], hit[2]))
        selected = []
        for _, corpus_id, start, end in hits:
            if any(cid == corpus_id and max(start, a) <= min(end, b) for cid, a, b in selected):
                continue
            selected.append((corpus_id, start, end))
            if len(selected) == 2:
                break
        return selected

    def read(self, hit, *, timeout_seconds: float):
        corpus_id, start, end = hit
        metadata, _ = self._documents[corpus_id]
        raw = Path(metadata["path"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != metadata["text_sha256"]:
            raise ValueError("guideline changed between search and read")
        text = "\n".join(raw.decode("utf-8").splitlines()[start-1:end])
        excerpt = text[:6000]
        locator = f'{metadata["path"]}#L{start}-L{end}'
        if len(text) > len(excerpt):
            locator += f";excerpt_chars=0:{len(excerpt)} (window truncated)"
        return EvidenceCandidate(
            source_type="guideline", title=metadata.get("title") or corpus_id,
            locator=locator, excerpt=excerpt,
            publication_date=metadata.get("published_at"),
        )


class LiveEvidenceProvider:
    def __init__(self, manifest: Path, *, external_tools=()):
        self.local = LocalGuidelines(manifest)
        self.external_tools = set(external_tools)
        self.seen_public_requests: set[str] = set()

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
            try:
                previous_count = len(result.candidates)
                result.candidates.extend(adapter(query, budget, knowledge_cutoff))
                if len(result.candidates) == previous_count:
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

    def _local(self, query, budget, cutoff):
        hits = budget.run_tool("local_guideline_search", lambda timeout: self.local.search(query.query, timeout_seconds=timeout))
        for hit in hits:
            yield budget.run_tool("local_guideline_read", lambda timeout, hit=hit: self.local.read(hit, timeout_seconds=timeout))

    def _public_get(self, operation, url, params, budget, headers=None):
        key = json.dumps([url, params], sort_keys=True)
        if key in self.seen_public_requests:
            return None
        self.seen_public_requests.add(key)
        is_ncbi = url.startswith("https://eutils.ncbi.nlm.nih.gov/")
        return budget.run_tool(operation, lambda timeout: http.request(
            "POST" if is_ncbi else "GET", url,
            **({"data": params} if is_ncbi else {"params": params}),
            headers=headers, timeout_seconds=timeout,
        ))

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
