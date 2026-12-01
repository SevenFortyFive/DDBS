"""Global schema, fragmentation, allocation, and monitoring on the coordinator."""

import json
import logging
from hashlib import sha256
from sqlite3 import Error
from time import time

from ..errors import Problem
from ..storage.connection import backup_before, database


STRATEGIES = ('hybrid', 'hash', 'dataset')
CATALOG_VERSION = 2
QUERY_WINDOW_MINUTES = 60
QUERY_RETENTION_MINUTES = 24 * 60
LOGGER = logging.getLogger(__name__)

# The global keys use image IDs and names that are valid across storage nodes.
GLOBAL_RELATIONS = (
    ('datasets', ('name', 'created_at'), ('name',), '全局数据集目录'),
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
    'hash': ('哈希水平分片', ('record_key',),
             '对记录键做 SHA-256，取前 8 字节（大端）对总分片数取模，按分片编号顺序选取。'),
    'dataset': ('按数据集水平分片', ('dataset',),
                '首次导入时，在已有逻辑分片数最少的节点上创建一个写入分片。'),
    'hybrid': ('混合水平分片', ('dataset', 'record_key'),
               '首次导入时按已有逻辑分片数选取节点，每节点创建一个写入分片；按记录键哈希选片。'),
}

CATALOG_SCHEMA = (
    '''CREATE TABLE global_schemas (
        relation_name TEXT PRIMARY KEY NOT NULL, columns_json TEXT NOT NULL CHECK(json_valid(columns_json)),
        primary_key_json TEXT NOT NULL CHECK(json_valid(primary_key_json)), description TEXT NOT NULL)''',
    '''CREATE TABLE fragmentation_rules (
        strategy TEXT PRIMARY KEY NOT NULL CHECK(strategy IN ('hybrid', 'hash', 'dataset')),
        relation_name TEXT NOT NULL REFERENCES global_schemas(relation_name), fragment_type TEXT NOT NULL,
        keys_json TEXT NOT NULL CHECK(json_valid(keys_json)), rule TEXT NOT NULL)''',
    '''CREATE TABLE fragments (
        id INTEGER PRIMARY KEY CHECK(id > 0), strategy TEXT NOT NULL REFERENCES fragmentation_rules(strategy))''',
    '''CREATE TABLE database_nodes (
        id INTEGER PRIMARY KEY CHECK(id > 0), address TEXT,
        status TEXT NOT NULL DEFAULT 'unknown' CHECK(status IN ('unknown', 'online', 'offline')),
        last_checked_at REAL, last_error TEXT)''',
    '''CREATE TABLE fragment_allocations (
        fragment_id INTEGER PRIMARY KEY REFERENCES fragments(id),
        node_id INTEGER NOT NULL REFERENCES database_nodes(id))''',
    'CREATE TABLE datasets (name TEXT PRIMARY KEY NOT NULL CHECK(length(name) > 0), created_at TEXT)',
    '''CREATE TABLE placements (dataset TEXT NOT NULL REFERENCES datasets(name),
        shard INTEGER NOT NULL REFERENCES fragments(id), PRIMARY KEY(dataset, shard))''',
    '''CREATE TABLE dataset_routes (dataset TEXT NOT NULL REFERENCES datasets(name),
        shard INTEGER NOT NULL REFERENCES fragments(id), PRIMARY KEY(dataset, shard))''',
    '''CREATE TABLE query_statistics (
        minute INTEGER NOT NULL, operation TEXT NOT NULL CHECK(operation IN ('browse', 'search_image', 'search_vector')),
        execution TEXT NOT NULL CHECK(execution IN ('parallel', 'serial')),
        query_count INTEGER NOT NULL, total_ms REAL NOT NULL, max_ms REAL NOT NULL, node_requests INTEGER NOT NULL,
        request_bytes INTEGER NOT NULL, response_bytes INTEGER NOT NULL,
        PRIMARY KEY(minute, operation, execution))''',
    '''CREATE TABLE node_statistics (
        node_id INTEGER PRIMARY KEY REFERENCES database_nodes(id), sampled_at REAL NOT NULL,
        records INTEGER NOT NULL, image_bytes INTEGER NOT NULL, active_queries INTEGER,
        completed_queries INTEGER, database_bytes INTEGER, disk_free_bytes INTEGER)''',
    'CREATE INDEX idx_rules_relation ON fragmentation_rules(relation_name)',
    'CREATE INDEX idx_fragments_strategy ON fragments(strategy)',
    'CREATE INDEX idx_fragment_allocations_node ON fragment_allocations(node_id)',
    'CREATE INDEX idx_placements_fragment ON placements(shard)',
    'CREATE INDEX idx_dataset_routes_fragment ON dataset_routes(shard)',
)


