import base64
import http.client
import json
import re
import ssl
import time
from urllib.parse import urlsplit


LUMEAN = 'lumean'
HOST = 'api.lumean.app'
PREFIX = '/api/public'
MAX_BYTES = 96 * 1024 * 1024
MAX_ERROR_BYTES = 16 * 1024
ERROR_CODES = {'insufficient_balance', 'insufficient_allowance', 'payg_topup_required', 'quote_mismatch',
               'permission_denied', 'forbidden', 'subscription_required', 'active_subscription_required',
               'no_active_subscription', 'service_unavailable', 'access_denied', 'model_not_available',
               'insufficient_permissions', 'rate_limit_exceeded', 'service_access_denied'}
ERROR_FIELDS = {'name', 'task_type', 'task_data', 'prompt', 'text', 'model_id',
                'music_length_ms', 'n_variants', 'force_instrumental', 'duration_seconds',
                'loop', 'output_format'}
SENSITIVE = re.compile(r'auth|bearer|basic\b|key|token|secret|password|pwd|cookie|session|credential|proxy|'
                       r'signature|\bsig\b|ключ|токен|парол|секрет|подпис|прокси|sk-|https?|'
                       r'\w[.:]\w|[a-z0-9_-]{24,}', re.I)


class ApiError(Exception):
    def __init__(self, status, details=None):
        self.status = status
        self.details = details or {}
        super().__init__(status)


class HttpError(ApiError):
    pass


def network_details(error):
    details = {}
    phase = getattr(error, 'network_phase', None)
    if phase in ('connect', 'send', 'headers', 'read'):
        details['network_phase'] = phase
    if phase == 'connect' and error.args and isinstance(error.args[0], str):
        match = re.match(r'Tunnel connection failed: ([1-5][0-9]{2})(?: |$)', error.args[0])
        if match:
            details['proxy_http'] = int(match[1])
    for field in ('errno', 'winerror'):
        value = getattr(error, field, None)
        if type(value) is int:
            details[field] = value
    return details


def transient_poll_error(error):
    return isinstance(error, (TimeoutError, ConnectionResetError, ConnectionAbortedError,
                              BrokenPipeError, http.client.IncompleteRead)) or \
        network_details(error).get('proxy_http') in (502, 503, 504)


def error_details(document, credentials):
    def clean(value):
        if not isinstance(value, str) or len(value) > 240:
            return None
        value = ' '.join(value.split())
        if any(secret and secret in value for secret in credentials):
            return None
        if not re.fullmatch(r'''[a-zA-Zа-яА-ЯёЁ0-9 _.,:!()«»'"–—-]+''', value):
            return None
        checked = re.sub(r'(?<![\w.])0\.5(?!\w|\.\w)', 'half', value.replace('task_data.prompt', 'prompt'))
        if SENSITIVE.search(checked) or any(secret and secret in value for secret in credentials):
            return None
        return value

    def messages(values):
        if not isinstance(values, list):
            values = [values]
        return [safe for value in values[:3] if (safe := clean(value))]

    if not isinstance(document, dict):
        return {}
    details = {}
    for field in ('reason', 'error_code', 'code'):
        value = document.get(field)
        if isinstance(value, str) and value.lower() in ERROR_CODES:
            details['reason'] = value.lower()
            break
    if message := clean(document.get('message')):
        details['message'] = message
    elif isinstance(document.get('message'), str):
        message = document['message'].lower()
        topics = {'subscription': ('подписк', 'subscription'),
                  'permission': ('permission', 'прав для', 'недостаточно прав'),
                  'balance': ('баланс', 'balance'), 'quota': ('квот', 'quota')}
        for topic, words in topics.items():
            if any(word in message for word in words):
                details['message_topic'] = topic
                break
    errors = document.get('errors')
    if isinstance(errors, dict):
        fields = {}
        for field, values in errors.items():
            if len(fields) == 5:
                break
            if field.removeprefix('task_data.') in ERROR_FIELDS and (safe := messages(values)):
                fields[field] = safe
        if fields:
            details['errors'] = fields
    elif safe := messages(errors):
        details['errors'] = safe
    return details


class Transport:
    def __init__(self, profile):
        self.proxy, port = profile['ASTRA_PROXY'].split(':')
        self.port = int(port)
        self.proxy_auth = 'Basic ' + base64.b64encode(profile['CINEMATIC_PROXY_AUTH'].encode()).decode()
        self.auth = {'X-API-KEY': profile['LUMEAN_API_KEY']}
        self._credentials = (profile['LUMEAN_API_KEY'], *profile['CINEMATIC_PROXY_AUTH'].split(':', 1),
                             self.proxy_auth.removeprefix('Basic '))
        self.context = ssl.create_default_context()

    def _read_error(self, response):
        try:
            expected = response.length
            if expected is not None and expected > MAX_ERROR_BYTES:
                return {}
            content = response.read(MAX_ERROR_BYTES + 1)
            if len(content) > MAX_ERROR_BYTES or (expected is not None and len(content) != expected):
                return {}
            return error_details(json.loads(content), self._credentials) if content.lstrip().startswith(b'{') else {}
        except (OSError, http.client.HTTPException, ValueError):
            return {}

    def _request(self, host, path, headers, body=None, timeout=30):
        connection = http.client.HTTPSConnection(self.proxy, self.port, context=self.context, timeout=timeout)
        connection.set_tunnel(host, 443, headers={'Proxy-Authorization': self.proxy_auth})
        phase = 'connect'
        try:
            connection.connect()
            phase = 'send'
            connection.request('GET' if body is None else 'POST', path, body, headers)
            phase = 'headers'
            with connection.getresponse() as response:
                phase = 'read'
                if not 200 <= response.status < 300:
                    raise HttpError(response.status, self._read_error(response))
                expected = response.length
                if expected is not None and expected > MAX_BYTES:
                    raise ValueError('Oversize response')
                content = response.read(MAX_BYTES + 1)
                if len(content) > MAX_BYTES or (expected is not None and len(content) != expected):
                    raise ValueError('Invalid response length')
                return response.status, content
        except (OSError, http.client.HTTPException) as error:
            error.network_phase = phase
            raise
        finally:
            connection.close()

    def api(self, path, payload=None):
        headers = {'Accept': 'application/json', 'User-Agent': 'CinematicAstra/2.0',
                   'X-Locale': 'en', **self.auth}
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
            headers['Content-Type'] = 'application/json'
        status, response = self._request(HOST, PREFIX + path, headers, body, 420 if body is not None else 90)
        document = json.loads(response)
        if not isinstance(document, dict):
            raise ValueError('Invalid Lumean result')
        if document.get('error') or document.get('success') is False:
            raise ApiError(status, error_details(document, self._credentials))
        return status, document.get('data', document)

    def download(self, url):
        target = urlsplit(url)
        if (target.scheme != 'https' or target.netloc != target.hostname or target.fragment
                or not re.fullmatch(r'[a-z0-9.-]+\.[a-z]{2,}', target.hostname or '')):
            raise ValueError('Expected HTTPS media URL')
        path = target.path + ('?' + target.query if target.query else '')
        return self._request(target.hostname, path, {'Accept': '*/*'}, timeout=180)[1]

    def check(self):
        status, result = self.api('/key')
        return {'http': status, 'active': result.get('is_active') is True}
