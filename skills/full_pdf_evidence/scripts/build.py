"""Build a complete immutable, local PDF snapshot; publish only after verification."""
from pathlib import Path
import argparse,json,os,shutil,sqlite3,subprocess,tempfile
import fitz
from .common import file_sha,write_json,terms,sha_bytes


def build_collection(source, output, encoder_python, encoder_model, encoder_revision):
    source,output=Path(source).resolve(),Path(output).resolve()
    if output.exists():raise ValueError('immutable_snapshot_already_exists')
    inventory=json.loads((source/'corpus_manifest.json').read_text())
    flags=json.loads((source/'curation_flags.json').read_text()) if (source/'curation_flags.json').exists() else {}
    flags_by_name={d['file_name']:d for d in flags.get('documents',[])}
    old_metadata={}
    old_manifest=source/'runtime_manifest.effa0297e7d7.json'
    if old_manifest.exists():
        for item in json.loads(old_manifest.read_text()).get('corpora',[]):old_metadata[item['source_sha256']]=item
    output.parent.mkdir(parents=True,exist_ok=True)
    staging=Path(tempfile.mkdtemp(prefix='.building-',dir=output.parent))
    for folder in ['pdfs','texts']:(staging/folder).mkdir()
    connection=sqlite3.connect(staging/'index.sqlite')
    connection.executescript('''
    CREATE TABLE pages(corpus_id TEXT,pdf_page INTEGER,start_line INTEGER,end_line INTEGER,text TEXT,metadata_json TEXT,PRIMARY KEY(corpus_id,pdf_page));
    CREATE TABLE chunks(chunk_id TEXT PRIMARY KEY,corpus_id TEXT,pdf_page INTEGER,start_line INTEGER,end_line INTEGER,text TEXT,vector_row INTEGER);
    CREATE VIRTUAL TABLE chunks_fts USING fts5(chunk_id UNINDEXED,corpus_id UNINDEXED,terms);
    ''')
    documents=[];pages_for_encoder=[];tables=0;table_errors=0;ocr_count=0
    for doc in inventory['documents']:
        pdf=Path(doc['pdf_path']).resolve()
        if not pdf.is_relative_to((source/'originals').resolve()):raise ValueError('original_pdf_outside_collection')
        if file_sha(pdf)!=doc['pdf_sha256']:raise ValueError('source_pdf_hash_mismatch')
        cid='doctor_full_'+doc['pdf_sha256'][:12]
        shutil.copy2(pdf,staging/'pdfs'/pdf.name)
        original_lines=Path(doc['text_path']).read_text().splitlines()
        supplement=inventory.get('ocr_supplements',{}).get(doc['file_name'],{})
        metadata=old_metadata.get(doc['pdf_sha256'],{})
        flag=flags_by_name.get(doc['file_name'],{})
        document_flags=['full_text_not_clinically_certified']
        if flag.get('scope_status'):document_flags.append('source_scope:'+flag['scope_status'])
        if flag.get('reason'):document_flags.append('source_note:'+str(flag['reason']))
        if not metadata.get('published_at'):document_flags.append('publication_date_unverified')
        lines=[];page_count=0
        with fitz.open(pdf) as parsed:
            if parsed.page_count!=doc['page_count']:raise ValueError('pdf_page_count_mismatch')
            for page_info in doc['pages']:
                n=page_info['pdf_page'];page=parsed[n-1];start=len(lines)+1
                native='\n'.join(original_lines[page_info['start_line']-1:page_info['end_line']])
                lines.extend([f'===== PDF PAGE {n}: NATIVE TEXT =====',*native.splitlines()])
                ocr_file=Path(supplement.get('ocr_dir','/nonexistent'))/f'p{n:03d}.txt'
                ocr=ocr_file.read_text() if ocr_file.exists() else ''
                if ocr:lines.extend(['===== OCR SUPPLEMENT: VERIFY ORIGINAL PAGE =====',*ocr.splitlines()]);ocr_count+=1
                status='ocr_supplement_unverified' if ocr else ('low_native_text' if n in doc.get('low_text_pages',[]) else 'native_text')
                block_rows=[{'bbox':list(b[:4]),'text':b[4]} for b in page.get_text('blocks') if b[6]==0]
                table_rows=[];table_error=None
                try:
                    for table in page.find_tables().tables:
                        table_rows.append({'bbox':list(table.bbox),'cells':table.extract(),'quality':'automatic_unverified'})
                except Exception as exc:table_error=type(exc).__name__;table_errors+=1
                tables+=len(table_rows)
                page_meta={'pdf_page':n,'extraction_status':status,'ocr_visually_sampled':n in supplement.get('visually_checked_pages',[]),'native_blocks':block_rows,'tables':table_rows,'table_detection_error':table_error,'dimensions':[page.rect.width,page.rect.height],'source_native_line_range':[page_info['start_line'],page_info['end_line']],'has_ocr_supplement':bool(ocr),'clinical_approval':False}
                end=len(lines);text='\n'.join(lines[start-1:end])
                connection.execute('INSERT INTO pages VALUES(?,?,?,?,?,?)',(cid,n,start,end,text,json.dumps(page_meta,ensure_ascii=False)))
                pages_for_encoder.append({'corpus_id':cid,'pdf_page':n,'start_line':start,'text':text});page_count+=1
        body='\n'.join(lines)+'\n';text_path=f'texts/{cid}.md';(staging/text_path).write_text(body)
        documents.append({'corpus_id':cid,'document_id':cid,'block_id':cid,'text_path':text_path,'text_sha256':sha_bytes(body.encode()),'pdf_path':f'pdfs/{pdf.name}','source_sha256':doc['pdf_sha256'],'page_count':page_count,'title':metadata.get('title') or doc['file_name'],'source_version':metadata.get('source_version'),'published_at':metadata.get('published_at'),'tier':metadata.get('tier','review'),'tumor_scope':metadata.get('tumor_scope',['cns_general']),'quality_status':'full_document_unverified','quality_flags':document_flags,'extraction_version':'full-pdf-native-ocr-layout-1','full_text_status':'all_pages'})
        print(json.dumps({'parsed_document':len(documents),'registered_pages':len(pages_for_encoder),'automatic_tables':tables}),flush=True)
    if len(documents)!=inventory['document_count'] or len(pages_for_encoder)!=inventory['page_count']:raise ValueError('incomplete_collection')
    write_json(staging/'pages_for_encoder.json',pages_for_encoder)
    worker=Path(__file__).with_name('encoder_worker.py').resolve()
    completed=subprocess.run([str(Path(encoder_python).absolute()),str(worker),'--model',str(Path(encoder_model).resolve()),'--pages',str(staging/'pages_for_encoder.json'),'--output',str(staging)],capture_output=True,text=True,timeout=1800)
    (staging/'encoder_build.log').write_text(completed.stdout+'\n'+completed.stderr)
    if completed.returncode:raise ValueError('encoder_build_failed: '+str(staging/'encoder_build.log'))
    chunks=json.loads((staging/'chunks.json').read_text())
    for i,c in enumerate(chunks):
        connection.execute('INSERT INTO chunks VALUES(?,?,?,?,?,?,?)',(c['chunk_id'],c['corpus_id'],c['pdf_page'],c['start_line'],c['end_line'],c['text'],i))
        # Preserve term frequency in FTS; Chinese grams and English exact terms.
        connection.execute('INSERT INTO chunks_fts VALUES(?,?,?)',(c['chunk_id'],c['corpus_id'],' '.join(terms(c['text']))))
    connection.commit();connection.close()
    model_root=Path(encoder_model).resolve()
    model_files={str(p.relative_to(model_root)):file_sha(p) for p in sorted(model_root.rglob('*')) if p.is_file() and '.cache' not in p.parts}
    manifest={'manifest_version':'2.0.0','manifest_id':'doctor_full_v1_'+file_sha(staging/'index.sqlite')[:12],'collection_kind':'doctor_collection','collection_version':'1.0.0-rc.1','document_count':len(documents),'page_count':len(pages_for_encoder),'all_618_pages_registered':len(pages_for_encoder)==618,'chunk_count':len(chunks),'ocr_supplement_pages':ocr_count,'automatic_tables':tables,'table_detection_error_pages':table_errors,'all_pages_clinically_validated':False,'archive_sha256':inventory['archive_sha256'],'corpora':documents,'index_path':'index.sqlite','index_sha256':file_sha(staging/'index.sqlite'),'vector_path':'vectors.npy','vector_sha256':file_sha(staging/'vectors.npy'),'parser':{'name':'PyMuPDF','version':fitz.VersionBind,'canonical_text':'existing pdftotext layout + separately marked OCR'},'encoder':{'model_id':'intfloat/multilingual-e5-small','revision':encoder_revision,'model_path':str(model_root),'model_files':model_files,'python':str(Path(encoder_python).absolute()),'worker_path':str(worker),'worker_sha256':file_sha(worker),'chunk_tokens':384,'overlap_tokens':48,'query_prefix':'query: ','passage_prefix':'passage: '}}
    write_json(staging/'manifest.json',manifest)
    os.replace(staging,output)
    return manifest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ['source','output','encoder-python','encoder-model','encoder-revision']:parser.add_argument('--'+name,required=True)
    parser.add_argument('--publish-profile',action='store_true')
    args=parser.parse_args();m=build_collection(args.source,args.output,args.encoder_python,args.encoder_model,args.encoder_revision)
    if args.publish_profile:
        output=Path(args.output).resolve();pointer=output.parent/'current_profile.json';temp=pointer.with_suffix('.tmp')
        write_json(temp,{'profile':'doctor-full-v1','manifest_path':str(output/'manifest.json'),'manifest_sha256':file_sha(output/'manifest.json')});os.replace(temp,pointer)
    print(json.dumps({k:m[k] for k in ['manifest_id','document_count','page_count','chunk_count','automatic_tables','table_detection_error_pages']}))

if __name__=='__main__':main()
