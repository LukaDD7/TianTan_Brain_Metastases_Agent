# Tools and evidence surface

Use list_evidence_corpora(), search_evidence(query,corpus_id,max_results),
fetch_evidence_passage(corpus_id,start_line,end_line) for local sources;
pharmacy_label_lookup(drug_name,expected_route,required_sections),
normalize_drug_name_skill, drug_interaction_skill, perioperative_safety_skill,
PubMed and cns_drug_db_skill for indicated questions. Signatures remain scalar.

fetch_evidence_receipt(receipt_id,offset=0,max_chars=12000,section="") reads actual
run-local tool results; follow continuation_offset. For a captured label, pass
an exact available_sections name to read its safety_sections entry directly.
The reader retains original retrieval status and source provenance; selecting
a section never upgrades partial content to a complete label. It cannot access
arbitrary files/network.
The execution wrapper issues evidence_receipt_id, records full actual args and
result hash. Reusing a receipt does not prove clinical applicability.

Offline evidence permissions apply to all tools. Source and failure semantics
are documented in skills/molecular_evidence_tools/reference/drug_label_v2.md
and that package's local API references; SKILL.md includes the operational
subset because general host-file tools are not enabled for this SA.
