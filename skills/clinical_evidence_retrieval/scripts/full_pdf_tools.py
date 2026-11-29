"""Bounded full-page adapters. Public tools expose corpus IDs, never host paths."""
import json
from . import corpus_catalog as cat
from .search_evidence import _provenance,_corpus_permitted
from ..contracts import EvidenceHit,SearchEvidenceResult,StopSignal
from skills.full_pdf_evidence.scripts.runtime import page_record,render_page


def _entry(corpus_id):
    entry=cat.runtime_corpus().get(corpus_id)
    if entry is None or not entry.full_manifest_path:raise ValueError('not_a_registered_full_document')
    return entry


def bind_page_scope(function, allowed_scopes):
    """Keep document visibility consistent with the three existing scoped tools."""
    from functools import wraps
    scope = dict(allowed_scopes)
    @wraps(function)
    def bound(corpus_id: str, pdf_page: int):
        entry = cat.runtime_corpus().get(corpus_id)
        if entry is not None and not _corpus_permitted(entry, scope):
            artifact = {'status':'error','reason':'out_of_scope'}
            if function.__name__ == 'view_evidence_page':
                return ([{'type':'text','text':json.dumps(artifact)}],artifact)
            return SearchEvidenceResult(stop=StopSignal(reason='out_of_scope',message='Document is outside the bound specialist scope.')).model_dump_json()
        return function(corpus_id,pdf_page)
    return bound


def read_evidence_page(corpus_id: str, pdf_page: int) -> str:
    """Read a registered PDF page; check OCR/table flags and fetch continuation lines before citing."""
    try:
        entry=_entry(corpus_id);record=page_record(entry.full_manifest_path,corpus_id,pdf_page)
        start=record['start_line'];end=min(record['end_line'],start+99)
        provenance=_provenance(entry,start,end);provenance.pdf_pages=[int(pdf_page)]
        # Table locations and status are extraction metadata, not certified clinical data.
        meta=record['metadata'];summary={k:meta[k] for k in ['extraction_status','has_ocr_supplement','ocr_visually_sampled','table_detection_error']}
        summary.update(table_count=len(meta['tables']),table_bboxes=[t['bbox'] for t in meta['tables']],previous_page=record['previous_page'],next_page=record['next_page'],full_page_line_range=[record['start_line'],record['end_line']])
        summary['automatic_table_previews'] = [{'bbox':t['bbox'],'rows':t['cells'][:8],
            'total_rows':len(t['cells']),'truncated':len(t['cells'])>8,'quality':'automatic_unverified; read original page and footnotes'} for t in meta['tables'][:2]]
        return SearchEvidenceResult(hits=[EvidenceHit(text='\n'.join(record['text'].splitlines()[:100]),provenance=provenance)],corpora_searched=[corpus_id],tier_searched=[entry.tier],truncated=end<record['end_line'],continuation_start_line=end+1 if end<record['end_line'] else None,context_note=json.dumps(summary,ensure_ascii=False)).model_dump_json()
    except (ValueError,OSError) as exc:
        return SearchEvidenceResult(stop=StopSignal(reason='page_unavailable',message=f'{type(exc).__name__}: {exc}; use a listed document and physical page; never claim the image was read.')).model_dump_json()


def view_evidence_page_metadata(corpus_id: str,pdf_page: int) -> str:
    """Replay physical rendering identity without supplying image bytes to citation logs."""
    try:
        entry=_entry(corpus_id);_,artifact=render_page(entry.full_manifest_path,corpus_id,pdf_page)
        artifact['source_provenance']=json.loads(read_evidence_page(corpus_id,pdf_page))['hits'][0]['provenance']
        artifact['source_provenance']['line_range']=artifact['line_range']
        artifact['source_provenance']['extraction_version']='full-pdf-page-image-1'
        return json.dumps(artifact,ensure_ascii=False)
    except (ValueError,OSError) as exc:return json.dumps({'status':'error','reason':str(exc)})


def view_evidence_page(corpus_id: str,pdf_page: int) -> tuple:
    """View one registered physical PDF page as a real image. Verify dose units, table columns and footnotes visually; do not infer clinical approval."""
    import base64
    try:
        entry=_entry(corpus_id);raw,artifact=render_page(entry.full_manifest_path,corpus_id,pdf_page)
        artifact['source_provenance']=json.loads(read_evidence_page(corpus_id,pdf_page))['hits'][0]['provenance']
        artifact['source_provenance']['line_range']=artifact['line_range']
        artifact['source_provenance']['extraction_version']='full-pdf-page-image-1'
        content=[{'type':'text','text':json.dumps(artifact,ensure_ascii=False)},
                 {'type':'image_url','image_url':{'url':'data:image/png;base64,'+base64.b64encode(raw).decode()}}]
        return content,artifact
    except (ValueError,OSError) as exc:
        artifact={'status':'error','reason':str(exc),'clinical_approval':False}
        return [{'type':'text','text':json.dumps(artifact)}],artifact
