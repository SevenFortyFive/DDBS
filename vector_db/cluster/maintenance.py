"""Inspect local cluster files and rebuild conservative query coverage offline."""

from collections import defaultdict
from contextlib import ExitStack

from ..storage.connection import database, service_lock
from ..storage.node import NODE_APPLICATION_ID
from .catalog import Catalog
from .validation import IMAGE_ID


def inspect_routes(catalog_path, paths):
    """Read physical ownership, dataset occupancy, and the current directory routes."""
    problems = []
    with database(catalog_path, readonly=True) as db:
        db.execute('BEGIN')
        owners = dict(db.execute('SELECT id, node_id FROM fragments'))
        registered = {row['id'] for row in db.execute('SELECT id FROM database_nodes')}
        strategy = db.execute("SELECT value FROM config WHERE key = 'strategy'").fetchone()[0]
        routes = set(map(tuple, db.execute('SELECT dataset, shard FROM dataset_shards WHERE query_enabled')))
        dirty = set()
        pins = {}
        if db.execute('PRAGMA user_version').fetchone()[0] >= 4:
            dirty = {row['id'] for row in db.execute('SELECT id FROM fragments WHERE route_dirty')}
            pins = dict(db.execute('SELECT record_key, shard FROM import_assignments'))
        if db.execute('PRAGMA foreign_key_check').fetchone():
            problems.append('协调目录库存在外键错误')

    occupied = defaultdict(set)
    keys = set()
    for node in sorted(registered):
        path = paths[node]
        if not path.is_file():
            problems.append(f'节点 {node} 缺少数据库 {path.name}')
            continue
        with database(path, readonly=True) as db:
            db.execute('BEGIN')
            identity = db.execute('PRAGMA application_id').fetchone()[0]
            if identity not in (0, NODE_APPLICATION_ID + node):
                problems.append(f'{path.name} 的库身份与目录节点不匹配')
            if db.execute('PRAGMA foreign_key_check').fetchone():
                problems.append(f'{path.name} 存在外键错误')
            for row in db.execute('''SELECT i.id, i.shard, d.name FROM images i
                LEFT JOIN datasets d ON d.id = i.dataset_id'''):
                image_id, shard, name = row
                if owners.get(shard) != node:
                    problems.append(f'图片 {image_id} 在节点 {node}，分片 {shard} 属于 {owners.get(shard, "未知节点")}')
                match = IMAGE_ID.fullmatch(image_id)
                if not match or int(match[1]) != shard:
                    problems.append(f'图片 {image_id} 的编号与分片 {shard} 不匹配')
                if match:
                    if match[2] in keys:
                        problems.append(f'图片 {image_id} 的记录键重复')
                    keys.add(match[2])
                    if match[2] in pins and pins[match[2]] != shard:
                        problems.append(f'图片 {image_id} 与导入分配记录不匹配')
                if name is None:
                    problems.append(f'图片 {image_id} 缺少数据集')
                else:
                    occupied[shard].add(name)

    actual = {(dataset, shard) for shard, datasets in occupied.items() for dataset in datasets}
    return {
        'strategy': strategy, 'owners': owners, 'occupied': occupied, 'dirty': dirty, 'problems': problems,
        'empty': sorted(routes - actual), 'missing': sorted(actual - routes) if strategy != 'hash' else [],
    }


def check_local_routes(args):
    root = args.data_dir
    catalog_path = root / 'catalog.sqlite'
    if not catalog_path.is_file():
        raise ValueError(f'找不到 {catalog_path}')
    with database(catalog_path, readonly=True) as db:
        nodes = [row['id'] for row in db.execute('SELECT id FROM database_nodes ORDER BY id')]
    paths = {node: root / f'node-{node}.sqlite' for node in nodes}
    apply = getattr(args, 'apply', False)
    with ExitStack() as locks:
        if apply:
            for path in (catalog_path, *paths.values()):
                locks.enter_context(service_lock(path))
        result = inspect_routes(catalog_path, paths)
        print(f'{len(nodes)} 个节点，{len(result["owners"])} 个分片')
        for label, key in (('空查询路由', 'empty'), ('缺失查询路由', 'missing'), ('待核对分片', 'dirty')):
            print(f'{label}：{sorted(result[key]) or "无"}')
        for problem in result['problems']:
            print(problem)
        if result['problems']:
            raise ValueError('分片归属核对失败，请先处理上述问题。')
        if apply:
            catalog = Catalog(catalog_path, result['strategy'], len(nodes))
            with database(catalog_path) as db:
                db.execute('BEGIN IMMEDIATE')
                for shard in result['owners']:
                    catalog.reconcile_shard(db, shard, result['occupied'].get(shard, ()))
                db.execute('UPDATE fragments SET route_dirty = 0')
            print('已按节点库存修复查询路由。')
        elif args.command == 'verify' and result['missing']:
            raise ValueError('存在缺失查询路由，可停机后运行 gc-routes --apply 修复。')
