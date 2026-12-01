"""Node schema, versioned migrations, and vector backfill.

Schema history (``PRAGMA user_version``):

- version 0/1: one ``images`` table that mixed record fields, file bytes, and
  one vector;
- version 2: records split into ``images``, ``image_files``, ``image_capture``,
  ``image_embeddings`` plus the equipment tables;
- version 3: adds the second model version and backfills it from stored bytes.
- version 4: adds dataset and category dictionaries, tags, and record history.

A migration runs inside one ``BEGIN IMMEDIATE`` transaction. ``backup_before``
copies the file first, so a failed migration leaves the original database
untouched and reportable.
"""

from datetime import UTC, datetime
from hashlib import sha256
from math import isfinite
from sqlite3 import sqlite_version
from struct import iter_unpack

from ..errors import Problem
from ..images.features import LEGACY_MODEL, MODEL, describe, inspect_image
from .connection import backup_before, database
from .writes import write_capture, write_embedding, write_file


SCHEMA_VERSION = 4
CELL_TEXT_LIMIT = 1000
VECTOR_SAMPLE_SIZE = 6
SCHEMA = (
    '''CREATE TABLE images (
        id TEXT PRIMARY KEY NOT NULL, shard INTEGER NOT NULL CHECK(shard > 0),
        filename TEXT NOT NULL, category TEXT NOT NULL, dataset TEXT NOT NULL,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        revision INTEGER NOT NULL DEFAULT 1 CHECK(revision > 0)
    )''',
    '''CREATE TABLE image_files (
        image_id TEXT PRIMARY KEY NOT NULL REFERENCES images(id) ON DELETE CASCADE,
        mime TEXT NOT NULL, size INTEGER NOT NULL CHECK(size = length(content) AND size > 0),
        width INTEGER CHECK(width > 0), height INTEGER CHECK(height > 0),
        sha256 TEXT NOT NULL CHECK(length(sha256) = 64), content BLOB NOT NULL, thumbnail BLOB
    )''',
    '''CREATE TABLE cameras (
        id INTEGER PRIMARY KEY, make TEXT NOT NULL, model TEXT NOT NULL,
        UNIQUE (make, model), CHECK (make <> '' OR model <> '')
    )''',
    '''CREATE TABLE lenses (
        id INTEGER PRIMARY KEY, make TEXT NOT NULL, model TEXT NOT NULL,
        UNIQUE (make, model), CHECK (make <> '' OR model <> '')
    )''',
    '''CREATE TABLE image_capture (
        image_id TEXT PRIMARY KEY NOT NULL REFERENCES images(id) ON DELETE CASCADE,
        camera_id INTEGER REFERENCES cameras(id), lens_id INTEGER REFERENCES lenses(id),
        captured_at TEXT, timezone_offset TEXT CHECK(timezone_offset IS NULL OR captured_at IS NOT NULL),
        exposure_seconds REAL CHECK(exposure_seconds > 0), f_number REAL CHECK(f_number > 0),
        focal_length_mm REAL CHECK(focal_length_mm > 0), exposure_bias_ev REAL, iso INTEGER CHECK(iso > 0),
        source TEXT NOT NULL CHECK(source IN ('exif', 'manual', 'none'))
    )''',
    '''CREATE TABLE image_embeddings (
        image_id TEXT NOT NULL REFERENCES images(id) ON DELETE CASCADE,
        model TEXT NOT NULL, dimension INTEGER NOT NULL CHECK(dimension > 0),
        vector BLOB NOT NULL CHECK(length(vector) = 4 * dimension),
        source TEXT NOT NULL CHECK(source IN ('extracted', 'manual', 'legacy')),
        updated_at TEXT NOT NULL, PRIMARY KEY(image_id, model)
    )''',
    'CREATE INDEX idx_images_dataset_category ON images(dataset, category, id)',
    'CREATE INDEX idx_images_dataset ON images(dataset, id)',
    'CREATE INDEX idx_images_category ON images(category, id)',
    'CREATE INDEX idx_images_shard ON images(shard)',
    'CREATE INDEX idx_capture_time ON image_capture(captured_at, image_id)',
    'CREATE INDEX idx_capture_camera ON image_capture(camera_id, image_id)',
    'CREATE INDEX idx_capture_lens ON image_capture(lens_id)',
    'CREATE INDEX idx_camera_model ON cameras(model COLLATE NOCASE)',
)


TAXONOMY_SCHEMA = (
    'CREATE TABLE datasets (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE CHECK(length(name) > 0))',
    'CREATE TABLE categories (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE CHECK(length(name) > 0))',
    'CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE CHECK(length(name) BETWEEN 1 AND 40))',
    '''CREATE TABLE images_v4 (
        id TEXT PRIMARY KEY NOT NULL, shard INTEGER NOT NULL CHECK(shard > 0), filename TEXT NOT NULL,
        category_id INTEGER NOT NULL REFERENCES categories(id), dataset_id INTEGER NOT NULL REFERENCES datasets(id),
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1 CHECK(revision > 0)
    )''',
)

