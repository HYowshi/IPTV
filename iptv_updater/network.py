"""Bounded catalog GETs and conservative, HEAD-only stream checks.

This module deliberately never fetches a stream body. Only fetch_catalog()
performs GET, and its caller must supply an explicit catalog source URL.
Errors and health results contain fixed reason codes rather than request URLs.
"""

from base64 import b64encode
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
import math
import re
import socket
import ssl
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener


_REASONS = frozenset({
    'ok', 'not_found', 'gone', 'unauthorized', 'forbidden', 'method_not_allowed',
    'rate_limited', 'server_error', 'http_error', 'timeout', 'network_error',
    'tls_error', 'invalid_url', 'unsupported_scheme', 'invalid_headers',
    'redirect', 'redirect_limit', 'unsafe_redirect', 'error_content',
    'invalid_content_type', 'unsupported_content_encoding', 'size_limit',
    'invalid_content_length', 'unsupported_encoding', 'invalid_encoding',
    'hls_manifest', 'not_catalog', 'catalog_error',
})
_TRANSIENT_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_CATALOG_TYPES = frozenset({
    '', 'text/plain', 'text/m3u', 'audio/mpegurl', 'audio/x-mpegurl',
    'application/mpegurl', 'application/x-mpegurl',
    'application/vnd.apple.mpegurl', 'application/octet-stream',
})
_ERROR_TYPES = frozenset({
    'text/html', 'application/xhtml+xml', 'application/json',
    'application/problem+json', 'application/xml', 'text/xml',
})
_ENCODINGS = {
    'utf-8': 'utf-8-sig', 'utf8': 'utf-8-sig', 'utf-8-sig': 'utf-8-sig',
    'iso-8859-1': 'iso-8859-1', 'latin-1': 'iso-8859-1', 'latin1': 'iso-8859-1',
    'windows-1252': 'cp1252', 'cp1252': 'cp1252',
}
_HLS_TAG = re.compile(br'(?m)^[ \t]*#EXT-X-')
_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")


@dataclass(frozen=True)
class HealthResult:
    state: str
    reason: str
    status: int | None = None


@dataclass(frozen=True)
class CatalogDocument:
    text: str = field(repr=False)
    base_url: str = field(repr=False)


class CatalogError(Exception):
    """A safe reason code; raw transport errors and URLs never escape."""

    def __init__(self, reason: str, status: int | None = None, *, retry_after=None):
        self.reason = reason if reason in _REASONS else 'catalog_error'
        self.status = status if isinstance(status, int) else None
        self.retry_after = retry_after
        super().__init__(self.reason)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _prepare_url(url: str):
    if not isinstance(url, str) or not url or any(ord(char) <= 32 or ord(char) == 127 for char in url):
        raise CatalogError('invalid_url')
    try:
        parts = urlsplit(url)
        if parts.scheme.lower() not in ('http', 'https'):
            raise CatalogError('unsupported_scheme')
        host, port = parts.hostname, parts.port
        if not host or any(char in host for char in '\\/?#@'):
            raise CatalogError('invalid_url')
        netloc = f'[{host}]' if ':' in host else host
        if port is not None:
            netloc += f':{port}'
        authorization = None
        if parts.username is not None:
            credentials = f'{unquote(parts.username)}:{unquote(parts.password or "")}'
            authorization = 'Basic ' + b64encode(credentials.encode('utf-8')).decode('ascii')
        clean_url = urlunsplit((parts.scheme.lower(), netloc, parts.path or '/', parts.query, ''))
        origin = (parts.scheme.lower(), host.lower(), port or (443 if parts.scheme.lower() == 'https' else 80))
        return clean_url, origin, authorization
    except (ValueError, UnicodeError):
        raise CatalogError('invalid_url') from None


def _status_reason(status: int):
    known = {401: 'unauthorized', 403: 'forbidden', 404: 'not_found',
             405: 'method_not_allowed', 410: 'gone', 429: 'rate_limited'}
    return known.get(status, 'server_error' if status >= 500 else 'http_error')


