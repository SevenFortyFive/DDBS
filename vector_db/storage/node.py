"""Node-local storage: transactions, record reads, and vector scoring.

Each storage process owns one SQLite file and answers internal requests from
the coordinator. A record is split across ``images``, ``image_files``,
``image_capture`` and ``image_embeddings``; foreign keys keep the parts in
sync. Read paths open a short transaction so the vector scan and the summary
lookup of one search see the same snapshot.
"""

import json
from contextlib import contextmanager
from shutil import disk_usage
from threading import Lock
from time import perf_counter

import numpy as np

from ..errors import Problem
from ..images.capture import FIELDS as CAPTURE_FIELDS
from ..images.features import CLASSIC_DIMENSIONS, IMAGE_TYPES, MODEL, MODEL_DIMENSIONS, decode_base64, normalize, resolve_model
from ..ranking import rank_batches
from .connection import database
from .queries import CARD_FIELDS, CARD_FROM, SUMMARY_FIELDS, SUMMARY_FROM, build_where
from .schema import SCHEMA_VERSION, describe_schema, initialize
from .writes import replace_tags, taxonomy_id, write_capture, write_embedding, write_file, write_revision


VECTOR_BATCH_SIZE = 512


class Storage:
    """Own record transactions and query snapshots for one SQLite storage node."""

    def __init__(self, path, node):
        self.path, self.node = path, node
        self._query_lock = Lock()
        self._active_queries = 0
        self._completed_queries = 0
        initialize(self.path)

    def schema(self):
        return {'node': self.node, **describe_schema(self.path)}

    @contextmanager
    def query_workload(self):
        """Count internal browse and similarity queries active in this process."""
        with self._query_lock:
            self._active_queries += 1
        try:
            yield
        finally:
            with self._query_lock:
                self._active_queries -= 1
                self._completed_queries += 1

    # -- record shaping -----------------------------------------------------

    def _record_fields(self, image_id, model):
        return {
            'node': self.node,
            'model': model,
            'dimension': MODEL_DIMENSIONS[model],
            'path': f'/api/images/{image_id}/content',
            'thumbnail_path': f'/api/images/{image_id}/thumbnail',
        }

    def _summary(self, row, model=MODEL):
        """Turn one joined SQL row into the JSON shape returned to the browser."""
        record = dict(row)
        capture = {key: record.pop(key) for key in CAPTURE_FIELDS}
        for key in ('camera_make', 'camera_model', 'lens_make', 'lens_model'):
            capture[key] = capture[key] or None
        capture['source'] = record.pop('capture_source')
        record.update(
            **self._record_fields(record['id'], model),
            capture=capture,
            tags=json.loads(record.pop('tags_json')),
            database=self.path.name,
        )
        return record

    def _card(self, row, model):
        return {**dict(row), **self._record_fields(row['id'], model)}

    def _projection(self, name, filter_joins=''):
        """Reuse the same card and summary SQL for browsing and search results."""
        if name == 'card':
            return CARD_FIELDS, CARD_FROM + filter_joins, self._card
        return SUMMARY_FIELDS, SUMMARY_FROM, self._summary

    def _read_summary(self, db, image_id):
        row = db.execute(f'SELECT {SUMMARY_FIELDS} FROM {SUMMARY_FROM} WHERE i.id = ?', (image_id,)).fetchone()
        if row is None:
            raise Problem(404, '未找到图片记录')
        return self._summary(row)

    # -- read ---------------------------------------------------------------

    def detail(self, image_id, model=None):
        """Read one record together with the embedding of the selected model."""
        model = resolve_model(model)
        with database(self.path) as db:
            db.execute('BEGIN')
            record = self._read_summary(db, image_id)
            feature = db.execute('''SELECT vector, dimension, source, updated_at FROM image_embeddings
                                    WHERE image_id = ? AND model = ?''', (image_id, model)).fetchone()
            history = [dict(row) for row in db.execute('''SELECT revision, action, changed_fields, snapshot, recorded_at
                FROM image_revisions WHERE image_id = ? ORDER BY revision DESC LIMIT 20''', (image_id,))]
        for entry in history:
            entry['changed_fields'] = json.loads(entry['changed_fields'])
            entry['snapshot'] = json.loads(entry['snapshot'])
        record.update(
            model=model,
            dimension=MODEL_DIMENSIONS[model],
            embedding=np.frombuffer(feature['vector'], dtype='<f4').tolist() if feature else None,
            embedding_source=feature['source'] if feature else None,
            embedding_updated_at=feature['updated_at'] if feature else None,
            history=history,
        )
        return record

    def content(self, image_id, *, thumbnail=False):
        """Return the original file bytes or the JPEG thumbnail bytes."""
        if thumbnail:
            fields = """COALESCE(thumbnail, content) AS content,
                        CASE WHEN thumbnail IS NULL THEN mime ELSE 'image/jpeg' END AS mime"""
        else:
            fields = 'content, mime'
        with database(self.path) as db:
            row = db.execute(f'SELECT {fields} FROM image_files WHERE image_id = ?', (image_id,)).fetchone()
        if row is None:
            raise Problem(404, '未找到图片记录')
        return row['content'], row['mime']

    def list_records(self, body):
        """Return one keyset page of records plus the total matching count."""
        where, args, joins = build_where(body)
        fields, source, shape = self._projection(body.get('projection'), joins)
        page_where, page_args = where, list(args)
        if body.get('after'):
            page_where = (where + ' AND ' if where else ' WHERE ') + 'i.id > ?'
            page_args.append(body['after'])
        with database(self.path) as db:
            db.execute('BEGIN')
            total = db.execute(f'SELECT COUNT(*) FROM images i{joins}{where}', args).fetchone()[0]
            rows = db.execute(
                f'SELECT {fields} FROM {source}{page_where} ORDER BY i.id LIMIT ?',
                (*page_args, body['limit']),
            ).fetchall()
        return {'records': [shape(row, MODEL) for row in rows], 'total': total}

    def search(self, body):
        """Score every matching vector and return this node's local Top-K."""
        start = perf_counter()
        model = resolve_model(body.get('model'), body.get('vector'))
        query = normalize(body.get('vector'), model)
        where, args, joins = build_where(body)
        with database(self.path) as db:
            # The vector scan and the summary lookup share one snapshot while
            # other requests may still write to this node.
            db.execute('BEGIN')
            cursor = db.execute(
                f'''SELECT i.id, v.vector FROM images i
                    JOIN image_embeddings v ON v.image_id = i.id AND v.model = ? AND v.dimension = ?
                    {joins}{where}''',
                (model, MODEL_DIMENSIONS[model], *args),
            )
            batches = iter(lambda: cursor.fetchmany(VECTOR_BATCH_SIZE), [])
            top, scored = rank_batches(batches, query, body['k'])

            records = []
            if top:
                fields, source, shape = self._projection(body.get('projection'))
                placeholders = ','.join('?' for _ in top)
                rows = db.execute(
                    f'SELECT {fields} FROM {source} WHERE i.id IN ({placeholders})',
                    [row['id'] for row in top],
                )
                summaries = {row['id']: shape(row, model) for row in rows}
                records = [{**summaries[row['id']], 'score': row['score']} for row in top]
        return {'records': records, 'scored': scored, 'elapsed_ms': round((perf_counter() - start) * 1000, 2)}

    def stats(self):
        """Sample data volume, available disk space, and process query load."""
        with database(self.path) as db:
            db.execute('BEGIN')
            shards = [dict(row) for row in db.execute('''SELECT i.shard, count(*) AS records, sum(f.size) AS image_bytes
                FROM images i JOIN image_files f ON f.image_id = i.id
                GROUP BY i.shard ORDER BY i.shard''')]
            indexed = dict(db.execute('SELECT model, count(*) FROM image_embeddings GROUP BY model'))
            datasets = dict(db.execute('''SELECT d.name, count(*) FROM images i JOIN datasets d ON d.id = i.dataset_id
                GROUP BY d.name ORDER BY d.name'''))
            database_bytes = db.execute('PRAGMA page_count').fetchone()[0] * db.execute('PRAGMA page_size').fetchone()[0]
        with self._query_lock:
            active, completed = self._active_queries, self._completed_queries
        try:
            disk_free_bytes = disk_usage(self.path.parent).free
        except OSError:
            disk_free_bytes = None
        return {
            'node': self.node,
            'records': sum(row['records'] for row in shards),
            'datasets': datasets,
            'shards': shards,
            'image_bytes': sum(row['image_bytes'] for row in shards),
            'database': self.path.name,
            'schema_version': SCHEMA_VERSION,
            'indexed_by_model': indexed,
            'active_queries': active,
            'completed_queries': completed,
            'database_bytes': database_bytes,
            'disk_free_bytes': disk_free_bytes,
        }

    # -- write --------------------------------------------------------------

    def _replace_file(self, db, image_id, body):
        """Store a replacement file and recompute every model version."""
        data = decode_base64(body.get('image'))
        if body.get('mime') not in IMAGE_TYPES.values():
            raise Problem(400, '不支持的图片类型')
        metadata = body['asset']
        write_file(db, image_id, data, body['mime'], metadata)

        embeddings = body.get('embeddings')
        if not isinstance(embeddings, dict) or not CLASSIC_DIMENSIONS.keys() <= embeddings.keys() <= MODEL_DIMENSIONS.keys():
            raise Problem(400, '图片缺少所需的特征向量版本')
        db.execute('DELETE FROM image_embeddings WHERE image_id = ?', (image_id,))
        for model, vector in embeddings.items():
            write_embedding(db, image_id, normalize(vector, model).tobytes(), 'extracted', body['now'], model=model)
        capture = metadata['exif']
        return capture, 'exif' if capture else 'none'

    def _apply_file_and_capture(self, db, image_id, body, existing_capture):
        """Update file bytes and capture fields when the patch changes either one."""
        new_file = 'image' in body
        if new_file:
            base, source = self._replace_file(db, image_id, body)
        else:
            base = {key: existing_capture[key] for key in CAPTURE_FIELDS}
            source = existing_capture['source']

        patch = body.get('capture', {})
        edited = any(base.get(key) != value for key, value in patch.items())
        if not (new_file or edited):
            return

        combined = {**base, **patch}
        if 'captured_at' in patch and not patch['captured_at'] and 'timezone_offset' not in patch:
            combined['timezone_offset'] = None
        if edited:
            source = 'manual' if any(value is not None for value in combined.values()) else 'none'
        write_capture(db, image_id, combined, source)

    def add(self, body):
        """Insert a record once; a retried import returns the existing record."""
        image_id = body['id']
        with database(self.path) as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM images WHERE id = ?', (image_id,)).fetchone():
                return {'inserted': False, 'record': self._read_summary(db, image_id)}
            category = taxonomy_id(db, 'categories', body['category'])
            dataset = taxonomy_id(db, 'datasets', body['dataset'])
            db.execute('''INSERT INTO images(id, shard, filename, category_id, dataset_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)''',
                (image_id, body['shard'], body['filename'], category, dataset, body['now'], body['now']))
            self._apply_file_and_capture(db, image_id, body, {})
            replace_tags(db, image_id, body.get('tags', ()))
            record = self._read_summary(db, image_id)
            write_revision(db, record, 'import', [])
            return {'inserted': True, 'record': record}

    @staticmethod
    def _check_revision(current, expected):
        """Reject a write built from a stale copy of the record."""
        if expected is not None and current != expected:
            raise Problem(409, '记录已被其他操作修改，请重新打开详情后再试')

    def update(self, image_id, body):
        """Apply a patch and bump the revision used for optimistic locking."""
        with database(self.path) as db:
            db.execute('BEGIN IMMEDIATE')
            current = self._read_summary(db, image_id)
            self._check_revision(current['revision'], body.get('expected_revision'))

            updates = {'updated_at': body['now']}
            if 'filename' in body:
                updates['filename'] = body['filename']
            for key, table in (('category', 'categories'), ('dataset', 'datasets')):
                if key in body:
                    updates[f'{key}_id'] = taxonomy_id(db, table, body[key])
            assignments = ', '.join(f'{key} = ?' for key in updates)
            db.execute(f'UPDATE images SET {assignments}, revision = revision + 1 WHERE id = ?',
                       (*updates.values(), image_id))

            self._apply_file_and_capture(db, image_id, body, current['capture'])
            if 'tags' in body:
                replace_tags(db, image_id, body['tags'])
            if 'vector' in body and 'image' not in body:
                model = resolve_model(body.get('model'), body['vector'])
                write_embedding(db, image_id, normalize(body['vector'], model).tobytes(), 'manual', body['now'],
                                model=model)
            record = self._read_summary(db, image_id)
            changed = [key for key in ('filename', 'category', 'dataset', 'tags', 'capture') if current[key] != record[key]]
            if 'image' in body:
                changed.append('file')
            if 'image' in body or 'vector' in body:
                changed.append('embedding')
            write_revision(db, record, 'update', changed)
            return record

    def delete(self, image_id, expected):
        """Delete one record; the declared foreign keys cascade to child tables."""
        with database(self.path) as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT revision FROM images WHERE id = ?', (image_id,)).fetchone()
            if row is None:
                raise Problem(404, '未找到图片记录')
            self._check_revision(row['revision'], expected)
            db.execute('DELETE FROM images WHERE id = ?', (image_id,))
        return {'deleted': image_id}
