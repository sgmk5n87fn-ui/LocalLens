#!/usr/bin/env python3
"""Authenticated-by-pipe JSON RPC. No ports, no remote requests, no source writes."""
import argparse
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Reserve stdout exclusively for protocol, including during third-party imports.
protocol = sys.stdout
sys.stdout = sys.stderr
from engine import Engine
from vault import Vault


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data', default=str(Path.home() / 'Library/Application Support/LocalLens'))
    parser.add_argument('--secret', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    # The app can stop the worker and decoder/copy children together on lock.
    if os.getpgrp() != os.getpid():
        os.setsid()
    vault = Vault(args.data)
    engine = None if args.secret else Engine(args.data)
    unlock_lock = threading.Lock()
    output_lock = threading.Lock()
    pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix='rpc')

    def dispatch(request):
        nonlocal engine
        response = {'id': request.get('id')}
        try:
            method, params = request['method'], request.get('params', {})
            if method == 'vault_info': result = {'exists': vault.exists, 'unlocked': args.secret and engine is not None}
            elif method == 'vault_unlock':
                if not args.secret:
                    raise ValueError('シークレット用の処理エンジンで解除してください')
                with unlock_lock:
                    if engine is not None:
                        raise ValueError('解除済みです')
                    password = params['password']
                    key = vault.create(password) if params.get('create') else vault.unlock(password)
                    engine = Engine(vault.directory, secret_key=key)
                    password = None; key = None
                    result = {'ok': True}
            elif engine is None:
                raise ValueError('シークレット領域がロックされています')
            elif method == 'vault_change_password':
                if not args.secret:
                    raise ValueError('シークレットモードで変更してください')
                vault.change_password(params['password']); result = {'ok': True}
            elif method == 'thumbnail': result = engine.thumbnail_data(params['key'])
            elif method == 'status': result = engine.status()
            elif method == 'add_root': result = engine.add_root(params['path'])
            elif method == 'remove_root': result = engine.remove_root(params['id'])
            elif method == 'rescan': result = engine.enqueue(params['id'])
            elif method == 'control': result = engine.job_control(params['id'], params['action'])
            elif method == 'search': result = engine.search(**params)
            elif method == 'save_collection': result = engine.save_collection(params['name'], params['file_ids'])
            elif method == 'delete_collection':
                engine.db.execute('DELETE FROM collections WHERE id=?', (params['id'],))
                result = {'ok': True}
            elif method == 'load_model':
                engine.backend.load()
                result = {'ok': True}
            elif method == 'set_model': result = engine.configure_model(params['variant'])
            elif method == 'preview_operation': result = engine.operations.preview(params['file_ids'], params['destination'], params['kind'])
            elif method == 'execute_operation': result = engine.operations.execute(params['id'])
            elif method == 'undo_operation': result = engine.operations.undo(params['id'])
            elif method == 'create_folder': result = engine.operations.create_folder(params['parent'], params['name'])
            else: raise ValueError('未知の操作です')
            response['result'] = result
        except Exception as exc:
            response['error'] = str(exc)
        with output_lock:
            protocol.write(json.dumps(response, ensure_ascii=False, allow_nan=False) + '\n')
            protocol.flush()

    try:
        for line in sys.stdin:
            try:
                request = json.loads(line)
                pool.submit(dispatch, request)
            except (ValueError, TypeError):
                continue
    finally:
        if engine is not None:
            engine.stop.set(); engine.wake.set()
        pool.shutdown(wait=True, cancel_futures=True)
        if engine is not None:
            engine.close()


if __name__ == '__main__':
    main()
