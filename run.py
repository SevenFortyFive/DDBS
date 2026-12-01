"""Command line entry point for the image vector database.

``launch`` starts one coordinator and three storage processes on the local
machine, waits until the storage schema is ready, and optionally seeds demo
data. The individual ``coordinator`` and ``node`` commands are also exposed so
each process can be started separately.
"""

import argparse
import os
import re
import socket
import subprocess
import sys
import time
import webbrowser
from functools import partial
from pathlib import Path
from secrets import token_urlsafe
from urllib.parse import urlsplit

from vector_db.cluster.catalog import STRATEGIES, Catalog
from vector_db.cluster.coordinator import Coordinator
from vector_db.cluster.maintenance import check_local_routes
from vector_db.errors import Problem
from vector_db.images.resnet import load_resnet
from vector_db.network.access import Access, bearer
from vector_db.network.api import CoordinatorHTTP, StorageHTTP
from vector_db.network.node_client import NodeClient
from vector_db.network.transport import rpc, server
from vector_db.storage.backfill import backfill_resnet
from vector_db.storage.connection import service_lock
from vector_db.storage.node import Storage
from vector_db.storage.schema import SCHEMA_VERSION


ROOT = Path(__file__).resolve().parent
ADMIN_PASSWORD_ENV = 'VECTOR_DB_ADMIN_PASSWORD'
INTERNAL_TOKEN_ENV = 'VECTOR_DB_INTERNAL_TOKEN'


def internal_token():
    token = os.environ.get(INTERNAL_TOKEN_ENV, '')
    if not re.fullmatch(r'[A-Za-z0-9_-]{32,}', token):
        raise ValueError(f'请为协调进程和存储进程设置相同的 {INTERNAL_TOKEN_ENV}（至少 32 个字母、数字、下划线或连字符）。')
    return token


def site_configuration(args, node_count):
    """Resolve node sites by CLI order and validate the simulated RTT bounds."""
    sites = args.node_sites or tuple(range(1, node_count + 1))
    if len(sites) != node_count or any(not 1 <= site <= 8 for site in sites):
        raise ValueError('请按节点顺序填写站点编号（1–8），数量须与节点数一致')
    low, high = args.site_delay
    if not 0 <= low <= high <= 500:
        raise ValueError('跨站模拟延迟须满足 0 ≤ 最小值 ≤ 最大值 ≤ 500 毫秒')
    return sites, (low, high)


def serve_application(args, application):
    """Serve one application until Ctrl+C."""
    with server(args.bind, args.port, application) as instance:
        print(f'{args.command} http://{args.bind}:{args.port}', flush=True)
        try:
            instance.serve_forever()
        except KeyboardInterrupt:
            pass


def coordinator(args):
    """Start the coordinator process."""
    token = internal_token()
    configured_password = os.environ.get(ADMIN_PASSWORD_ENV)
    password = configured_password or token_urlsafe(18)
    args.db.parent.mkdir(parents=True, exist_ok=True)
    urls = [url.rstrip('/') for url in args.nodes.split(',')]
    parsed = [urlsplit(url) for url in urls]
    valid = (1 <= len(urls) <= 8 and len(set(urls)) == len(urls)
             and all(url.scheme in ('http', 'https') and url.hostname
                     and not (url.path or url.query or url.fragment) for url in parsed))
    if not valid:
        raise ValueError('请按节点编号顺序提供 1–8 个不同的 HTTP 节点地址')

    _, delay = site_configuration(args, len(urls))
    if args.resnet:
        load_resnet()
    with service_lock(args.db):
        catalog = Catalog(args.db, args.strategy, len(urls), sites=args.node_sites)
        nodes = NodeClient(urls, partial(rpc, headers=bearer(token)), sites=catalog.sites(), site_delay=delay)
        try:
            app = Coordinator(catalog, nodes, resnet_enabled=args.resnet)
            if not configured_password:
                print(f'本次管理员密码：{password}', flush=True)
            serve_application(args, CoordinatorHTTP(app, ROOT / 'web', Access(password, token, args.port)))
        finally:
            nodes.close()


def node(args):
    """Start one storage node process."""
    token = internal_token()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    with service_lock(args.db):
        serve_application(args, StorageHTTP(Storage(args.db, args.id), token))


