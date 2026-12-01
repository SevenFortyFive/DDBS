"""Coordinator operations: validate requests, route writes, merge query results.

The coordinator owns no image data. It extracts features, asks
:class:`~vector_db.cluster.catalog.Catalog` which storage node and shard should hold a
record, forwards the write, and fans queries out to the nodes selected by the
catalog. Search results from all targeted nodes are merged here by the single
ranking rule in :mod:`vector_db.ranking`.
"""

from datetime import UTC, datetime
from math import isclose
from threading import Lock
from time import perf_counter
from uuid import UUID, uuid4

from ..errors import Problem
from ..images.capture import validate_capture
from ..images.demo import DATASETS, dataset_files, example_info, photo_files, photo_manifest, record_key
from ..images.features import (
    CLASSIC_DIMENSIONS, DIMENSION, IMAGE_LIMIT, MODEL, MODEL_DIMENSIONS, RESNET_MODEL, decode_base64, describe,
    normalize, resolve_model,
)
from ..ranking import ranking_key
from ..storage.schema import describe_schema, read_table_rows
from .catalog import MAX_PARTITIONS
from .validation import IMAGE_ID, filters_of, filename, integer, label, prepare_image, projection_of, revision, tag_list


def now() -> str:
    """Return the timestamp stored on every record mutation."""
    return datetime.now(UTC).isoformat(timespec='seconds')


def image_id_for(shard, key):
    return f's{shard:02}-{key}'