HISTORY_SCHEMA = (
    '''CREATE TABLE image_tags (
        image_id TEXT NOT NULL REFERENCES images(id) ON DELETE CASCADE,
        tag_id INTEGER NOT NULL REFERENCES tags(id), PRIMARY KEY (image_id, tag_id)
    )''',
    '''CREATE TABLE image_revisions (
        image_id TEXT NOT NULL REFERENCES images(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL CHECK(revision > 0),
        action TEXT NOT NULL CHECK(action IN ('import', 'update', 'migration')),
        changed_fields TEXT NOT NULL CHECK(json_valid(changed_fields) AND json_type(changed_fields) = 'array'),
        snapshot TEXT NOT NULL CHECK(json_valid(snapshot) AND json_type(snapshot) = 'object'),
        recorded_at TEXT NOT NULL, PRIMARY KEY(image_id, revision)
    )''',
    'CREATE INDEX idx_images_dataset_category ON images(dataset_id, category_id, id)',
    'CREATE INDEX idx_images_dataset ON images(dataset_id, id)',
    'CREATE INDEX idx_images_category ON images(category_id, id)',
    'CREATE INDEX idx_images_shard ON images(shard)',
    'CREATE INDEX idx_image_tags_tag ON image_tags(tag_id, image_id)',
)


def migrate_taxonomy(db):
    """Rebuild the image parent while keeping the existing child foreign-key target."""
    for statement in TAXONOMY_SCHEMA:
        db.execute(statement)
    db.execute('INSERT INTO datasets(name) SELECT DISTINCT dataset FROM images ORDER BY dataset')
    db.execute('INSERT INTO categories(name) SELECT DISTINCT category FROM images ORDER BY category')
    db.execute('''INSERT INTO images_v4(id, shard, filename, category_id, dataset_id, created_at, updated_at, revision)
        SELECT i.id, i.shard, i.filename, c.id, d.id, i.created_at, i.updated_at, i.revision
        FROM images i JOIN categories c ON c.name = i.category JOIN datasets d ON d.name = i.dataset''')
    old_count = db.execute('SELECT count(*) FROM images').fetchone()[0]
    if db.execute('SELECT count(*) FROM images_v4').fetchone()[0] != old_count:
        raise ValueError('更新图片分类时记录数不一致')
    db.execute('DROP TABLE images')
    db.execute('ALTER TABLE images_v4 RENAME TO images')
    for statement in HISTORY_SCHEMA:
        db.execute(statement)
    db.execute('''INSERT INTO image_revisions(image_id, revision, action, changed_fields, snapshot, recorded_at)
        SELECT i.id, i.revision, 'migration', '[]',
            json_object('filename', i.filename, 'category', c.name, 'dataset', d.name,
                        'tags', json('[]'), 'sha256', f.sha256), i.updated_at
        FROM images i JOIN categories c ON c.id = i.category_id JOIN datasets d ON d.id = i.dataset_id
        JOIN image_files f ON f.image_id = i.id''')


def migrate_legacy(db):
    """Rebuild a version 1 database: parse EXIF, recreate files, keep the old vector."""
    db.execute('''INSERT INTO images(id, shard, filename, category, dataset, created_at, updated_at)
                  SELECT id, shard, filename, category, dataset, created_at, updated_at FROM images_v1''')
    for row in db.execute('SELECT id, mime, image, vector, updated_at FROM images_v1'):
        try:
            metadata = inspect_image(row['image'])
        except Problem:
            metadata = {'sha256': sha256(row['image']).hexdigest(), 'exif': {}}
        capture = metadata['exif']
        write_file(db, row['id'], row['image'], row['mime'], metadata)
        write_capture(db, row['id'], capture, 'exif' if capture else 'none')
        write_embedding(db, row['id'], row['vector'], 'legacy', row['updated_at'], model=LEGACY_MODEL)
    if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
        raise ValueError('旧数据迁移后的外键校验失败')
    db.execute('DROP TABLE images_v1')


def backfill_model(db):
    """Compute the current model's vector for records that do not have one yet."""
    timestamp = datetime.now(UTC).isoformat(timespec='seconds')
    rows = db.execute('''SELECT f.image_id, f.content FROM image_files f
        WHERE NOT EXISTS (SELECT 1 FROM image_embeddings e WHERE e.image_id=f.image_id AND e.model=?)''', (MODEL,))
    for row in rows:
        try:
            vector, _ = describe(row['content'])
        except Problem:
            # Preserve the old vector when the stored content no longer decodes.
            continue
        write_embedding(db, row['image_id'], vector.tobytes(), 'extracted', timestamp)


def _table_names(db):
    return [row['name'] for row in db.execute("SELECT name FROM sqlite_schema WHERE type = 'table' "
                                             "AND name NOT GLOB 'sqlite_*' ORDER BY name")]


