"""Manage short-lived SQLite connections and transaction cleanup.

Connections are cheap and never shared between server threads. The context
manager commits when the block succeeds and rolls back when it raises, so each
caller decides the transaction boundary with ``BEGIN`` / ``BEGIN IMMEDIATE``.
"""

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile


@contextmanager
def database(path, *, timeout=7):
    """Open a connection with row access by name and commit or roll back on exit."""
    connection = sqlite3.connect(path, timeout=timeout)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute('PRAGMA foreign_keys=ON')
        with connection:
            yield connection
    finally:
        connection.close()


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