def _retry_after(headers):
    value = headers.get('Retry-After')
    if value is None:
        return None
    try:
        seconds = float(value)
    except (ValueError, TypeError):
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            seconds = (date - datetime.now(timezone.utc)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return None
    return min(2.0, max(0.0, seconds)) if math.isfinite(seconds) else None


def _safe_transport_reason(error):
    reason = error.reason if isinstance(error, URLError) else error
    if isinstance(reason, (socket.timeout, TimeoutError)):
        return 'timeout'
    if isinstance(reason, ssl.SSLError):
        return 'tls_error'
    return 'network_error'


class CatalogClient:
    def __init__(self, timeout=8, max_bytes=4 * 1024 * 1024, retries=1, per_host=2, head_redirects=0):
        if not isinstance(timeout, (float, int)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError('timeout must be positive and finite')
        if not isinstance(max_bytes, int) or max_bytes <= 0:
            raise ValueError('max_bytes must be a positive integer')
        if not isinstance(per_host, int) or per_host <= 0:
            raise ValueError('per_host must be a positive integer')
        if not isinstance(retries, int) or retries < 0:
            raise ValueError('retries must be a nonnegative integer')
        if type(head_redirects) is not int or not 0 <= head_redirects <= 5:
            raise ValueError('head_redirects must be between zero and five')
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.retries = min(retries, 2)
        self.per_host = per_host
        self.head_redirects = head_redirects
        self._semaphores = {}
        self._semaphore_lock = threading.Lock()
        self._opener = build_opener(_NoRedirect(), HTTPSHandler(context=ssl.create_default_context()))

    def _semaphore(self, origin):
        with self._semaphore_lock:
            return self._semaphores.setdefault(origin, threading.BoundedSemaphore(self.per_host))

    @contextmanager
    def _response(self, url, origin, method, headers):
        with self._semaphore(origin):
            response = None
            try:
                request = Request(url, headers=headers, method=method)
                try:
                    response = self._opener.open(request, timeout=self.timeout)
                except HTTPError as error:
                    response = error
                yield response
            except CatalogError:
                raise
            except (OSError, URLError, HTTPException) as error:
                raise CatalogError(_safe_transport_reason(error)) from None
            except (ValueError, UnicodeError):
                raise CatalogError('invalid_url') from None
            finally:
                if response is not None:
                    response.close()

    def _pause(self, attempt, retry_after):
        delay = retry_after if retry_after is not None else min(2.0, 0.1 * (2 ** attempt))
        if delay > 0:
            time.sleep(delay)

    def fetch_catalog(self, url: str) -> str:
        """GET one explicit M3U catalog with byte, redirect and retry limits."""
        return self.fetch_catalog_document(url).text

    def fetch_catalog_document(self, url: str) -> CatalogDocument:
        """Keep the final catalog location for relative channel references."""
        for attempt in range(self.retries + 1):
            try:
                return self._fetch_once(url)
            except CatalogError as error:
                transient = error.reason in ('network_error', 'timeout') or error.status in _TRANSIENT_STATUSES
                if not transient or attempt == self.retries:
                    raise
                self._pause(attempt, error.retry_after)
        raise CatalogError('catalog_error')

    def _fetch_once(self, url):
        current, origin, authorization = _prepare_url(url)
        headers = {'User-Agent': 'IPTV-Catalog-Updater/1.0', 'Accept-Encoding': 'identity',
                   'Accept': 'audio/x-mpegurl, application/vnd.apple.mpegurl, text/plain'}
        if authorization is not None:
            headers['Authorization'] = authorization
        for redirects in range(6):
            with self._response(current, origin, 'GET', headers) as response:
                status = response.status
                if status in _REDIRECT_STATUSES:
                    if redirects == 5:
                        raise CatalogError('redirect_limit', status)
                    location = response.headers.get('Location')
                    if not location:
                        raise CatalogError('unsafe_redirect', status)
                    try:
                        target, target_origin, target_auth = _prepare_url(urljoin(current, location))
                    except (CatalogError, ValueError):
                        raise CatalogError('unsafe_redirect', status) from None
                    if target_auth is not None or (origin[0] == 'https' and target_origin[0] != 'https'):
                        raise CatalogError('unsafe_redirect', status)
                    if target_origin != origin:
                        headers.pop('Authorization', None)
                    current, origin = target, target_origin
                    continue
                if not 200 <= status < 300:
                    raise CatalogError(_status_reason(status), status, retry_after=_retry_after(response.headers))
                return CatalogDocument(self._read_catalog(response), current)
        raise CatalogError('redirect_limit')

    def _read_catalog(self, response):
        headers = response.headers
        content_type = headers.get_content_type().lower() if headers.get('Content-Type') else ''
        if content_type not in _CATALOG_TYPES:
            raise CatalogError('invalid_content_type', response.status)
        if headers.get('Content-Encoding', 'identity').strip().lower() not in ('', 'identity'):
            raise CatalogError('unsupported_content_encoding', response.status)
        declared_length = headers.get('Content-Length')
        if declared_length is not None:
            try:
                length = int(declared_length)
            except ValueError:
                raise CatalogError('invalid_content_length', response.status) from None
            if length < 0:
                raise CatalogError('invalid_content_length', response.status)
            if length > self.max_bytes:
                raise CatalogError('size_limit', response.status)
        charset = (headers.get_content_charset() or 'utf-8').lower().replace('_', '-')
        encoding = _ENCODINGS.get(charset)
        if encoding is None:
            raise CatalogError('unsupported_encoding', response.status)
        data = bytearray()
        deadline = time.monotonic() + self.timeout
        while True:
            if time.monotonic() > deadline:
                raise CatalogError('timeout')
            # read1 returns available bytes so an HLS header can be rejected
            # without waiting for the rest of a live or incomplete manifest.
            chunk = response.read1(min(65536, self.max_bytes - len(data) + 1))
            if not chunk:
                break
            previous_tail = bytes(data[-64:])
            if _HLS_TAG.search(previous_tail + chunk):
                raise CatalogError('hls_manifest', response.status)
            data.extend(chunk)
            if len(data) > self.max_bytes:
                raise CatalogError('size_limit', response.status)
        if declared_length is not None and len(data) != length:
            raise CatalogError('network_error', response.status)
        try:
            text = data.decode(encoding)
        except UnicodeError:
            raise CatalogError('invalid_encoding', response.status) from None
        stripped = text.lstrip('\ufeff \t\r\n')
        first_line = stripped.splitlines()[0] if stripped else ''
        if first_line != '#EXTM3U' and not first_line.startswith(('#EXTM3U ', '#EXTM3U\t')):
            raise CatalogError('not_catalog', response.status)
        return text

    def head(self, url: str, headers=None) -> HealthResult:
        """Probe headers only; redirects and ambiguous responses stay unknown."""
        for attempt in range(self.retries + 1):
            try:
                result, retry_after = self._head_once(url, headers)
            except CatalogError as error:
                result = HealthResult('unknown', error.reason, error.status)
                retry_after = error.retry_after
            transient = result.reason in ('network_error', 'timeout') or result.status in _TRANSIENT_STATUSES
            if not transient or attempt == self.retries:
                return result
            self._pause(attempt, retry_after)
        return HealthResult('unknown', 'network_error')

    def _head_once(self, url, headers):
        current, origin, authorization = _prepare_url(url)
        request_headers = {'User-Agent': 'IPTV-Catalog-Updater/1.0', 'Accept-Encoding': 'identity'}
        if authorization is not None:
            request_headers['Authorization'] = authorization
        if headers is not None:
            if not hasattr(headers, 'items'):
                raise CatalogError('invalid_headers')
            for key, value in headers.items():
                if (not isinstance(key, str) or not _HEADER_NAME.fullmatch(key)
                        or not isinstance(value, str) or any(ord(char) < 32 or ord(char) == 127 for char in value)
                        or key.lower() in ('host', 'content-length', 'transfer-encoding', 'connection', 'proxy-authorization')):
                    raise CatalogError('invalid_headers')
                request_headers[key] = value
        for redirect_number in range(self.head_redirects + 1):
            with self._response(current, origin, 'HEAD', request_headers) as response:
                status = response.status
                retry_after = _retry_after(response.headers)
                if status in _REDIRECT_STATUSES:
                    if not self.head_redirects:
                        return HealthResult('unknown', 'redirect', status), retry_after
                    if redirect_number == self.head_redirects:
                        return HealthResult('unknown', 'redirect_limit', status), retry_after
                    location = response.headers.get('Location')
                    if not location:
                        return HealthResult('unknown', 'unsafe_redirect', status), retry_after
                    try:
                        target, next_origin, target_auth = _prepare_url(urljoin(current, location))
                    except (CatalogError, ValueError):
                        return HealthResult('unknown', 'unsafe_redirect', status), retry_after
                    safe_headers = {'user-agent', 'accept', 'accept-encoding'}
                    has_sensitive = any(key.lower() not in safe_headers for key in request_headers)
                    if (target_auth is not None or (origin[0] == 'https' and next_origin[0] != 'https')
                            or (origin != next_origin and has_sensitive)):
                        return HealthResult('unknown', 'unsafe_redirect', status), retry_after
                    current, origin = target, next_origin
                    continue
                if 200 <= status < 300:
                    content_type = response.headers.get_content_type().lower() if response.headers.get('Content-Type') else ''
                    if content_type in _ERROR_TYPES or content_type.endswith('+json'):
                        return HealthResult('unknown', 'error_content', status), retry_after
                    return HealthResult('reachable', 'ok', status), retry_after
                state = 'unreachable' if status in (404, 410) else 'unknown'
                return HealthResult(state, _status_reason(status), status), retry_after