def process(*arguments, env=None):
    """Start a detached Python child process running this script."""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
    return subprocess.Popen([sys.executable, '-u', str(ROOT / 'run.py'), *map(str, arguments)],
                            creationflags=flags, env=env)


def check_ports(ports):
    """Fail early when a port is invalid or already bound on loopback."""
    if len(set(ports)) != 4 or any(not 1 <= port <= 65535 for port in ports):
        raise ValueError('请设置四个不同且有效的端口')
    for port in ports:
        with socket.socket() as probe:
            try:
                probe.bind(('127.0.0.1', port))
            except OSError as error:
                raise ValueError(f'端口 {port} 无法绑定。请换用 --port 和 --node-port。') from error


def spawn_cluster(children, root, args, ports, password, token):
    """Start three storage nodes and the coordinator, appending to ``children``."""
    node_urls = []
    node_env = {**os.environ, INTERNAL_TOKEN_ENV: token}
    node_env.pop(ADMIN_PASSWORD_ENV, None)
    for node_id, port in enumerate(ports[1:], 1):
        node_urls.append(f'http://127.0.0.1:{port}')
        children.append(process('node', '--id', node_id, '--port', port, '--db', root / f'node-{node_id}.sqlite',
                                env=node_env))

    url = f'http://127.0.0.1:{args.port}'
    flags = ['--site-delay', *args.site_delay]
    if args.node_sites:
        flags.extend(('--node-sites', ','.join(map(str, args.node_sites))))
    if args.resnet:
        flags.append('--resnet')
    children.append(process('coordinator', '--port', args.port, '--db', root / 'catalog.sqlite',
                            '--strategy', args.strategy, '--nodes', ','.join(node_urls), *flags,
                            env={**node_env, ADMIN_PASSWORD_ENV: password}))
    return url


