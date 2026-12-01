"""Global schema, fragmentation, and allocation on the coordinator."""

from hashlib import sha256

from ..errors import Problem
from ..storage.connection import backup_before, database


STRATEGIES = ('hybrid', 'hash', 'dataset')
CATALOG_VERSION = 4
MAX_PARTITIONS = 64

# The global keys use image IDs and names that are valid across storage nodes.
GLOBAL_RELATIONS = (
    ('datasets', ('name',), ('name',), '全局数据集目录'),
    ('images', ('id', 'filename', 'dataset', 'category', 'created_at', 'updated_at', 'revision'),
     ('id',), '图库主记录，dataset 引用 datasets.name'),
    ('image_files', ('image_id', 'mime', 'size', 'width', 'height', 'sha256', 'content', 'thumbnail'),
     ('image_id',), '原图及缩略图，image_id 引用 images.id'),
    ('image_capture', ('image_id', 'camera_make', 'camera_model', 'lens_make', 'lens_model',
                       'captured_at', 'timezone_offset', 'exposure_seconds', 'f_number',
                       'focal_length_mm', 'exposure_bias_ev', 'iso', 'source'),
     ('image_id',), '拍摄元数据，image_id 引用 images.id'),
    ('image_embeddings', ('image_id', 'model', 'dimension', 'vector', 'source', 'updated_at'),
     ('image_id', 'model'), '按模型版本区分的向量，image_id 引用 images.id'),
    ('image_tags', ('image_id', 'tag'), ('image_id', 'tag'), '图片和标签，image_id 引用 images.id'),
    ('image_revisions', ('image_id', 'revision', 'action', 'changed_fields', 'snapshot', 'recorded_at'),
     ('image_id', 'revision'), '图片修订记录，image_id 引用 images.id'),
)
FRAGMENTATION = {
    'hash': (('record_key',), '对记录键哈希，在固定分片中取模。数据集查询访问所有节点。'),
    'dataset': (('dataset',), '首次导入时，优先在原图占用较小的在线节点上分配一个写入分片。'),
    'hybrid': (('dataset', 'record_key'),
               '按数据集分配候选分片，新记录键按哈希选片。扩片只影响尚未分配的记录键。'),
}

CATALOG_SCHEMA = (
    'CREATE TABLE database_nodes (id INTEGER PRIMARY KEY CHECK(id > 0))',
    '''CREATE TABLE fragments (
        id INTEGER PRIMARY KEY CHECK(id > 0), node_id INTEGER NOT NULL REFERENCES database_nodes(id))''',
    'CREATE TABLE datasets (name TEXT PRIMARY KEY NOT NULL CHECK(length(name) > 0))',
    '''CREATE TABLE dataset_shards (
        dataset TEXT NOT NULL REFERENCES datasets(name),
        shard INTEGER NOT NULL REFERENCES fragments(id),
        write_enabled INTEGER NOT NULL DEFAULT 0 CHECK(write_enabled IN (0, 1)),
        query_enabled INTEGER NOT NULL DEFAULT 0 CHECK(query_enabled IN (0, 1)),
        CHECK(write_enabled OR query_enabled), PRIMARY KEY(dataset, shard))''',
    'CREATE INDEX idx_fragments_node ON fragments(node_id)',
    'CREATE INDEX idx_dataset_shards_shard ON dataset_shards(shard)',
)


