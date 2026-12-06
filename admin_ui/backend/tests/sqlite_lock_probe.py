"""Isolated two-process check of AccountStore's live writer exclusion."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile


def contender(path):
    code = '''import json,sqlite3,sys
with sqlite3.connect(sys.argv[1],timeout=0) as db:
 try:
  db.execute("BEGIN IMMEDIATE")
  print(json.dumps({"acquired":True}))
 except sqlite3.Error as error:
  print(json.dumps({"acquired":False,"code":error.sqlite_errorcode,"name":error.sqlite_errorname}))
'''
    return json.loads(subprocess.check_output([sys.executable, '-c', code, str(path)], text=True))


def account_probe(directory, mode=0o600):
    from services.accounts import AccountStore
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / 'accounts.db'
    store = AccountStore(path)
    with closing(store._connect()) as db, db:
        db.execute('CREATE TABLE lock_probe(value TEXT)')
        db.execute("INSERT INTO lock_probe VALUES('initial')")
    os.chmod(path, mode)
    writer = store._connect()
    writer.execute('BEGIN IMMEDIATE')
    writer.execute("UPDATE lock_probe SET value='writerA'")
    before = contender(path)
    # Model the second ASGI thread constructing its own store while the first
    # thread's SQLite connection owns a write transaction in this process.
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(AccountStore, path).result(timeout=10)
    after = contender(path)
    try:
        writer.commit()
        commit = {'ok': True}
    except sqlite3.Error as error:
        commit = {'ok': False, 'code': error.sqlite_errorcode, 'name': error.sqlite_errorname}
    finally:
        writer.close()
    released = contender(path)
    with closing(sqlite3.connect(path)) as db:
        value = db.execute('SELECT value FROM lock_probe').fetchone()[0]
    return {'before': before, 'after': after, 'commit': commit, 'released': released,
            'value': value, 'mode': oct(path.stat().st_mode & 0o777)}


def passed(result):
    return (result['before'] == result['after'] == {'acquired': False, 'code': sqlite3.SQLITE_BUSY, 'name': 'SQLITE_BUSY'}
            and result['commit'] == {'ok': True} and result['released'] == {'acquired': True}
            and result['value'] == 'writerA' and result['mode'] == '0o600')


if __name__ == '__main__':
    import auth
    with tempfile.TemporaryDirectory(prefix='synthetic-sqlite-lock-') as directory:
        auth.USERS_PATH = str(Path(directory) / 'absent-users.json')
        results = [account_probe(Path(directory) / str(mode), mode) for mode in (0o600, 0o644)]
        print(json.dumps({'uid': os.geteuid(), 'gid': os.getegid(), 'results': results}), flush=True)
        raise SystemExit(0 if all(passed(result) for result in results) else 1)
