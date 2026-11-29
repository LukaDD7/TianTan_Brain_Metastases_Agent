"""Read-only full-PDF access. No network calls, clinical decisions or arbitrary paths."""
from pathlib import Path
from functools import lru_cache
import base64,calendar,json,sqlite3,subprocess
from datetime import date
import numpy as np
from .common import file_sha,contained,terms,rrf,sha_bytes

ROOT=Path(__file__).resolve().parents[3]
DEFAULT_POINTER=ROOT/'workspace/references/doctor_brain_metastasis_20261007/full_corpus/current_profile.json'

def resolve_profile(profile='auto',explicit=()):
    if explicit or profile=='legacy':return list(explicit),{'profile':'explicit' if explicit else 'legacy'}
    if profile not in {'auto','doctor-full-v1'}:raise ValueError('unknown_evidence_profile')
    if not DEFAULT_POINTER.exists():
        if profile=='doctor-full-v1':raise ValueError('doctor_full_profile_not_installed')
        return [],{'profile':'legacy','reason':'full_profile_not_installed'}
    value=json.loads(DEFAULT_POINTER.read_text());p=Path(value['manifest_path']).resolve()
    if not p.is_relative_to(DEFAULT_POINTER.parent.resolve()):raise ValueError('profile_path_escape')
    if file_sha(p)!=value['manifest_sha256']:raise ValueError('profile_manifest_hash_mismatch')
    load_snapshot(str(p))
    return [str(p)],{'profile':'doctor-full-v1','manifest_sha256':value['manifest_sha256']}


def _versioned(path):
    p=Path(path).resolve();return str(p),file_sha(p)

@lru_cache(maxsize=8)
def _load(path,digest):
    p=Path(path);m=json.loads(p.read_text())
    if m.get('manifest_version')!='2.0.0':raise ValueError('not_a_full_pdf_manifest')
    for key,hash_key in [('index_path','index_sha256'),('vector_path','vector_sha256')]:
        target=contained(p.parent,m[key])
        if file_sha(target)!=m[hash_key]:raise ValueError('snapshot_hash_mismatch')
    if len(m['corpora'])!=m['document_count']:raise ValueError('document_count_mismatch')
    for doc in m['corpora']:
        for key in ['text_path','pdf_path']:contained(p.parent,doc[key])
    return m


def load_snapshot(path):
    m=_load(*_versioned(path))
    # Stat-aware hashes detect modifications even after an earlier successful read.
    for key,h in [('index_path','index_sha256'),('vector_path','vector_sha256')]:
        if _stat_hash(str(contained(Path(path).parent,m[key])),* _stat(contained(Path(path).parent,m[key])))!=m[h]:raise ValueError('snapshot_hash_mismatch')
    return m

def _stat(path):
    s=Path(path).stat();return s.st_mtime_ns,s.st_size

@lru_cache(maxsize=256)
def _stat_hash(path,mtime,size):
    return file_sha(path)


def connection(path,m):
    return sqlite3.connect('file:'+str(contained(Path(path).parent,m['index_path']))+'?mode=ro',uri=True)


def document(path,cid):
    m=load_snapshot(path)
    doc=next((d for d in m['corpora'] if d['corpus_id']==cid),None)
    if doc is None:raise ValueError('unknown_registered_document')
    for key,h in [('pdf_path','source_sha256'),('text_path','text_sha256')]:
        p=contained(Path(path).parent,doc[key])
        if _stat_hash(str(p),*_stat(p))!=doc[h]:raise ValueError('source_hash_mismatch')
    return m,doc


def page_record(path,cid,page):
    m,doc=document(path,cid)
    if not 1<=int(page)<=doc['page_count']:raise ValueError('page_out_of_range')
    with connection(path,m) as c:row=c.execute('SELECT start_line,end_line,text,metadata_json FROM pages WHERE corpus_id=? AND pdf_page=?',(cid,int(page))).fetchone()
    if row is None:raise ValueError('registered_page_missing')
    return {'corpus_id':cid,'pdf_page':int(page),'start_line':row[0],'end_line':row[1],'text':row[2],'metadata':json.loads(row[3]),'source_sha256':doc['source_sha256'],'text_sha256':doc['text_sha256'],'document_id':doc['document_id'],'previous_page':int(page)-1 if int(page)>1 else None,'next_page':int(page)+1 if int(page)<doc['page_count'] else None}


