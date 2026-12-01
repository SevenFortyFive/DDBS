"""HTTP adapters in front of the coordinator and the storage nodes.

Two small routing tables keep the request dispatch readable: the coordinator
serves the browser plus the public API, while a storage node only answers
internal coordinator traffic.
"""

import re

from ..cluster.validation import IMAGE_ID, table_page
from ..errors import Problem
from ..images.demo import PHOTO_DIR, photo_manifest
from .access import has_internal_token, require_same_origin


DEMO_PHOTO_PATH = re.compile(r'/demo/photos/([a-z0-9-]+\.jpg)')
JS_MODULE_PATH = re.compile(r'/js/([a-z0-9-]+)\.js')
DATABASE_PATH = re.compile(r'/api/(?:catalog|nodes/([1-9]))/(schema|rows)')
PUBLIC_FILES = {
    '/': ('index.html', 'text/html'),
    '/app.js': ('app.js', 'text/javascript'),
    '/style.css': ('style.css', 'text/css'),
}
LIBRARY_RECORD_FIELDS = (
    'id', 'filename', 'dataset', 'category', 'tags', 'capture', 'mime', 'size',
    'width', 'height', 'path', 'thumbnail_path', 'model', 'dimension', 'score', 'embedding', 'example',
)


def library_record(record):
    """Project a record into the ordinary user's global external view."""
    return {key: record[key] for key in LIBRARY_RECORD_FIELDS if key in record}


class CoordinatorHTTP:
    """Translate browser requests into coordinator operations."""

    def __init__(self, coordinator, static, access):
        self.coordinator = coordinator
        self.static = static
        self.access = access
        self._get = {
            '/api/library': coordinator.library_options,
            '/api/demo/photos': photo_manifest,
        }
        self._post = {
            '/api/images/import': self._import_batch,
            '/api/search': self._search,
            '/api/demo': self._seed,
            '/api/demo/photos': self._seed_photos,
        }

    def __call__(self, request, path, params):
        method = request.command
        if path == '/api/session':
            return self._session(request), None
        if method == 'GET':
            if path in PUBLIC_FILES:
                return self._static(*PUBLIC_FILES[path])
            if match := JS_MODULE_PATH.fullmatch(path):
                return self._static(f'js/{match[1]}.js', 'text/javascript')
            if match := DEMO_PHOTO_PATH.fullmatch(path):
                return self._demo_photo(match[1])
            if path in self._get:
                return self._get[path](), None
            if path == '/api/images':
                result = self.coordinator.browse(params)
                return self._query_view(request, result), None
            if path == '/api/nodes':
                self._require_admin(request)
                return self.coordinator.status(), None
            if match := DATABASE_PATH.fullmatch(path):
                self._require_admin(request)
                node = int(match[1]) if match[1] else None
                if match[2] == 'schema':
                    return self.coordinator.database_schema(node), None
                return self.coordinator.database_rows(node, *table_page(params)), None
        if method == 'POST' and path in self._post:
            if path != '/api/search':
                self._require_admin(request)
            return self._post[path](request, params), None
        if path.startswith('/api/images/'):
            return self._image(request, path.removeprefix('/api/images/'), params)
        raise Problem(404, '接口不存在')

    # -- browser pages and static assets ------------------------------------

    def _static(self, name, content_type):
        try:
            data = (self.static / name).read_bytes()
        except FileNotFoundError:
            raise Problem(404, '静态文件不存在') from None
        return data, f'{content_type}; charset=utf-8'

    def _demo_photo(self, name):
        try:
            return (PHOTO_DIR / name).read_bytes(), 'image/jpeg'
        except FileNotFoundError:
            raise Problem(404, '未找到实拍案例图片') from None

    # -- public API ---------------------------------------------------------

    def _session(self, request):
        if request.command == 'GET':
            return {'role': 'admin' if self.access.is_admin(request) else 'user'}
        if request.command == 'POST':
            return self.access.login(request)
        if request.command == 'DELETE':
            return self.access.logout(request)
        raise Problem(405, '请求方法不支持')

    def _require_admin(self, request):
        if not self.access.is_admin(request):
            raise Problem(403, '请先登录管理员视图')
        require_same_origin(request)

    def _query_view(self, request, result):
        if self.access.is_admin(request):
            return result
        return {**{key: result[key] for key in ('total', 'next', 'k', 'model', 'dimension') if key in result},
                'records': [library_record(record) for record in result['records']]}

    def _import_batch(self, request, params):
        return self.coordinator.import_batch(request.read_json())

    def _search(self, request, params):
        body = request.read_json()
        if not self.access.is_admin(request):
            body.pop('serial', None)
            body.pop('compare', None)
        elif body.get('compare') is True:
            require_same_origin(request)
        return self._query_view(request, self.coordinator.search(body))

    def _seed(self, request, params):
        return self.coordinator.seed()

    def _seed_photos(self, request, params):
        return self.coordinator.seed(photo_demo=True)

    # -- one record ---------------------------------------------------------

    def _image(self, request, path, params):
        image_id, separator, asset = path.partition('/')
        if IMAGE_ID.fullmatch(image_id) is None:
            raise Problem(404, '未找到图片记录')

        method = request.command
        if separator:
            if method == 'GET' and asset in ('content', 'thumbnail'):
                return self.coordinator.content(image_id, thumbnail=asset == 'thumbnail')
            raise Problem(404, '接口不存在')
        if method == 'GET':
            record = self.coordinator.detail(image_id, params.get('model'))
            return (record if self.access.is_admin(request) else library_record(record)), None
        if method == 'PATCH':
            self._require_admin(request)
            return self.coordinator.update(image_id, request.read_json()), None
        if method == 'DELETE':
            self._require_admin(request)
            return self.coordinator.delete(image_id, params.get('expected_revision')), None
        raise Problem(405, '请求方法不支持')


