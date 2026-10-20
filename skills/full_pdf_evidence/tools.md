# Tool surface
All Agent inputs are scalars. No raw path, shell expression or encoded query object is accepted.
- list_evidence_corpora(): list document IDs, page counts and source quality.
- search_evidence(query: str, corpus_id: str, max_results: int=5): local hybrid ranking; empty corpus_id explicitly searches the installed full collection.
- fetch_evidence_passage(corpus_id: str, start_line: int, end_line: int): bounded raw text, maximum 100 physical lines.
- read_evidence_page(corpus_id: str, pdf_page: int): page text/line map, native/OCR state, table locations and adjacent page hints.
- view_evidence_page(corpus_id: str, pdf_page: int): real image content plus replayable source artifact. The rendering is local; model use sends only selected page context to the configured model endpoint.
