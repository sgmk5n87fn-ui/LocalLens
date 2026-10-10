import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from engine import Engine
from operations import digest, rename_exclusive
from test_engine import CountingBackend


class OperationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.source = self.base / 'source'; self.source.mkdir()
        self.target = self.base / 'target'; self.target.mkdir()
        self.file = self.source / '日本語.txt'; self.file.write_text('安全なファイル操作を検証します。')
        self.engine = Engine(self.base / 'index', backend=CountingBackend(), start=False)
        self.root = self.engine.add_root(str(self.source))['id']; self.engine.scan(self.root)
        self.file_id = self.engine.db.one('SELECT id FROM files')['id']
    def tearDown(self): self.engine.close(); self.temp.cleanup()
    def preview(self, kind='move'): return self.engine.operations.preview([self.file_id], str(self.target), kind)

    def test_move_and_undo_preserve_id_vectors(self):
        calls = self.engine.backend.calls
        plan = self.preview(); self.engine.operations.execute(plan['id'])
        self.assertFalse(self.file.exists()); self.assertTrue((self.target / self.file.name).exists())
        result = self.engine.search()['items'][0]; self.assertEqual(result['id'], self.file_id)
        self.assertEqual(result['status'], 'detached')
        self.engine.operations.undo(plan['id']); self.assertTrue(self.file.exists())
        self.assertEqual(self.engine.backend.calls, calls)

    def test_registered_destination_tracks_and_reuses(self):
        new_root = self.engine.add_root(str(self.target))['id']
        plan = self.preview(); self.engine.operations.execute(plan['id'])
        self.engine.scan(new_root)
        file = self.engine.db.one('SELECT * FROM files WHERE id=?', (self.file_id,))
        self.assertEqual(file['root_id'], new_root); self.assertEqual(file['status'], 'ready')
        self.assertEqual(self.engine.backend.calls, 1)

    def test_copy_preserves_source_and_content(self):
        plan = self.preview('copy'); self.engine.operations.execute(plan['id'])
        self.assertTrue(self.file.exists()); self.assertEqual(digest(self.file), digest(self.target / self.file.name))

    def test_collisions_before_and_after_preview_never_overwrite(self):
        destination = self.target / self.file.name; destination.write_text('existing')
        with self.assertRaises(ValueError): self.preview()
        destination.unlink(); plan = self.preview(); destination.write_text('new race')
        with self.assertRaises(OSError): self.engine.operations.execute(plan['id'])
        self.assertEqual(destination.read_text(), 'new race'); self.assertTrue(self.file.exists())

    def test_changed_source_prevents_operation(self):
        plan = self.preview(); self.file.write_text('modified')
        with self.assertRaises(ValueError): self.engine.operations.execute(plan['id'])
        self.assertTrue(self.file.exists()); self.assertFalse((self.target / self.file.name).exists())

    def test_changed_destination_or_original_collision_prevents_undo(self):
        plan = self.preview(); self.engine.operations.execute(plan['id'])
        self.file.write_text('new original')
        with self.assertRaises(ValueError): self.engine.operations.undo(plan['id'])
        self.assertEqual(self.file.read_text(), 'new original')
        self.file.unlink(); (self.target / self.file.name).write_text('changed destination')
        with self.assertRaises(ValueError): self.engine.operations.undo(plan['id'])
        self.assertFalse(self.file.exists())

    def test_cross_volume_branch_keeps_recovery_and_undo(self):
        plan = self.preview(); operation = self.engine.operations._read(plan['id'])
        operation['items'][0]['cross_volume'] = True; self.engine.operations._save(operation)
        self.engine.operations.execute(plan['id'])
        operation = self.engine.operations._read(plan['id'])
        recovery = Path(operation['items'][0]['recovery'])
        self.assertTrue(recovery.exists()); self.assertFalse(self.file.exists())
        self.engine.operations.undo(plan['id']); self.assertTrue(self.file.exists())
        self.assertFalse((self.target / self.file.name).exists())
        self.assertEqual(len(list((self.target / '.LocalLens-Recovery').iterdir())), 1)

    def test_interrupted_rename_can_be_recovered(self):
        plan = self.preview(); operation = self.engine.operations._read(plan['id'])
        operation['items'][0]['state'] = 'renaming'; self.engine.operations._save(operation, 'running')
        rename_exclusive(self.file, self.target / self.file.name)
        self.engine.close(); self.engine = Engine(self.base / 'index', backend=CountingBackend(), start=False)
        self.assertEqual(self.engine.operations._read(plan['id'])['state'], 'interrupted')
        self.engine.operations.execute(plan['id']); self.engine.operations.undo(plan['id'])
        self.assertTrue(self.file.exists())

    def test_copy_verification_failure_keeps_source(self):
        plan = self.preview('copy')
        with patch.object(self.engine.operations, '_copy_verified', side_effect=ValueError('failed verification')):
            with self.assertRaises(ValueError): self.engine.operations.execute(plan['id'])
        self.assertTrue(self.file.exists()); self.assertEqual(self.engine.operations._read(plan['id'])['state'], 'failed')

    def test_new_folder_collision_rejected(self):
        result = self.engine.operations.create_folder(str(self.target), '新しいフォルダ')
        self.assertTrue(Path(result['path']).is_dir())
        with self.assertRaises(FileExistsError): self.engine.operations.create_folder(str(self.target), '新しいフォルダ')

    def test_missing_destination_metadata_does_not_block_move(self):
        root = self.engine.add_root(str(self.target))['id']
        target = self.target / self.file.name; target.write_text('old content')
        self.engine.scan(root); target.unlink(); self.engine.scan(root)
        plan = self.preview(); self.engine.operations.execute(plan['id'])
        self.assertEqual(self.engine.db.one('SELECT id FROM files WHERE path=?',(str(target),))['id'],self.file_id)

    def test_interrupted_undo_can_be_recovered(self):
        plan=self.preview();self.engine.operations.execute(plan['id'])
        operation=self.engine.operations._read(plan['id'])
        operation['items'][0]['state']='undo_move_intent';self.engine.operations._save(operation,'undoing')
        rename_exclusive(self.target / self.file.name,self.file)
        self.engine.close();self.engine=Engine(self.base / 'index',backend=CountingBackend(),start=False)
        self.assertEqual(self.engine.operations._read(plan['id'])['state'],'undo_interrupted')
        self.engine.operations.undo(plan['id']);self.assertTrue(self.file.exists())


if __name__ == '__main__': unittest.main(verbosity=2)
