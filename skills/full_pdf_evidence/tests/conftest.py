"""Small real PDF/SQLite snapshot for bounded lexical and page-access tests."""
from pathlib import Path
import json,sqlite3
import fitz,numpy as np,pytest
from skills.full_pdf_evidence.scripts.common import file_sha,terms,write_json

@pytest.fixture
def snapshot(tmp_path):
    (tmp_path/'texts').mkdir();(tmp_path/'pdfs').mkdir()
    pdf=fitz.open()
    for text in ['FIRST PAGE safety table','SECOND PAGE monitoring renal function']:
        page=pdf.new_page();page.insert_text((40,60),text)
    pdf.save(tmp_path/'pdfs/source.pdf');pdf.close()
    native=['===== PAGE 1 =====','Carboplatin monitoring.','卡铂 肾功能监测。','===== PAGE 2 =====','Pemetrexed renal function and CBC.','培美曲塞。']
    body='\n'.join(native)+'\n';(tmp_path/'texts/doc.md').write_text(body)
    doc={'corpus_id':'doctor_full_unit','document_id':'doctor_full_unit','block_id':'doctor_full_unit','title':'Unverified test source','source_version':None,'published_at':None,'quality_status':'full_document_unverified','quality_flags':['not_clinically_certified'],'tumor_scope':['cns_general'],'tier':'review','text_path':'texts/doc.md','text_sha256':file_sha(tmp_path/'texts/doc.md'),'pdf_path':'pdfs/source.pdf','source_sha256':file_sha(tmp_path/'pdfs/source.pdf'),'page_count':2}
    c=sqlite3.connect(tmp_path/'index.sqlite');c.executescript('CREATE TABLE pages(corpus_id TEXT,pdf_page INT,start_line INT,end_line INT,text TEXT,metadata_json TEXT); CREATE TABLE chunks(chunk_id TEXT,corpus_id TEXT,pdf_page INT,start_line INT,end_line INT,text TEXT,vector_row INT); CREATE VIRTUAL TABLE chunks_fts USING fts5(chunk_id UNINDEXED,corpus_id UNINDEXED,terms);')
    for n,a,b in [(1,1,3),(2,4,6)]:
        text='\n'.join(native[a-1:b]);meta={'extraction_status':'native_text','has_ocr_supplement':False,'ocr_visually_sampled':False,'table_detection_error':None,'tables':[]}
        c.execute('INSERT INTO pages VALUES(?,?,?,?,?,?)',(doc['corpus_id'],n,a,b,text,json.dumps(meta)))
        key='chunk'+str(n);c.execute('INSERT INTO chunks VALUES(?,?,?,?,?,?,?)',(key,doc['corpus_id'],n,a,b,text,n-1));c.execute('INSERT INTO chunks_fts VALUES(?,?,?)',(key,doc['corpus_id'],' '.join(terms(text))))
    c.commit();c.close()
    # Lexical-only fixture vectors are not used as semantic evidence.
    np.save(tmp_path/'vectors.npy',np.zeros((2,3),dtype='float32'),allow_pickle=False)
    manifest={'manifest_version':'2.0.0','manifest_id':'full_unit','collection_kind':'doctor_collection','document_count':1,'page_count':2,'corpora':[doc],'index_path':'index.sqlite','index_sha256':file_sha(tmp_path/'index.sqlite'),'vector_path':'vectors.npy','vector_sha256':file_sha(tmp_path/'vectors.npy'),'encoder':{'revision':'unit-lexical-only','model_path':str(tmp_path/'absent'),'model_files':{},'worker_path':str(tmp_path/'absent_worker'),'worker_sha256':'absent','python':str(tmp_path/'absent_python')}}
    write_json(tmp_path/'manifest.json',manifest);return tmp_path/'manifest.json'
