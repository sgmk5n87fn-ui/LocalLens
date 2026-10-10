import base64
import io
import json
import os
import select
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from database import Database
from engine import Engine
from vault import Vault

PASSWORD = 'LocalLens-test-vault-2026'


class TestProvider:
    signature = 'vault-test-v1'
    def text(self, value, query=False):
        result = np.zeros(768, dtype=np.float32); result[0] = 1; return result
    def image(self, image): return self.text('image')


class VaultTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.vault = Vault(self.base / 'app')

    def tearDown(self): self.temp.cleanup()

    def test_password_wrapping_wrong_password_and_rotation(self):
        key = self.vault.create(PASSWORD)
        raw = self.vault.metadata.read_bytes()
        self.assertNotIn(PASSWORD.encode(), raw); self.assertNotIn(key, raw)
        self.assertEqual(Vault(self.base / 'app').unlock(PASSWORD), key)
        with self.assertRaises(ValueError): Vault(self.base / 'app').unlock('incorrect')
        with self.assertRaises(ValueError): self.vault.create(PASSWORD)
        self.vault.change_password(PASSWORD + '-changed')
        with self.assertRaises(ValueError): Vault(self.base / 'app').unlock(PASSWORD)
        self.assertEqual(Vault(self.base / 'app').unlock(PASSWORD + '-changed'), key)
        self.assertEqual(self.vault.metadata.stat().st_mode & 0o777, 0o600)

    def test_password_length_boundary_and_four_digit_rotation(self):
        with self.assertRaises(ValueError): self.vault.create('123')
        self.assertFalse(self.vault.exists)
        self.assertFalse(self.vault.directory.exists())
        key = self.vault.create('1234')
        self.assertEqual(Vault(self.base / 'app').unlock('1234'), key)
        with self.assertRaises(ValueError): self.vault.change_password('456')
        self.assertEqual(Vault(self.base / 'app').unlock('1234'), key)
        self.vault.change_password('5678')
        self.assertEqual(Vault(self.base / 'app').unlock('5678'), key)
        with self.assertRaises(ValueError): Vault(self.base / 'app').unlock('1234')

    def test_cipher_database_wal_and_thumbnails_do_not_expose_plaintext(self):
        key = self.vault.create(PASSWORD)
        engine = Engine(self.vault.directory, backend=TestProvider(), start=False, secret_key=key)
        marker = 'SECRET-TEXT-9be1214-機密'
        root = self.base / 'SecretFolder-unique-9be1214'; root.mkdir()
        (root / 'SecretFile-9be1214.txt').write_text(marker)
        Image.new('RGBA', (60, 40), (255, 0, 0, 100)).save(root / 'SecretImage-9be1214.png')
        try:
            root_id = engine.add_root(root)['id']; engine.scan(root_id)
            self.assertEqual(engine.status()['counts']['ready'], 2)
            rows = engine.db.rows('SELECT * FROM thumbnails')
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['data'][:4], b'RIFF')
            with Image.open(io.BytesIO(rows[0]['data'])) as thumb:
                self.assertIn('A', thumb.getbands())
            reference = engine.db.one("SELECT thumbnail FROM contents WHERE kind='image'")['thumbnail']
            self.assertTrue(reference.startswith('vault:'))
            png = base64.b64decode(engine.thumbnail_data(reference)['data'])
            self.assertTrue(png.startswith(b'\x89PNG'))
            self.assertFalse((self.vault.directory / 'thumbnails').exists())
            self.assertEqual((self.vault.directory/'index.sqlite3').stat().st_mode & 0o777, 0o600)
            self.assertEqual(engine.db.one('PRAGMA temp_store')['temp_store'], 2)
            for file in self.vault.directory.iterdir():
                if file.is_file():
                    raw = file.read_bytes()
                    for secret in [marker, root.name, 'SecretFile-9be1214', PASSWORD]:
                        self.assertNotIn(secret.encode(), raw, file.name)
                    self.assertFalse(raw.startswith(b'SQLite format 3'), file.name)
            with sqlite3.connect(self.vault.directory / 'index.sqlite3') as plain:
                with self.assertRaises(sqlite3.DatabaseError): plain.execute('SELECT * FROM files').fetchall()
            with self.assertRaises(ValueError): engine.thumbnail_data('/etc/passwd')
        finally: engine.close()
        reopened = Engine(self.vault.directory, backend=TestProvider(), start=False, secret_key=Vault(self.base/'app').unlock(PASSWORD))
        try:
            self.assertEqual(len(reopened.search(marker, mode='semantic')['items']), 2)
        finally: reopened.close()

    def test_normal_and_secret_search_are_separate(self):
        key = self.vault.create(PASSWORD)
        normal = Engine(self.base/'app',backend=TestProvider(),start=False)
        secret = Engine(self.vault.directory,backend=TestProvider(),start=False,secret_key=key)
        try:
            for engine,name in [(normal,'public_scope_7e92'),(secret,'secret_scope_8df4')]:
                root=self.base/name;root.mkdir();(root/(name+'.txt')).write_text(name)
                engine.scan(engine.add_root(root)['id'])
            self.assertEqual(normal.search('secret_scope_8df4',mode='filename')['items'], [])
            self.assertEqual(secret.search('public_scope_7e92',mode='filename')['items'], [])
            self.assertEqual(len(normal.search('public_scope_7e92',mode='filename')['items']), 1)
            self.assertEqual(len(secret.search('secret_scope_8df4',mode='filename')['items']), 1)
        finally: normal.close();secret.close()

    def test_normal_thumbnail_is_webp_and_preserves_alpha(self):
        engine=Engine(self.base/'normal',backend=TestProvider(),start=False)
        try:
            path=Path(engine._thumbnail(Image.new('RGBA',(20,20),(0,100,200,80)),'test'))
            self.assertEqual(path.suffix,'.webp')
            with Image.open(path) as image: self.assertIn('A',image.getbands())
        finally:engine.close()

    def test_rpc_locked_worker_never_opens_index_or_accepts_search(self):
        process = subprocess.Popen([sys.executable, '-u', str(Path(__file__).resolve().parents[1]/'backend/service.py'),
                                    '--data', str(self.base/'app'), '--secret'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        def rpc(method,params=None):
            process.stdin.write(json.dumps({'id':method,'method':method,'params':params or {}})+'\n');process.stdin.flush()
            self.assertTrue(select.select([process.stdout],[],[],15)[0], 'RPC timeout')
            return json.loads(process.stdout.readline())
        try:
            self.assertEqual(rpc('vault_info')['result'], {'exists':False,'unlocked':False})
            for method in ['search','status','add_root','thumbnail','execute_operation']:
                self.assertIn('ロック',rpc(method)['error'])
            self.assertFalse((self.vault.directory/'index.sqlite3').exists())
            self.assertTrue(rpc('vault_unlock',{'password':PASSWORD,'create':True})['result']['ok'])
            self.assertEqual(rpc('status')['result']['roots'], [])
            self.assertIn('解除済み',rpc('vault_unlock',{'password':PASSWORD})['error'])
        finally:
            process.stdin.close();process.wait(timeout=20)
            output=process.stderr.read();process.stdout.close();process.stderr.close()
            self.assertNotIn(PASSWORD,output)
        self.assertTrue(self.vault.exists)
        self.assertFalse((self.base/'app'/'index.sqlite3').exists())
        process = subprocess.Popen([sys.executable, '-u', str(Path(__file__).resolve().parents[1]/'backend/service.py'),
                                    '--data', str(self.base/'app'), '--secret'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            self.assertEqual(rpc('vault_info')['result'], {'exists':True,'unlocked':False})
            self.assertIn('ロック',rpc('status')['error'])
            self.assertIn('パスワード',rpc('vault_unlock',{'password':'incorrect'})['error'])
            self.assertTrue(rpc('vault_unlock',{'password':PASSWORD})['result']['ok'])
            self.assertEqual(rpc('status')['result']['roots'], [])
        finally:
            process.stdin.close();process.wait(timeout=20)
            process.stdout.close();process.stderr.close()


if __name__=='__main__':unittest.main()
