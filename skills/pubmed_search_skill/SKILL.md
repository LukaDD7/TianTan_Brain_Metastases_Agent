---
name: pubmed-search
description: "Deterministic NCBI PubMed literature search that returns PMIDs and abstracts. MAY be called as fallback when NCCN guidelines and OncoKB have no answer, or when CNS-specific efficacy data is needed to differentiate between multiple guideline-recommended drugs. The SA synthesizes conclusions from returned abstracts — conclusions must NOT be inferred from training data."
allowed_tools: ["pubmed_search_skill"]
---

## Deterministic Query Tool — NOT Latent Reasoning

This skill performs a deterministic API query to NCBI PubMed. The tool returns PMIDs and abstracts.
The SA agent reads those abstracts and synthesizes conclusions using Latent reasoning. The SA must NOT substitute training-data knowledge for the actual search results.

---

## MUST CALL WHEN

- NCCN guidelines AND OncoKB both lack a specific answer (e.g., rare mutation, atypical tumor type).
- Multiple drugs are guideline-recommended and you need recent head-to-head or CNS-specific efficacy data to differentiate them (e.g., "Drug A vs. Drug B for iORR in brain metastases").
- A drug's CNS penetration or intracranial response rate is not present in the CNS drug database.
- Emerging therapies (ADCs, bispecifics, novel combinations) are being considered for a refractory patient.
- The most recent evidence (last 2–3 years) is needed for a drug whose guidelines may be outdated.

---

## MUST NOT infer from training data

- Clinical trial outcomes, response rates, or PFS data for specific drugs — retrieve and cite from actual PMIDs.
- Whether a drug has demonstrated CNS activity — look it up.
- Whether a query has already been run in this session — check conversation context before re-running.
- Clinical conclusions from abstracts — do not shortcut: read the returned abstract, then synthesize.

---

## Query Protocol

Call the registered Python tool directly. Do not use shell, `execute`, or the legacy script path in V9.

```python
pubmed_search_skill(query="{FOCUSED_QUERY}", max_results=5)
```

### Query Construction Rules

Always apply MeSH terms and publication type filters to reduce noise:

| Objective | Query Template |
|---|---|
| Compare drug efficacy in CNS | `"Drug A" AND "Drug B" AND "Brain Metastases"[Mesh] AND "Clinical Trial"[ptyp]` |
| CNS penetration / BBB data | `"Drug Name" AND ("Blood-Brain Barrier"[Mesh] OR "Cerebrospinal Fluid"[Title/Abstract])` |
| Resistance to a drug | `"{Mutation}" AND "{Drug}" AND "Resistance" AND "2023"[Date - Publication] : "3000"[Date - Publication]` |
| Rare tumor type or VUS | `"{Rare Primary}" AND "Brain Metastases" AND "Case Reports"[ptyp]` |
| Emerging therapy | `"Brain Metastases"[Mesh] AND ("Antibody-Drug Conjugates"[Mesh] OR "{Novel Drug}")` |

### Fallback Hierarchy (query discipline)

1. Run the primary focused query.
2. If zero results: simplify by removing MeSH specificity or date filters and re-run once.
3. If still zero results: do not run further permutations — state "No PubMed evidence found" and proceed.
4. Never run the same query twice in a session.
5. When a first query fails because it is too strict, change one meaningful variable only: drug synonym, disease term, CNS/brain-metastasis wording, date filter, or publication type.

---

## Output Format

The script returns a list of objects, each containing:

| Field | Content |
|---|---|
| `pmid` | PubMed ID |
| `title` | Article title |
| `abstract` | Full abstract text |
| `pub_date` | Publication year |
| `pub_type` | Study type (RCT, Case Report, Meta-Analysis, etc.) |

**Evidence weight for MDT synthesis:**

| Study Type | Weight | Use |
|---|---|---|
| Meta-Analysis / Phase III RCT | Primary | Backbone of recommendation |
| Phase II Trial | Strong | Alternative for refractory cases |
| Retrospective Cohort / RWE | Moderate | Supporting real-world evidence |
| Case Report / Case Series | Low | Last resort for VUS or rare tumors |

Evidence older than 10 years should be explicitly flagged as potentially outdated.

**Citation format for every PubMed-derived recommendation:**
```
[PubMed: PMID {NUMBER}] ({Study Type}) — {Key Metric, e.g., "mPFS 12.5 months in CNS"}
```

Do not output raw JSON or XML. Synthesize the clinical significance from the abstract.

## CitedClaim Provenance

For every PubMed-derived claim, preserve replayable provenance:

- `citation`: `PMID:<number>` for a returned article.
- `tool_name`: `pubmed_search_skill`.
- `tool_args`: exactly the query and max_results used, e.g. `{"query": "osimertinib CNS", "max_results": 5}`.
- `source_core_summary`: one sentence copied from the returned title/abstract that directly supports the claim.
- `verification_method`: `pubmed_pmid_check` or `pubmed_abstract_match`.

Do not cite a PMID from memory or from a guideline/reference list unless it was returned by the tool in this session or carried forward from an upstream verified CitedClaim.
