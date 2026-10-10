"""Read-only retrieval checks and source-integrity validation after the app is closed."""
import hashlib
import json
import sys
import time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from engine import Engine

engine=Engine(Path.home()/'Library/Application Support/LocalLens',start=False)
try:
    report={'status':engine.status(),'queries':{},'source_integrity':{}}
    for query,kind in [('鎧を着た白いクマ','image'),('タキシードを着た男性のイラスト','image'),('柔道の練習','video'),('手を振っている人','video')]:
        start=time.monotonic();items=engine.search(query,mode='semantic',kind=kind,limit=5)['items']
        report['queries'][query]={'seconds':time.monotonic()-start,'results':[{k:x[k] for k in ['name','path','kind','score','start_seconds','end_seconds']} for x in items]}
    sample=engine.db.one("SELECT * FROM files WHERE status='ready' AND kind='image' AND path LIKE '%生成イラスト%' LIMIT 1")
    images=engine.search(image_path=sample['path'],kind='image',mode='semantic',limit=5)['items']
    assert images[0]['content_hash']==sample['content_hash'] and images[0]['score']>0.99
    report['image_query_self_similarity']=images[0]['score']
    videos=engine.search(image_path=sample['path'],kind='video',mode='semantic',limit=5)['items']
    assert videos and all(x['kind']=='video' for x in videos)
    report['image_to_video_results']=[{k:x[k] for k in ['name','score','start_seconds','end_seconds']} for x in videos]
    video=engine.db.one("SELECT * FROM files WHERE status='ready' AND kind='video' LIMIT 1")
    part=engine.db.one('SELECT start_seconds FROM segments WHERE content_hash=? AND model=? ORDER BY ordinal LIMIT 1',(video['content_hash'],engine.backend.signature))
    similar=engine.search(similar_file_id=video['id'],similar_start_seconds=part['start_seconds'],kind='video',mode='semantic',limit=5)['items']
    assert similar[0]['content_hash']==video['content_hash'] and similar[0]['score']>0.99
    report['video_interval_self_similarity']=similar[0]['score']
    files=engine.db.rows("SELECT f.path,f.content_hash FROM files f JOIN roots r ON r.id=f.root_id WHERE r.name IN ('Embedding1','Embedding2','Embedding3')")
    checked=0
    for file in files:
        digest=hashlib.sha256()
        with open(file['path'],'rb') as stream:
            for block in iter(lambda:stream.read(1024**2),b''):digest.update(block)
        assert digest.hexdigest()==file['content_hash'],file['path']
        checked+=1
    report['source_integrity']={'checked_files':checked,'all_match_indexed_hash':True}
    target=Path(__file__).resolve().parents[1]/'docs/final-validation.json'
    target.write_text(json.dumps(report,ensure_ascii=False,indent=2))
    print(json.dumps({'ready':report['status']['counts'].get('ready'),'integrity':report['source_integrity'],
                      'image_self':report['image_query_self_similarity'],'video_self':report['video_interval_self_similarity']},indent=2))
finally:engine.close()
