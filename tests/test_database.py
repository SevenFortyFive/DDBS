"""End-to-end tests for placement, ranking, storage, and the HTTP adapters.

The cluster tests use three temporary SQLite files and an in-memory RPC so a
whole import → search → edit → delete workflow runs without opening a socket.
"""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import UUID
import base64
import json
import sqlite3

import numpy as np
from PIL import Image, TiffImagePlugin

from vector_db.cluster.catalog import CATALOG_VERSION, Catalog
from vector_db.cluster.coordinator import Coordinator
from vector_db.cluster.maintenance import check_local_routes, inspect_routes
from vector_db.errors import Problem
from vector_db.images.demo import PHOTO_DIR, photo_manifest, photo_token, record_key
from vector_db.images.features import DIMENSION, LEGACY_MODEL, MODEL, MODEL_DIMENSIONS, RESNET_MODEL, describe
from vector_db.network.access import Access, bearer
from vector_db.network.api import CoordinatorHTTP, StorageHTTP
from vector_db.network.node_client import NodeClient
from vector_db.network.transport import Handler
from vector_db.ranking import rank_batches, ranking_key
from vector_db.storage.backfill import backfill_resnet
from vector_db.storage.connection import database, service_lock
from vector_db.storage.node import Storage


def jpeg(model='A7 IV', with_exif=True):
    image = Image.new('RGB', (640, 420), '#5686a1')
    out = BytesIO()
    if with_exif:
        data = Image.Exif()
        data[271] = 'Sony'
        data[272] = model
        ratio = TiffImagePlugin.IFDRational
        data[34665] = {36867: '2024:06:15 12:30:04', 36881: '+08:00', 37521: '123456',
                       33434: ratio(1, 125), 33437: ratio(28, 10), 34855: 200, 37386: ratio(35, 1),
                       37380: ratio(-1, 3), 42035: 'Sigma', 42036: '35 mm Art'}
        image.save(out, format='JPEG', exif=data)
    else:
        image.save(out, format='JPEG')
    return out.getvalue()


class MemoryHandler(Handler):
    def setup(self):
        self.rfile = self.request
        self.wfile = self.server.output

    def finish(self):
        self.wfile.flush()


def request(app, method, path, body=None, raw=False, *, headers=None, response_headers=None, metrics=None):
    data = json.dumps(body).encode() if body is not None else b''
    request_bytes = len(data)
    fields = {'Host': 'localhost', 'Content-Type': 'application/json', 'Content-Length': len(data), **(headers or {})}
    encoded_headers = ''.join(f'{key}: {value}\r\n' for key, value in fields.items())
    encoded = f'{method} {path} HTTP/1.0\r\n{encoded_headers}\r\n'.encode('ascii') + data
    output = BytesIO()
    MemoryHandler(BytesIO(encoded), ('127.0.0.1', 0), SimpleNamespace(application=app, output=output))
    head, _, data = output.getvalue().partition(b'\r\n\r\n')
    headers = head.decode('ascii').splitlines()
    status = int(headers[0].split()[1])
    if status != 200:
        raise Problem(status, json.loads(data)['error'])
    if response_headers is not None:
        response_headers.update(line.split(': ', 1) for line in headers[1:] if ': ' in line)
    if metrics is not None:
        metrics.update(request_bytes=request_bytes, response_bytes=len(data))
    if raw:
        mime = next(header.split(': ', 1)[1] for header in headers if header.startswith('Content-Type:'))
        return data, mime
    return json.loads(data)


LEGACY = '''CREATE TABLE images(id TEXT PRIMARY KEY, shard INTEGER NOT NULL, filename TEXT NOT NULL,
    category TEXT NOT NULL, dataset TEXT NOT NULL, mime TEXT NOT NULL, size INTEGER NOT NULL, image BLOB NOT NULL,
    vector BLOB NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)'''
DATE = '2024-06-15'
IMAGE_ID = 's01-' + '0' * 32


