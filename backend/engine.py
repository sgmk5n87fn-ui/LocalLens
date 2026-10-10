"""Durable local index, reconciliation and retrieval; never modifies source files."""
import hashlib
import base64
import io
import heapq
import json
import os
import plistlib
import queue
import shutil
import stat
import subprocess
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from database import Database
from embedding import GemmaMLX, MODEL_SPECS, model_cache_path

IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
TEXTS = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".yaml", ".yml", ".py", ".swift", ".html", ".css", ".js", ".log"}
VIDEOS = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
AUDIOS = {".wav", ".mp3", ".m4a", ".aiff", ".aif", ".flac", ".ogg"}
PACKAGES = {".app", ".photoslibrary", ".bundle", ".framework", ".git", ".venv"}
LIMITS = {"image": 128 * 1024**2, "text": 16 * 1024**2, "pdf": 128 * 1024**2, "video": 2 * 1024**3, "audio": 256 * 1024**2}


def kind_of(path):
    ext = Path(path).suffix.lower()
    return "image" if ext in IMAGES else "text" if ext in TEXTS else "pdf" if ext == ".pdf" else "video" if ext in VIDEOS else "audio" if ext in AUDIOS else "other"


def chunks(text, length=1800, overlap=180):
    text = text.replace("\x00", "").strip()
    for i in range(0, len(text), length - overlap):
        value = text[i:i + length]
        if value.strip():
            yield value
        if i + length >= len(text):
            break


def volume_info(path):
    """A mounted volume UUID, independent of its current /Volumes display name."""
    try:
        result = subprocess.run(["/usr/sbin/diskutil", "info", "-plist", str(path)], capture_output=True, timeout=5)
        info = plistlib.loads(result.stdout)
        return {"volume_id": info.get("VolumeUUID") or info.get("DiskUUID"),
                "mount_point": info.get("MountPoint", "/"), "device": os.stat(path).st_dev}
    except Exception:
        # Device number remains a conservative fallback, never assume another disk is the original.
        return {"volume_id": None, "mount_point": str(Path(path).anchor), "device": os.stat(path).st_dev}


class Interrupted(Exception):
    pass


