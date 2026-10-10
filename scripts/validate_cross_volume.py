"""Real APFS/SSD operations using exclusively newly-created disposable test files."""
import json
import tempfile
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
from engine import Engine
from operations import digest
from test_engine import CountingBackend

report = {}
with tempfile.TemporaryDirectory(prefix='.LocalLens-test-',dir='/Volumes/SSD1') as a, tempfile.TemporaryDirectory(prefix='.LocalLens-test-',dir='/Volumes/SSD2') as b, tempfile.TemporaryDirectory(prefix='locallens-ops-') as d:
    source, target = Path(a).resolve(), Path(b).resolve()
    file = source / '検証用.txt'; file.write_text('このファイルはLocalLensのテストのためだけに作成しました。')
    original_hash = digest(file)
    engine = Engine(Path(d) / 'index', backend=CountingBackend(),start=False)
    try:
        root = engine.add_root(str(source))['id']; engine.scan(root)
        file_id = engine.db.one('SELECT id FROM files')['id']
        plan = engine.operations.preview([file_id],str(target),'move')
        assert plan['items'][0]['cross_volume']
        engine.operations.execute(plan['id'])
        saved = engine.operations._read(plan['id'])['items'][0]
        assert digest(target/file.name) == original_hash and not file.exists()
        assert digest(saved['recovery']) == original_hash
        report['ssd1_to_ssd2_verified_move'] = True
        report['source_recovery_retained'] = True
        engine.operations.undo(plan['id'])
        assert file.exists() and digest(file) == original_hash and not (target/file.name).exists()
        report['cross_volume_undo'] = True
    finally: engine.close()
Path(__file__).resolve().parents[1].joinpath('docs/cross-volume-validation.json').write_text(json.dumps(report,indent=2))
print(json.dumps(report,indent=2))