class CatalogTests(TestCase):
    def test_each_strategy_routes_writes_and_queries(self):
        with TemporaryDirectory(prefix='vector-catalog-') as directory:
            root = Path(directory)

            hybrid = Catalog(root / 'hybrid.sqlite', 'hybrid', 3)
            shard, node = hybrid.place('Photos', 'a' * 32, 2)
            hybrid.begin_write(shard, 'Photos')
            hybrid.finish_write(shard)
            self.assertEqual(hybrid.query_plan('Photos'), {node: [shard]})
            self.assertEqual(hybrid.query_plan(None), {1: None, 2: None, 3: None})

            per_dataset = Catalog(root / 'dataset.sqlite', 'dataset', 3)
            first, first_node = per_dataset.place('A', 'b' * 32, 3)
            second, second_node = per_dataset.place('B', 'c' * 32, 3)
            per_dataset.begin_write(first, 'A')
            per_dataset.finish_write(first)
            per_dataset.begin_write(second, 'B')
            per_dataset.finish_write(second)
            self.assertNotEqual(first_node, second_node)
            self.assertEqual(per_dataset.query_plan('A'), {first_node: [first]})
            self.assertEqual(per_dataset.query_plan('B'), {second_node: [second]})

            hashed = Catalog(root / 'hash.sqlite', 'hash', 3)
            shard, node = hashed.place('A', 'd' * 32, 1)
            self.assertIn(shard, (1, 2, 3))
            self.assertEqual(hashed.query_plan('A'), {1: None, 2: None, 3: None})
            self.assertEqual(hashed.describe()['datasets']['A'],
                             {'write_shards': [1, 2, 3], 'query_shards': [1, 2, 3]})
            with database(hashed.path) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM dataset_shards').fetchone()[0], 0)

    def test_catalog_migration_preserves_fragment_ids_and_routes(self):
        for version in (0, 1):
            with self.subTest(version=version), TemporaryDirectory(prefix='vector-catalog-') as directory:
                path = Path(directory) / 'catalog.sqlite'
                with database(path) as db:
                    db.execute(f'PRAGMA user_version={version}')
                    if version == 1:
                        db.execute('CREATE TABLE storage_nodes(id INTEGER PRIMARY KEY)')
                        db.execute('INSERT INTO storage_nodes VALUES (1), (2)')
                        db.execute('CREATE TABLE datasets(name TEXT PRIMARY KEY, created_at TEXT)')
                        db.execute("INSERT INTO datasets VALUES ('Photos', '2026-01-01'), ('Archive', NULL)")
                        db.execute('CREATE TABLE shards(id INTEGER PRIMARY KEY, node INTEGER REFERENCES storage_nodes(id))')
                        dataset_column = 'dataset TEXT REFERENCES datasets(name)'
                        shard_column = 'shard INTEGER REFERENCES shards(id)'
                    else:
                        db.execute('CREATE TABLE shards(id INTEGER PRIMARY KEY, node INTEGER)')
                        dataset_column, shard_column = 'dataset TEXT', 'shard INTEGER'
                    db.execute('INSERT INTO shards VALUES (7, 2), (9, 1)')
                    for table in ('placements', 'dataset_routes'):
                        db.execute(f'CREATE TABLE {table}({dataset_column}, {shard_column}, PRIMARY KEY(dataset, shard))')
                    db.execute("INSERT INTO placements VALUES ('Photos', 7)")
                    db.execute("INSERT INTO dataset_routes VALUES ('Photos', 7), ('Archive', 9), ('Archive', 7)")
                catalog = Catalog(path, 'hybrid', 2)
                self.assertEqual(catalog.place('Photos', 'a' * 32, 1), (7, 2))
                self.assertEqual(catalog.locate(9), 1)
                self.assertEqual(catalog.query_plan('Archive'), {2: [7], 1: [9]})
                description = Catalog(path, 'hybrid', 2).describe()
                self.assertEqual(description['shards'], [{'id': 7, 'node_id': 2}, {'id': 9, 'node_id': 1}])
                self.assertEqual(description['datasets']['Photos'], {'write_shards': [7], 'query_shards': [7]})
                with database(path) as db:
                    self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], CATALOG_VERSION)
                    self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
                with database(path.with_name('catalog.before-v3.sqlite')) as backup:
                    self.assertEqual(backup.execute('SELECT node FROM shards WHERE id = 7').fetchone()[0], 2)

    def test_v2_migration_preserves_write_only_and_query_only_shards(self):
        with TemporaryDirectory(prefix='vector-catalog-') as directory:
            path = Path(directory) / 'catalog.sqlite'
            with database(path) as db:
                db.executescript('''
                    PRAGMA user_version=2;
                    CREATE TABLE global_schemas(relation_name TEXT PRIMARY KEY);
                    CREATE TABLE fragmentation_rules(strategy TEXT PRIMARY KEY, relation_name TEXT REFERENCES global_schemas);
                    CREATE TABLE database_nodes(id INTEGER PRIMARY KEY);
                    CREATE TABLE fragments(id INTEGER PRIMARY KEY, strategy TEXT REFERENCES fragmentation_rules);
                    CREATE TABLE fragment_allocations(fragment_id INTEGER PRIMARY KEY REFERENCES fragments,
                                                       node_id INTEGER REFERENCES database_nodes);
                    CREATE TABLE datasets(name TEXT PRIMARY KEY, created_at TEXT);
                    CREATE TABLE placements(dataset TEXT REFERENCES datasets, shard INTEGER REFERENCES fragments);
                    CREATE TABLE dataset_routes(dataset TEXT REFERENCES datasets, shard INTEGER REFERENCES fragments);
                    CREATE TABLE node_statistics(node_id INTEGER REFERENCES database_nodes);
                    CREATE TABLE query_statistics(query_count INTEGER);
                    INSERT INTO global_schemas VALUES ('images');
                    INSERT INTO fragmentation_rules VALUES ('hybrid', 'images');
                    INSERT INTO database_nodes VALUES (1), (2);
                    INSERT INTO fragments VALUES (4, 'hybrid'), (5, 'hybrid');
                    INSERT INTO fragment_allocations VALUES (4, 1), (5, 2);
                    INSERT INTO datasets VALUES ('Photos', '2026-01-01'), ('Moved', NULL), ('Empty', NULL);
                    INSERT INTO placements VALUES ('Photos', 4), ('Photos', 5);
                    INSERT INTO dataset_routes VALUES ('Photos', 4), ('Moved', 5);
                    INSERT INTO query_statistics VALUES (42);
                ''')
            catalog = Catalog(path, 'hybrid', 2)
            self.assertEqual(catalog.describe()['datasets'], {
                'Empty': {'write_shards': [], 'query_shards': []},
                'Moved': {'write_shards': [], 'query_shards': [5]},
                'Photos': {'write_shards': [4, 5], 'query_shards': [4]},
            })
            self.assertEqual(catalog.query_plan('Photos'), {1: [4]})
            catalog.begin_write(5, 'Photos')
            catalog.finish_write(5)
            self.assertEqual(Catalog(path, 'hybrid', 2).query_plan('Photos'), {1: [4], 2: [5]})
            with database(path) as db:
                tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                self.assertEqual({row['name'] for row in tables},
                                 {'config', 'database_nodes', 'fragments', 'datasets', 'dataset_shards', 'import_assignments'})
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
            with database(path.with_name('catalog.before-v3.sqlite')) as backup:
                self.assertEqual(backup.execute('SELECT query_count FROM query_statistics').fetchone()[0], 42)


class RankingTests(TestCase):
    def test_batch_cutoff_keeps_ties_for_stable_top_k(self):
        batches = []
        for shard in (2, 1):
            batches.append([{'id': f's{shard:02}-{key:032x}', 'vector': np.asarray([score], dtype='<f4').tobytes()}
                            for key, score in ((20, 0.9), (8, 0.9), (7, 0.9), (6, 0.4), (5, 0.3))])
        result, scored = rank_batches(iter(batches), np.asarray([1.0], dtype='<f4'), 3)
        expected = [{'id': row['id'], 'score': float(np.frombuffer(row['vector'], dtype='<f4')[0])}
                    for batch in batches for row in batch]
        self.assertEqual(scored, 10)
        self.assertEqual(result, sorted(expected, key=ranking_key)[:3])


class MigrationTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix='vector-migration-')
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'node-1.sqlite'
        self.image = jpeg()
        self.vector = describe(self.image, model=LEGACY_MODEL)[0].tobytes()

    def legacy_file(self, vector):
        with database(self.path) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute(LEGACY)
            db.execute('''INSERT INTO images VALUES (?, 1, 'old.jpg', 'camera', 'archive', 'image/jpeg',
                ?, ?, ?, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')''',
                       (IMAGE_ID, len(self.image), self.image, vector))

    def test_migration_preserves_bytes_and_backfills_metadata(self):
        self.legacy_file(self.vector)
        for _ in range(2):
            storage = Storage(self.path, 1)
            info = storage.detail(IMAGE_ID)
            self.assertEqual(info['capture']['camera_model'], 'A7 IV')
            self.assertEqual(info['capture']['captured_at'], DATE + 'T12:30:04.123456')
            self.assertEqual(info['embedding_source'], 'extracted')
            self.assertEqual(len(info['embedding']), DIMENSION)
            self.assertEqual(storage.detail(IMAGE_ID, LEGACY_MODEL)['embedding_source'], 'legacy')
            self.assertEqual(info['revision'], 1)
            self.assertEqual(info['history'][0]['action'], 'migration')
            self.assertEqual(info['history'][0]['snapshot']['dataset'], 'archive')
        with database(self.path) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 4)
            self.assertEqual(db.execute('SELECT content FROM image_files').fetchone()[0], self.image)
            self.assertEqual(db.execute('SELECT vector FROM image_embeddings WHERE model=?', (LEGACY_MODEL,)).fetchone()[0], self.vector)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
        backup_path = self.path.with_name('node-1.before-v2.sqlite')
        with database(backup_path) as backup:
            self.assertEqual(backup.execute('SELECT image,vector FROM images').fetchone()[:], (self.image, self.vector))

    def test_migration_failure_rolls_back_schema_and_data(self):
        self.legacy_file(b'invalid vector')
        with self.assertRaises(sqlite3.IntegrityError):
            Storage(self.path, 1)
        with database(self.path) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT vector FROM images').fetchone()[0], b'invalid vector')
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='image_files'").fetchone())


class ClusterTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix='vector-cluster-')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.internal = 'test-cluster-token'
        urls = [f'http://node-{node}' for node in range(1, 4)]
        self.nodes = {url: StorageHTTP(Storage(self.root / f'node-{node}.sqlite', node), self.internal)
                      for node, url in enumerate(urls, 1)}

        def in_memory_rpc(base, method, path, body, raw, *, metrics=None):
            if base not in self.nodes:
                raise Problem(503, '节点离线')
            return request(self.nodes[base], method, path, body, raw, headers=bearer(self.internal), metrics=metrics)

        nodes = NodeClient(urls, in_memory_rpc)
        self.addCleanup(nodes.close)
        catalog = Catalog(self.root / 'catalog.sqlite', 'hybrid', len(urls))
        self.app = CoordinatorHTTP(Coordinator(catalog, nodes), Path('web'), Access('测试管理员', self.internal, 8760))

    def call(self, method, path, body=None, raw=False):
        return request(self.app, method, path, body, raw, headers=bearer(self.internal))

    def test_management_reports_query_traces_and_live_node_health(self):
        record = self.ingest(jpeg())['record']
        detail = self.call('GET', f'/api/images/{record["id"]}')
        browse = self.call('GET', '/api/images?dataset=Photos')['trace']
        search = self.call('POST', '/api/search', {'vector': detail['embedding'], 'serial': True})['trace']
        with self.assertRaises(Problem) as denied:
            request(self.app, 'GET', '/api/nodes')
        self.assertEqual(denied.exception.status, 403)

        status = self.call('GET', '/api/nodes')
        self.assertIn('images', {row['relation_name'] for row in status['global_schemas']})
        self.assertEqual(status['strategy'], 'hybrid')
        self.assertEqual(status['shards'], [{'id': record['shard'], 'node_id': record['node']}])
        for trace in (browse, search):
            for field in ('request_bytes', 'response_bytes'):
                self.assertGreater(trace[field], 0)
                self.assertEqual(trace[field], sum(node[field] for node in trace['nodes']))
        sample = status['nodes'][0]
        self.assertTrue(sample['online'])
        self.assertEqual(sample['records'], 1)
        self.assertGreater(sample['database_bytes'], sample['image_bytes'])
        self.assertEqual(status['nodes'][1]['records'], 0)

        self.nodes.pop('http://node-1')
        offline = self.call('GET', '/api/nodes')['nodes'][0]
        self.assertFalse(offline['online'])
        self.assertNotIn('records', offline)

    def test_gallery_projection_keeps_filters_and_cursor_pagination(self):
        first = self.ingest(jpeg())['record']
        self.ingest(jpeg())
        self.ingest(jpeg('Other camera'))
        self.ingest(jpeg(), dataset='Other')
        query = '/api/images?' + urlencode({'dataset': 'Photos', 'camera_model': 'A7 IV',
                                            'lens_model': '35 mm Art', 'iso_min': 200,
                                            'orientation': 'landscape', 'limit': 1})
        summary = self.call('GET', query)
        cards = self.call('GET', query + '&projection=card')
        card = cards['records'][0]
        self.assertEqual(cards['total'], 2)
        self.assertEqual(cards['next'], summary['next'])
        self.assertEqual(card, {key: summary['records'][0][key] for key in card})
        self.assertNotIn('capture', card)
        self.assertEqual(cards['trace']['targeted_nodes'], [first['node']])
        self.assertLess(cards['trace']['response_bytes'], summary['trace']['response_bytes'])
        next_page = self.call('GET', query + '&projection=card&after=' + cards['next'])
        self.assertGreater(next_page['records'][0]['id'], card['id'])
        self.assertIsNone(next_page['next'])
        self.expect_status(400, 'GET', query + '&projection=unknown')

    def test_search_comparison_measures_pruning_and_vertical_projection(self):
        record = self.ingest(jpeg())['record']
        self.ingest(jpeg('Other camera'), dataset='Other')
        detail = self.call('GET', f'/api/images/{record["id"]}')
        body = {'vector': detail['embedding'], 'dataset': 'Photos', 'camera_model': 'A7 IV', 'iso_min': 100}
        full = self.call('POST', '/api/search', body)
        result = self.call('POST', '/api/search', {**body, 'compare': True})
        card = result['records'][0]
        self.assertEqual(card, {key: full['records'][0][key] for key in card})
        self.assertNotIn('capture', card)
        self.assertIn('capture', full['records'][0])
        trace = result['trace']
        self.assertEqual(trace['selected_fragments'], 1)
        self.assertFalse(trace['global_merge'])
        baseline, horizontal, optimized = trace['comparison']
        self.assertEqual(baseline['targeted_nodes'], [1, 2, 3])
        self.assertEqual(horizontal['targeted_nodes'], [record['node']])
        self.assertEqual(optimized['targeted_nodes'], [record['node']])
        self.assertTrue(all(plan['same_results'] for plan in trace['comparison']))
        self.assertTrue(all(plan['scored'] == 1 for plan in trace['comparison']))
        self.assertLess(optimized['response_bytes'], horizontal['response_bytes'])
        self.nodes.pop('http://node-2')
        public = request(self.app, 'POST', '/api/search', {**body, 'compare': True, 'projection': 'card'})
        self.assertEqual(public['records'][0]['id'], record['id'])
        self.assertNotIn('trace', public)

    def test_site_delay_is_only_applied_to_contacted_remote_nodes_and_reused_in_comparison(self):
        self.ingest(jpeg(), dataset='Local')
        record = self.ingest(jpeg(), dataset='Remote')['record']
        detail = self.call('GET', f'/api/images/{record["id"]}')
        self.app.coordinator.nodes.site_delay_ms = (40, 70)
        body = {'vector': detail['embedding'], 'dataset': 'Remote', 'compare': True}
        target = 'vector_db.network.node_client'
        with patch(f'{target}.randint', side_effect=(40, 70)) as sample, patch(f'{target}.sleep') as wait:
            result = self.call('POST', '/api/search', body)

        trace = result['trace']
        self.assertEqual(trace['targeted_sites'], [2])
        self.assertEqual(trace['nodes'][0]['simulated_delay_ms'], 40)
        self.assertEqual([plan['cross_site_requests'] for plan in trace['comparison']], [2, 1, 1])
        self.assertTrue(all(plan['same_results'] for plan in trace['comparison']))
        self.assertEqual(sample.call_count, 2)
        self.assertCountEqual([args.args[0] for args in wait.call_args_list], [0.04, 0.04, 0.07, 0.04])

    def test_management_schema_reads_the_selected_nodes_sqlite_metadata(self):
        path = '/api/nodes/2/schema'
        with self.assertRaises(Problem) as denied:
            request(self.app, 'GET', path)
        self.assertEqual(denied.exception.status, 403)
        with self.assertRaises(Problem) as internal_denied:
            request(self.nodes['http://node-2'], 'GET', '/internal/schema')
        self.assertEqual(internal_denied.exception.status, 403)

        with database(self.root / 'node-2.sqlite') as db:
            db.execute('CREATE INDEX test_filename ON images(filename COLLATE NOCASE DESC)')
            page_size = db.execute('PRAGMA page_size').fetchone()[0]
        schema = self.call('GET', path)
        self.assertEqual((schema['node'], schema['database']), (2, 'node-2.sqlite'))
        self.assertEqual((schema['schema_version'], schema['journal_mode'], schema['page_size']), (4, 'wal', page_size))
        relations = {table['name']: table for table in schema['tables']}
        self.assertEqual(len(relations), 11)
        fields = {column['name']: column for column in relations['image_embeddings']['columns']}
        self.assertEqual([fields['image_id']['pk'], fields['model']['pk'], fields['vector']['type']], [1, 2, 'BLOB'])
        self.assertEqual(relations['image_embeddings']['foreign_keys'][0]['on_delete'], 'CASCADE')
        index = next(index for index in relations['images']['indexes'] if index['name'] == 'test_filename')
        self.assertEqual(index['keys'], [{'name': 'filename', 'descending': 1, 'collation': 'NOCASE'}])
        node_one = self.call('GET', '/api/nodes/1/schema')
        self.assertFalse(any(index['name'] == 'test_filename' for table in node_one['tables'] for index in table['indexes']))

        self.expect_status(404, 'GET', '/api/nodes/4/schema')
        self.nodes.pop('http://node-2')
        self.expect_status(503, 'GET', path)

    def test_admin_can_page_through_actual_node_rows(self):
        path = '/api/nodes/1/rows?table=images&limit=1'
        with self.assertRaises(Problem) as denied:
            request(self.app, 'GET', path)
        self.assertEqual(denied.exception.status, 403)

        raw = jpeg()
        photos = sorted(self.ingest(raw)['record']['id'] for _ in range(3))
        other = self.ingest(raw, dataset='Other')['record']
        for offset, image_id in enumerate(photos):
            page = self.call('GET', f'{path}&offset={offset}')
            self.assertEqual((page['offset'], page['total'], page['limit']), (offset, 3, 1))
            self.assertEqual(page['rows'][0][page['columns'].index('id')], image_id)
        self.assertEqual(self.call('GET', f'{path}&offset=20')['offset'], 2)
        node_two = self.call('GET', '/api/nodes/2/rows?table=images')
        self.assertEqual(node_two['total'], 1)
        self.assertEqual(node_two['rows'][0][node_two['columns'].index('id')], other['id'])
        empty = self.call('GET', '/api/nodes/3/rows?table=images')
        self.assertEqual((empty['total'], empty['rows']), (0, []))
        self.assertIn('id', empty['columns'])

        file_page = self.call('GET', '/api/nodes/1/rows?table=image_files&limit=1')
        file_row = dict(zip(file_page['columns'], file_page['rows'][0]))
        self.assertEqual(file_row['content'], {'bytes': len(raw)})
        self.assertGreater(file_row['thumbnail']['bytes'], 0)
        vector_page = self.call('GET', '/api/nodes/1/rows?table=image_embeddings')
        model_index = vector_page['columns'].index('model')
        row = next(row for row in vector_page['rows'] if row[model_index] == MODEL)
        embedding = dict(zip(vector_page['columns'], row))
        detail = self.call('GET', f'/api/images/{embedding["image_id"]}')
        self.assertEqual(embedding['vector'],
                         {'bytes': 4 * detail['dimension'], 'sample': detail['embedding'][:6]})

        self.expect_status(400, 'GET', '/api/nodes/1/rows?table=images&limit=51')
        self.expect_status(400, 'GET', '/api/nodes/1/rows?table=images&offset=-1')
        self.expect_status(404, 'GET', '/api/nodes/1/rows?table=sqlite_schema')
        self.expect_status(404, 'GET', '/api/nodes/1/rows?' + urlencode({'table': 'images" JOIN image_files'}))
        self.expect_status(404, 'GET', '/api/nodes/4/rows?table=images')
        self.nodes.pop('http://node-1')
        self.expect_status(503, 'GET', path)

    def test_admin_can_read_coordinator_schema_and_rows(self):
        row = self.ingest(jpeg())['record']
        path = '/api/catalog/rows?table=fragments'
        with self.assertRaises(Problem) as denied:
            request(self.app, 'GET', path)
        self.assertEqual(denied.exception.status, 403)
        schema = self.call('GET', '/api/catalog/schema')
        self.assertEqual(schema['database'], 'catalog.sqlite')
        self.assertIn('fragments', {table['name'] for table in schema['tables']})
        page = self.call('GET', path)
        self.assertEqual(page['total'], 1)
        fragment = dict(zip(page['columns'], page['rows'][0]))
        self.assertEqual((fragment['id'], fragment['node_id']), (row['shard'], row['node']))

    def ingest(self, raw, dataset='Photos', token=None, capture=None, partitions=1):
        file = {'filename': ' photo.jpg ', 'image': base64.b64encode(raw).decode()}
        if token is not None:
            file['request_id'] = token
        if capture is not None:
            file['capture'] = capture
        return self.call('POST', '/api/images/import',
                         {'dataset': dataset, 'category': 'camera', 'partitions': partitions, 'files': [file]})['results'][0]

    def expect_status(self, status, method, path, body=None):
        with self.assertRaises(Problem) as caught:
            self.call(method, path, body)
        self.assertEqual(caught.exception.status, status)

    def test_user_view_is_read_only_and_projects_record_fields(self):
        row = self.ingest(jpeg())['record']
        path = f"/api/images/{row['id']}"
        self.assertEqual(request(self.app, 'GET', '/api/session'), {'role': 'user'})
        options = request(self.app, 'GET', '/api/library')
        self.assertEqual(options['datasets'], ['Photos'])
        self.assertNotIn('nodes', options)

        listing = request(self.app, 'GET', '/api/images?dataset=Photos')
        detail = request(self.app, 'GET', path)
        results = request(self.app, 'POST', '/api/search', {'vector': detail['embedding'], 'serial': True})
        for reply in (listing, results):
            self.assertNotIn('trace', reply)
            self.assertEqual(reply['records'][0]['id'], row['id'])
            self.assertNotIn('node', reply['records'][0])
        self.assertTrue(detail['capture']['camera_model'])
        self.assertTrue({'node', 'shard', 'database', 'sha256', 'revision', 'history'}.isdisjoint(detail))
        self.assertAlmostEqual(results['records'][0]['score'], 1.0, places=6)
        self.assertTrue(request(self.app, 'GET', path + '/thumbnail', raw=True)[0])

        for method, endpoint in (('GET', '/api/nodes'), ('POST', '/api/images/import'), ('POST', '/api/demo'),
                                  ('POST', '/api/demo/photos'), ('PATCH', path), ('DELETE', path)):
            with self.subTest(method=method, endpoint=endpoint), self.assertRaises(Problem) as caught:
                request(self.app, method, endpoint, headers={'Cookie': 'vector_db_admin_8760=admin'})
            self.assertEqual(caught.exception.status, 403)
        with self.assertRaises(Problem) as caught:
            request(next(iter(self.nodes.values())), 'GET', '/internal/stats')
        self.assertEqual(caught.exception.status, 403)

    def test_admin_session_allows_management_and_is_revoked_on_logout(self):
        row = self.ingest(jpeg())['record']
        path = f"/api/images/{row['id']}"
        with self.assertRaises(Problem) as caught:
            request(self.app, 'POST', '/api/session', {'password': 'wrong'})
        self.assertEqual(caught.exception.status, 401)

        response_headers = {}
        login = request(self.app, 'POST', '/api/session', {'password': '测试管理员'},
                        headers={'Origin': 'http://localhost'}, response_headers=response_headers)
        self.assertEqual(login, {'role': 'admin'})
        cookie = response_headers['Set-Cookie']
        self.assertIn('HttpOnly', cookie)
        self.assertIn('SameSite=Strict', cookie)
        headers = {'Cookie': cookie.split(';', 1)[0]}
        self.assertEqual(request(self.app, 'GET', '/api/session', headers=headers)['role'], 'admin')
        self.assertEqual(len(request(self.app, 'GET', '/api/nodes', headers=headers)['nodes']), 3)
        self.assertEqual(request(self.app, 'GET', '/api/nodes/3/schema', headers=headers)['node'], 3)
        detail = request(self.app, 'GET', path, headers=headers)
        self.assertEqual(len(detail['history']), 1)
        self.assertEqual(detail['node'], row['node'])
        with self.assertRaises(Problem) as caught:
            request(self.app, 'PATCH', path, {'category': 'cross-origin'},
                    headers={**headers, 'Origin': 'http://localhost:8123'})
        self.assertEqual(caught.exception.status, 403)
        request(self.app, 'PATCH', path, {'category': '更新'}, headers=headers)
        request(self.app, 'DELETE', '/api/session', headers=headers, response_headers=response_headers)
        self.assertIn('Max-Age=0', response_headers['Set-Cookie'])
        self.assertEqual(request(self.app, 'GET', '/api/session', headers=headers)['role'], 'user')
        with self.assertRaises(Problem) as caught:
            request(self.app, 'DELETE', path, headers=headers)
        self.assertEqual(caught.exception.status, 403)

    def test_import_detail_thumbnail_and_deduplicated_equipment(self):
        raw = jpeg()
        token = '12345678-1234-5678-9012-123456789abc'
        row = self.ingest(raw, token=token)['record']
        self.assertFalse(self.ingest(raw, token=token)['inserted'])
        self.ingest(raw)
        info = self.call('GET', f'/api/images/{row["id"]}')
        self.assertEqual((info['width'], info['height'], info['sha256']), (640, 420, sha256(raw).hexdigest()))
        capture = info['capture']
        self.assertEqual(capture['source'], 'exif')
        self.assertEqual(capture['captured_at'], DATE + 'T12:30:04.123456')
        self.assertEqual((capture['camera_make'], capture['camera_model'], capture['lens_make'], capture['lens_model']),
                         ('Sony', 'A7 IV', 'Sigma', '35 mm Art'))
        self.assertEqual((capture['timezone_offset'], capture['iso'], capture['f_number'], capture['focal_length_mm']),
                         ('+08:00', 200, 2.8, 35.0))
        self.assertAlmostEqual(capture['exposure_seconds'], 1 / 125)
        self.assertAlmostEqual(capture['exposure_bias_ev'], -1 / 3)
        thumbnail, mime = self.call('GET', row['thumbnail_path'], raw=True)
        self.assertEqual(mime, 'image/jpeg')
        with Image.open(BytesIO(thumbnail)) as image:
            self.assertEqual(image.width, 384)
            self.assertFalse(image.getexif())
        self.assertEqual(self.call('GET', row['path'], raw=True), (raw, 'image/jpeg'))
        with database(self.root / f'node-{row["node"]}.sqlite') as db:
            self.assertEqual(db.execute('SELECT count(*) FROM cameras').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM lenses').fetchone()[0], 1)

    def test_filters_before_scoring_and_after_dataset_change(self):
        raw = jpeg()
        first = self.ingest(raw)['record']
        self.ingest(jpeg('a7 iv'), capture={'captured_at': DATE + 'T23:59:59'})
        self.ingest(jpeg('Other'))
        self.ingest(jpeg(with_exif=False))
        self.ingest(raw, dataset='Other', partitions=3)
        params = '?camera_model=A7+IV&captured_from=' + DATE + '&captured_to=' + DATE + '&dataset=Photos&limit=1'
        result = self.call('GET', '/api/images' + params)
        self.assertEqual(len(result['records']), 1)
        self.assertEqual(len(result['trace']['targeted_nodes']), 1)
        following = self.call('GET', '/api/images' + params + '&after=' + result['next'])
        self.assertEqual(len(following['records']), 1)
        self.assertIsNone(following['next'])
        query = {'image': base64.b64encode(raw).decode(), 'camera_model': 'A7 IV', 'captured_to': DATE,
                 'dataset': 'Photos', 'k': 5}
        results = self.call('POST', '/api/search', query)
        self.assertEqual(results['trace']['scored'], 2)
        self.assertEqual(results['trace']['targeted_nodes'], [first['node']])
        self.assertEqual(len(results['records']), 2)
        full_query = {k: v for k, v in query.items() if k != 'dataset'}
        full = self.call('POST', '/api/search', full_query)
        serial = self.call('POST', '/api/search', {**full_query, 'serial': True})
        self.assertEqual(full['trace']['targeted_nodes'], [1, 2, 3])
        self.assertEqual(full['records'], serial['records'])
        path = f'/api/images/{first["id"]}'
        self.call('PATCH', path, {'dataset': 'Moved', 'expected_revision': 1})
        moved = self.call('POST', '/api/search', dict(query, dataset='Moved'))
        self.assertEqual([row['id'] for row in moved['records']], [first['id']])
        self.expect_status(400, 'GET', '/api/images?captured_from=2024-06-16&captured_to=' + DATE)

    def test_refuses_all_requests_to_swapped_nodes_and_pins_storage_identity(self):
        raw = jpeg()
        row = self.ingest(raw)['record']
        client = self.app.coordinator.nodes
        addresses = client._addresses
        addresses[1], addresses[2] = addresses[2], addresses[1]
        status = self.call('GET', '/api/nodes')['nodes']
        self.assertEqual([node['online'] for node in status], [False, False, True])
        path = f'/api/images/{row["id"]}'
        self.expect_status(503, 'GET', path)
        self.expect_status(503, 'GET', path + '/content')
        self.expect_status(503, 'GET', '/api/images?dataset=Photos')
        self.assertEqual(self.ingest(raw)['status'], 503)
        with database(self.root / 'node-2.sqlite') as db:
            self.assertEqual(db.execute('SELECT count(*) FROM images').fetchone()[0], 0)
        with self.assertRaisesRegex(ValueError, '身份'):
            Storage(self.root / 'node-1.sqlite', 2)

    def test_dataset_edit_and_delete_prune_empty_routes(self):
        first = self.ingest(jpeg())['record']
        path = f'/api/images/{first["id"]}'
        moved = self.call('PATCH', path, {'dataset': 'Moved', 'expected_revision': 1})
        self.assertEqual((moved['id'], moved['shard']), (first['id'], first['shard']))
        self.expect_status(409, 'PATCH', path, {'dataset': 'FailedEdit', 'expected_revision': 1})
        routes = self.call('GET', '/api/nodes')['datasets']
        self.assertEqual(routes['Photos'], {'write_shards': [first['shard']], 'query_shards': []})
        self.assertEqual(routes['Moved'], {'write_shards': [], 'query_shards': [first['shard']]})
        self.assertNotIn('FailedEdit', routes)
        self.call('DELETE', path)
        self.assertNotIn('Moved', self.call('GET', '/api/nodes')['datasets'])

    def test_uncertain_write_keeps_routes_until_offline_repair(self):
        row = self.ingest(jpeg())['record']
        client = self.app.coordinator.nodes
        update = client.update

        def commit_without_response(*args):
            update(*args)
            raise Problem(503, '模拟响应超时')

        path = f'/api/images/{row["id"]}'
        with patch.object(client, 'update', side_effect=commit_without_response):
            self.expect_status(503, 'PATCH', path, {'dataset': 'Moved'})
        self.assertEqual(self.call('GET', '/api/images?dataset=Moved')['total'], 1)
        self.expect_status(409, 'PATCH', path, {'dataset': 'FailedEdit', 'expected_revision': 1})
        catalog_path = self.root / 'catalog.sqlite'
        paths = {node: self.root / f'node-{node}.sqlite' for node in range(1, 4)}
        result = inspect_routes(catalog_path, paths)
        self.assertEqual(result['empty'], [('FailedEdit', row['shard']), ('Photos', row['shard'])])
        self.assertEqual(result['dirty'], {row['shard']})
        self.assertEqual(result['missing'], [])
        args = SimpleNamespace(data_dir=self.root, apply=True, command='gc-routes')
        with service_lock(paths[1]), self.assertRaisesRegex(ValueError, '正在运行'):
            check_local_routes(args)
        with patch('builtins.print'):
            check_local_routes(args)
        result = inspect_routes(catalog_path, paths)
        self.assertFalse(result['empty'] or result['dirty'] or result['missing'])
        self.assertEqual(self.call('GET', '/api/images?dataset=Moved')['total'], 1)

    def test_hybrid_expansion_preserves_old_and_new_import_assignments(self):
        raw = jpeg()
        first_token = str(UUID(int=1))
        first = self.ingest(raw, token=first_token)['record']
        # Recreate the v3 layout without the fields introduced by migration.
        catalog_path = self.root / 'catalog.sqlite'
        with database(catalog_path) as db:
            db.execute('DROP TABLE import_assignments')
            db.execute('ALTER TABLE dataset_shards DROP COLUMN legacy_write')
            db.execute('ALTER TABLE fragments DROP COLUMN route_dirty')
            db.execute('ALTER TABLE database_nodes DROP COLUMN site')
            db.execute('PRAGMA user_version=3')
        self.app.coordinator.catalog = Catalog(catalog_path, 'hybrid', 3, sites=(1, 2, 2))
        self.assertTrue(catalog_path.with_name('catalog.before-v4.sqlite').exists())
        self.assertEqual(Catalog(catalog_path, 'hybrid', 3).sites(), (1, 2, 2))

        def slots(token, count):
            key = record_key('Photos', UUID(token))
            return int.from_bytes(sha256(key.encode('ascii')).digest()[:8], 'big') % count

        self.assertNotEqual(slots(first_token, 5), 0)
        retry = self.ingest(raw, token=first_token, partitions=5)
        self.assertFalse(retry['inserted'])
        self.assertEqual(retry['record']['id'], first['id'])
        routes = self.call('GET', '/api/nodes')['datasets']['Photos']
        self.assertEqual(len(routes['write_shards']), 5)
        self.assertEqual(routes['query_shards'], [first['shard']])
        new_token = next(str(UUID(int=index)) for index in range(2, 50)
                         if slots(str(UUID(int=index)), 5) and slots(str(UUID(int=index)), 6) != slots(str(UUID(int=index)), 5))
        second = self.ingest(raw, token=new_token)['record']
        self.assertNotEqual(second['shard'], first['shard'])
        retry = self.ingest(raw, token=new_token, partitions=6)
        self.assertFalse(retry['inserted'])
        self.assertEqual(retry['record']['id'], second['id'])
        self.assertEqual(self.call('GET', '/api/images?dataset=Photos')['total'], 2)
        fragments = [part for node in self.call('GET', '/api/nodes')['nodes'] for part in node['fragments']]
        self.assertEqual({part['shard']: part['records'] for part in fragments},
                         {first['shard']: 1, second['shard']: 1})

    def test_new_dataset_prefers_less_occupied_online_node(self):
        raw = jpeg()
        first = self.ingest(raw)['record']
        del self.nodes['http://node-3']
        with database(self.root / 'catalog.sqlite') as db:
            db.execute('INSERT INTO fragments(node_id) VALUES (2), (2), (2)')
        second = self.ingest(raw, dataset='Second')['record']
        self.assertEqual((first['node'], second['node']), (1, 2))
        third = self.ingest(raw, dataset='Third')['record']
        self.assertEqual(third['node'], 1)  # Equal live load breaks ties by allocated shards.

    def test_tags_and_revision_history_across_catalog_and_storage(self):
        raw = base64.b64encode(jpeg()).decode()
        first = self.call('POST', '/api/images/import', {'dataset': 'Archive', 'category': '户外',
            'tags': ['水边', '远景', '远景'], 'files': [{'filename': 'one.jpg', 'image': raw}]})['results'][0]['record']
        second = self.call('POST', '/api/images/import', {'dataset': 'Archive', 'category': '户外',
            'tags': ['水边'], 'files': [{'filename': 'two.jpg', 'image': raw}]})['results'][0]['record']
        self.assertEqual(set(first['tags']), {'水边', '远景'})
        found = self.call('GET', '/api/images?' + urlencode({'tags': '水边，远景', 'dataset': 'Archive'}))
        self.assertEqual([row['id'] for row in found['records']], [first['id']])
        search = self.call('POST', '/api/search', {'image': raw, 'tags': ['水边', '远景']})
        self.assertEqual(search['trace']['scored'], 1)
        self.assertEqual(search['records'][0]['id'], first['id'])
        path = f'/api/images/{first["id"]}'
        self.call('PATCH', path, {'dataset': 'Moved', 'tags': [], 'expected_revision': 1})
        self.expect_status(409, 'PATCH', path, {'tags': ['过期版本'], 'expected_revision': 1})
        self.expect_status(400, 'PATCH', path, {'tags': ['a,b'], 'expected_revision': 2})
        detail = self.call('GET', path)
        self.assertEqual(detail['tags'], [])
        self.assertEqual([row['revision'] for row in detail['history']], [2, 1])
        self.assertEqual(detail['history'][0]['changed_fields'], ['dataset', 'tags'])
        self.assertEqual(set(detail['history'][1]['snapshot']['tags']), {'水边', '远景'})
        inventory = self.call('GET', '/api/nodes')['datasets']
        self.assertEqual(inventory['Archive']['write_shards'], [first['shard']])
        self.assertEqual(inventory['Moved'], {'write_shards': [], 'query_shards': [first['shard']]})
        self.call('DELETE', path + '?expected_revision=2')
        with database(self.root / f'node-{second["node"]}.sqlite') as db:
            self.assertEqual(db.execute('SELECT count(*) FROM categories').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM image_revisions WHERE image_id=?', (first['id'],)).fetchone()[0], 0)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('UPDATE images SET category_id=-1 WHERE id=?', (second['id'],))

    def test_combined_metadata_filters_and_totals(self):
        raw = jpeg()
        target = self.ingest(raw)['record']
        self.ingest(raw, dataset='Other')
        self.ingest(raw, capture={'iso': 800})
        self.ingest(jpeg(with_exif=False))
        filters = {'dataset': 'Photos', 'name_contains': 'PHOTO', 'camera_make': 'sony',
                   'lens_model': '35 mm art', 'iso_min': 200, 'iso_max': 200,
                   'f_number_max': 3, 'focal_length_mm_min': 35, 'exposure_seconds_max': 0.01,
                   'exposure_bias_ev_min': -1, 'capture_source': 'exif', 'mime': 'image/jpeg',
                   'orientation': 'landscape'}
        listed = self.call('GET', '/api/images?' + urlencode(filters))
        self.assertEqual(listed['total'], 1)
        self.assertEqual([row['id'] for row in listed['records']], [target['id']])
        result = self.call('POST', '/api/search', {**filters, 'image': base64.b64encode(raw).decode()})
        self.assertEqual(result['trace']['scored'], 1)
        self.assertEqual(len(result['trace']['targeted_nodes']), 1)
        self.assertEqual([row['id'] for row in result['records']], [target['id']])
        page = self.call('GET', '/api/images?limit=1')
        second = self.call('GET', '/api/images?limit=1&after=' + page['next'])
        self.assertEqual((page['total'], second['total']), (4, 4))
        self.assertEqual(self.call('GET', '/api/images?name_contains=%25')['total'], 0)
        self.assertEqual(self.call('GET', '/api/images?orientation=portrait')['total'], 0)
        self.expect_status(400, 'GET', '/api/images?iso_min=800&iso_max=200')
        self.expect_status(400, 'GET', '/api/images?capture_source=unknown')

    def test_demo_photo_credit_matches_original_content(self):
        manifest = photo_manifest()
        photo = manifest['categories'][0]['references'][0]
        row = self.ingest((PHOTO_DIR / photo['filename']).read_bytes(), dataset=manifest['dataset'],
                          token=str(photo_token(photo)))['record']
        path = '/api/images/' + row['id']
        detail = self.call('GET', path)
        self.assertEqual(detail['example']['source'], photo['source'])
        self.assertEqual(detail['example']['license'], photo['license'])
        self.call('PATCH', path, {'image': base64.b64encode(jpeg()).decode()})
        self.assertNotIn('example', self.call('GET', path))

    def test_metadata_update_revision_replacement_and_delete(self):
        row = self.ingest(jpeg())['record']
        image_id = row['id']
        path = f'/api/images/{image_id}'
        bad = {'capture': {'iso': -1}, 'expected_revision': 1}
        self.expect_status(400, 'PATCH', path, bad)
        bad = {'capture': {'captured_at': '2024-02-31T12:00'}, 'expected_revision': 1}
        self.expect_status(400, 'PATCH', path, bad)
        updated = self.call('PATCH', path, {'capture': {'captured_at': None, 'iso': 400}, 'expected_revision': 1})
        self.assertIsNone(updated['capture']['timezone_offset'])
        self.assertEqual(updated['capture']['source'], 'manual')
        self.assertEqual(updated['capture']['iso'], 400)
        self.expect_status(409, 'PATCH', path, {'category': 'stale', 'expected_revision': 1})
        self.expect_status(409, 'DELETE', path + '?expected_revision=1')
        replacement = base64.b64encode(jpeg(with_exif=False)).decode()
        self.expect_status(400, 'PATCH', path, {'image': replacement, 'capture': {'timezone_offset': '+08:00'}})
        self.assertEqual(self.call('GET', path)['sha256'], row['sha256'])
        self.assertEqual(self.call('GET', path)['revision'], 2)
        refreshed = self.call('PATCH', path, {'image': replacement, 'expected_revision': 2})
        self.assertEqual(refreshed['capture']['source'], 'none')
        self.assertIsNone(refreshed['capture']['iso'])
        manual_vector = [1] + [0] * (DIMENSION - 1)
        self.call('PATCH', path, {'vector': manual_vector, 'expected_revision': 3})
        record = self.call('GET', path)
        self.assertEqual(record['embedding_source'], 'manual')
        self.assertEqual(record['embedding'], manual_vector)
        with database(self.root / f'node-{row["node"]}.sqlite') as db:
            self.assertEqual(db.execute('PRAGMA foreign_keys').fetchone()[0], 1)
        self.call('DELETE', path + '?expected_revision=4')
        self.expect_status(404, 'GET', path)
        self.expect_status(404, 'GET', row['path'])
        with database(self.root / f'node-{row["node"]}.sqlite') as db:
            for table in ('images', 'image_files', 'image_capture', 'image_embeddings'):
                self.assertEqual(db.execute(f'SELECT count(*) FROM {table}').fetchone()[0], 0)

    def test_resnet_ingest_and_query_keeps_models_separate(self):
        raw = jpeg()
        query = {'image': base64.b64encode(raw).decode(), 'model': RESNET_MODEL}
        self.expect_status(503, 'POST', '/api/search', query)
        self.app.coordinator.resnet_enabled = True
        with patch('vector_db.images.features.extract_resnet', return_value=np.arange(1, 513)) as encoder:
            record = self.ingest(raw)['record']
            result = self.call('POST', '/api/search', query)
            self.assertEqual(result['dimension'], 512)
            self.assertEqual([row['id'] for row in result['records']], [record['id']])
            self.assertTrue(all(call.args[0].size == (640, 420) for call in encoder.call_args_list))
        detail = self.call('GET', f'/api/images/{record["id"]}?model={RESNET_MODEL}')
        self.assertAlmostEqual(np.linalg.norm(detail['embedding']), 1, places=6)
        by_vector = self.call('POST', '/api/search', {'vector': detail['embedding']})
        self.assertEqual(by_vector['model'], RESNET_MODEL)
        self.assertEqual(by_vector['records'][0]['id'], record['id'])
        status = self.call('GET', '/api/nodes')
        self.assertEqual(status['models'][RESNET_MODEL], 512)

    def test_resnet_backfill_preserves_classic_vectors_and_revision(self):
        record = self.ingest(jpeg())['record']
        path = f'/api/images/{record["id"]}'
        classic_before = self.call('GET', path)
        db_path = self.root / f'node-{record["node"]}.sqlite'
        with patch('vector_db.images.features.extract_resnet', return_value=np.arange(1, 513)) as encoder:
            self.assertEqual(backfill_resnet(db_path), (1, 0))
            self.assertEqual(backfill_resnet(db_path), (0, 0))
            encoder.assert_called_once()
        classic_after = self.call('GET', path)
        self.assertEqual(classic_before, classic_after)
        learned = self.call('GET', path + f'?model={RESNET_MODEL}')
        self.assertEqual(len(learned['embedding']), 512)
        self.assertEqual(learned['embedding_source'], 'extracted')

    def test_model_queries_do_not_mix_versions(self):
        raw = jpeg()
        record = self.ingest(raw)['record']
        path = f'/api/images/{record["id"]}'
        default = self.call('GET', path)
        legacy = self.call('GET', f'{path}?model={LEGACY_MODEL}')
        self.assertEqual((default['model'], legacy['model']), (MODEL, LEGACY_MODEL))
        self.assertEqual(len(default['embedding']), DIMENSION)
        self.assertEqual(len(legacy['embedding']), MODEL_DIMENSIONS[LEGACY_MODEL])
        old_query = self.call('POST', '/api/search', {'vector': legacy['embedding']})
        self.assertEqual(old_query['model'], LEGACY_MODEL)
        self.assertEqual(old_query['records'][0]['id'], record['id'])
        self.expect_status(400, 'POST', '/api/search', {'model': MODEL, 'vector': legacy['embedding']})
        old_manual = [1] + [0] * (MODEL_DIMENSIONS[LEGACY_MODEL] - 1)
        self.call('PATCH', path, {'vector': old_manual})
        self.assertEqual(self.call('GET', f'{path}?model={LEGACY_MODEL}')['embedding'], old_manual)
        self.assertEqual(self.call('GET', path)['embedding'], default['embedding'])

    def test_cross_shard_top_k_and_cursor_order(self):
        raw = jpeg()
        rows = [self.ingest(raw, dataset=dataset, token=f'00000000-0000-0000-0000-{number:012d}')['record']
                for dataset in ('First', 'Second', 'Third') for number in range(1, 4)]
        self.assertEqual({row['node'] for row in rows}, {1, 2, 3})

        query = {'image': base64.b64encode(raw).decode(), 'k': 2}
        expected = sorted(rows, key=lambda row: row['id'].split('-', 1)[1])[:2]
        for serial in (False, True):
            result = self.call('POST', '/api/search', {**query, 'serial': serial})
            self.assertEqual([row['id'] for row in result['records']], [row['id'] for row in expected])
            self.assertEqual(result['trace']['scored'], 9)
            self.assertEqual(result['trace']['sent_candidates'], 6)

        paged_ids = []
        path = '/api/images?limit=4'
        for _ in range(3):
            page = self.call('GET', path)
            paged_ids.extend(row['id'] for row in page['records'])
            if page['next'] is None:
                break
            path = f'/api/images?limit=4&after={page["next"]}'
        self.assertIsNone(page['next'])
        self.assertEqual(paged_ids, sorted(row['id'] for row in rows))

    def test_offline_node_only_fails_queries_targeting_it(self):
        raw = jpeg()
        row = self.ingest(raw)['record']
        del self.nodes['http://node-3']

        status = self.call('GET', '/api/nodes')['nodes']
        self.assertEqual([node['online'] for node in status], [True, True, False])
        self.assertIn('节点 3', status[2]['error'])

        query = {'image': base64.b64encode(raw).decode()}
        result = self.call('POST', '/api/search', {**query, 'dataset': 'Photos'})
        self.assertEqual(result['trace']['targeted_nodes'], [row['node']])
        self.assertEqual([record['id'] for record in result['records']], [row['id']])
        empty = self.call('POST', '/api/search', {**query, 'dataset': 'Absent'})
        self.assertEqual(empty['trace']['targeted_nodes'], [])
        self.assertEqual(empty['records'], [])
        self.expect_status(503, 'POST', '/api/search', query)

    def test_status_reports_node_counts_and_storage_location(self):
        first = self.ingest(jpeg())['record']
        self.ingest(jpeg('Other'), dataset='Other')

        status = self.call('GET', '/api/nodes')
        self.assertEqual([node['records'] for node in status['nodes']], [1, 1, 0])
        self.assertRegex(first['database'], r'^node-\d\.sqlite$')
        self.assertEqual(self.call('GET', f'/api/images/{first["id"]}')['database'], first['database'])

    def test_vector_search_respects_capture_filters(self):
        target = self.ingest(jpeg())['record']
        self.ingest(jpeg('Other'))
        embedding = self.call('GET', f'/api/images/{target["id"]}')['embedding']

        result = self.call('POST', '/api/search', {'vector': embedding, 'model': MODEL, 'k': 3,
                                                   'dataset': 'Photos', 'camera_model': 'A7 IV'})
        self.assertEqual([record['id'] for record in result['records']], [target['id']])
        self.assertEqual(result['trace']['targeted_nodes'], [target['node']])
        self.expect_status(400, 'POST', '/api/search', {'vector': [0.1, 0.2, 0.3], 'model': MODEL})

    def test_serves_javascript_modules(self):
        data, mime = self.call('GET', '/js/dom.js', raw=True)
        self.assertIn('text/javascript', mime)
        self.assertIn(b'export', data)
        self.expect_status(404, 'GET', '/js/missing.js')
