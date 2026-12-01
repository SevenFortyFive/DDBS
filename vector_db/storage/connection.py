"""Manage short-lived SQLite connections and transaction cleanup.

Connections are cheap and never shared between server threads. The context
manager commits when the block succeeds and rolls back when it raises, so each
caller decides the transaction boundary with ``BEGIN`` / ``BEGIN IMMEDIATE``.
"""

import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile


@contextmanager
def database(path, *, timeout=7, readonly=False):
    """Open a connection with row access by name and commit or roll back on exit."""
    source = Path(path).resolve().as_uri() + '?mode=ro' if readonly else path
    connection = sqlite3.connect(source, timeout=timeout, uri=readonly)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute('PRAGMA foreign_keys=ON')
        with connection:
            yield connection
    finally:
        connection.close()


@contextmanager
def service_lock(path):
    """Hold an OS lock for a database while it is served or repaired offline."""
    lock_path = path.resolve().with_name(f'{path.name}.service.lock')
    with lock_path.open('a+b') as file:
        file.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError(f'{path.name} 正在运行或维护。请先停止相关进程。') from error
        yield


def backup_before(path, version):
    """Save a recoverable SQLite snapshot before a schema upgrade."""
    path = Path(path)
    target = path.with_name(f'{path.stem}.before-v{version}.sqlite')
    if target.exists():
        return
    with NamedTemporaryFile(dir=path.parent, suffix='.backup.tmp', delete=False) as file:
        temporary = Path(file.name)
    try:
        with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(temporary)) as backup:
            source.backup(backup)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
