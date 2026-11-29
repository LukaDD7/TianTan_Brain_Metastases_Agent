"""Isolated local encoder. Runtime is offline and never executes model remote code."""
import argparse,bisect,json,os
from pathlib import Path
os.environ['HF_HUB_OFFLINE']='1'
os.environ['TOKENIZERS_PARALLELISM']='false'
import numpy as np
import torch
from sentence_transformers import SentenceTransformer

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--model',required=True)
    parser.add_argument('--pages')
    parser.add_argument('--output')
    parser.add_argument('--query')
    args=parser.parse_args()
    torch.set_num_threads(4)
    model=SentenceTransformer(args.model,device='cpu',local_files_only=True,trust_remote_code=False)
    if args.query is not None:
        vector=model.encode(['query: '+args.query],normalize_embeddings=True,show_progress_bar=False)
        print(json.dumps(vector[0].tolist()));return
    pages=json.loads(Path(args.pages).read_text());chunks=[]
    for page in pages:
        text=page['text']
        encoded=model.tokenizer(text,add_special_tokens=False,return_offsets_mapping=True,truncation=False)
        offsets=encoded['offset_mapping'];newlines=[i for i,c in enumerate(text) if c=='\n']
        for start in range(0,len(offsets),336):
            end=min(start+384,len(offsets));a=offsets[start][0];b=offsets[end-1][1]
            chunk=text[a:b]
            if not chunk.strip():continue
            chunks.append({'chunk_id':f"{page['corpus_id']}:p{page['pdf_page']}:t{start}",
                           'corpus_id':page['corpus_id'],'pdf_page':page['pdf_page'],
                           'start_line':page['start_line']+bisect.bisect_left(newlines,a),
                           'end_line':page['start_line']+bisect.bisect_left(newlines,b),
                           'text':chunk,'token_count':end-start})
            if end==len(offsets):break
    vectors=model.encode(['passage: '+c['text'] for c in chunks],batch_size=16,
                         normalize_embeddings=True,show_progress_bar=False)
    output=Path(args.output);np.save(output/'vectors.npy',vectors.astype('float32'),allow_pickle=False)
    (output/'chunks.json').write_text(json.dumps(chunks,ensure_ascii=False))
    print(json.dumps({'chunks':len(chunks),'dimensions':int(vectors.shape[1]),'encoder':'multilingual-e5-small'}))

if __name__=='__main__':main()
