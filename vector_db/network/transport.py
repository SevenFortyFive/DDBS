"""HTTP transport shared by the coordinator and the storage nodes.

The browser and the internal node API speak the same small JSON protocol:
a handler returns ``(payload, content_type)``, where ``None`` means the
payload should be encoded as UTF-8 JSON. :class:`Problem` carries a status and
a message that is safe to show to the user.
"""

import json
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from ..errors import Problem


class ClusterHTTPServer(ThreadingHTTPServer):
    """One server per process; every request runs on its own daemon thread."""

    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    """Decode one request, call the application, and encode the response."""

    def do_GET(self):
        self.handle_request()

    do_POST = do_PATCH = do_DELETE = do_GET

    def handle_request(self):
        url = urlsplit(self.path)
        self.response_headers = {}
        try:
            # Last value wins, which keeps the API predictable for repeated keys.
            params = {key: values[-1] for key, values in parse_qs(url.query, keep_blank_values=True).items()}
            payload, content_type = self.server.application(self, url.path, params)
            if content_type is None:
                payload = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
                content_type = 'application/json; charset=utf-8'
            self.send_bytes(200, payload, content_type)
        except Problem as error:
            self.send_bytes(error.status, json.dumps({'error': error.message}, ensure_ascii=False).encode('utf-8'),
                            'application/json; charset=utf-8')
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            traceback.print_exc()
            self.send_bytes(500, b'{"error":"Internal server error"}', 'application/json; charset=utf-8')

    def send_bytes(self, status, payload, content_type):
        """Write one complete response, ignoring clients that already left."""
        try:
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', len(payload))
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Cache-Control', 'no-store')
            for name, value in self.response_headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def read_json(self):
        """Read a bounded JSON object request body."""
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 42 * 1024 * 1024:
                raise Problem(413, '请求体必须在 42 MiB 以内')
            body = json.loads(self.rfile.read(size))
        except (ValueError, RecursionError) as error:
            raise Problem(400, '请求需要合法的 JSON') from error
        if not isinstance(body, dict):
            raise Problem(400, '请求需要 JSON 对象')
        return body

    def log_message(self, *_):
        """Silence the default access log; the coordinator reports health instead."""


def server(bind, port, application):
    """Create (but do not start) an HTTP server bound to one application."""
    instance = ClusterHTTPServer((bind, port), Handler)
    instance.application = application
    return instance


def rpc(base, method, path, body=None, raw=False, timeout=6, *, headers=None, metrics=None):
    """Call another cluster process and decode its JSON or raw reply."""
    # Storage traffic must go directly to the configured node, so bypass any
    # proxy configured for the user's shell.
    opener = build_opener(ProxyHandler({}))
    data = json.dumps(body, allow_nan=False).encode('utf-8') if body is not None else None
    request = Request(base + path, data=data, method=method,
                      headers={'Content-Type': 'application/json', **(headers or {})})
    try:
        with opener.open(request, timeout=timeout) as response:
            content = response.read()
            if metrics is not None:
                metrics.update(request_bytes=len(data or b''), response_bytes=len(content))
            return (content, response.headers.get_content_type()) if raw else json.loads(content)
    except HTTPError as error:
        try:
            detail = json.loads(error.read()).get('error', HTTPStatus(error.code).phrase)
        except (ValueError, AttributeError):
            detail = str(error.code)
        raise Problem(error.code, detail) from error
    except (URLError, TimeoutError, ConnectionError, ValueError) as error:
        raise Problem(503, '节点连接失败或超时') from error
