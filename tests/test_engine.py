import hashlib
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from engine import Engine, Interrupted, chunks


class CountingBackend:
    """Deterministic provider only for reconciliation tests; real-model tests are separate."""
    signature = 'test-model-v1'
    state = 'test'
    def __init__(self): self.calls = 0
    def text(self, value, query=False):
        self.calls += 1
        vector = np.zeros(768, dtype=np.float32)
        for byte in hashlib.sha256(value.encode()).digest(): vector[byte] += 1
        return vector / np.linalg.norm(vector)
    def image(self, image): return self.text(str(np.array(image).sum()))
    def video(self, frames): return self.image(frames[0])


class IndexTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / 'source'; self.root.mkdir()
        self.provider = CountingBackend()
        self.engine = Engine(self.base / 'index', backend=self.provider, start=False)
        self.root_id = self.engine.add_root(str(self.root))['id']
    def tearDown(self):
        self.engine.close(); self.temp.cleanup()
    def scan(self):
        job = self.engine.enqueue(self.root_id)['id']
        self.engine.scan(self.root_id, job)
        return job
    def files(self): return self.engine.db.rows('SELECT * FROM files ORDER BY path')

    def test_recursive_rename_duplicate_and_update(self):
        child = self.root / 'nested'; child.mkdir()
        file = child / '旅行.txt'; file.write_text('海辺の旅と青い空', encoding='utf-8')
        self.scan(); original = self.files()[0]; count = self.provider.calls
        self.scan(); self.assertEqual(self.provider.calls, count)
        renamed = child / '名前変更.txt'; file.rename(renamed)
        self.scan(); self.assertEqual(self.files()[0]['id'], original['id']); self.assertEqual(self.provider.calls, count)
        duplicate = self.root / 'コピー.txt'; duplicate.write_bytes(renamed.read_bytes())
        self.scan(); self.assertEqual(self.provider.calls, count)
        self.assertEqual(len(self.engine.search()['items']), 2)
        renamed.write_text('山で撮影した夕日', encoding='utf-8'); self.scan()
        self.assertEqual(self.provider.calls, count + 1)

    def test_symlinks_and_nested_roots_rejected(self):
        outside = self.base / 'private.txt'; outside.write_text('outside')
        (self.root / 'link.txt').symlink_to(outside)
        (self.root / 'dir-link').symlink_to(self.base, target_is_directory=True)
        inner = self.root / 'inner'; inner.mkdir()
        with self.assertRaises(ValueError): self.engine.add_root(str(inner))
        with self.assertRaises(ValueError): self.engine.add_root(str(self.base))
        self.scan(); self.assertEqual(self.files(), [])

    def test_missing_vs_offline_and_partial_walk(self):
        path = self.root / 'one.txt'; path.write_text('memo'); self.scan()
        moved = self.base / 'disconnected'; self.root.rename(moved)
        self.scan(); self.assertNotEqual(self.engine.roots()[0]['status'], 'online')
        self.assertEqual(self.files()[0]['status'], 'ready')
        self.assertFalse(self.engine.search()['items'][0]['available'])
        moved.rename(self.root)
        def inaccessible(*args, **kwargs):
            kwargs['onerror'](PermissionError('permission denied'))
            return iter([])
        with patch('engine.os.walk', side_effect=inaccessible): self.scan()
        self.assertEqual(self.files()[0]['status'], 'ready')
        path.unlink(); self.scan()
        self.assertEqual(self.files()[0]['status'], 'missing')

    def test_same_size_same_mtime_still_checks_ctime(self):
        import os
        path = self.root / 'one.txt'; path.write_text('alpha'); self.scan()
        old = path.stat(); count = self.provider.calls
        path.write_text('bravo'); os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.scan(); self.assertEqual(self.provider.calls, count + 1)

    def test_changed_chunk_reuses_identical_parts(self):
        path = self.root / 'long.txt'; text = 'a' * 5000; path.write_text(text); self.scan()
        count = self.provider.calls
        path.write_text(text[:2200] + 'b' + text[2201:]); self.scan()
        self.assertLess(self.provider.calls - count, len(list(chunks(text))))

    def test_model_signature_isolation(self):
        (self.root / 'one.txt').write_text('memo'); self.scan(); count = self.provider.calls
        self.provider.signature = 'test-model-v2'
        self.assertEqual(self.engine.search('memo', mode='semantic')['items'], [])
        self.scan(); self.assertEqual(self.provider.calls, count + 2)  # One query + one new document.
        self.assertEqual(len(self.engine.search('memo', mode='semantic')['items']), 1)

    def test_precision_switch_preserves_vectors_ids_and_reuses_on_return(self):
        (self.root / 'one.txt').write_text('memo'); self.scan()
        original_id = self.files()[0]['id']
        first = self.provider; first.variant = '4bit'
        second = CountingBackend(); second.variant = 'bf16'; second.signature = 'test-bf16-v1'
        providers = {'4bit': first, 'bf16': second}
        with patch('engine.GemmaMLX', side_effect=lambda variant: providers[variant]), patch('engine.model_cache_path', return_value=self.base):
            self.engine.close(); self.engine = Engine(self.base / 'index', start=False)
            self.engine.configure_model('bf16')
            self.assertEqual(self.engine.backend.signature, first.signature)  # Changes only after restart.
            self.engine.close(); self.engine = Engine(self.base / 'index', start=False)
            self.assertEqual(self.files()[0]['status'], 'pending')
            self.assertEqual(self.engine.search('memo', mode='semantic')['items'], [])
            self.assertEqual(len(self.engine.search('one.txt', mode='filename')['items']), 1)
            self.scan(); self.assertEqual(self.files()[0]['id'], original_id)
            self.assertEqual(self.engine.db.one('SELECT COUNT(DISTINCT model) n FROM segments')['n'], 2)
            self.assertEqual(len(self.engine.search('memo', mode='semantic')['items']), 1)
            self.engine.configure_model('4bit')
            self.engine.close(); self.engine = Engine(self.base / 'index', start=False)
            count = first.calls
            self.scan(); self.assertEqual(first.calls, count)
            self.assertEqual(self.files()[0]['status'], 'ready')
            self.assertEqual(self.files()[0]['id'], original_id)

    def test_precision_switch_rejects_busy_invalid_and_uninstalled(self):
        with self.assertRaises(ValueError): self.engine.configure_model('unknown')
        with self.assertRaisesRegex(ValueError, 'インデックス処理'): self.engine.configure_model('bf16')
        self.scan()
        with patch('engine.model_cache_path', side_effect=FileNotFoundError()):
            with self.assertRaisesRegex(ValueError, '未導入'): self.engine.configure_model('bf16')
        self.assertIsNone(self.engine.db.one("SELECT value FROM settings WHERE key='model_variant'"))
        self.engine.db.execute("INSERT INTO operations(id,kind,state,plan,created) VALUES('busy','move','running','[]',0)")
        with self.assertRaisesRegex(ValueError, 'ファイル操作'): self.engine.configure_model('bf16')

    def test_skip_metadata_and_filters_and_collections(self):
        (self.root / 'image.png').write_bytes(b'not an image')
        (self.root / 'record.xyz').write_bytes(b'unknown')
        (self.root / 'notes.txt').write_text('memo'); self.scan()
        statuses = {x['name']: x['status'] for x in self.files()}
        self.assertEqual(statuses['image.png'], 'error'); self.assertEqual(statuses['record.xyz'], 'skipped')
        item = self.engine.search('notes', mode='filename')['items'][0]
        collection = self.engine.save_collection('調査', [item['id']])['id']
        self.assertEqual(len(self.engine.search(collection_id=collection)['items']), 1)
        self.assertEqual(len(self.engine.search(extension='.txt', path_filter='source')['items']), 1)

    def test_cancelled_scan_never_marks_unseen_missing(self):
        (self.root / 'one.txt').write_text('memo'); self.scan()
        job = self.engine.enqueue(self.root_id)['id']; self.engine.job_control(job, 'cancel')
        with self.assertRaises(Interrupted): self.engine.scan(self.root_id, job)
        self.assertEqual(self.files()[0]['status'], 'ready')

    def test_restart_recovers_jobs_and_keeps_pause(self):
        running = self.engine.enqueue(self.root_id)['id']
        self.engine.db.execute("UPDATE jobs SET state='running' WHERE id=?", (running,))
        self.engine.close()
        self.engine = Engine(self.base / 'index', backend=self.provider, start=False)
        self.assertEqual(self.engine.db.one('SELECT state FROM jobs WHERE id=?', (running,))['state'], 'queued')
        self.engine.job_control(running, 'pause'); self.engine.close()
        self.engine = Engine(self.base / 'index', backend=self.provider, start=False)
        self.assertIn(running, self.engine.paused)
        self.engine.job_control(running, 'resume'); self.scan()

    def test_pause_resume_at_checkpoint(self):
        (self.root / 'one.txt').write_text('memo')
        job = self.engine.enqueue(self.root_id)['id']; self.engine.job_control(job, 'pause')
        thread = threading.Thread(target=self.engine.scan, args=(self.root_id, job)); thread.start()
        time.sleep(0.1); self.assertTrue(thread.is_alive())
        self.engine.job_control(job, 'resume'); thread.join(timeout=10)
        self.assertFalse(thread.is_alive()); self.assertEqual(self.files()[0]['status'], 'ready')

    def test_unregister_does_not_modify_source(self):
        path = self.root / 'one.txt'; path.write_text('memo'); self.scan()
        self.assertEqual(self.engine.status()['segment_count'], 1)
        self.engine.remove_root(self.root_id)
        self.assertEqual(self.engine.search()['items'], []); self.assertEqual(path.read_text(), 'memo')
        self.assertEqual(self.engine.status()['segment_count'], 0)
        self.assertEqual(self.engine.db.one('SELECT COUNT(*) n FROM segments')['n'], 1)

    def test_watchdog_updates_add_change_rename(self):
        self.engine.close(); self.engine = Engine(self.base / 'index', backend=self.provider, start=True, poll_seconds=5)
        def wait_for(predicate):
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if predicate(): return
                time.sleep(0.15)
            self.fail('automatic reconciliation timed out')
        path = self.root / 'auto.txt'; path.write_text('first')
        wait_for(lambda: self.engine.db.one("SELECT id FROM files WHERE path=? AND status='ready'", (str(path),)))
        count = self.provider.calls; path.write_text('second')
        wait_for(lambda: self.provider.calls > count)
        renamed = self.root / 'renamed.txt'; path.rename(renamed)
        wait_for(lambda: self.engine.db.one("SELECT id FROM files WHERE path=? AND status='ready'", (str(renamed),)))


if __name__ == '__main__': unittest.main(verbosity=2)