class Catalog:
    """Choose write shards and find the nodes a query must visit."""

    def __init__(self, path, strategy, node_count, *, sites=None):
        self.path, self.strategy, self.node_count = path, strategy, node_count
        with database(path) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            self._check_config(db)
            self._initialize_schema(db)
            if strategy == 'hash':
                db.executemany('INSERT OR IGNORE INTO fragments(id, node_id) VALUES (?, ?)',
                               ((node, node) for node in range(1, node_count + 1)))
            if sites is not None:
                db.executemany('UPDATE database_nodes SET site = ? WHERE id = ?',
                               ((site, node) for node, site in enumerate(sites, 1)))

    def sites(self):
        with database(self.path) as db:
            return tuple(row['site'] for row in db.execute('SELECT site FROM database_nodes ORDER BY id'))

    def _initialize_schema(self, db):
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version == CATALOG_VERSION:
            return
        if version not in (0, 1, 2, 3):
            raise ValueError(f'不支持的协调目录数据库版本 {version}')
        if version < 3:
            self._initialize_v3(db, version)
        else:
            backup_before(self.path, CATALOG_VERSION)
        db.execute('ALTER TABLE database_nodes ADD COLUMN site INTEGER NOT NULL DEFAULT 1 CHECK(site BETWEEN 1 AND 8)')
        db.execute('UPDATE database_nodes SET site = id')
        db.execute('ALTER TABLE fragments ADD COLUMN route_dirty INTEGER NOT NULL DEFAULT 0 CHECK(route_dirty IN (0, 1))')
        db.execute('''ALTER TABLE dataset_shards ADD COLUMN legacy_write INTEGER NOT NULL DEFAULT 0
                      CHECK(legacy_write IN (0, 1) AND legacy_write <= write_enabled)''')
        db.execute('UPDATE dataset_shards SET legacy_write = write_enabled')
        db.execute('''CREATE TABLE import_assignments (
            record_key TEXT PRIMARY KEY NOT NULL, shard INTEGER NOT NULL REFERENCES fragments(id))''')
        if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
            raise ValueError('协调目录库迁移后的外键校验失败')
        db.execute(f'PRAGMA user_version={CATALOG_VERSION}')

    def _initialize_v3(self, db, version):
        legacy = version > 0 or db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='shards'").fetchone() is not None
        if legacy:
            backup_before(self.path, 3)
            if version > 0:
                db.execute('ALTER TABLE datasets RENAME TO datasets_legacy')
            if version == 2:
                db.execute('ALTER TABLE fragments RENAME TO fragments_legacy')
                db.execute('ALTER TABLE database_nodes RENAME TO database_nodes_legacy')

        for statement in CATALOG_SCHEMA:
            db.execute(statement)
        db.executemany('INSERT INTO database_nodes VALUES (?)', ((node,) for node in range(1, self.node_count + 1)))
        if legacy:
            self._migrate_routes(db, version)

    def _migrate_routes(self, db, version):
        if version == 0:
            db.execute('''INSERT INTO datasets(name)
                SELECT dataset FROM placements UNION SELECT dataset FROM dataset_routes''')
        else:
            db.execute('INSERT INTO datasets SELECT name FROM datasets_legacy')

        if version == 2:
            db.execute('''INSERT INTO fragments
                SELECT f.id, a.node_id FROM fragments_legacy f
                LEFT JOIN fragment_allocations a ON a.fragment_id = f.id''')
        else:
            db.execute('INSERT INTO fragments SELECT id, node FROM shards')

        if self.strategy != 'hash':
            db.execute('''INSERT INTO dataset_shards(dataset, shard, write_enabled, query_enabled)
                SELECT dataset, shard, max(write_enabled), max(query_enabled)
                FROM (
                    SELECT dataset, shard, 1 AS write_enabled, 0 AS query_enabled FROM placements
                    UNION ALL
                    SELECT dataset, shard, 0, 1 FROM dataset_routes
                ) GROUP BY dataset, shard''')

        obsolete = ['placements', 'dataset_routes']
        if version == 2:
            obsolete.extend(('fragment_allocations', 'node_statistics', 'query_statistics', 'fragments_legacy',
                             'database_nodes_legacy', 'fragmentation_rules', 'global_schemas'))
        else:
            obsolete.append('shards')
            if version == 1:
                obsolete.append('storage_nodes')
        if version > 0:
            obsolete.append('datasets_legacy')
        for table in obsolete:
            db.execute(f'DROP TABLE {table}')

    def _check_config(self, db):
        """Reject reuse of a data directory with a different topology."""
        for key, value in {'strategy': self.strategy, 'node_count': str(self.node_count)}.items():
            db.execute('INSERT OR IGNORE INTO config VALUES (?, ?)', (key, value))
            if db.execute('SELECT value FROM config WHERE key = ?', (key,)).fetchone()[0] != value:
                raise ValueError('该目录已使用其他分片策略或节点数量，请选择不同的数据目录')

    def place(self, dataset, record_key, desired_partitions, *, load=None, exists=None):
        """Pin the shard for a hybrid import before sending the write to storage."""
        hash_prefix = sha256(record_key.encode('ascii')).digest()[:8]
        hash_value = int.from_bytes(hash_prefix, 'big')
        with database(self.path) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR IGNORE INTO datasets VALUES (?)', (dataset,))
            shards = self._write_shards(db, dataset, desired_partitions, load)
            shard = shards[hash_value % len(shards)]
            if self.strategy == 'hybrid':
                pinned = db.execute('SELECT shard FROM import_assignments WHERE record_key = ?', (record_key,)).fetchone()
                if pinned:
                    shard = pinned['shard']
                else:
                    legacy = [row['shard'] for row in db.execute(
                        'SELECT shard FROM dataset_shards WHERE dataset = ? AND legacy_write ORDER BY shard', (dataset,))]
                    if legacy:
                        old_shard = legacy[hash_value % len(legacy)]
                        if old_shard != shard and exists and exists(self._owner(db, old_shard), old_shard):
                            shard = old_shard
                    db.execute('INSERT INTO import_assignments VALUES (?, ?)', (record_key, shard))
            return shard, self._owner(db, shard)

    def _write_shards(self, db, dataset, desired_partitions, load):
        if self.strategy == 'hash':
            return [row['id'] for row in db.execute('SELECT id FROM fragments ORDER BY id')]

        allocated = db.execute('''SELECT d.shard, f.node_id FROM dataset_shards d JOIN fragments f ON f.id = d.shard
            WHERE d.dataset = ? AND d.write_enabled ORDER BY d.shard''', (dataset,)).fetchall()
        shards = [row['shard'] for row in allocated]
        size = desired_partitions if self.strategy == 'hybrid' else 1
        if len(shards) >= size:
            return shards

        counts = dict(db.execute('SELECT node_id, count(*) FROM fragments GROUP BY node_id'))
        loads = load() if load else {node: (0, 0) for node in range(1, self.node_count + 1)}
        if not loads:
            raise Problem(503, '没有可分配新分片的在线节点')
        per_dataset = {}
        for row in allocated:
            node = row['node_id']
            per_dataset[node] = per_dataset.get(node, 0) + 1
        while len(shards) < size:
            node = min(loads, key=lambda node: (
                per_dataset.get(node, 0), *loads[node], counts.get(node, 0), node))
            shard = db.execute('INSERT INTO fragments(node_id) VALUES (?)', (node,)).lastrowid
            db.execute('INSERT INTO dataset_shards(dataset, shard, write_enabled) VALUES (?, ?, 1)', (dataset, shard))
            shards.append(shard)
            per_dataset[node] = per_dataset.get(node, 0) + 1
        return shards

    def _enable_query(self, db, dataset, shard):
        # Hash mode always broadcasts, so it needs no per-dataset routing rows.
        if self.strategy != 'hash':
            db.execute('''INSERT INTO dataset_shards(dataset, shard, query_enabled) VALUES (?, ?, 1)
                ON CONFLICT(dataset, shard) DO UPDATE SET query_enabled = 1 WHERE query_enabled = 0''', (dataset, shard))

    def begin_write(self, shard, dataset=None):
        """Publish coverage before RPC and remember that a timed-out write may still finish."""
        with database(self.path) as db:
            db.execute('BEGIN IMMEDIATE')
            clean = not db.execute('SELECT route_dirty FROM fragments WHERE id = ?', (shard,)).fetchone()[0]
            db.execute('UPDATE fragments SET route_dirty = 1 WHERE id = ?', (shard,))
            if dataset is not None:
                db.execute('INSERT OR IGNORE INTO datasets VALUES (?)', (dataset,))
                self._enable_query(db, dataset, shard)
        return clean

    def finish_write(self, shard, occupied=None):
        with database(self.path) as db:
            db.execute('BEGIN IMMEDIATE')
            if occupied is not None:
                self.reconcile_shard(db, shard, occupied)
            db.execute('UPDATE fragments SET route_dirty = 0 WHERE id = ?', (shard,))

    def reconcile_shard(self, db, shard, occupied):
        """Synchronize coverage with an authoritative shard inventory."""
        if self.strategy == 'hash':
            return
        rows = db.execute('SELECT dataset, write_enabled FROM dataset_shards WHERE shard = ? AND query_enabled',
                          (shard,)).fetchall()
        for row in rows:
            dataset = row['dataset']
            if dataset in occupied:
                continue
            if row['write_enabled']:
                db.execute('UPDATE dataset_shards SET query_enabled = 0 WHERE dataset = ? AND shard = ?',
                           (dataset, shard))
            else:
                db.execute('DELETE FROM dataset_shards WHERE dataset = ? AND shard = ?', (dataset, shard))
                db.execute('''DELETE FROM datasets WHERE name = ?
                    AND NOT EXISTS (SELECT 1 FROM dataset_shards WHERE dataset = ?)''', (dataset, dataset))
        for dataset in occupied:
            db.execute('INSERT OR IGNORE INTO datasets VALUES (?)', (dataset,))
            self._enable_query(db, dataset, shard)

    @staticmethod
    def _owner(db, shard):
        row = db.execute('SELECT node_id FROM fragments WHERE id = ?', (shard,)).fetchone()
        if row is None:
            raise Problem(404, '未找到图片记录')
        return row['node_id']

    def locate(self, shard):
        """Return the storage node that owns the shard."""
        with database(self.path) as db:
            return self._owner(db, shard)

    def query_plan(self, dataset):
        """Map target nodes to allowed shards, with None meaning all shards on a node."""
        if dataset is None or self.strategy == 'hash':
            return {node: None for node in range(1, self.node_count + 1)}
        with database(self.path) as db:
            rows = db.execute('''SELECT d.shard, f.node_id FROM dataset_shards d
                JOIN fragments f ON f.id = d.shard WHERE d.dataset = ? AND d.query_enabled ORDER BY d.shard''',
                              (dataset,)).fetchall()
        result = {}
        for row in rows:
            result.setdefault(row['node_id'], []).append(row['shard'])
        return result

    def dataset_names(self):
        with database(self.path) as db:
            return [row['name'] for row in db.execute('SELECT name FROM datasets ORDER BY name')]

    def register_dataset(self, dataset):
        with database(self.path) as db:
            db.execute('INSERT OR IGNORE INTO datasets VALUES (?)', (dataset,))

    def describe(self):
        """Return one snapshot of routing and its logical schema definitions."""
        with database(self.path) as db:
            db.execute('BEGIN')
            shards = [dict(row) for row in db.execute('SELECT id, node_id FROM fragments ORDER BY id')]
            uncertain = [row['id'] for row in db.execute('SELECT id FROM fragments WHERE route_dirty ORDER BY id')]
            fixed = [shard['id'] for shard in shards] if self.strategy == 'hash' else []
            datasets = {row['name']: {'write_shards': fixed.copy(), 'query_shards': fixed.copy()}
                        for row in db.execute('SELECT name FROM datasets ORDER BY name')}
            for row in db.execute('SELECT dataset, shard, write_enabled, query_enabled FROM dataset_shards ORDER BY shard'):
                route = datasets[row['dataset']]
                if row['write_enabled']:
                    route['write_shards'].append(row['shard'])
                if row['query_enabled']:
                    route['query_shards'].append(row['shard'])

        keys, rule = FRAGMENTATION[self.strategy]
        return {
            'strategy': self.strategy,
            'shards': shards,
            'uncertain_shards': uncertain,
            'datasets': datasets,
            'global_schemas': [
                {'relation_name': name, 'columns': columns, 'primary_key': key, 'description': description}
                for name, columns, key, description in GLOBAL_RELATIONS
            ],
            'fragmentation_rule': {'keys': keys, 'rule': rule},
        }
