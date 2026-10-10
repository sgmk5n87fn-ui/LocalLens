"""Password-wrapped random vault key. No source paths or passwords on disk."""
import base64
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

AAD = b'LocalLens/vault-key/v1'


class Vault:
    def __init__(self, base_directory):
        self.directory = Path(base_directory) / 'Secret'
        self.metadata = self.directory / 'vault.json'
        self.key = None

    @property
    def exists(self):
        return self.metadata.is_file()

    @staticmethod
    def _derive(password, salt):
        if not isinstance(password, str) or len(password) > 1024:
            raise ValueError('パスワードが無効です')
        return Scrypt(salt=salt, length=32, n=32768, r=8, p=1).derive(password.encode('utf-8'))

    def _wrapped(self, password, key):
        if len(password) < 12:
            raise ValueError('パスワードは12文字以上にしてください')
        salt, nonce = os.urandom(16), os.urandom(12)
        wrapped = AESGCM(self._derive(password, salt)).encrypt(nonce, key, AAD)
        return {'version': 1, 'kdf': 'scrypt-n32768-r8-p1',
                **{name: base64.b64encode(value).decode('ascii') for name, value in
                   [('salt', salt), ('nonce', nonce), ('wrapped_key', wrapped)]}}

    def create(self, password):
        if self.exists or (self.directory / 'index.sqlite3').exists():
            raise ValueError('シークレット領域は作成済みです。解除してください')
        key = os.urandom(32)
        data = json.dumps(self._wrapped(password, key)).encode('utf-8')
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.directory, 0o700)
        fd = os.open(self.metadata, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
        self.key = key
        return key

    def unlock(self, password):
        if not self.exists:
            raise ValueError('シークレット領域を先に作成してください')
        try:
            data = json.loads(self.metadata.read_text())
            if data['version'] != 1 or data['kdf'] != 'scrypt-n32768-r8-p1':
                raise ValueError('Unsupported vault format')
            salt, nonce, wrapped = [base64.b64decode(data[name], validate=True)
                                    for name in ['salt', 'nonce', 'wrapped_key']]
            key = AESGCM(self._derive(password, salt)).decrypt(nonce, wrapped, AAD)
            if len(key) != 32:
                raise ValueError('Invalid key')
        except Exception as exc:
            raise ValueError('パスワードが違うか、シークレット領域を読み込めません') from exc
        self.key = key
        return key

    def change_password(self, password):
        if self.key is None:
            raise ValueError('シークレット領域がロックされています')
        data = json.dumps(self._wrapped(password, self.key)).encode('utf-8')
        temporary = self.metadata.with_suffix('.new')
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
        temporary.replace(self.metadata)
