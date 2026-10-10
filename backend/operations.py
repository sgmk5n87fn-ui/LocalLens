"""Explicit, previewed file operations. Never overwrite; keep cross-volume recovery copies."""
import ctypes
import hashlib
import json
import os
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path


def rename_exclusive(source, destination):
    # macOS kernel rejects an existing destination, including symlinks and races.
    library = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
    function = library.renamex_np
    function.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    function.restype = ctypes.c_int
    if function(os.fsencode(source), os.fsencode(destination), 4) != 0:  # RENAME_EXCL
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(destination))


def digest(path):
    result = hashlib.sha256()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('通常のファイルのみ操作できます')
        for block in iter(lambda: stream.read(1024**2), b''):
            result.update(block)
    return result.hexdigest()


class FileOperations:
    def __init__(self, engine):
        self.engine = engine
        self.db = engine.db
        self.lock = threading.Lock()
        self.db.execute("UPDATE operations SET state='interrupted',error='中断しました。元ファイルと移動先を確認し、再試行してください。' WHERE state='running'")
        self.db.execute("UPDATE operations SET state='undo_interrupted',error='Undoが中断しました。再試行できます。' WHERE state='undoing'")

    def _save(self, operation, state=None, error=None):
        if state: operation['state'] = state
        self.db.execute('UPDATE operations SET state=?,plan=?,error=? WHERE id=?',
                        (operation['state'], json.dumps(operation['items'], ensure_ascii=False), error, operation['id']))

    def _read(self, operation_id):
        operation = self.db.one('SELECT * FROM operations WHERE id=?', (operation_id,))
        if not operation: raise ValueError('操作が見つかりません')
        operation['items'] = json.loads(operation['plan'])
        return operation

    def preview(self, file_ids, destination, kind):
        if kind not in {'move', 'copy'} or not file_ids: raise ValueError('ファイルと操作を選択してください')
        if len(file_ids) > 500: raise ValueError('一度の操作は500件までです')
        target = Path(destination).expanduser().resolve(strict=True)
        if not target.is_dir(): raise ValueError('移動先フォルダを選んでください')
        info = target.stat()
        items, names = [], set()
        for file_id in dict.fromkeys(file_ids):
            file = self.db.one('SELECT * FROM files WHERE id=?', (file_id,))
            if not file: raise ValueError('ファイルが見つかりません')
            source = Path(file['path'])
            if source.is_symlink() or not source.is_file() or source.resolve() != source:
                raise ValueError(f'元ファイルを安全に参照できません: {source.name}')
            root = self.db.one('SELECT * FROM roots WHERE id=?', (file['root_id'],))
            if file['status'] != 'detached' and self.engine.availability(root) != 'online':
                raise ValueError('元のディスクが接続されていません')
            dest = target / source.name
            if source == dest or os.path.lexists(dest) or source.name.casefold() in names:
                raise ValueError(f'同名ファイルが衝突します: {source.name}。別のフォルダを選んでください。')
            names.add(source.name.casefold())
            source_info = source.stat()
            hash_value = digest(source)
            after = source.stat()
            if (source_info.st_ino, source_info.st_size, source_info.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
                raise ValueError('確認中に元ファイルが変更されました')
            items.append({'id': file_id, 'name': source.name, 'source': str(source), 'destination': str(dest),
                          'hash': hash_value, 'size': after.st_size, 'inode': after.st_ino, 'device': after.st_dev,
                          'destination_device': info.st_dev, 'destination_inode': info.st_ino,
                          'cross_volume': after.st_dev != info.st_dev, 'state': 'planned', 'recovery': None})
        operation_id = str(uuid.uuid4())
        self.db.execute("INSERT INTO operations(id,kind,state,plan,created) VALUES(?,?,'preview',?,?)",
                        (operation_id, kind, json.dumps(items, ensure_ascii=False), time.time()))
        return {'id': operation_id, 'kind': kind, 'items': items, 'state': 'preview'}

    def _copy_verified(self, source, destination, expected_hash):
        if os.path.lexists(destination): raise FileExistsError(f'同名ファイルがあります: {destination.name}')
        # ditto preserves Finder metadata, extended attributes, ACLs and resource forks.
        staging = Path(tempfile.mkdtemp(prefix='.locallens-stage-', dir=destination.parent))
        temp = staging / 'payload'
        try:
            result = subprocess.run(['/usr/bin/ditto', '--rsrc', '--extattr', '--acl', str(source), str(temp)],
                                    capture_output=True, timeout=3600)
            if result.returncode != 0: raise OSError(result.stderr.decode(errors='replace'))
            with open(temp, 'rb') as stream: os.fsync(stream.fileno())
            if digest(temp) != expected_hash: raise ValueError('コピーの検証に失敗しました。元ファイルを保持しています。')
            rename_exclusive(temp, destination)
            staging.rmdir()
        except BaseException:
            # Failed staging data is deliberately retained for inspection, never remove source.
            raise

    def _recovery_path(self, source, operation_id, prefix=''):
        folder = source.parent / '.LocalLens-Recovery'
        if folder.is_symlink(): raise ValueError('復旧フォルダがシンボリックリンクです')
        folder.mkdir(mode=0o700, exist_ok=True)
        return folder / (prefix + operation_id + '-' + source.name)

    def execute(self, operation_id):
        with self.lock:
            operation = self._read(operation_id)
            if operation['state'] not in {'preview', 'interrupted', 'failed'}:
                raise ValueError('この操作は実行済みです')
            self._save(operation, 'running')
            try:
                for item in operation['items']:
                    if item['state'] == 'done': continue
                    source, destination = Path(item['source']), Path(item['destination'])
                    parent = destination.parent
                    parent_info = parent.stat()
                    if parent.resolve() != parent or (parent_info.st_dev, parent_info.st_ino) != (item['destination_device'], item['destination_inode']):
                        raise ValueError('移動先フォルダまたはディスクが変わりました')
                    if item['state'] == 'planned':
                        info = source.lstat()
                        if source.resolve() != source or not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != (item['device'], item['inode']) or digest(source) != item['hash']:
                            raise ValueError(f'プレビュー後に元ファイルが変わりました: {source.name}')
                        if operation['kind'] == 'move' and not item['cross_volume']:
                            # Save intent first; crash recovery never repeats an overwrite.
                            item['state'] = 'renaming'; self._save(operation)
                            with self.engine.control_lock:
                                rename_exclusive(source, destination)
                        else:
                            item['state'] = 'copying'; self._save(operation)
                    if item['state'] == 'copying':
                        if not destination.exists():
                            if digest(source) != item['hash']: raise ValueError('元ファイルが変更されています')
                            self._copy_verified(source, destination, item['hash'])
                        if digest(destination) != item['hash']: raise ValueError('移動先の内容が一致しません')
                        item['state'] = 'copied'; self._save(operation)
                    if item['state'] == 'renaming':
                        if source.exists() and not destination.exists() and digest(source) == item['hash']:
                            with self.engine.control_lock:
                                rename_exclusive(source, destination)
                        if source.exists() or not destination.is_file() or digest(destination) != item['hash']:
                            raise ValueError('移動を完了できませんでした。両方の場所を確認してください。')
                    elif operation['kind'] == 'move' and item['state'] == 'copied':
                        if digest(destination) != item['hash']: raise ValueError('移動先が変更されています')
                        if source.exists():
                            info = source.lstat()
                            if info.st_ino != item['inode'] or digest(source) != item['hash']: raise ValueError('元ファイルが変更されています。復旧コピーを保持しています。')
                            recovery = self._recovery_path(source, operation_id)
                            item['recovery'] = str(recovery); self._save(operation)
                            with self.engine.control_lock:
                                rename_exclusive(source, recovery)
                        elif not item['recovery'] or not Path(item['recovery']).exists():
                            raise ValueError('元ファイルの復旧コピーを確認できません')
                    if operation['kind'] == 'move':
                        self.engine.sync_location(item['id'], destination, item['hash'])
                    else:
                        for root in self.engine.roots():
                            if Path(root['path']) in destination.parents: self.engine.enqueue(root['id'])
                    item['state'] = 'done'; self._save(operation)
                self._save(operation, 'completed')
            except BaseException as exc:
                self._save(operation, 'failed', str(exc))
                raise
            return {'ok': True}

    def undo(self, operation_id):
        with self.lock:
            operation = self._read(operation_id)
            if operation['kind'] != 'move' or operation['state'] not in {'completed', 'undo_failed', 'undo_interrupted'}:
                raise ValueError('移動のみ元に戻せます')
            # Check every endpoint before touching any of the selected files.
            for item in operation['items']:
                if item['state'] == 'undone': continue
                resuming = item['state'] in {'undo_move_intent','undo_restore_intent','undo_archiving'}
                if os.path.lexists(item['source']):
                    if not resuming or digest(item['source']) != item['hash']:
                        raise ValueError('元の場所に同名ファイルがあります。上書きせず中止しました。')
                destination = Path(item['destination'])
                if destination.exists():
                    if digest(destination) != item['hash']: raise ValueError('移動先の内容が変更されています。Undoを中止しました。')
                elif not resuming:
                    raise ValueError('移動先が見つかりません')
                if item['cross_volume'] and not Path(item['source']).exists() and (not item['recovery'] or digest(item['recovery']) != item['hash']):
                    raise ValueError('元ディスクの復旧コピーが利用できません')
            self._save(operation, 'undoing')
            try:
                for item in reversed(operation['items']):
                    if item['state'] == 'undone': continue
                    source, destination = Path(item['source']), Path(item['destination'])
                    if item['cross_volume']:
                        item['state'] = 'undo_restore_intent'; self._save(operation)
                        if not source.exists(): rename_exclusive(Path(item['recovery']), source)
                        backup = Path(item.get('undo_recovery') or self._recovery_path(destination, operation_id, 'undo-'))
                        item['undo_recovery'] = str(backup); item['state'] = 'undo_archiving'; self._save(operation)
                        if destination.exists(): rename_exclusive(destination, backup)
                        elif not backup.exists() or digest(backup) != item['hash']:
                            raise ValueError('移動先の復旧コピーを確認できません')
                    else:
                        item['state'] = 'undo_move_intent'; self._save(operation)
                        if not source.exists(): rename_exclusive(destination, source)
                        elif destination.exists(): raise ValueError('Undoの両方のパスが存在します。確認してください。')
                    self.engine.sync_location(item['id'], source, item['hash'])
                    item['state'] = 'undone'; self._save(operation)
                self._save(operation, 'undone')
            except BaseException as exc:
                self._save(operation, 'undo_failed', str(exc))
                raise
        return {'ok': True}

    def create_folder(self, parent, name):
        if not name.strip() or name in {'.','..'} or '/' in name or '\x00' in name:
            raise ValueError('有効なフォルダ名を入力してください')
        parent = Path(parent).resolve(strict=True)
        target = parent / name
        target.mkdir()  # Existing paths are rejected, never merged.
        return {'path': str(target)}