class Catalog:
    """Choose write shards and map datasets to the nodes a query must visit.

    Strategies differ only in how many shards a dataset owns:

    - ``hash``: one shard per node, records are hashed by key across all of them;
    - ``dataset``: each dataset gets a single shard on the least loaded node;
    - ``hybrid``: each dataset gets ``partitions`` shards, then hashes by key.
    """

    def __init__(self, path, strategy, node_count, *, addresses=()):
        self.path, self.strategy, self.node_count = path, strategy, node_count
        with database(path) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            self._check_config(db)
            self._initialize_schema(db)
            # Refresh descriptive rules for existing catalogs as well as new ones.
            db.executemany('UPDATE fragmentation_rules SET rule = ? WHERE strategy = ? AND rule <> ?',
                           ((rule, mode, rule) for mode, (_, _, rule) in FRAGMENTATION.items()))
            for node, address in enumerate(addresses, 1):
                changed = db.execute('''UPDATE database_nodes SET address = ?, status = 'unknown',
                    last_checked_at = NULL, last_error = NULL WHERE id = ? AND address IS NOT ?''',
                    (address, node, address)).rowcount
                if changed:
                    db.execute('DELETE FROM node_statistics WHERE node_id = ?', (node,))
            if strategy == 'hash':
                for node in range(1, node_count + 1):
                    db.execute('INSERT OR IGNORE INTO fragments VALUES (?, ?)', (node, strategy))
                    db.execute('INSERT OR IGNORE INTO fragment_allocations VALUES (?, ?)', (node, node))

    def _initialize_schema(self, db):
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version == CATALOG_VERSION:
            return
        if version not in (0, 1):
            raise ValueError(f'不支持的协调目录数据库版本 {version}')
        legacy = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shards'").fetchone()
        route_tables = ('placements', 'dataset_routes')
        if legacy:
            backup_before(self.path, CATALOG_VERSION)
            old_tables = (*route_tables, 'datasets') if version == 1 else route_tables
            for table in old_tables:
                db.execute(f'ALTER TABLE {table} RENAME TO {table}_legacy')
        for statement in CATALOG_SCHEMA:
            db.execute(statement)
        db.executemany('INSERT INTO global_schemas VALUES (?, ?, ?, ?)',
                       ((name, json.dumps(columns), json.dumps(key), description)
                        for name, columns, key, description in GLOBAL_RELATIONS))
        db.executemany("INSERT INTO fragmentation_rules VALUES (?, 'images', ?, ?, ?)",
                       ((strategy, kind, json.dumps(keys), rule)
                        for strategy, (kind, keys, rule) in FRAGMENTATION.items()))
        db.executemany('INSERT INTO database_nodes(id) VALUES (?)',
                       ((node,) for node in range(1, self.node_count + 1)))
        if legacy:
            if version == 1:
                db.execute('INSERT INTO datasets SELECT name, created_at FROM datasets_legacy')
            else:
                db.execute('''INSERT INTO datasets(name)
                    SELECT dataset FROM placements_legacy UNION SELECT dataset FROM dataset_routes_legacy''')
            db.execute('INSERT INTO fragments SELECT id, ? FROM shards', (self.strategy,))
            db.execute('INSERT INTO fragment_allocations SELECT id, node FROM shards')
            for table in route_tables:
                db.execute(f'INSERT INTO {table} SELECT dataset, shard FROM {table}_legacy')
                db.execute(f'DROP TABLE {table}_legacy')
            db.execute('DROP TABLE shards')
            if version == 1:
                db.execute('DROP TABLE storage_nodes')
                db.execute('DROP TABLE datasets_legacy')
        if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
            raise ValueError('协调目录库迁移后的外键校验失败')
        db.execute(f'PRAGMA user_version={CATALOG_VERSION}')

    @staticmethod
    def _register_dataset(db, dataset):
        db.execute('''INSERT INTO datasets(name, created_at)
            VALUES (?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')) ON CONFLICT(name) DO NOTHING''', (dataset,))

    def _check_config(self, db):
        """Reject reuse of a data directory with a different topology."""
        for key, value in {'strategy': self.strategy, 'node_count': str(self.node_count)}.items():
            db.execute('INSERT OR IGNORE INTO config VALUES (?, ?)', (key, value))
            if db.execute('SELECT value FROM config WHERE key = ?', (key,)).fetchone()[0] != value:
                raise ValueError('该目录已使用其他分片策略或节点数量，请选择不同的数据目录')

    def place(self, dataset, record_key, desired_partitions):
        """Choose a stable write shard and register it for queries before the node write."""
        with database(self.path) as db:
            db.execute('BEGIN IMMEDIATE')
            self._register_dataset(db, dataset)
            shards = self._write_shards(db, dataset, desired_partitions)
            hash_prefix = sha256(record_key.encode('ascii')).digest()[:8]
            shard = shards[int.from_bytes(hash_prefix, 'big') % len(shards)]
            node = db.execute('SELECT node_id FROM fragment_allocations WHERE fragment_id = ?', (shard,)).fetchone()[0]
            db.execute('INSERT OR IGNORE INTO dataset_routes VALUES (?, ?)', (dataset, shard))
            return shard, node

    def _write_shards(self, db, dataset, desired_partitions):
        """Return the dataset's shards, creating placements on first import."""
        if self.strategy == 'hash':
            return [row['id'] for row in db.execute('SELECT id FROM fragments ORDER BY id')]

        shards = [row['shard'] for row in db.execute(
            'SELECT shard FROM placements WHERE dataset = ? ORDER BY shard', (dataset,))]
        if shards:
            return shards

        size = desired_partitions if self.strategy == 'hybrid' else 1
        counts = dict(db.execute('SELECT node_id, count(*) FROM fragment_allocations GROUP BY node_id'))
        nodes = sorted(range(1, self.node_count + 1), key=lambda node: (counts.get(node, 0), node))
        for node in nodes[:size]:
            shard = db.execute('INSERT INTO fragments(strategy) VALUES (?)', (self.strategy,)).lastrowid
            db.execute('INSERT INTO fragment_allocations VALUES (?, ?)', (shard, node))
            db.execute('INSERT INTO placements VALUES (?, ?)', (dataset, shard))
            shards.append(shard)
        return shards

    def extend_route(self, dataset, shard):
        """Allow queries for ``dataset`` to reach ``shard``.

        Called before a record is moved to a new dataset. Committing the route
        first means a failed write can only widen the query plan, never hide a
        record that already moved.
        """
        with database(self.path) as db:
            self._register_dataset(db, dataset)
            db.execute('INSERT OR IGNORE INTO dataset_routes VALUES (?, ?)', (dataset, shard))

    def locate(self, shard):
        """Return the storage node that owns ``shard``."""
        with database(self.path) as db:
            row = db.execute('SELECT node_id FROM fragment_allocations WHERE fragment_id = ?', (shard,)).fetchone()
        if row is None:
            raise Problem(404, '未找到图片记录')
        return row['node_id']

    def query_plan(self, dataset):
        """Map target nodes to allowed shards, with None meaning all shards on a node."""
        if dataset is None or self.strategy == 'hash':
            return {node: None for node in range(1, self.node_count + 1)}
        with database(self.path) as db:
            rows = db.execute('''SELECT d.shard, a.node_id FROM dataset_routes d
                JOIN fragment_allocations a ON a.fragment_id = d.shard
                WHERE d.dataset = ? ORDER BY d.shard''', (dataset,)).fetchall()
        result = {}
        for row in rows:
            result.setdefault(row['node_id'], []).append(row['shard'])
        return result

    def dataset_names(self):
        """List public dataset names without reading their shard assignments."""
        with database(self.path) as db:
            return [row['name'] for row in db.execute('SELECT name FROM datasets ORDER BY name')]

    def describe(self):
        """Return the shard table and the shards registered for each dataset."""
        with database(self.path) as db:
            db.execute('BEGIN')
            allocations = [dict(row) for row in db.execute('SELECT * FROM fragment_allocations ORDER BY fragment_id')]
            shards = [{'id': row['fragment_id'], 'node': row['node_id']} for row in allocations]
            inventory = {row['name']: {'created_at': row['created_at'],
                                       'write_shards': [shard['id'] for shard in shards] if self.strategy == 'hash' else []}
                         for row in db.execute('SELECT name, created_at FROM datasets ORDER BY name')}
            for row in db.execute('SELECT dataset, shard FROM placements ORDER BY shard'):
                inventory[row['dataset']]['write_shards'].append(row['shard'])
            rows = db.execute('''SELECT d.dataset, d.shard, a.node_id FROM dataset_routes d
                JOIN fragment_allocations a ON a.fragment_id = d.shard ORDER BY d.dataset, d.shard''').fetchall()
            metadata = self._metadata(db, allocations)
        datasets = {name: [] for name in inventory}
        for row in rows:
            datasets[row['dataset']].append({'shard': row['shard'], 'node': row['node_id']})
        return {'strategy': self.strategy, 'shards': shards, 'datasets': datasets,
                'dataset_inventory': inventory, 'metadata': metadata}

    def record_query(self, operation, trace, elapsed_ms):
        """Accumulate a completed browse or search without making telemetry a query dependency."""
        minute = int(time()) // 60
        try:
            with database(self.path, timeout=0.15) as db:
                db.execute('''INSERT INTO query_statistics VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?)
                    ON CONFLICT(minute, operation, execution) DO UPDATE SET
                    query_count = query_count + 1, total_ms = total_ms + excluded.total_ms,
                    max_ms = max(max_ms, excluded.max_ms), node_requests = node_requests + excluded.node_requests,
                    request_bytes = request_bytes + excluded.request_bytes,
                    response_bytes = response_bytes + excluded.response_bytes''',
                    (minute, operation, trace['execution'], elapsed_ms, elapsed_ms,
                     len(trace['targeted_nodes']), trace['request_bytes'], trace['response_bytes']))
                db.execute('DELETE FROM query_statistics WHERE minute < ?', (minute - QUERY_RETENTION_MINUTES + 1,))
        except Error:
            LOGGER.warning('无法保存查询统计', exc_info=True)

    def record_nodes(self, nodes, checked_at):
        """Store the latest health check and the last successful sample for each node."""
        with database(self.path) as db:
            db.execute('BEGIN IMMEDIATE')
            for node in nodes:
                online = node['online']
                db.execute('''UPDATE database_nodes SET status = ?, last_checked_at = ?, last_error = ?
                    WHERE id = ? AND (last_checked_at IS NULL OR last_checked_at <= ?)''',
                    ('online' if online else 'offline', checked_at, node.get('error'), node['node'], checked_at))
                if online:
                    db.execute('''INSERT INTO node_statistics VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(node_id) DO UPDATE SET sampled_at = excluded.sampled_at,
                        records = excluded.records, image_bytes = excluded.image_bytes,
                        active_queries = excluded.active_queries, completed_queries = excluded.completed_queries,
                        database_bytes = excluded.database_bytes, disk_free_bytes = excluded.disk_free_bytes
                        WHERE excluded.sampled_at >= node_statistics.sampled_at''',
                        (node['node'], checked_at, node['records'], node['image_bytes'], node.get('active_queries'),
                         node.get('completed_queries'), node.get('database_bytes'), node.get('disk_free_bytes')))

    @staticmethod
    def _metadata(db, allocations):
        """Read all catalog layers and summarize the newest query buckets."""
        def rows(sql, params=()):
            return [dict(row) for row in db.execute(sql, params)]

        schemas = rows('SELECT * FROM global_schemas ORDER BY relation_name')
        for row in schemas:
            row['columns'] = json.loads(row.pop('columns_json'))
            row['primary_key'] = json.loads(row.pop('primary_key_json'))
        rules = rows("""SELECT r.*, r.strategy = c.value AS active FROM fragmentation_rules r
                        JOIN config c ON c.key = 'strategy' ORDER BY active DESC, r.strategy""")
        for row in rules:
            row['keys'] = json.loads(row.pop('keys_json'))
        minute = int(time()) // 60
        queries = rows('''SELECT operation, execution, sum(query_count) AS query_count,
            round(1.0 * sum(query_count) / ?, 3) AS queries_per_minute,
            round(sum(total_ms) / sum(query_count), 2) AS avg_ms, max(max_ms) AS max_ms,
            sum(node_requests) AS node_requests, sum(request_bytes) AS request_bytes,
            sum(response_bytes) AS response_bytes FROM query_statistics WHERE minute BETWEEN ? AND ?
            GROUP BY operation, execution ORDER BY operation, execution''',
            (QUERY_WINDOW_MINUTES, minute - QUERY_WINDOW_MINUTES + 1, minute))
        return {'global_schemas': schemas, 'fragmentation_rules': rules,
                'fragments': rows('SELECT * FROM fragments ORDER BY id'),
                'database_nodes': rows('SELECT * FROM database_nodes ORDER BY id'),
                'fragment_allocations': allocations, 'query_statistics': queries,
                'query_window_minutes': QUERY_WINDOW_MINUTES,
                'node_statistics': rows('SELECT * FROM node_statistics ORDER BY node_id')}
