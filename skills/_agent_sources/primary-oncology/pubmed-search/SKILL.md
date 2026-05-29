---
name: pubmed-search
description: "Deterministic PubMed search returning PMIDs and abstracts. MAY be called as fallback when NCCN + OncoKB have no answer, or to differentiate multiple guideline-recommended drugs with CNS-specific efficacy data. SA synthesizes conclusions from abstracts — not from training data."
---

Use focused Boolean queries. Cite only PMIDs returned by the actual search.
Do not run the same query twice. Do not substitute training-data knowledge for retrieved abstracts.

Full protocol: `/skills/pubmed_search_skill/SKILL.md`
