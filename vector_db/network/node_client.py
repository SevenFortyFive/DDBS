"""Internal client used by the coordinator to call storage nodes.

Every node request goes through :func:`vector_db.network.transport.rpc`. Reads are
dispatched in parallel across all targeted nodes; writes target exactly one
node. Failures are translated into a ``503`` that names the node, which keeps
the browser error messages actionable.
"""

from concurrent.futures import ThreadPoolExecutor
from random import randint
from time import perf_counter, sleep
from urllib.parse import urlencode

from ..errors import Problem


RECORDS_PATH = '/internal/records'


class NodeClient:
    """Send record operations and planned queries to the cluster's storage nodes."""

    coordinator_site = 1

    def __init__(self, addresses, send, *, sites=None, site_delay=(0, 0)):
        self._addresses = dict(enumerate(addresses, 1))
        self._sites = dict(zip(self._addresses, sites if sites is not None else self._addresses, strict=True))
        self.site_delay_ms = tuple(site_delay)
        self._send = send
        self._pool = ThreadPoolExecutor(max_workers=max(8, 4 * len(self._addresses)))

    def close(self):
        """Stop the worker threads at coordinator shutdown."""
        self._pool.shutdown()

    def _request(self, node, method, path, body=None, *, raw=False, delay_ms=None, **options):
        """Send one request and turn transport failures into an actionable ``503``."""
        if node not in self._addresses:
            raise Problem(404, f'未登记节点 {node}')
        if delay_ms is None:
            delay_ms = self._delay_for(node)
        if delay_ms:
            sleep(delay_ms / 1000)
        try:
            separator = '&' if '?' in path else '?'
            return self._send(self._addresses[node], method, f'{path}{separator}node={node}', body, raw, **options)
        except Problem as error:
            if error.status >= 500:
                raise Problem(503, f'节点 {node} 请求失败（{error.message}）') from error
            raise

    def _delay_for(self, node):
        if self._sites[node] == self.coordinator_site or not self.site_delay_ms[1]:
            return 0
        return randint(*self.site_delay_ms)

    def sample_delays(self, plan):
        """Sample each target node's artificial RTT once for this execution."""
        return {node: self._delay_for(node) for node in plan}

    # -- writes and single-record reads -------------------------------------

    def add(self, node, body):
        return self._request(node, 'POST', RECORDS_PATH, body)

    def exists(self, node, image_id):
        return self._request(node, 'GET', f'{RECORDS_PATH}/{image_id}/exists')['exists']

    def occupied(self, node, shard):
        return self._request(node, 'GET', f'/internal/occupancy?shard={shard}')['datasets']

    def detail(self, node, image_id, model):
        return self._request(node, 'GET', f'{RECORDS_PATH}/{image_id}?{urlencode({"model": model})}')

    def content(self, node, image_id, *, thumbnail=False):
        name = 'thumbnail' if thumbnail else 'content'
        return self._request(node, 'GET', f'{RECORDS_PATH}/{image_id}/{name}', raw=True)

    def update(self, node, image_id, body):
        return self._request(node, 'PATCH', f'{RECORDS_PATH}/{image_id}', body)

    def delete(self, node, image_id, expected_revision):
        path = f'{RECORDS_PATH}/{image_id}'
        if expected_revision is not None:
            path += f'?expected_revision={expected_revision}'
        return self._request(node, 'DELETE', path)

    # -- planned queries ----------------------------------------------------

    def _timed_query(self, node, path, body, delay_ms):
        start = perf_counter()
        metrics = {}
        reply = self._request(node, 'POST', path, body, delay_ms=delay_ms, metrics=metrics)
        return reply, round((perf_counter() - start) * 1000, 2), metrics

    def query(self, operation, plan, body, *, serial=False, delays=None):
        """Send one query to every node in ``plan`` and collect the replies.

        ``plan`` maps a node number to the shards it may read, with ``None``
        meaning every local shard. The returned trace records which nodes were
        targeted or pruned and how long each node took, so the browser can show
        the effect of shard pruning and parallel dispatch.
        """
        path = f'/internal/{operation}'
        jobs = {node: {**body, 'shards': shards} for node, shards in plan.items()}
        if delays is None:
            delays = self.sample_delays(plan)

        if serial:
            results = {node: self._timed_query(node, path, data, delays[node]) for node, data in jobs.items()}
        else:
            futures = {node: self._pool.submit(self._timed_query, node, path, data, delays[node])
                       for node, data in jobs.items()}
            results = {node: future.result() for node, future in futures.items()}

        nodes = []
        for node, (reply, rpc_ms, metrics) in sorted(results.items()):
            nodes.append({
                'node': node,
                'site': self._sites[node],
                'simulated_delay_ms': delays[node],
                'shards': plan[node],
                'scored': reply.get('scored'),
                'returned': len(reply['records']),
                'local_ms': reply.get('elapsed_ms'),
                'rpc_ms': rpc_ms,
                **metrics,
            })
        trace = {
            'execution': 'serial' if serial else 'parallel',
            'targeted_nodes': sorted(plan),
            'targeted_sites': sorted({node['site'] for node in nodes}),
            'cross_site_requests': sum(node['site'] != self.coordinator_site for node in nodes),
            'site_delay_enabled': bool(self.site_delay_ms[1]),
            'pruned_nodes': sorted(self._addresses.keys() - plan.keys()),
            'nodes': nodes,
            'request_bytes': sum(node['request_bytes'] for node in nodes),
            'response_bytes': sum(node['response_bytes'] for node in nodes),
        }
        return [reply for reply, _, _ in results.values()], trace

    # -- health -------------------------------------------------------------

    def schema(self, node):
        schema = self._request(node, 'GET', '/internal/schema')
        if schema.get('node') != node:
            raise Problem(503, f'节点地址返回编号 {schema.get("node")}，预期为 {node}')
        return schema

    def table_rows(self, node, name, limit, offset):
        params = urlencode({'table': name, 'limit': limit, 'offset': offset})
        return self._request(node, 'GET', f'/internal/rows?{params}')

    def _status(self, node):
        """Read one node's statistics, reporting the reason when it is offline."""
        try:
            info = self._request(node, 'GET', '/internal/stats')
            if info.get('node') != node:
                raise Problem(503, f'节点地址返回编号 {info.get("node")}，预期为 {node}')
        except Problem as error:
            return {'node': node, 'site': self._sites[node], 'online': False, 'error': error.message}
        return {**info, 'site': self._sites[node], 'online': True}

    def status(self):
        """Read every node's statistics in parallel."""
        return list(self._pool.map(self._status, self._addresses))

    def allocation_load(self):
        return {row['node']: (row['image_bytes'], row['records']) for row in self.status() if row['online']}