def wait_until_ready(url, children, timeout, headers):
    """Poll the coordinator until every node is online and on the current schema."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if any(child.poll() is not None for child in children):
            raise ValueError('服务启动失败，请检查上方输出')
        try:
            nodes = rpc(url, 'GET', '/api/nodes', timeout=1, headers=headers)['nodes']
            if all(node['online'] and node.get('schema_version') == SCHEMA_VERSION for node in nodes):
                return
        except Problem:
            pass
        time.sleep(0.1)
    raise ValueError('等待存储节点启动超时。旧库迁移时可增加 --startup-timeout。')


def seed_demo(url, args, headers):
    """Import the synthetic or photo demo data after the cluster is ready."""
    if args.seed:
        response = rpc(url, 'POST', '/api/demo', {}, timeout=120, headers=headers)
        print(f'合成示例：新增 {response["inserted"]} 张，已有 {response["existing"]} 张。', flush=True)
    if args.seed_photos:
        response = rpc(url, 'POST', '/api/demo/photos', {}, timeout=120, headers=headers)
        print(f'实拍案例：新增 {response["inserted"]} 张，已有 {response["existing"]} 张。', flush=True)


def stop_children(children):
    """Terminate every child process, killing any that ignores termination."""
    for child in children:
        if child.poll() is None:
            child.terminate()
    for child in children:
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def index_resnet(args):
    """Warm the pretrained weights and index existing local storage databases."""
    print('正在加载 ResNet-18 的 ImageNet 权重…', flush=True)
    load_resnet()
    total = 0
    for path in sorted(args.data_dir.glob('node-*.sqlite')):
        if not re.fullmatch(r'node-[1-8]\.sqlite', path.name):
            continue
        written, skipped = backfill_resnet(path)
        total += written
        print(f'{path.name}：新增 {written} 条 ResNet 向量，跳过 {skipped} 张。', flush=True)
    print(f'ResNet-18 准备就绪，共补算 {total} 条向量。', flush=True)


def launch(args):
    """Run the full local cluster and keep it alive until interrupted."""
    ports = [args.port, *range(args.node_port, args.node_port + 3)]
    site_configuration(args, len(ports) - 1)
    check_ports(ports)

    root = args.data_dir or ROOT / '.data' / args.strategy
    configured_password = os.environ.get(ADMIN_PASSWORD_ENV)
    password = configured_password or token_urlsafe(18)
    token = token_urlsafe(32)
    headers = bearer(token)
    children = []
    try:
        if args.resnet:
            indexer = process('index-resnet', '--data-dir', root)
            children.append(indexer)
            if indexer.wait() != 0:
                raise ValueError('ResNet 初始化或补算失败，请检查上方信息。')
            children.pop()
        url = spawn_cluster(children, root, args, ports, password, token)
        wait_until_ready(url, children, args.startup_timeout, headers)
        seed_demo(url, args, headers)
        print(f'图片向量数据库已启动：{url}   分片策略：{args.strategy}', flush=True)
        if not configured_password:
            print(f'本次管理员密码：{password}', flush=True)
        print('按 Ctrl+C 关闭集群。', flush=True)
        if args.open:
            webbrowser.open(url)
        while all(child.poll() is None for child in children):
            time.sleep(0.5)
        raise ValueError('一个服务已退出，集群停止')
    except KeyboardInterrupt:
        pass
    finally:
        stop_children(children)


def main():
    parser = argparse.ArgumentParser(description='分布式图片向量数据库')
    commands = parser.add_subparsers(dest='command', required=True)

    local = commands.add_parser('launch', help='本机启动协调节点和三个独立存储进程')
    local.add_argument('--port', type=int, default=8760)
    local.add_argument('--node-port', type=int, default=8761, help='首个存储节点端口，后续节点递增')
    local.add_argument('--data-dir', type=Path)
    local.add_argument('--strategy', choices=STRATEGIES, default='hybrid')
    local.add_argument('--seed', action='store_true', help='导入 18 张可复现的合成示例')
    local.add_argument('--seed-photos', action='store_true', help='导入 Wikimedia Commons 实拍案例')
    local.add_argument('--resnet', action='store_true', help='启用 ResNet-18 并补算已有图片的神经网络向量')
    local.add_argument('--open', action='store_true', help='集群就绪后打开网页')
    local.add_argument('--startup-timeout', type=int, default=120, help='等待节点启动或迁移的秒数')
    local.set_defaults(action=launch)

    shard = commands.add_parser('node', help='启动一个存储节点')
    gateway = commands.add_parser('coordinator', help='启动协调节点')
    for command in (shard, gateway):
        command.add_argument('--bind', default='127.0.0.1')
        command.add_argument('--port', type=int, required=True)
        command.add_argument('--db', type=Path, required=True)
    shard.add_argument('--id', type=int, required=True)
    shard.set_defaults(action=node)
    gateway.add_argument('--strategy', choices=STRATEGIES, default='hybrid')
    gateway.add_argument('--nodes', required=True, help='按节点编号顺序排列的地址，以逗号分隔')
    gateway.add_argument('--resnet', action='store_true', help='在协调进程启用 ResNet-18 提取')
    gateway.set_defaults(action=coordinator)

    for command in (local, gateway):
        command.add_argument('--node-sites', type=lambda value: tuple(map(int, value.split(','))), metavar='1,2,3',
                             help='各节点的逻辑站点编号，默认与节点编号相同；协调节点在站点 1')
        command.add_argument('--site-delay', nargs=2, type=int, default=(40, 120), metavar=('MIN_MS', 'MAX_MS'),
                             help='每次跨站请求的模拟往返延迟，默认 40–120 毫秒，设为 0 0 可关闭')

    neural = commands.add_parser('index-resnet', help='为本地存储节点补算 ResNet-18 向量')
    neural.add_argument('--data-dir', type=Path, default=ROOT / '.data' / 'hybrid')
    neural.set_defaults(action=index_resnet)

    verify = commands.add_parser('verify', help='只读核对本地节点、分片和查询路由')
    gc_routes = commands.add_parser('gc-routes', help='预览或离线修复本地查询路由')
    gc_routes.add_argument('--apply', action='store_true', help='停止集群后应用修复')
    for command in (verify, gc_routes):
        command.add_argument('--data-dir', type=Path, default=ROOT / '.data' / 'hybrid')
        command.set_defaults(action=check_local_routes)

    args = parser.parse_args()
    try:
        args.action(args)
    except (Problem, ValueError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