class Engine:
    def __init__(self, directory, backend=None, start=True, poll_seconds=90, secret_key=None):
        self.secret = secret_key is not None
        self.db = Database(directory, secret_key=secret_key)
        selected = self.db.one("SELECT value FROM settings WHERE key='model_variant'")
        self.backend = backend or GemmaMLX(selected['value'] if selected else ('bf16' if self.secret else '4bit'))
        self.thumbnails = self.db.directory / "thumbnails"
        if not self.secret:
            self.thumbnails.mkdir(exist_ok=True)
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.control_lock = threading.RLock()
        self.query_lock = threading.Lock()
        self.query_cache = OrderedDict()
        self.active = None
        self.paused = set()
        self.cancelled = set()
        self.dirty = {}
        self.observer = None
        self.watches = {}
        self.poll_seconds = poll_seconds
        self.scan_tokens = {}
        self.db.execute("UPDATE jobs SET state='queued',phase='再起動から復旧' WHERE state='running'")
        self.paused = {x["id"] for x in self.db.rows("SELECT id FROM jobs WHERE state='paused'")}
        from operations import FileOperations
        self.operations = FileOperations(self)
        self.worker = self.monitor = None
        if backend is None:
            self._prepare_model_index()
        if start:
            self.worker = threading.Thread(target=self._work, daemon=True, name="index-worker")
            self.monitor = threading.Thread(target=self._monitor, daemon=True, name="index-monitor")
            self.worker.start()
            self.monitor.start()

    def _prepare_model_index(self):
        """Retain prior vectors and file IDs, while exposing only the active model."""
        previous = self.db.one("SELECT value FROM settings WHERE key='active_model'")
        with self.db.transaction() as db:
            changed = db.execute("UPDATE files SET status='pending',error=NULL WHERE status='ready' AND NOT EXISTS(SELECT 1 FROM segments s WHERE s.content_hash=files.content_hash AND s.model=?)", (self.backend.signature,)).rowcount
            changed += db.execute("UPDATE files SET status='ready',error=NULL WHERE status='pending' AND EXISTS(SELECT 1 FROM segments s WHERE s.content_hash=files.content_hash AND s.model=?)", (self.backend.signature,)).rowcount
            db.execute("INSERT INTO settings(key,value) VALUES('active_model',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (self.backend.signature,))
        if changed:
            self.bump_revision()
        if previous and previous['value'] != self.backend.signature:
            for root in self.roots():
                self.enqueue(root['id'])
        else:
            for root in self.db.rows("SELECT DISTINCT root_id id FROM files WHERE status='pending'"):
                self.enqueue(root['id'])

    def configure_model(self, variant):
        if variant not in MODEL_SPECS:
            raise ValueError("対応していないモデルです")
        with self.control_lock:
            if self.active or self.db.one("SELECT id FROM jobs WHERE state IN ('queued','running','paused')"):
                raise ValueError("インデックス処理の完了またはキャンセル後にモデルを切り替えてください")
            if self.db.one("SELECT id FROM operations WHERE state IN ('running','undoing')"):
                raise ValueError("ファイル操作の完了後にモデルを切り替えてください")
            try:
                model_cache_path(variant)
            except Exception as exc:
                raise ValueError("モデルが未導入です。Setup.commandで取得してから切り替えてください") from exc
            self.db.execute("INSERT INTO settings(key,value) VALUES('model_variant',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (variant,))
        return {"restart_required": True}

    def roots(self):
        return self.db.rows("""SELECT r.*, COUNT(f.id) AS file_count,
          SUM(CASE WHEN f.status='ready' THEN 1 ELSE 0 END) AS indexed_count
          FROM roots r LEFT JOIN files f ON f.root_id=r.id AND f.status!='missing'
          GROUP BY r.id ORDER BY r.name""")

    def add_root(self, path):
        original = Path(path).expanduser().absolute()
        if original.is_symlink():
            raise ValueError("シンボリックリンクは登録できません")
        path = original.resolve(strict=True)
        if not path.is_dir():
            raise ValueError("フォルダを選択してください")
        if path == Path(path.anchor):
            raise ValueError("ディスク全体は登録できません。対象フォルダを選んでください")
        for root in self.roots():
            other = Path(root["path"])
            if path == other or path in other.parents or other in path.parents:
                raise ValueError(f"登録済みフォルダと重複しています: {root['path']}")
        if path == self.db.directory.resolve() or self.db.directory.resolve() in path.parents or path in self.db.directory.resolve().parents:
            raise ValueError("アプリのインデックス保存先を含むフォルダは登録できません")
        info = volume_info(path)
        root_id = str(uuid.uuid4())
        relative = os.path.relpath(path, info["mount_point"])
        self.db.execute("INSERT INTO roots(id,path,name,volume_id,mount_point,relative_path,device) VALUES(?,?,?,?,?,?,?)",
                        (root_id, str(path), path.name, info["volume_id"], info["mount_point"], relative, info["device"]))
        self.enqueue(root_id)
        return {"id": root_id}

    def remove_root(self, root_id):
        # Cancel and wait before deleting its DB rows to avoid orphan writes.
        with self.control_lock:
            for job in self.db.rows("SELECT id FROM jobs WHERE root_id=? AND state IN ('queued','running','paused')", (root_id,)):
                self.cancelled.add(job["id"])
                self.paused.discard(job["id"])
                self.db.execute("UPDATE jobs SET state='cancelled' WHERE id=?", (job["id"],))
            self.db.execute("DELETE FROM roots WHERE id=?", (root_id,))
        self.wake.set()
        return {"ok": True}

    def enqueue(self, root_id):
        if not self.db.one("SELECT id FROM roots WHERE id=?", (root_id,)):
            raise ValueError("登録フォルダが見つかりません")
        with self.control_lock:
            existing = self.db.one("SELECT id FROM jobs WHERE root_id=? AND state IN ('queued','running','paused')", (root_id,))
            if existing:
                return existing
            job_id = str(uuid.uuid4())
            self.db.execute("INSERT INTO jobs(id,root_id,state,started) VALUES(?,?,'queued',?)", (job_id, root_id, time.time()))
        self.wake.set()
        return {"id": job_id}

    def job_control(self, job_id, action):
        with self.control_lock:
            job = self.db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
            if not job:
                raise ValueError("ジョブが見つかりません")
            if action == "pause" and job["state"] in {"queued", "running"}:
                self.paused.add(job_id)
                self.db.execute("UPDATE jobs SET state='paused',phase='一時停止' WHERE id=?", (job_id,))
            elif action == "resume" and job["state"] == "paused":
                self.paused.discard(job_id)
                self.db.execute("UPDATE jobs SET state=?,phase='再開' WHERE id=?", ("running" if self.active == job_id else "queued", job_id))
            elif action == "cancel":
                self.cancelled.add(job_id)
                self.paused.discard(job_id)
                self.db.execute("UPDATE jobs SET state='cancelled',phase='キャンセル' WHERE id=?", (job_id,))
        self.wake.set()
        return {"ok": True}

    def _checkpoint(self, job_id):
        while job_id in self.paused and not self.stop.is_set():
            self.wake.wait(0.5)
            self.wake.clear()
        if self.stop.is_set() or job_id in self.cancelled or not self.db.one("SELECT id FROM jobs WHERE id=?", (job_id,)):
            raise Interrupted()

    def _work(self):
        while not self.stop.is_set():
            job = self.db.one("SELECT * FROM jobs WHERE state='queued' ORDER BY started LIMIT 1")
            if not job:
                self.wake.wait(0.5)
                self.wake.clear()
                continue
            self.active = job["id"]
            try:
                self.scan(job["root_id"], job["id"])
            except Interrupted:
                pass
            except Exception as exc:
                self.db.execute("UPDATE jobs SET state='failed',error=?,finished=? WHERE id=?", (str(exc), time.time(), job["id"]))
            finally:
                self.active = None

    def availability(self, root):
        path = Path(root["path"])
        mount = Path(root["mount_point"] or "/")
        if not path.exists():
            return "offline" if not mount.exists() else "unavailable"
        try:
            if path.is_symlink() or os.stat(path).st_dev != root["device"]:
                return "offline"
            if not os.access(path, os.R_OK | os.X_OK):
                return "unavailable"
            return "online"
        except OSError:
            return "unavailable"

    def _monitor(self):
        from watchdog.observers import Observer
        from watchdog.events import FileSystemEventHandler
        engine = self
        class Handler(FileSystemEventHandler):
            def __init__(self, root_id): self.root_id = root_id
            def on_any_event(self, event):
                if event.event_type not in {"opened", "closed_no_write"}:
                    with engine.control_lock:
                        engine.dirty[self.root_id] = time.monotonic()
        self.observer = Observer()
        self.observer.start()
        last_reconcile = time.monotonic()
        last_volumes = 0
        while not self.stop.wait(2):
            if time.monotonic() - last_volumes > 30:
                self.refresh_volumes()
                last_volumes = time.monotonic()
            roots = self.roots()
            live = {x["id"] for x in roots}
            for root_id in set(self.watches) - live:
                self.observer.unschedule(self.watches.pop(root_id))
            for root in roots:
                state = self.availability(root)
                if state != root["status"]:
                    self.db.execute("UPDATE roots SET status=? WHERE id=?", (state, root["id"]))
                    if state == "online":
                        self.enqueue(root["id"])
                if state == "online" and root["id"] not in self.watches:
                    try:
                        self.watches[root["id"]] = self.observer.schedule(Handler(root["id"]), root["path"], recursive=True)
                    except Exception:
                        pass  # Periodic reconciliation still works without notifications.
                elif state != "online" and root["id"] in self.watches:
                    self.observer.unschedule(self.watches.pop(root["id"]))
            now = time.monotonic()
            for root in roots:
                if self.availability(root) != "online":
                    continue
                with self.control_lock:
                    dirty_at = self.dirty.get(root["id"])
                    active_job = self.db.one("SELECT id FROM jobs WHERE root_id=? AND state IN ('queued','running','paused')", (root["id"],))
                    if active_job:
                        continue  # Keep the dirty event for a second pass after the active scan.
                    if (dirty_at is not None and now - dirty_at > 2) or now - last_reconcile > self.poll_seconds:
                        self.dirty.pop(root["id"], None)
                        self.enqueue(root["id"])
            if now - last_reconcile > self.poll_seconds:
                last_reconcile = now
        self.observer.stop()
        self.observer.join(timeout=3)

    def refresh_volumes(self):
        for root in self.roots():
            if not root['volume_id']:
                continue
            candidates = [Path(root['mount_point'])]
            if str(root['mount_point']).startswith('/Volumes/'):
                candidates.extend(Path('/Volumes').iterdir())
            for mount in dict.fromkeys(candidates):
                if not mount.exists():
                    continue
                try:
                    info = volume_info(mount)
                    if info['volume_id'] != root['volume_id']:
                        continue
                    new_path = str(mount / root['relative_path'])
                    if new_path != root['path'] or info['device'] != root['device']:
                        with self.control_lock, self.db.transaction() as db:
                            files = db.execute('SELECT id,path FROM files WHERE root_id=?', (root['id'],)).fetchall()
                            for item in files:
                                relative = os.path.relpath(item['path'], root['path'])
                                db.execute('UPDATE files SET path=? WHERE id=?', (str(Path(new_path) / relative), item['id']))
                            db.execute('UPDATE roots SET path=?,mount_point=?,device=? WHERE id=?',
                                       (new_path, str(mount), info['device'], root['id']))
                        if root['id'] in self.watches and self.observer:
                            self.observer.unschedule(self.watches.pop(root['id']))
                    break
                except (OSError, ValueError):
                    continue

    def scan(self, root_id, job_id=None):
        root = self.db.one("SELECT * FROM roots WHERE id=?", (root_id,))
        if root is None:
            raise Interrupted()
        if job_id is None:
            job_id = self.enqueue(root_id)["id"]
        self._checkpoint(job_id)
        if Path(root['path']).exists() and root['volume_id']:
            info = volume_info(root['path'])
            if info['volume_id'] != root['volume_id']:
                self.db.execute("UPDATE roots SET status='offline' WHERE id=?", (root_id,))
                self.db.execute("UPDATE jobs SET state='offline',phase='別のディスクです' WHERE id=?", (job_id,))
                return
        state = self.availability(root)
        self.db.execute("UPDATE roots SET status=? WHERE id=?", (state, root_id))
        if state != "online":
            self.db.execute("UPDATE jobs SET state='offline',phase='フォルダにアクセスできません',finished=? WHERE id=?", (time.time(), job_id))
            return
        token = str(uuid.uuid4())
        self.scan_tokens[root_id] = token
        self.db.execute("UPDATE jobs SET state='running',phase='ファイル検出',discovered=0,completed=0,reused=0,errors=0,error=NULL WHERE id=?", (job_id,))
        paths = []
        walk_errors = []
        for folder, directories, names in os.walk(root["path"], followlinks=False, onerror=walk_errors.append):
            self._checkpoint(job_id)
            safe_directories = []
            for d in directories:
                child = Path(folder, d)
                if d.startswith('.') or child.suffix.lower() in PACKAGES or child.is_symlink():
                    continue
                try:
                    if child.stat().st_dev == root['device']:
                        safe_directories.append(d)
                except OSError as exc:
                    walk_errors.append(exc)
            directories[:] = safe_directories
            for name in names:
                if not name.startswith('.'):
                    path = Path(folder, name)
                    try:
                        mode = path.lstat().st_mode
                        if stat.S_ISREG(mode) and not path.is_symlink():
                            paths.append(path)
                    except OSError as exc:
                        walk_errors.append(exc)
            self.db.execute("UPDATE jobs SET discovered=? WHERE id=?", (len(paths), job_id))
        errors, completed, reused = 0, 0, 0
        for path in paths:
            self._checkpoint(job_id)
            if self.availability(root) != "online":
                self.db.execute("UPDATE roots SET status='offline' WHERE id=?", (root_id,))
                self.db.execute("UPDATE jobs SET state='offline',phase='切断のため中断',finished=? WHERE id=?", (time.time(), job_id))
                return
            self.db.execute("UPDATE jobs SET phase='Embedding生成',current=? WHERE id=?", (str(path), job_id))
            try:
                reused += int(self._index_file(root, path, token, job_id))
            except Interrupted:
                raise
            except Exception as exc:
                errors += 1
                self.db.execute("UPDATE files SET status='error',error=? WHERE path=?", (str(exc), str(path)))
            completed += 1
            self.db.execute("UPDATE jobs SET completed=?,reused=?,errors=? WHERE id=?", (completed, reused, errors, job_id))
            # Yield resources between files, allowing interactive queries and UI polling.
            time.sleep(0.015)
        self._checkpoint(job_id)
        if self.availability(root) == "online" and not walk_errors:
            removed = self.db.execute("UPDATE files SET status='missing',error=NULL WHERE root_id=? AND status NOT IN ('missing','detached') AND (seen IS NULL OR seen!=?)", (root_id, token))
            if removed:
                self.bump_revision()
        message = str(walk_errors[0]) if walk_errors else None
        self.db.execute("UPDATE roots SET last_scan=?,error=? WHERE id=?", (time.time(), message, root_id))
        self.db.execute("UPDATE jobs SET state=?,phase='完了',current=NULL,errors=?,error=?,finished=? WHERE id=?",
                        ("completed" if not walk_errors else "partial", errors + len(walk_errors), message, time.time(), job_id))

    def bump_revision(self):
        self.db.execute("INSERT INTO settings(key,value) VALUES('revision','1') ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1")

    def _safe_stat(self, root, path):
        # Both resolved ancestors and O_NOFOLLOW protect against symlink replacements.
        resolved = path.resolve(strict=True)
        if Path(root["path"]) not in resolved.parents or path.is_symlink():
            raise ValueError("登録範囲外またはシンボリックリンクです")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_dev != root["device"]:
            raise ValueError("特殊ファイルまたは別ボリュームです")
        return info

    def _hash(self, path):
        digest = hashlib.sha256()
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, 'rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(block)
        return digest.hexdigest()

    def _index_file(self, root, path, token, job_id):
        info = self._safe_stat(root, path)
        resource = f"{root['volume_id'] or root['device']}:{info.st_ino}"
        old = self.db.one("SELECT * FROM files WHERE path=?", (str(path),))
        if old is None or old['resource_key'] != resource:
            moved = self.db.one("SELECT * FROM files WHERE root_id=? AND resource_key=? ORDER BY modified DESC LIMIT 1", (root["id"], resource))
            if moved and not Path(moved["path"]).exists():
                old = moved
        file_id = old["id"] if old else str(uuid.uuid4())
        kind = kind_of(path)
        metadata_changed = old is None or any([old['path'] != str(path), old['mtime_ns'] != info.st_mtime_ns,
                                                old['ctime_ns'] != info.st_ctime_ns, old['size'] != info.st_size])
        self._checkpoint(job_id)
        with self.control_lock:
            if job_id in self.cancelled:
                raise Interrupted()
            latest = self._safe_stat(root,path)
            if (latest.st_ino,latest.st_size,latest.st_mtime_ns,latest.st_ctime_ns) != (info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns):
                raise ValueError('検出後に変更または移動されました。次のスキャンで再試行します')
            self.resolve_path_collision(file_id, str(path))
            self.db.execute("""INSERT INTO files(id,root_id,path,name,extension,resource_key,size,mtime_ns,ctime_ns,kind,status,seen,modified)
              VALUES(?,?,?,?,?,?,?,?,?,?,'pending',?,?) ON CONFLICT(id) DO UPDATE SET
              root_id=excluded.root_id,path=excluded.path,name=excluded.name,extension=excluded.extension,resource_key=excluded.resource_key,
              size=excluded.size,mtime_ns=excluded.mtime_ns,ctime_ns=excluded.ctime_ns,seen=excluded.seen,
              kind=excluded.kind,modified=excluded.modified""",
              (file_id, root["id"], str(path), path.name, path.suffix.lower(), resource, info.st_size,
               info.st_mtime_ns, info.st_ctime_ns, kind, token, info.st_mtime))
        if kind == "other" or info.st_size > LIMITS.get(kind, 0):
            reason = "未対応形式（ファイル名で検索できます）" if kind == "other" else "サイズ上限を超えています"
            self.db.execute("UPDATE files SET status='skipped',error=? WHERE id=?", (reason, file_id))
            if metadata_changed: self.bump_revision()
            return True
        unchanged = old and old["size"] == info.st_size and old["mtime_ns"] == info.st_mtime_ns and old["ctime_ns"] == info.st_ctime_ns
        content_hash = old["content_hash"] if unchanged else None
        if content_hash and self.db.one("SELECT id FROM segments WHERE content_hash=? AND model=?", (content_hash, self.backend.signature)):
            self.db.execute("UPDATE files SET status='ready',error=NULL WHERE id=?", (file_id,))
            if metadata_changed: self.bump_revision()
            return True
        content_hash = content_hash or self._hash(path)
        after = self._safe_stat(root, path)
        if (after.st_size, after.st_mtime_ns, after.st_ctime_ns, after.st_ino) != (info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino):
            raise ValueError("読込中に変更されました。次回スキャンで再試行します")
        self.db.execute("INSERT OR IGNORE INTO contents(hash,kind,size) VALUES(?,?,?)", (content_hash, kind, info.st_size))
        self.db.execute("UPDATE files SET content_hash=?,status='pending',error=NULL WHERE id=?", (content_hash, file_id))
        existing = self.db.one("SELECT id FROM segments WHERE content_hash=? AND model=?", (content_hash, self.backend.signature))
        if existing:
            self.db.execute("UPDATE files SET status='ready' WHERE id=?", (file_id,))
            if metadata_changed: self.bump_revision()
            return True
        # Prepare derived data in memory; publish all segments atomically only on full success.
        segments, thumbnail, duration = self._extract(path, kind, content_hash, root, job_id)
        after = self._safe_stat(root, path)
        if (after.st_size, after.st_mtime_ns, after.st_ctime_ns, after.st_ino) != (info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino):
            raise ValueError("処理中に変更されました。再スキャンが必要です")
        self._checkpoint(job_id)
        with self.control_lock:
            if job_id in self.cancelled:
                raise Interrupted()
            with self.db.transaction() as db:
                for ordinal, segment in enumerate(segments):
                    db.execute("INSERT OR REPLACE INTO segments(content_hash,model,ordinal,modality,text,page,start_seconds,end_seconds,vector,dimension) VALUES(?,?,?,?,?,?,?,?,?,768)",
                      (content_hash, self.backend.signature, ordinal, kind, segment.get("text"), segment.get("page"),
                       segment.get("start"), segment.get("end"), segment["vector"].astype('<f4').tobytes()))
                db.execute("UPDATE contents SET thumbnail=?,duration=? WHERE hash=?", (thumbnail, duration, content_hash))
                db.execute("UPDATE files SET status='ready',error=NULL WHERE id=?", (file_id,))
        self.bump_revision()
        return False

    def _text_vector(self, text):
        key = hashlib.sha256(text.encode('utf-8')).hexdigest()
        cached = self.db.one("SELECT vector FROM vector_cache WHERE key=? AND model=?", (key, self.backend.signature))
        if cached:
            return np.frombuffer(cached["vector"], dtype='<f4').copy()
        vector = self.backend.text(text)
        self.db.execute("INSERT OR IGNORE INTO vector_cache(key,model,vector) VALUES(?,?,?)", (key, self.backend.signature, vector.astype('<f4').tobytes()))
        return vector

    def _thumbnail(self, image, content_hash):
        thumb = ImageOps.exif_transpose(image).convert('RGBA' if 'A' in image.getbands() else 'RGB')
        thumb.thumbnail((480, 360))
        encoded = io.BytesIO()
        thumb.save(encoded, format='WEBP', quality=80, method=4)
        if self.secret:
            self.db.execute('INSERT OR REPLACE INTO thumbnails(key,data) VALUES(?,?)', (content_hash, encoded.getvalue()))
            return 'vault:' + content_hash
        path = self.thumbnails / (content_hash + ".webp")
        temp = path.with_suffix('.tmp')
        temp.write_bytes(encoded.getvalue())
        temp.replace(path)
        return str(path)

    def thumbnail_data(self, key):
        if not self.secret or not key.startswith('vault:'):
            raise ValueError('サムネイルを読み込めません')
        row = self.db.one('SELECT data FROM thumbnails WHERE key=?', (key[6:],))
        if row is None:
            raise ValueError('サムネイルがありません')
        # PNG transport uses the native decoder; stored thumbnail remains WebP.
        with Image.open(io.BytesIO(row['data'])) as image:
            output = io.BytesIO(); image.save(output, format='PNG')
        return {'data': base64.b64encode(output.getvalue()).decode('ascii')}

    def _extract(self, path, kind, content_hash, root, job_id):
        segments, thumbnail, duration = [], None, None
        if kind == "image":
            with Image.open(path) as source:
                image = ImageOps.exif_transpose(source)
                thumbnail = self._thumbnail(image, content_hash)
                image = image.convert('RGB')
                image.thumbnail((2048, 2048))
                segments.append({"vector": self.backend.image(image)})
        elif kind in {"text", "pdf"}:
            if kind == "text":
                raw = path.read_bytes()
                text = None
                for encoding in ['utf-8-sig', 'utf-16', 'cp932']:
                    try:
                        text = raw.decode(encoding)
                        break
                    except UnicodeError:
                        continue
                if text is None:
                    raise ValueError("対応する文字コードで読み込めません")
                pages = [(None, text)]
            else:
                from pypdf import PdfReader
                reader = PdfReader(path)
                if reader.is_encrypted:
                    raise ValueError("暗号化PDFには対応していません")
                if len(reader.pages) > 300:
                    raise ValueError("PDFは300ページまで対応します")
                pages = [(i + 1, page.extract_text() or '') for i, page in enumerate(reader.pages)]
            for page, text in pages:
                for chunk in chunks(text):
                    self._checkpoint(job_id)
                    segments.append({"vector": self._text_vector(chunk), "text": chunk, "page": page})
            if not segments:
                raise ValueError("抽出可能なテキストがありません（スキャンPDFのOCRは未対応）")
        elif kind == "video":
            import cv2
            capture = cv2.VideoCapture(str(path))
            try:
                fps = capture.get(cv2.CAP_PROP_FPS)
                count = capture.get(cv2.CAP_PROP_FRAME_COUNT)
                if fps <= 0 or count <= 0:
                    raise ValueError("動画をデコードできません")
                duration = count / fps
                if duration > 600:
                    raise ValueError("MVPの動画上限は10分です")
                for start in np.arange(0, duration, 12):
                    self._checkpoint(job_id)
                    self.db.execute("UPDATE jobs SET phase=? WHERE id=?", (f"動画区間 {int(start // 12) + 1} / {int(np.ceil(duration / 12))}", job_id))
                    self._safe_stat(root, path)
                    end = min(float(start) + 12, duration)
                    frames = []
                    for second in np.linspace(start, max(start, end - 0.05), 4):
                        capture.set(cv2.CAP_PROP_POS_MSEC, float(second) * 1000)
                        success, frame = capture.read()
                        if success:
                            image = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                            image.thumbnail((768, 768))
                            frames.append(image)
                    if not frames:
                        raise ValueError("動画区間をデコードできません")
                    if thumbnail is None:
                        thumbnail = self._thumbnail(frames[0], content_hash)
                    segments.append({"vector": self.backend.video(frames), "start": float(start), "end": end})
            finally:
                capture.release()
        elif kind == 'audio':
            ffmpeg = shutil.which('ffmpeg') or next((x for x in ['/opt/homebrew/bin/ffmpeg','/usr/local/bin/ffmpeg'] if Path(x).exists()), None)
            if not ffmpeg: raise ValueError('音声処理にはローカルのffmpegが必要です')
            ffprobe = str(Path(ffmpeg).with_name('ffprobe'))
            probe = subprocess.run([ffprobe,'-v','error','-show_entries','format=duration','-of','json',str(path)],capture_output=True,timeout=20)
            duration = float(json.loads(probe.stdout)['format']['duration'])
            if duration > 600: raise ValueError('MVPの音声上限は10分です')
            for start in np.arange(0, duration, 15):
                self._checkpoint(job_id)
                self._safe_stat(root,path)
                end = min(float(start)+15,duration)
                self.db.execute('UPDATE jobs SET phase=? WHERE id=?',(f'音声区間 {int(start // 15)+1} / {int(np.ceil(duration / 15))}',job_id))
                decoded = subprocess.run([ffmpeg,'-v','error','-nostdin','-ss',str(float(start)),'-i',str(path),'-t',str(end-start),
                                          '-vn','-ac','1','-ar','16000','-f','f32le','-'],capture_output=True,timeout=60)
                if decoded.returncode != 0: raise ValueError('音声をデコードできません')
                waveform = np.frombuffer(decoded.stdout,dtype='<f4').copy()
                if not waveform.size: raise ValueError('音声区間が空です')
                segments.append({'vector':self.backend.audio(waveform),'start':float(start),'end':end})
        return segments, thumbnail, duration

    def search(self, query='', mode='hybrid', root_id=None, kind=None, extension=None, path_filter=None,
               after=None, before=None, collection_id=None, image_path=None, similar_file_id=None,
               similar_start_seconds=None, limit=150):
        limit = max(1, min(int(limit), 500))
        where = ["f.status!='missing'"]
        args = []
        for clause, value in [("f.root_id=?", root_id), ("f.kind=?", kind), ("f.extension=?", extension),
                               ("f.modified>=?", after), ("f.modified<=?", before)]:
            if value is not None and value != '':
                where.append(clause)
                args.append(value)
        if path_filter:
            where.append("instr(lower(f.path),lower(?))>0")
            args.append(path_filter)
        if collection_id:
            where.append("EXISTS(SELECT 1 FROM collection_items ci WHERE ci.file_id=f.id AND ci.collection_id=?)")
            args.append(collection_id)
        sql = "SELECT f.*,r.status AS root_status,r.name AS root_name,c.thumbnail,c.duration FROM files f JOIN roots r ON r.id=f.root_id LEFT JOIN contents c ON c.hash=f.content_hash WHERE " + " AND ".join(where)
        has_semantic = mode != 'filename' and bool(query.strip() or image_path or similar_file_id)
        vector = None
        if has_semantic:
            if similar_file_id:
                source_where = 'f.id=? AND s.model=?'
                source_args = [similar_file_id,self.backend.signature]
                if similar_start_seconds is not None:
                    source_where += ' AND s.start_seconds=?';source_args.append(similar_start_seconds)
                sources = self.db.rows('SELECT s.vector FROM files f JOIN segments s ON s.content_hash=f.content_hash WHERE '+source_where,source_args)
                if not sources:
                    raise ValueError("このファイルにはEmbeddingがありません")
                vector = np.mean([np.frombuffer(source['vector'],dtype='<f4') for source in sources],axis=0)
                vector /= max(float(np.linalg.norm(vector)),1e-8)
            elif image_path:
                # Image query is an explicit user selection, not an indexing root.
                with Image.open(image_path) as source:
                    image = ImageOps.exif_transpose(source).convert('RGB')
                    image.thumbnail((2048, 2048))
                    vector = self.backend.image(image)
            else:
                key = (self.backend.signature, query.strip())
                with self.query_lock:
                    vector = self.query_cache.get(key)
                    if vector is None:
                        vector = self.backend.text(query.strip(), query=True)
                        self.query_cache[key] = vector
                        while len(self.query_cache) > 32:
                            self.query_cache.popitem(last=False)
        # Content vectors are visited once, bounded in blocks; aliases expand afterwards.
        scores = {}
        if vector is not None:
            content_filter = "SELECT DISTINCT f.content_hash FROM files f JOIN roots r ON r.id=f.root_id WHERE f.status IN ('ready','detached') AND " + " AND ".join(where)
            lexical_hashes = set()
            if mode == 'hybrid' and query.strip():
                lexical_hashes = {x['content_hash'] for x in self.db.rows(content_filter + " AND instr(lower(f.name || ' ' || f.path),lower(?))>0", args + [query])}
            top = []
            best_for_content = None
            def retain(candidate):
                if candidate is None:
                    return
                key, score, segment = candidate
                rank = score + (0.18 if key in lexical_hashes else 0)
                record = (rank, key, score, segment)
                if len(top) < limit:
                    heapq.heappush(top, record)
                elif rank > top[0][0]:
                    heapq.heapreplace(top, record)
            with self.db.lock:
                cursor = self.db.db.execute("SELECT s.* FROM segments s WHERE s.model=? AND s.content_hash IN (" + content_filter + ") ORDER BY s.content_hash,s.ordinal", [self.backend.signature] + args)
                while True:
                    block = cursor.fetchmany(512)
                    if not block:
                        break
                    matrix = np.stack([np.frombuffer(x['vector'], dtype='<f4') for x in block])
                    similarities = matrix @ vector
                    for segment, score in zip(block, similarities):
                        key = segment['content_hash']
                        if best_for_content is not None and best_for_content[0] != key:
                            retain(best_for_content)
                            best_for_content = None
                        if best_for_content is None or score > best_for_content[1]:
                            metadata = {k:segment[k] for k in ['text','page','start_seconds','end_seconds']}
                            best_for_content = (key, float(score), metadata)
                retain(best_for_content)
            scores = {key:(score, segment) for _,key,score,segment in top}
        results = []
        # Row iteration avoids loading an entire giant library into UI memory.
        with self.db.lock:
            cursor = self.db.db.execute(sql, args)
            while True:
                block = cursor.fetchmany(512)
                if not block:
                    break
                for row in block:
                    item = dict(row)
                    match = bool(query.strip()) and query.casefold() in (item['name'] + ' ' + item['path']).casefold()
                    if mode == 'filename' and query.strip() and not match:
                        continue
                    semantic = scores.get(item['content_hash']) if item['status'] in {'ready','detached'} else None
                    if vector is not None and not semantic and not (mode == 'hybrid' and match):
                        continue
                    score = semantic[0] if semantic else 0.0
                    item['score'] = score
                    item['rank'] = score + (0.18 if match and mode == 'hybrid' else 0)
                    segment = semantic[1] if semantic else {}
                    item['snippet'] = (segment.get('text') or '')[:600]
                    item['page'] = segment.get('page')
                    item['start_seconds'] = segment.get('start_seconds')
                    item['end_seconds'] = segment.get('end_seconds')
                    item['available'] = item['root_status'] == 'online' if item['status'] != 'detached' else Path(item['path']).is_file()
                    if item['status'] == 'detached': item['root_name'] = '登録外（自動更新なし）'
                    results.append(item)
                # Keep only the best candidates to bound metadata memory.
                results.sort(key=lambda x: (x['rank'], x['modified'] or 0) if vector is not None else (x['modified'] or 0, 0), reverse=True)
                results = results[:limit]
        return {"items": results, "semantic": vector is not None, "model": self.backend.signature}

    def collections(self):
        return self.db.rows("SELECT c.*,COUNT(ci.file_id) AS file_count FROM collections c LEFT JOIN collection_items ci ON ci.collection_id=c.id GROUP BY c.id ORDER BY c.name")

    def save_collection(self, name, file_ids):
        name = name.strip()
        if not name:
            raise ValueError("コレクション名を入力してください")
        existing = self.db.one("SELECT id FROM collections WHERE name=?", (name,))
        collection_id = existing['id'] if existing else str(uuid.uuid4())
        with self.db.transaction() as db:
            db.execute("INSERT OR IGNORE INTO collections(id,name) VALUES(?,?)", (collection_id, name))
            for file_id in file_ids:
                db.execute("INSERT OR IGNORE INTO collection_items(collection_id,file_id) VALUES(?,?)", (collection_id, file_id))
        return {"id": collection_id}

    def status(self):
        counts = {row['status']: row['n'] for row in self.db.rows("SELECT status,COUNT(*) n FROM files GROUP BY status")}
        return {"roots": self.roots(), "jobs": self.db.rows("SELECT * FROM jobs ORDER BY started DESC LIMIT 20"),
                "collections": self.collections(), "counts": counts, "model_state": getattr(self.backend, 'state', '利用可能'),
                "model_error": getattr(self.backend, 'error', None), "model": self.backend.signature,
                "model_variant": getattr(self.backend, 'variant', 'custom'),
                "index_path": str(self.db.directory), "index_revision": int((self.db.one("SELECT value FROM settings WHERE key='revision'") or {'value':0})['value']),
                "segment_count": self.db.one("SELECT COUNT(*) n FROM segments s WHERE s.model=? AND EXISTS(SELECT 1 FROM files f WHERE f.content_hash=s.content_hash AND f.status IN ('ready','detached'))", (self.backend.signature,))['n'],
                "operations": self.db.rows("SELECT id,kind,state,created,error FROM operations WHERE state!='preview' ORDER BY created DESC LIMIT 20"),
                "errors": self.db.rows("SELECT id,path,error,status FROM files WHERE status IN ('error','skipped') ORDER BY status LIMIT 100")}

    def sync_location(self, file_id, destination, verified_hash):
        """Track an explicitly moved file without scanning unrelated destination files."""
        destination = Path(destination)
        file = self.db.one('SELECT * FROM files WHERE id=?', (file_id,))
        if not file: return
        root = next((r for r in self.roots() if Path(r['path']) in destination.parents), None)
        info = destination.stat()
        known_content = file['content_hash'] if file['content_hash'] == verified_hash else None
        has_vectors = known_content and self.db.one('SELECT id FROM segments WHERE content_hash=? AND model=?',(known_content,self.backend.signature))
        status = ('ready' if has_vectors else 'pending') if root else 'detached'
        with self.control_lock:
            self.resolve_path_collision(file_id, str(destination))
            self.db.execute('UPDATE files SET root_id=?,path=?,name=?,resource_key=?,size=?,mtime_ns=?,ctime_ns=?,modified=?,content_hash=?,status=?,error=NULL,seen=? WHERE id=?',
                (root['id'] if root else file['root_id'], str(destination), destination.name,
                 f"{root['volume_id'] if root else info.st_dev}:{info.st_ino}", info.st_size, info.st_mtime_ns,
                 info.st_ctime_ns, info.st_mtime, known_content, status, self.scan_tokens.get(root['id']) if root else None, file_id))
            self.bump_revision()
        if root: self.enqueue(root['id'])

    def resolve_path_collision(self, file_id, path):
        previous = self.db.one('SELECT id FROM files WHERE path=? AND id!=?', (path,file_id))
        if previous:
            # Only merge database aliases; the already-verified physical file is never touched.
            with self.db.transaction() as db:
                db.execute('INSERT OR IGNORE INTO collection_items(collection_id,file_id) SELECT collection_id,? FROM collection_items WHERE file_id=?', (file_id,previous['id']))
                db.execute('DELETE FROM files WHERE id=?', (previous['id'],))

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.worker:
            self.worker.join(timeout=15)
        if self.monitor:
            self.monitor.join(timeout=5)
        if not self.worker or not self.worker.is_alive():
            self.db.close()