def render_page(path,cid,page):
    import fitz
    m,doc=document(path,cid);record=page_record(path,cid,page)
    with fitz.open(contained(Path(path).parent,doc['pdf_path'])) as pdf:
        native=pdf[int(page)-1];scale=min(2.0,1800/max(native.rect.width,native.rect.height));raw=native.get_pixmap(matrix=fitz.Matrix(scale,scale),alpha=False).tobytes('png')
    return raw,{'status':'success','corpus_id':cid,'pdf_page':int(page),'source_sha256':doc['source_sha256'],'text_sha256':doc['text_sha256'],'line_range':[record['start_line'],record['end_line']],'render_sha256':sha_bytes(raw),'renderer':'PyMuPDF-png-max1800-v1','clinical_approval':False}

@lru_cache(maxsize=128)
def _query_vector(path,manifest_hash,query,worker_hash,model_state):
    m=load_snapshot(path);enc=m['encoder']
    worker=Path(enc['worker_path']);python=Path(enc['python']);model=Path(enc['model_path'])
    if worker.resolve()!=Path(__file__).with_name('encoder_worker.py').resolve():raise ValueError('untrusted_encoder_worker')
    if file_sha(worker)!=enc['worker_sha256']:raise ValueError('encoder_worker_hash_mismatch')
    for name,h in enc['model_files'].items():
        p=contained(model,name)
        if _stat_hash(str(p),*_stat(p))!=h:raise ValueError('encoder_model_hash_mismatch')
    result=subprocess.run([str(python),str(worker),'--model',str(model),'--query',query],capture_output=True,text=True,timeout=90)
    if result.returncode:raise ValueError('local_encoder_error')
    return np.asarray(json.loads(result.stdout),dtype=np.float32)


def search_snapshot(path,query,corpus_id='',max_results=5,expanded_query=None,semantic=True):
    m=load_snapshot(path);limit=max(1,min(int(max_results),50));query_terms=list(dict.fromkeys(terms(expanded_query or query)))
    if not query.strip():return {'hits':[],'retrieval_mode':'lexical','semantic_status':'empty_query'}
    if corpus_id:document(path,corpus_id)
    where=' AND corpus_id=?' if corpus_id else '';params=[]
    expression=' OR '.join('"'+t.replace('"','')+'"' for t in query_terms)
    with connection(path,m) as c:
        lexical=[]
        if expression:
            sql='SELECT chunk_id FROM chunks_fts WHERE chunks_fts MATCH ?'+where+' ORDER BY bm25(chunks_fts) LIMIT 40'
            lexical=[r[0] for r in c.execute(sql,[expression,*([corpus_id] if corpus_id else [])])]
        rows=c.execute('SELECT chunk_id,corpus_id,pdf_page,start_line,end_line,text,vector_row FROM chunks'+(' WHERE corpus_id=?' if corpus_id else ''),[corpus_id] if corpus_id else []).fetchall()
    semantic_ids=[];status='disabled';failure=None
    if semantic:
        try:
            enc=m['encoder'];model=Path(enc['model_path'])
            state=tuple((name,*_stat(contained(model,name))) for name in enc['model_files'])
            q=_query_vector(str(Path(path).resolve()),file_sha(path),query,file_sha(enc['worker_path']),state)
            vectors=np.load(contained(Path(path).parent,m['vector_path']),allow_pickle=False,mmap_mode='r')
            scores=[(float(vectors[r[6]]@q),r[0]) for r in rows]
            semantic_ids=[key for _,key in sorted(scores,key=lambda v:(-v[0],v[1]))[:40]];status='available'
        except (OSError,ValueError,subprocess.SubprocessError) as exc:status='unavailable';failure=type(exc).__name__
    table={r[0]:r for r in rows};hits=[];chosen=[]
    for key,score,ranks in rrf(lexical,semantic_ids,min(100,limit*6)):
        r=table[key]
        if any(r[1]==p[0] and max(0,min(r[4],p[2])-max(r[3],p[1])+1)/max(1,min(r[4]-r[3]+1,p[2]-p[1]+1))>0.6 for p in chosen):continue
        document(path,r[1]);chosen.append((r[1],r[3],r[4]));hits.append({'corpus_id':r[1],'pdf_page':r[2],'start_line':r[3],'end_line':r[4],'text':r[5],'ranking':{'rrf_score':score,**ranks},'chunk_id':key})
        if len(hits)>=limit:break
    return {'hits':hits,'retrieval_mode':'hybrid_rrf' if status=='available' else 'lexical','semantic_status':status,'semantic_failure_type':failure,'index_sha256':m['index_sha256'],'encoder_revision':m['encoder']['revision'],'clinical_approval':False}