def _columns(db, name):
    return [dict(column) for column in db.execute('''
        SELECT name, type, "notnull" AS not_null, pk, dflt_value AS default_value
        FROM pragma_table_info(?, 'main') ORDER BY cid''', (name,))]


def describe_schema(path):
    """Read the local relation and storage definitions from SQLite metadata."""
    with database(path, readonly=True) as db:
        db.execute('BEGIN')
        tables = []
        for name in _table_names(db):
            columns = _columns(db, name)
            foreign_keys = [dict(key) for key in db.execute('''
                SELECT id, seq, "from" AS source, "table" AS target_table, "to" AS target_column,
                       on_update, on_delete
                FROM pragma_foreign_key_list(?, 'main') ORDER BY id, seq''', (name,))]
            indexes = []
            for index in db.execute('''SELECT name, "unique", origin, partial
                                      FROM pragma_index_list(?, 'main') ORDER BY name''', (name,)):
                keys = [dict(key) for key in db.execute('''
                    SELECT name, "desc" AS descending, coll AS collation
                    FROM pragma_index_xinfo(?, 'main') WHERE key = 1 ORDER BY seqno''', (index['name'],))]
                indexes.append({**dict(index), 'keys': keys})
            tables.append({'name': name, 'columns': columns, 'foreign_keys': foreign_keys, 'indexes': indexes})
        return {
            'database': path.name,
            'schema_version': db.execute('PRAGMA user_version').fetchone()[0],
            'sqlite_version': sqlite_version,
            'journal_mode': db.execute('PRAGMA journal_mode').fetchone()[0],
            'page_size': db.execute('PRAGMA page_size').fetchone()[0],
            'tables': tables,
        }


def _quoted(name):
    return '"' + name.replace('"', '""') + '"'


def _cell_preview(value, blob_size):
    if blob_size is not None:
        preview = {'bytes': blob_size}
        if value and len(value) % 4 == 0:
            preview['sample'] = [number if isfinite(number) else None for (number,) in iter_unpack('<f', value)]
        return preview
    if isinstance(value, str) and len(value) > CELL_TEXT_LIMIT:
        return {'text': value[:CELL_TEXT_LIMIT], 'truncated': True}
    if (isinstance(value, int) and abs(value) > 2 ** 53 - 1
            or isinstance(value, float) and not isfinite(value)):
        return str(value)
    return value


def read_table_rows(path, name, limit, offset):
    """Page through a table in key order using one read-only snapshot per page."""
    with database(path, readonly=True) as db:
        db.execute('BEGIN')
        if name not in _table_names(db):
            raise Problem(404, '未找到该数据库表')
        fields = _columns(db, name)
        columns = [field['name'] for field in fields]
        keys = sorted((field for field in fields if field['pk']), key=lambda field: field['pk'])
        order = ', '.join(_quoted(field['name']) for field in keys) or 'rowid'
        source = _quoted(name)
        values, sizes = [], []
        for column in columns:
            field = _quoted(column)
            sample = 'NULL'
            if (name, column) == ('image_embeddings', 'vector'):
                sample = f'substr({field}, 1, {4 * VECTOR_SAMPLE_SIZE})'
            values.append(f"CASE typeof({field}) WHEN 'blob' THEN {sample} "
                          f"WHEN 'text' THEN substr({field}, 1, {CELL_TEXT_LIMIT + 1}) ELSE {field} END")
            sizes.append(f"CASE WHEN typeof({field}) = 'blob' THEN length({field}) END")
        total = db.execute(f'SELECT count(*) FROM main.{source}').fetchone()[0]
        if offset >= total:
            offset = (total - 1) // limit * limit if total else 0
        cells = ', '.join(values + sizes)
        records = db.execute(f'SELECT {cells} FROM main.{source} ORDER BY {order} LIMIT ? OFFSET ?', (limit, offset))
        rows = [[_cell_preview(value, size) for value, size in zip(row[:len(columns)], row[len(columns):])]
                for row in records]
    return {'table': name, 'columns': columns, 'rows': rows, 'total': total, 'limit': limit, 'offset': offset}


def initialize(path):
    """Create or migrate the node database, returning immediately when current."""
    with database(path) as db:
        db.execute('PRAGMA journal_mode=WAL')
        # SQLite cannot rebuild an FK parent with enforcement active without cascading its children.
        db.execute('PRAGMA foreign_keys=OFF')
        db.execute('BEGIN IMMEDIATE')
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version == SCHEMA_VERSION:
            return
        if version not in (0, 1, 2, 3):
            raise ValueError(f'不支持的存储数据库版本 {version}')
        if version < 2:
            legacy = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='images'").fetchone()
            if legacy:
                backup_before(path, 2)
                db.execute('ALTER TABLE images RENAME TO images_v1')
            for statement in SCHEMA:
                db.execute(statement)
            if legacy:
                migrate_legacy(db)
        else:
            backup_before(path, 4)
        if version < 3:
            backfill_model(db)
        migrate_taxonomy(db)
        if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
            raise ValueError('存储库升级后的外键校验失败')
        db.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
