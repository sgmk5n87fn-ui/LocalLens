"""Index the three explicitly authorized test roots, without altering their files."""
import json
import sys
import time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from engine import Engine

data = Path.home() / 'Library/Application Support/LocalLens'
engine = Engine(data, start=False)
start = time.monotonic()
try:
    for folder in [str(Path.home() / 'Desktop/Embedding3'), '/Volumes/SSD1/Embedding1', '/Volumes/SSD2/Embedding2']:
        root = engine.db.one('SELECT id FROM roots WHERE path=?', (folder,))
        root_id = root['id'] if root else engine.add_root(folder)['id']
        print('indexing', folder, flush=True)
        job = engine.enqueue(root_id)['id']
        engine.scan(root_id, job)
        print(json.dumps(engine.db.one('SELECT * FROM jobs WHERE id=?', (job,)), ensure_ascii=False), flush=True)
    queries = ['猫のイラスト', '海辺の風景', 'スクリーンショット', '人物の写真', '手を振っている人']
    report = {'seconds': time.monotonic() - start, 'status': engine.status(), 'queries': {}}
    for query in queries:
        t = time.monotonic()
        results = engine.search(query, mode='semantic', limit=5)
        report['queries'][query] = {'seconds': time.monotonic() - t,
          'results': [{k: x[k] for k in ['name', 'path', 'kind', 'score', 'start_seconds', 'end_seconds']} for x in results['items']]}
    target = Path(__file__).resolve().parents[1] / 'docs/real-data-validation.json'
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print('report', target, flush=True)
finally:
    engine.close()
