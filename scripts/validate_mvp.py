"""Integration test with the real local model, temporary sources and automatic updates."""
import json
import tempfile
import time
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from engine import Engine

def wait_for(predicate, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate(): return
        time.sleep(0.2)
    raise AssertionError('Automatic indexing timed out')

report = {}
with tempfile.TemporaryDirectory(prefix='locallens-real-') as folder:
    base = Path(folder).resolve(); source = base / 'sources'; source.mkdir()
    (source / 'nested').mkdir()
    travel = source / 'nested/旅の記録.txt'
    travel.write_text('沖縄の海辺を散歩しました。青い海と白い砂浜で夕日を見ました。', encoding='utf-8')
    (source / '技術メモ.md').write_text('機械学習のニューラルネットワークとデータベース設計についての議論。', encoding='utf-8')
    engine = Engine(base / 'index', poll_seconds=8)
    try:
        root = engine.add_root(str(source))['id']
        wait_for(lambda: engine.status()['counts'].get('ready') == 2)
        result = engine.search('海と砂浜の旅行について', mode='semantic')
        assert result['items'][0]['name'] == '旅の記録.txt', result
        report['japanese_retrieval'] = [{k:x[k] for k in ['name','score']} for x in result['items']]
        old = engine.db.one('SELECT * FROM files WHERE path=?', (str(travel),))
        travel.write_text('雪の山に登り、山頂でスキーを楽しみました。', encoding='utf-8')
        wait_for(lambda: (engine.db.one('SELECT content_hash,status FROM files WHERE id=?', (old['id'],)) or {}).get('content_hash') != old['content_hash'])
        wait_for(lambda: engine.db.one('SELECT status FROM files WHERE id=?',(old['id'],))['status'] == 'ready')
        report['changed_file_reindexed'] = True
        renamed = travel.with_name('冬の記録.txt'); travel.rename(renamed)
        wait_for(lambda: engine.db.one('SELECT id FROM files WHERE path=?',(str(renamed),)))
        assert engine.db.one('SELECT id FROM files WHERE path=?',(str(renamed),))['id'] == old['id']
        report['rename_preserves_id'] = True
        (source / '追加.txt').write_text('かわいい猫が窓辺で眠っています。',encoding='utf-8')
        wait_for(lambda: engine.status()['counts'].get('ready') == 3)
        report['new_file_autoindexed'] = True
        result = engine.search('窓のそばで寝ている猫',mode='semantic')
        assert result['items'][0]['name'] == '追加.txt'
        report['new_file_retrieval'] = [{k:x[k] for k in ['name','score']} for x in result['items']]
    finally:
        engine.close()
target=Path(__file__).resolve().parents[1]/'docs/mvp-integration.json'
target.write_text(json.dumps(report,ensure_ascii=False,indent=2))
print(json.dumps(report,ensure_ascii=False,indent=2))
