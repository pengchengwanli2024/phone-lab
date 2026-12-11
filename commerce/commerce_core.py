"""Durable, shared offline task core. No marketplace side effects."""
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
import atexit
import json
import os
import sqlite3
import threading
import uuid

PLATFORMS = ('ozon','tiktok','amazon','mercado','temu')
_THREAD_POOL = threading.local()
_ALL_POOLED = set()
_POOL_LOCK = threading.Lock()
_MAX_CACHED_PER_THREAD = 8


def _close_quietly(conn):
    try:
        conn.close()
    except sqlite3.Error:
        pass
    with _POOL_LOCK:
        _ALL_POOLED.discard(conn)


@atexit.register
def _close_all_pooled():
    with _POOL_LOCK:
        conns = list(_ALL_POOLED)
        _ALL_POOLED.clear()
    for conn in conns:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def _thread_cache():
    cache = getattr(_THREAD_POOL, 'conns', None)
    if cache is None:
        cache = OrderedDict()
        _THREAD_POOL.conns = cache
    return cache


def _open_connection(path):
    conn = sqlite3.connect(path, timeout=20)
    conn.execute('PRAGMA busy_timeout=5000')
    if path != ':memory:':
        conn.execute('PRAGMA synchronous=NORMAL')
    return conn


def _file_identity(path):
    try:
        st = os.stat(path)
        return (st.st_dev, st.st_ino)
    except OSError:
        return None


class Core:
    def __init__(self,db_path):
        self.path=str(db_path)
        self._initialized=False
        self._transaction=threading.local()
        Path(self.path).parent.mkdir(parents=True,exist_ok=True)
        with self.db() as c:
            if self.path != ':memory:':
                c.execute('PRAGMA journal_mode=WAL')
                c.execute('PRAGMA synchronous=NORMAL')
            c.execute('CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL)')
        self._initialized=True

    def close(self):
        """Close this thread's cached SQLite connection for self.path if idle."""
        cache = _thread_cache()
        entry = cache.pop(self.path, None)
        if entry is not None and not entry['in_use']:
            _close_quietly(entry['conn'])

    @contextmanager
    def db(self):
        bound=getattr(self._transaction,'connection',None)
        if bound is not None:
            yield bound
            return
        if self.path == ':memory:':
            connection = _open_connection(self.path)
            try:
                with connection: yield connection
            finally: connection.close()
            return
        cache = _thread_cache()
        ident = _file_identity(self.path)
        entry = cache.get(self.path)
        if entry is not None and (entry['in_use'] or entry['ident'] != ident or ident is None):
            if not entry['in_use']:
                cache.pop(self.path, None)
                _close_quietly(entry['conn'])
                entry = None
            else:
                # Nested db() outside atomic(): fall back to an isolated transient connection.
                connection = _open_connection(self.path)
                try:
                    with connection: yield connection
                finally: connection.close()
                return
        if entry is None:
            if self._initialized and ident is None:
                raise sqlite3.OperationalError('database_file_removed')
            conn = _open_connection(self.path)
            ident = _file_identity(self.path)
            with _POOL_LOCK:
                _ALL_POOLED.add(conn)
            entry = {'conn': conn, 'ident': ident, 'in_use': False}
            cache[self.path] = entry
            while len(cache) > _MAX_CACHED_PER_THREAD:
                evict_key = next((k for k, v in cache.items() if k != self.path and not v['in_use']), None)
                if evict_key is None:
                    break
                evicted = cache.pop(evict_key)
                _close_quietly(evicted['conn'])
        else:
            cache.move_to_end(self.path)
        entry['in_use'] = True
        try:
            with entry['conn']:
                yield entry['conn']
        except sqlite3.Error:
            # Discard connection on SQLite error so a broken handle is never reused.
            cache.pop(self.path, None)
            _close_quietly(entry['conn'])
            raise
        finally:
            entry['in_use'] = False
            if entry['ident'] is None:
                entry['ident'] = _file_identity(self.path)

    @contextmanager
    def atomic(self, *, reuse=False):
        """Reuse one transaction for existing nested domain calls in this thread."""
        if getattr(self._transaction,'connection',None) is not None:
            if reuse:
                yield self._transaction.connection
                return
            raise ValueError('nested_atomic_not_supported')
        with self.db() as connection:
            connection.execute('BEGIN IMMEDIATE')
            self._transaction.connection=connection
            try:yield connection
            finally:self._transaction.connection=None

    @staticmethod
    def present(row):
        if row is None: raise ValueError('task_not_found')
        return dict(json.loads(row[2]),id=row[0],status=row[3])

    def invoke(self,name,args):
        if not isinstance(args,dict):raise ValueError('invalid_arguments')
        if name=='commerce_status':return {'platforms':list(PLATFORMS),'mode':'unconfigured'}
        if name not in ('commerce_task_create','commerce_task_list','commerce_task_get','commerce_task_cancel'):raise ValueError('unknown_tool')
        if name=='commerce_task_create':
            key=args.get('idempotency_key');kind=args.get('kind');data=args.get('input',{})
            if not isinstance(key,str) or not key.strip() or len(key)>160 or not isinstance(kind,str) or kind not in ('analysis','draft','report') or not isinstance(data,dict):raise ValueError('invalid_task')
            try:payload=json.dumps(dict(kind=kind,input=data),sort_keys=True,ensure_ascii=False,allow_nan=False)
            except (ValueError,TypeError):raise ValueError('invalid_input')
            if len(payload)>20000:raise ValueError('input_too_large')
            with self.db() as c:
                if not c.in_transaction:c.execute('BEGIN IMMEDIATE')
                row=c.execute('SELECT * FROM tasks WHERE idempotency_key=?',(key,)).fetchone()
                if row is not None:
                    if row[2]!=payload:raise ValueError('idempotency_conflict')
                    return self.present(row)
                row=(str(uuid.uuid4()),key,payload,'queued')
                c.execute('INSERT INTO tasks VALUES (?,?,?,?)',row)
                return self.present(row)
        with self.db() as c:
            if name=='commerce_task_list':
                return {'tasks':[self.present(r)for r in c.execute('SELECT * FROM tasks ORDER BY rowid DESC LIMIT 100')]}
            tid=args.get('task_id')
            if not isinstance(tid,str) or not tid:raise ValueError('invalid_task_id')
            if name=='commerce_task_cancel' and not c.in_transaction:c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT * FROM tasks WHERE id=?',(tid,)).fetchone()
            task=self.present(row)
            if name=='commerce_task_cancel':
                if task['status'] not in ('queued','cancelled'):raise ValueError('task_not_cancellable')
                c.execute("UPDATE tasks SET status='cancelled' WHERE id=? AND status='queued'",(tid,));task['status']='cancelled'
            return task
