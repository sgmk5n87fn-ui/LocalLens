"""Real BF16 inference and encrypted storage using newly created test data only."""
import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

os.environ['HF_HUB_OFFLINE'] = '1'
os.environ['TRANSFORMERS_OFFLINE'] = '1'
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from PIL import Image, ImageDraw
from embedding import GemmaMLX
from engine import Engine
from vault import Vault

parser = argparse.ArgumentParser()
parser.add_argument('--data', type=Path, default=Path('.test-data/secret-ui'))
args = parser.parse_args()
base = args.data.resolve()
if base.exists():
    raise SystemExit('Test destination already exists; choose a fresh --data directory.')
base.mkdir(parents=True)
sources = base.parent / (base.name + '-sources')
public_root = sources / 'Public-demo'; private_root = sources / 'SECRET-demo-7e92'
public_root.mkdir(parents=True); private_root.mkdir()
(public_root/'公開メモ.txt').write_text('公開資料。Macのファイルを検索するアプリのテスト。')
public_image = Image.new('RGB',(400,300),(235,248,242)); ImageDraw.Draw(public_image).rectangle((80,60,320,240),fill=(40,180,90)); public_image.save(public_root/'公開サンプル.png')
marker = 'SECRET-marker-7e92'
(private_root/'秘密の旅行記.txt').write_text(marker+' 海辺の旅行。青い海と白い砂浜で、家族と夕日を見ました。')
(private_root/'秘密の技術メモ.txt').write_text(marker+' SQLiteデータベースの設計。テーブルとインデックスについて。')
image = Image.new('RGBA',(400,300),(255,255,255,0)); ImageDraw.Draw(image).ellipse((100,50,300,250),fill=(240,40,40,255)); image.save(private_root/'秘密の赤い丸.png')
hashes = {str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in sources.rglob('*') if p.is_file()}
vault = Vault(base); key = vault.create('LocalLens-test-vault-2026')
provider = GemmaMLX('bf16')
normal = Engine(base,backend=provider,start=False)
secret = Engine(vault.directory,backend=provider,start=False,secret_key=key)
report = {'data':str(base),'model':provider.signature,'checks':{}}
try:
    normal.db.execute("INSERT INTO settings(key,value) VALUES('model_variant','bf16')")
    normal.scan(normal.add_root(public_root)['id'])
    root_id = secret.add_root(private_root)['id']; secret.scan(root_id)
    result = secret.search('海辺の家族旅行',mode='semantic',kind='text')
    assert result['items'][0]['name']=='秘密の旅行記.txt'
    report['japanese_query'] = result
    assert normal.search(marker,mode='semantic')['items'][0]['root_name']=='Public-demo'
    assert not normal.search('秘密の',mode='filename')['items']
    assert not secret.search('公開',mode='filename')['items']
    report['checks']['separate_search'] = True
    picture = secret.db.one("SELECT * FROM files WHERE kind='image'")
    similar = secret.search(image_path=picture['path'],kind='image',mode='semantic')
    assert similar['items'][0]['score']>0.999
    report['image_similarity'] = similar['items'][0]['score']
    secret.save_collection('SECRET-collection-7e92',[picture['id']])
    secret.close()
    secret = Engine(vault.directory,backend=provider,start=True,secret_key=Vault(base).unlock('LocalLens-test-vault-2026'),poll_seconds=2)
    def wait_for(condition):
        until=time.monotonic()+30
        while time.monotonic()<until:
            if condition():return
            time.sleep(0.2)
        raise AssertionError('Automatic update timeout')
    added=private_root/'秘密の追加.txt';added.write_text(marker+' 猫が窓辺で眠っています。')
    wait_for(lambda:secret.db.one("SELECT id FROM files WHERE name=? AND status='ready'",(added.name,)))
    original_id=secret.db.one('SELECT id FROM files WHERE name=?',(added.name,))['id']
    renamed=private_root/'秘密の名前変更.txt';added.rename(renamed)
    wait_for(lambda:secret.db.one("SELECT id FROM files WHERE name=? AND status='ready'",(renamed.name,)))
    assert secret.db.one('SELECT id FROM files WHERE name=?',(renamed.name,))['id']==original_id
    renamed.write_text(marker+' 山の稜線を歩いて登山しました。')
    expected=hashlib.sha256(renamed.read_bytes()).hexdigest()
    wait_for(lambda:secret.db.one("SELECT id FROM files WHERE name=? AND content_hash=? AND status='ready'",(renamed.name,expected)))
    report['checks']['automatic_add_rename_update'] = True
    report['status'] = secret.status()
    report['cipher_version'] = secret.db.one('PRAGMA cipher_version')
    report['checks']['encrypted_webp'] = secret.db.one('SELECT count(*) n FROM thumbnails')['n']==1
    assert report['checks']['encrypted_webp']
    for p in base.rglob('*'):
        if p.is_file():
            raw=p.read_bytes()
            for value in [marker,private_root.name,'秘密の旅行記','SECRET-collection-7e92','LocalLens-test-vault-2026']:
                assert value.encode() not in raw, p.name
    report['checks']['no_plaintext_in_app_files'] = True
    for path,digest in hashes.items():assert hashlib.sha256(Path(path).read_bytes()).hexdigest()==digest
    report['checks']['original_fixtures_unchanged'] = True
finally:
    normal.close();secret.close()
Path('docs/secret-validation.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
print(json.dumps({'data':str(base),'checks':report['checks'],'ready_files':report['status']['counts'].get('ready'),'japanese_top_score':result['items'][0]['score'],'image_self_similarity':report['image_similarity']},ensure_ascii=False,indent=2))