class StorageHTTP:
    """Receive internal node requests and invoke node-local operations."""

    def __init__(self, storage, internal_token):
        self.storage = storage
        self.internal_token = internal_token
        self._post = {
            '/internal/records': self._add,
            '/internal/list': self._list,
            '/internal/search': self._search,
        }

    def __call__(self, request, path, params):
        if not has_internal_token(request, self.internal_token):
            raise Problem(403, '存储节点需要集群内部凭证')
        if params.get('node') != str(self.storage.node):
            raise Problem(503, f'节点身份不匹配，收到节点 {params.get("node", "未知")} 的请求，本节点为 {self.storage.node}')
        method = request.command
        if method == 'GET' and path == '/internal/stats':
            return self.storage.stats(), None
        if method == 'GET' and path == '/internal/schema':
            return self.storage.schema(), None
        if method == 'GET' and path == '/internal/rows':
            return self.storage.table_rows(*table_page(params)), None
        if method == 'GET' and path == '/internal/occupancy':
            return {'datasets': self.storage.occupied(int(params['shard']))}, None
        if method == 'POST' and path in self._post:
            return self._post[path](request, params), None
        if path.startswith('/internal/records/'):
            return self._record(request, path.removeprefix('/internal/records/'), params)
        raise Problem(404, '接口不存在')

    def _add(self, request, params):
        body = request.read_json()
        match = IMAGE_ID.fullmatch(body.get('id', ''))
        if not match or int(match[1]) != body.get('shard'):
            raise Problem(409, '图片编号与分片不匹配')
        return self.storage.add(body)

    def _list(self, request, params):
        return self.storage.list_records(request.read_json())

    def _search(self, request, params):
        return self.storage.search(request.read_json())

    def _record(self, request, path, params):
        image_id, separator, asset = path.partition('/')
        method = request.command
        if separator:
            if method == 'GET' and asset == 'exists':
                return {'exists': self.storage.exists(image_id)}, None
            if method == 'GET' and asset in ('content', 'thumbnail'):
                return self.storage.content(image_id, thumbnail=asset == 'thumbnail')
            raise Problem(404, '接口不存在')
        if method == 'GET':
            return self.storage.detail(image_id, params.get('model')), None
        if method == 'PATCH':
            return self.storage.update(image_id, request.read_json()), None
        if method == 'DELETE':
            revision = int(params['expected_revision']) if 'expected_revision' in params else None
            return self.storage.delete(image_id, revision), None
        raise Problem(405, '请求方法不支持')
