"""Snapshot primitives and bilingual lexical normalization."""
from pathlib import Path
import hashlib,json,re,unicodedata

def sha_bytes(raw):
    return hashlib.sha256(raw).hexdigest()

def file_sha(path):
    return sha_bytes(Path(path).read_bytes())

def write_json(path, value):
    Path(path).write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')

def contained(base, value):
    path=(Path(base)/value).resolve()
    if not path.is_relative_to(Path(base).resolve()):
        raise ValueError('snapshot_path_escape')
    return path

def terms(text):
    text=unicodedata.normalize('NFKC',text).casefold()
    words=re.findall(r'[a-z0-9]+(?:[.-][a-z0-9]+)*',text)
    for sequence in re.findall(r'[\u3400-\u9fff]+',text):
        words.extend([sequence] if len(sequence)<2 else [sequence[i:i+2] for i in range(len(sequence)-1)])
    return words

def rrf(lexical, semantic, limit):
    scores={};ranks={}
    for name,rows in [('lexical',lexical),('semantic',semantic)]:
        for rank,key in enumerate(rows,1):
            scores[key]=scores.get(key,0)+1/(60+rank)
            ranks.setdefault(key,{})[name+'_rank']=rank
    return [(key,scores[key],ranks[key]) for key in sorted(scores,key=lambda k:(-scores[k],k))[:limit]]
