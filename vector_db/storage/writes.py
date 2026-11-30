"""Row-level writes shared by live requests and the schema migration.

Keeping the upsert statements here means a migrated record and a freshly
imported record are written by exactly the same code path.
"""

import json

from ..errors import Problem
from ..images.capture import CAPTURE_COLUMNS
from ..images.features import MODEL, MODEL_DIMENSIONS, decode_base64


def _equipment_id(db, equipment, make, model):
    """Return the id of a camera or lens row, creating it on first use."""
    if not (make or model):
        return None
    identity = (make or '', model or '')
    db.execute(f'INSERT INTO {equipment}(make, model) VALUES (?, ?) ON CONFLICT(make, model) DO NOTHING', identity)
    return db.execute(f'SELECT id FROM {equipment} WHERE make = ? AND model = ?', identity).fetchone()[0]


def write_capture(db, image_id, capture, source):
    """Insert or replace the capture row for one image.

    ``source`` is ``exif``, ``manual`` or ``none`` and is shown in the UI.
    """
    if capture.get('timezone_offset') and not capture.get('captured_at'):
        raise Problem(400, '填写时区偏移前请填写拍摄时间')

    camera = _equipment_id(db, 'cameras', capture.get('camera_make'), capture.get('camera_model'))
    lens = _equipment_id(db, 'lenses', capture.get('lens_make'), capture.get('lens_model'))
    columns = ('camera_id', 'lens_id', *CAPTURE_COLUMNS, 'source')
    values = (camera, lens, *(capture.get(key) for key in CAPTURE_COLUMNS), source)
    placeholders = ', '.join('?' for _ in range(len(values) + 1))
    updates = ', '.join(f'{key} = excluded.{key}' for key in columns)
    db.execute(f'''INSERT INTO image_capture(image_id, {', '.join(columns)}) VALUES ({placeholders})
                   ON CONFLICT(image_id) DO UPDATE SET {updates}''', (image_id, *values))


def write_file(db, image_id, data, mime, metadata):
    """Insert or replace the stored bytes, dimensions, hash, and thumbnail."""
    thumbnail = decode_base64(metadata['thumbnail']) if metadata.get('thumbnail') else None
    db.execute('''INSERT INTO image_files(image_id, mime, size, width, height, sha256, content, thumbnail)
                  VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(image_id) DO UPDATE SET
                  mime = excluded.mime, size = excluded.size, width = excluded.width,
                  height = excluded.height, sha256 = excluded.sha256,
                  content = excluded.content, thumbnail = excluded.thumbnail''',
               (image_id, mime, len(data), metadata.get('width'), metadata.get('height'),
                metadata['sha256'], data, thumbnail))


def write_embedding(db, image_id, vector, source, timestamp, *, model=MODEL):
    """Insert or replace one model's vector for an image.

    ``vector`` is the normalised little-endian float32 byte string that the
    ranking kernel reads back with ``numpy.frombuffer``.
    """
    db.execute('''INSERT INTO image_embeddings(image_id, model, dimension, vector, source, updated_at)
                  VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(image_id, model) DO UPDATE SET
                  dimension = excluded.dimension, vector = excluded.vector,
                  source = excluded.source, updated_at = excluded.updated_at''',
               (image_id, model, MODEL_DIMENSIONS[model], vector, source, timestamp))


def taxonomy_id(db, table, name):
    """Resolve a name to its node-local dictionary ID."""
    db.execute(f'INSERT INTO {table}(name) VALUES (?) ON CONFLICT(name) DO NOTHING', (name,))
    return db.execute(f'SELECT id FROM {table} WHERE name = ?', (name,)).fetchone()[0]


def replace_tags(db, image_id, names):
    """Replace the image's tag set in the caller's transaction."""
    db.execute('DELETE FROM image_tags WHERE image_id = ?', (image_id,))
    ids = [taxonomy_id(db, 'tags', name) for name in names]
    db.executemany('INSERT INTO image_tags(image_id, tag_id) VALUES (?, ?)', ((image_id, tag_id) for tag_id in ids))


def write_revision(db, record, action, changed_fields):
    """Record the final metadata together with the revision it describes."""
    snapshot = {key: record[key] for key in ('filename', 'dataset', 'category', 'tags', 'sha256')}
    db.execute('''INSERT INTO image_revisions(image_id, revision, action, changed_fields, snapshot, recorded_at)
        VALUES (?, ?, ?, ?, ?, ?)''', (record['id'], record['revision'], action,
        json.dumps(changed_fields, ensure_ascii=False), json.dumps(snapshot, ensure_ascii=False), record['updated_at']))
