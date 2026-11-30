"""Fill missing neural embeddings in existing node files without changing image revisions."""

from datetime import UTC, datetime

from ..errors import Problem
from ..images.features import RESNET_MODEL, describe
from .connection import database
from .schema import initialize
from .writes import write_embedding


def backfill_resnet(path):
    """Index missing images in ID order; retries leave stored vectors untouched."""
    initialize(path)
    cursor = ''
    written = skipped = 0
    while True:
        with database(path) as db:
            pending = db.execute('''SELECT f.image_id, f.content, f.sha256 FROM image_files f
                WHERE f.image_id > ? AND NOT EXISTS (SELECT 1 FROM image_embeddings e
                    WHERE e.image_id = f.image_id AND e.model = ?) ORDER BY f.image_id LIMIT 8''',
                (cursor, RESNET_MODEL)).fetchall()
        if not pending:
            return written, skipped
        cursor = pending[-1]['image_id']
        for row in pending:
            try:
                vector, _ = describe(row['content'], model=RESNET_MODEL)
            except Problem as error:
                if error.status != 400:
                    raise
                skipped += 1
                continue
            with database(path) as db:
                db.execute('BEGIN IMMEDIATE')
                # Inference runs outside the write lock. A replaced image or a concurrent
                # reindex must never receive an embedding computed from an older snapshot.
                match = db.execute('''SELECT 1 FROM image_files f WHERE f.image_id = ? AND f.sha256 = ?
                    AND NOT EXISTS (SELECT 1 FROM image_embeddings e WHERE e.image_id = f.image_id AND e.model = ?)''',
                    (row['image_id'], row['sha256'], RESNET_MODEL)).fetchone()
                if not match:
                    skipped += 1
                    continue
                timestamp = datetime.now(UTC).isoformat(timespec='seconds')
                write_embedding(db, row['image_id'], vector.tobytes(), 'extracted', timestamp, model=RESNET_MODEL)
                written += 1
