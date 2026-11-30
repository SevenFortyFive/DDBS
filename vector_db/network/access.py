"""Administrator sessions and credentials for coordinator-to-node requests."""

from hashlib import sha256
from http.cookies import CookieError, SimpleCookie
from secrets import compare_digest, token_urlsafe
from threading import Lock
from time import monotonic

from ..errors import Problem


SESSION_SECONDS = 8 * 60 * 60


def bearer(token):
    return {'Authorization': f'Bearer {token}'}


def has_internal_token(request, token):
    supplied = request.headers.get('Authorization', '')
    return compare_digest(supplied.encode(), bearer(token)['Authorization'].encode())


def require_same_origin(request):
    """Reject browser requests from other origins, including other local ports."""
    origin = request.headers.get('Origin')
    host = request.headers.get('Host', '').lower()
    if origin is not None and (not host or origin.lower() not in (f'http://{host}', f'https://{host}')):
        raise Problem(403, '请从图片向量库页面发起此操作')
    if request.headers.get('Sec-Fetch-Site') in ('cross-site', 'same-site'):
        raise Problem(403, '请从图片向量库页面发起此操作')


class Access:
    """Keep revocable administrator sessions in the coordinator process."""

    def __init__(self, password, internal_token, port):
        self._password = sha256(password.encode()).digest()
        self.internal_token = internal_token
        self._cookie_name = f'vector_db_admin_{port}'
        self._sessions = {}
        self._lock = Lock()

    def _session_token(self, request):
        try:
            cookie = SimpleCookie(request.headers.get('Cookie', '')).get(self._cookie_name)
        except CookieError:
            return None
        return cookie.value if cookie else None

    def is_admin(self, request):
        if has_internal_token(request, self.internal_token):
            return True
        token = self._session_token(request)
        with self._lock:
            return self._sessions.get(token, 0) > monotonic()

    def login(self, request):
        require_same_origin(request)
        if request.headers.get_content_type() != 'application/json':
            raise Problem(415, '管理员登录需要 JSON 请求')
        password = request.read_json().get('password')
        if not isinstance(password, str) or not compare_digest(
                sha256(password.encode(errors='surrogatepass')).digest(), self._password):
            raise Problem(401, '管理员密码错误')

        token = token_urlsafe(32)
        now = monotonic()
        with self._lock:
            self._sessions.pop(self._session_token(request), None)
            self._sessions = {key: expiry for key, expiry in self._sessions.items() if expiry > now}
            self._sessions[token] = now + SESSION_SECONDS
        self._set_cookie(request, token, SESSION_SECONDS)
        return {'role': 'admin'}

    def logout(self, request):
        require_same_origin(request)
        with self._lock:
            self._sessions.pop(self._session_token(request), None)
        self._set_cookie(request, '', 0)
        return {'role': 'user'}

    def _set_cookie(self, request, token, max_age):
        request.response_headers['Set-Cookie'] = (
            f'{self._cookie_name}={token}; Path=/api; Max-Age={max_age}; HttpOnly; SameSite=Strict')