class Coordinator:
    """Prepare image operations, resolve shard placement, and combine query results."""

    def __init__(self, catalog, nodes, *, resnet_enabled=False):
        self.catalog = catalog
        self.nodes = nodes
        self.resnet_enabled = resnet_enabled
        self._shard_locks = tuple(Lock() for _ in range(64))

    # -- shared helpers -----------------------------------------------------

    def _query(self, operation, body, *, projection, serial=False, plan=None, delays=None):
        """Apply the same shard routing and result projection to browse and search."""
        start = perf_counter()
        if plan is None:
            plan = self.catalog.query_plan(body.get('dataset'))
        replies, trace = self.nodes.query(operation, plan, {**body, 'projection': projection},
                                          serial=serial, delays=delays)
        fragments = None if None in plan.values() else sum(map(len, plan.values()))
        trace.update(strategy=self.catalog.strategy, projection=projection,
                     selected_fragments=fragments, global_merge=len(plan) > 1)
        return replies, trace, start

    def _location(self, image_id):
        """Map a validated image identifier to its logical shard and storage node."""
        match = IMAGE_ID.fullmatch(image_id)
        if match is None:
            raise Problem(404, '未找到图片记录')
        shard = int(match[1])
        return shard, self.catalog.locate(shard)

    @staticmethod
    def _request_token(item):
        """Read the optional idempotency token that makes a retried import safe."""
        try:
            return UUID(item['request_id']) if 'request_id' in item else uuid4()
        except (ValueError, TypeError, AttributeError) as error:
            raise Problem(400, '请求编号必须是 UUID') from error

    # -- import -------------------------------------------------------------

    def _import_one(self, item, dataset, default_category, partitions, default_tags=()):
        """Validate one uploaded image, place it, and write it to one node."""
        if not isinstance(item, dict):
            raise Problem(400, '图片条目必须是对象')
        name = filename(item.get('filename'))
        category = label(item.get('category', default_category), '类别')
        token = self._request_token(item)
        capture = validate_capture(item['capture']) if 'capture' in item else {}
        tags = tag_list(item['tags']) if 'tags' in item else list(default_tags)
        image = prepare_image(item.get('image'), include_resnet=self.resnet_enabled)

        key = record_key(dataset, token)
        shard, node = self.catalog.place(dataset, key, partitions, load=self.nodes.allocation_load,
                                         exists=lambda node, shard: self.nodes.exists(node, image_id_for(shard, key)))
        payload = {
            'id': image_id_for(shard, key),
            'shard': shard,
            'filename': name,
            'category': category,
            'dataset': dataset,
            **image,
            'capture': capture,
            'tags': tags,
            'now': now(),
        }
        return self._mutate_shard(shard, node, dataset, lambda: self.nodes.add(node, payload), importing=True)

    def import_batch(self, body):
        """Import up to 20 images into one dataset, reporting per-file failures."""
        dataset = label(body.get('dataset'), '数据集')
        category = label(body.get('category', '未分类'), '类别')
        tags = tag_list(body.get('tags', []))
        partitions = integer(body.get('partitions', 1), '分片数', 1, MAX_PARTITIONS)
        files = body.get('files')
        if not isinstance(files, list) or not 1 <= len(files) <= 20:
            raise Problem(400, '每批须包含 1–20 张图片')

        results = []
        for index, item in enumerate(files):
            try:
                results.append({'index': index, **self._import_one(item, dataset, category, partitions, tags)})
            except Problem as error:
                results.append({'index': index, 'error': error.message, 'status': error.status})
        return {'results': results}

    def seed(self, photo_demo=False):
        """Import the bundled demo photos or the reproducible synthetic images."""
        if photo_demo:
            manifest = photo_manifest()
            datasets = [(manifest['dataset'], 3, photo_files(manifest))]
        else:
            datasets = [(name, partitions, dataset_files(name, count))
                        for name, partitions, count, _ in DATASETS]

        inserted, existing = 0, 0
        for dataset, partitions, files in datasets:
            partitions = min(partitions, self.catalog.node_count)
            for file in files:
                response = self._import_one(file, dataset, '未分类', partitions)
                inserted += int(response['inserted'])
                existing += int(not response['inserted'])
        return {'inserted': inserted, 'existing': existing}

    # -- read ---------------------------------------------------------------

    def browse(self, params):
        """Return one page of records and the total number of matching records."""
        page_size = integer(params.get('limit', 12), '每页记录数', 1, 100)
        after = params.get('after')
        if after and not IMAGE_ID.fullmatch(after):
            raise Problem(400, '分页游标无效')

        query = {**filters_of(params), 'after': after, 'limit': page_size + 1}
        replies, trace, start = self._query('list', query, projection=projection_of(params))
        rows = [row for reply in replies for row in reply['records']]
        if trace['global_merge']:
            rows.sort(key=lambda row: row['id'])
        page = rows[:page_size]
        trace['elapsed_ms'] = round((perf_counter() - start) * 1000, 2)
        return {
            'records': page,
            'total': sum(reply['total'] for reply in replies),
            'next': page[-1]['id'] if len(rows) > page_size else None,
            'trace': trace,
        }

    def detail(self, image_id, model=None):
        """Read one record with its embedding and optional demo-photo credit."""
        _, node = self._location(image_id)
        record = self.nodes.detail(node, image_id, resolve_model(model))
        example = example_info(image_id, record['sha256'])
        return {**record, 'example': example} if example else record

    def content(self, image_id, *, thumbnail=False):
        """Read the original bytes or the thumbnail stored on the owning node."""
        _, node = self._location(image_id)
        return self.nodes.content(node, image_id, thumbnail=thumbnail)

    def _model_options(self):
        return {
            'model': MODEL,
            'dimension': DIMENSION,
            'models': MODEL_DIMENSIONS if self.resnet_enabled else CLASSIC_DIMENSIONS,
            'resnet_enabled': self.resnet_enabled,
            'image_limit': IMAGE_LIMIT,
        }

    def library_options(self):
        """Return the datasets and models needed to browse and search the library."""
        return {'datasets': self.catalog.dataset_names(), **self._model_options()}

    def database_schema(self, node):
        if node is None:
            return describe_schema(self.catalog.path)
        return self.nodes.schema(node)

    def database_rows(self, node, name, limit, offset):
        if node is None:
            return read_table_rows(self.catalog.path, name, limit, offset)
        return self.nodes.table_rows(node, name, limit, offset)

    def status(self):
        """Describe the cluster: routes, feature models, node health, and counts."""
        return {
            **self.catalog.describe(),
            'nodes': self.nodes.status(),
            'coordinator_site': self.nodes.coordinator_site,
            'site_delay_ms': self.nodes.site_delay_ms,
            'max_partitions': MAX_PARTITIONS,
            **self._model_options(),
        }

    # -- search -------------------------------------------------------------

    def _query_vector(self, body):
        """Turn a query image or a submitted vector into one normalised vector."""
        has_image, has_vector = 'image' in body, 'vector' in body
        if has_image == has_vector:
            raise Problem(400, '请提供一张查询图片或一个查询向量')

        start = perf_counter()
        model = resolve_model(body.get('model'), body.get('vector'))
        if has_image:
            if model == RESNET_MODEL and not self.resnet_enabled:
                raise Problem(503, '此协调节点未启用 ResNet 图片提取，请用 --resnet 启动。')
            vector, _ = describe(decode_base64(body['image']), model=model)
        else:
            vector = normalize(body['vector'], model)
        prepare_ms = round((perf_counter() - start) * 1000, 2)
        return model, vector, prepare_ms

    def _run_search(self, query, plan, projection, *, serial, delays):
        replies, trace, start = self._query('search', query, projection=projection, serial=serial,
                                            plan=plan, delays=delays)
        merge_start = perf_counter()
        rows = [row for reply in replies for row in reply['records']]
        if trace['global_merge']:
            rows.sort(key=ranking_key)
        trace.update(
            merge_ms=round((perf_counter() - merge_start) * 1000, 3),
            elapsed_ms=round((perf_counter() - start) * 1000, 2),
            scored=sum(reply['scored'] for reply in replies),
            sent_candidates=len(rows),
        )
        return rows[:query['k']], trace

    @staticmethod
    def _compare_search(plan_name, rows, trace, expected):
        return {
            'plan': plan_name,
            'targeted_nodes': trace['targeted_nodes'],
            'targeted_sites': trace['targeted_sites'],
            'cross_site_requests': trace['cross_site_requests'],
            'elapsed_ms': trace['elapsed_ms'],
            'scored': trace['scored'],
            'response_bytes': trace['response_bytes'],
            'same_results': len(rows) == len(expected) and all(
                row['id'] == match['id'] and isclose(row['score'], match['score'], rel_tol=0, abs_tol=1e-6)
                for row, match in zip(rows, expected)),
        }

    def search(self, body):
        """Run a Top-K similarity query, optionally measuring two control plans on the same input."""
        k = integer(body.get('k', 8), 'Top-K', 1, 100)
        compare = body.get('compare') is True
        projection = projection_of(body, default='card' if compare else 'summary')
        if compare and projection != 'card':
            raise Problem(400, '优化对照使用 card 投影')
        model, vector, prepare_ms = self._query_vector(body)
        query = {**filters_of(body), 'k': k, 'model': model, 'vector': vector.tolist()}
        plan = self.catalog.query_plan(query.get('dataset'))
        broadcast = self.catalog.query_plan(None) if compare else None
        delays = self.nodes.sample_delays(broadcast) if compare else None
        serial = body.get('serial') is True
        rows, trace = self._run_search(query, plan, projection, serial=serial, delays=delays)
        trace['prepare_ms'] = prepare_ms
        if compare:
            broadcast_rows, broadcast_trace = self._run_search(
                query, broadcast, 'summary', serial=serial, delays=delays)
            horizontal_rows, horizontal_trace = self._run_search(query, plan, 'summary', serial=serial, delays=delays)
            trace['comparison'] = [
                self._compare_search('broadcast', broadcast_rows, broadcast_trace, rows),
                self._compare_search('horizontal', horizontal_rows, horizontal_trace, rows),
                self._compare_search('optimized', rows, trace, rows),
            ]
        return {'records': rows, 'k': k, 'model': model, 'dimension': vector.size, 'trace': trace}

    # -- write --------------------------------------------------------------

    def _mutate_shard(self, shard, node, dataset, write, *, importing=False):
        if self.catalog.strategy == 'hash':
            if dataset is not None and not importing:
                self.catalog.register_dataset(dataset)
            return write()

        # A timed-out RPC can still commit. Retain its coverage until offline reconciliation.
        with self._shard_locks[shard % len(self._shard_locks)]:
            clean = self.catalog.begin_write(shard, dataset)
            try:
                result = write()
            except Problem as error:
                if clean and error.status < 500:
                    self._refresh_coverage(shard, node)
                raise
            if clean:
                if importing and result['inserted']:
                    self.catalog.finish_write(shard)
                else:
                    self._refresh_coverage(shard, node)
            return result

    def _refresh_coverage(self, shard, node):
        try:
            occupied = self.nodes.occupied(node, shard)
        except Problem:
            return
        self.catalog.finish_write(shard, occupied)

    def update(self, image_id, body):
        """Apply a metadata, capture, file, or vector patch to one record."""
        shard, node = self._location(image_id)
        patch = {key: label(body[key], name)
                 for key, name in (('dataset', '数据集'), ('category', '类别')) if key in body}
        if 'filename' in body:
            patch['filename'] = filename(body['filename'])
        if 'capture' in body:
            patch['capture'] = validate_capture(body['capture'])
        if 'tags' in body:
            patch['tags'] = tag_list(body['tags'])
        if 'image' in body and 'vector' in body:
            raise Problem(400, '替换图片会重算特征，请单独提交手动向量')
        if 'image' in body:
            patch.update(prepare_image(body['image'], include_resnet=self.resnet_enabled))
        if 'vector' in body:
            model = resolve_model(body.get('model'), body['vector'])
            patch['model'] = model
            patch['vector'] = normalize(body['vector'], model).tolist()
        if not patch:
            raise Problem(400, '请提供需要修改的字段')
        if 'expected_revision' in body:
            patch['expected_revision'] = revision(body['expected_revision'])

        patch['now'] = now()
        if 'dataset' in patch:
            return self._mutate_shard(shard, node, patch['dataset'], lambda: self.nodes.update(node, image_id, patch))
        return self.nodes.update(node, image_id, patch)

    def delete(self, image_id, expected_revision=None):
        """Delete one record after checking its optional revision."""
        shard, node = self._location(image_id)
        if expected_revision is not None:
            expected_revision = revision(expected_revision)
        return self._mutate_shard(shard, node, None, lambda: self.nodes.delete(node, image_id, expected_revision))
