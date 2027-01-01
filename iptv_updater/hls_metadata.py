"""Bounded inspection of publisher-declared HLS text metadata.

Only the explicitly supplied .m3u8 resource is requested. Variant references,
segments, key tags and every other payload reference are never followed. The
reported dimensions and rates are declarations, not decoded media measurements.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPSConnection, HTTPException
import math
import re
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit


_MANIFEST_TYPES = frozenset({
    'application/vnd.apple.mpegurl', 'audio/mpegurl', 'audio/x-mpegurl',
    'application/x-mpegurl',
})
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_RESERVED_HEADERS = frozenset({
    'host', 'content-length', 'transfer-encoding', 'connection',
    'proxy-authorization', 'proxy-connection', 'upgrade', 'te', 'trailer',
})
_ATTRIBUTE = re.compile(r'[ \t]*([A-Z0-9-]+)=("[^"\r\n]*"|[^,"\r\n]*)(?:,|$)')
_QUALITY_ATTRIBUTES = frozenset({'RESOLUTION', 'BANDWIDTH', 'FRAME-RATE', 'CODECS'})
_CODECS = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*(?:[ \t]*,[ \t]*[A-Za-z0-9][A-Za-z0-9._-]*)*')


@dataclass(frozen=True)
class ManifestMetadata:
    state: str
    reason: str
    height: int | None = None
    width: int | None = None
    fps: float | None = None
    bandwidth: int | None = None
    codecs: str | None = None
    variants: int = 0


class _InspectionError(Exception):
    """Internal errors carry fixed codes, never transport error text."""


def _prepare_request(url, headers):
    if (not isinstance(url, str) or not url
            or any(ord(char) <= 32 or ord(char) == 127 for char in url)):
        raise _InspectionError('invalid_url')
    try:
        parts = urlsplit(url)
        if parts.scheme.lower() not in ('http', 'https'):
            raise _InspectionError('unsupported_scheme')
        if (not parts.hostname or parts.username is not None or parts.password is not None
                or any(char in parts.hostname for char in '\\/?#@')):
            raise _InspectionError('invalid_url')
        # Force validation of malformed and out-of-range ports before networking.
        parts.port
        url.encode('ascii')
    except (ValueError, UnicodeError):
        raise _InspectionError('invalid_url') from None
    if not parts.path.lower().endswith('.m3u8'):
        raise _InspectionError('unsupported_extension')
    request_headers = {
        'User-Agent': 'IPTV-Manifest-Metadata/1.0',
        'Accept': ', '.join(sorted(_MANIFEST_TYPES)),
        'Accept-Encoding': 'identity',
        'Connection': 'close',
    }
    if headers is not None:
        if not isinstance(headers, Mapping):
            raise _InspectionError('invalid_headers')
        for key, value in headers.items():
            if (not isinstance(key, str) or not _HEADER_NAME.fullmatch(key)
                    or not isinstance(value, str)
                    or any(ord(char) < 32 or ord(char) == 127 or ord(char) > 255 for char in value)
                    or key.lower() in _RESERVED_HEADERS):
                raise _InspectionError('invalid_headers')
            if key.lower() == 'accept-encoding':
                if value.strip().lower() != 'identity':
                    raise _InspectionError('invalid_headers')
                continue
            # Replace default names case-insensitively rather than sending duplicates.
            for existing in tuple(request_headers):
                if existing.lower() == key.lower():
                    del request_headers[existing]
            request_headers[key] = value
    return parts, request_headers


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _InspectionError('timeout')
    return remaining


def _status_result(status):
    if 300 <= status < 400:
        return ManifestMetadata('unknown', 'redirect')
    reason = {401: 'unauthorized', 403: 'forbidden', 404: 'not_found',
              405: 'method_not_allowed', 410: 'gone', 429: 'rate_limited'}.get(
                  status, 'server_error' if status >= 500 else 'http_error')
    return ManifestMetadata('unreachable' if status in (404, 410) else 'unknown', reason)


def _read_manifest(response, transport, deadline, max_bytes):
    if response.headers.get_content_type().lower() not in _MANIFEST_TYPES:
        raise _InspectionError('invalid_content_type')
    if response.headers.get('Content-Encoding', 'identity').strip().lower() not in ('', 'identity'):
        raise _InspectionError('unsupported_content_encoding')
    lengths = response.headers.get_all('Content-Length', [])
    length = None
    if lengths:
        if (len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,20}', lengths[0])
                or response.headers.get('Transfer-Encoding')):
            raise _InspectionError('invalid_content_length')
        length = int(lengths[0])
        if length > max_bytes:
            raise _InspectionError('size_limit')
    data = bytearray()
    while not response.isclosed():
        transport.settimeout(_remaining(deadline))
        # read1 consumes available bytes, so a slowly streaming text response
        # cannot extend the total deadline by refreshing the socket timeout.
        chunk = response.read1(min(8192, max_bytes - len(data) + 1))
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > max_bytes:
            raise _InspectionError('size_limit')
    _remaining(deadline)
    if length is not None and len(data) != length:
        raise _InspectionError('network_error')
    try:
        return data.decode('utf-8', errors='strict')
    except UnicodeError:
        raise _InspectionError('invalid_encoding') from None


def _variant_attributes(text):
    attributes = {}
    position = 0
    if not text or text.endswith(','):
        return None
    while position < len(text):
        match = _ATTRIBUTE.match(text, position)
        if match is None:
            return None
        key, value = match.group(1), match.group(2).strip()
        if key in _QUALITY_ATTRIBUTES:
            if key in attributes:
                return None
            attributes[key] = value
        position = match.end()
    bandwidth = attributes.get('BANDWIDTH', '')
    if not re.fullmatch(r'[0-9]{1,19}', bandwidth) or not 0 < int(bandwidth) <= 2**63 - 1:
        return None
    width = height = fps = codecs = None
    if 'RESOLUTION' in attributes:
        resolution = re.fullmatch(r'([0-9]{1,5})x([0-9]{1,5})', attributes['RESOLUTION'])
        if resolution is None:
            return None
        width, height = int(resolution.group(1)), int(resolution.group(2))
        if not (0 < width <= 16384 and 0 < height <= 16384):
            return None
    if 'FRAME-RATE' in attributes:
        rate = attributes['FRAME-RATE']
        if not re.fullmatch(r'[0-9]{1,16}(?:\.[0-9]{1,16})?', rate):
            return None
        fps = float(rate)
        if not math.isfinite(fps) or fps <= 0:
            return None
    if 'CODECS' in attributes:
        raw = attributes['CODECS']
        if not raw.startswith('"') or not raw.endswith('"'):
            return None
        codecs = raw[1:-1]
        if len(codecs) > 512 or not _CODECS.fullmatch(codecs):
            return None
    return width, height, fps, int(bandwidth), codecs


def _is_variant_reference(line):
    if any(ord(char) <= 32 or ord(char) == 127 or char in '"<>\\' for char in line):
        return False
    try:
        reference = urlsplit(line)
        if reference.scheme and reference.scheme.lower() not in ('http', 'https'):
            return False
        if reference.scheme or reference.netloc:
            reference.port
            return bool(reference.hostname)
        return bool(reference.path or reference.query)
    except ValueError:
        return False


def _parse_manifest(text):
    lines = text.split('\n')
    if not lines or lines[0].removesuffix('\r') != '#EXTM3U':
        return ManifestMetadata('unknown', 'invalid_manifest')
    # A media playlist is reachable text, but cannot declare a measured quality.
    if any(line.startswith('#EXT-X-TARGETDURATION:') for line in lines[1:]):
        return ManifestMetadata('reachable', 'media_playlist')
    pending = best = None
    variants = 0
    for raw_line in lines[1:]:
        line = raw_line.removesuffix('\r')
        if line.startswith('#EXT-X-STREAM-INF:'):
            pending = _variant_attributes(line[len('#EXT-X-STREAM-INF:'):])
        elif line and not line.startswith('#'):
            # A reference is necessary for a complete STREAM-INF declaration.
            # Check URL syntax only; never resolve, retain, expose or request it.
            if pending is not None and _is_variant_reference(line):
                variants += 1
                score = lambda value: (value[1] or 0, value[2] or 0, value[3])
                if best is None or score(pending) > score(best):
                    best = pending
            pending = None
        # All other tags, including KEY tags and their payloads, are ignored.
    if best is None:
        return ManifestMetadata('unknown', 'invalid_manifest')
    return ManifestMetadata('reachable', 'master_playlist', width=best[0], height=best[1],
                            fps=best[2], bandwidth=best[3], codecs=best[4], variants=variants)


def inspect_hls_metadata(url, headers=None, timeout=3, max_bytes=128 * 1024) -> ManifestMetadata:
    """GET one named HLS text manifest; return only sanitized declared metadata.

    No redirects, retries, subplaylists, segments, keys or media requests occur.
    TLS certificates are verified using the platform trust configuration.
    """
    if (isinstance(timeout, bool) or not isinstance(timeout, (float, int))
            or not math.isfinite(timeout) or timeout <= 0):
        raise ValueError('timeout must be positive and finite')
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ValueError('max_bytes must be a positive integer')
    connection = response = timer = None
    expired = threading.Event()
    deadline = time.monotonic() + timeout
    try:
        parts, request_headers = _prepare_request(url, headers)
        if parts.scheme.lower() == 'https':
            connection = HTTPSConnection(parts.hostname, parts.port, timeout=_remaining(deadline),
                                         context=ssl.create_default_context())
        else:
            connection = HTTPConnection(parts.hostname, parts.port, timeout=_remaining(deadline))
        connection.connect()
        transport = connection.sock
        transport.settimeout(_remaining(deadline))

        def expire():
            expired.set()
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        # Socket inactivity limits alone do not bound a peer dripping headers.
        timer = threading.Timer(_remaining(deadline), expire)
        timer.daemon = True
        timer.start()
        target = parts.path + ('?' + parts.query if parts.query else '')
        connection.request('GET', target, headers=request_headers)
        response = connection.getresponse()
        _remaining(deadline)
        if not 200 <= response.status < 300:
            return _status_result(response.status)
        text = _read_manifest(response, transport, deadline, max_bytes)
        return _parse_manifest(text)
    except _InspectionError as error:
        return ManifestMetadata('unknown', str(error))
    except (socket.timeout, TimeoutError):
        return ManifestMetadata('unknown', 'timeout')
    except ssl.SSLError:
        return ManifestMetadata('unknown', 'timeout' if expired.is_set() else 'tls_error')
    except (OSError, HTTPException):
        return ManifestMetadata('unknown', 'timeout' if expired.is_set() else 'network_error')
    except (ValueError, UnicodeError):
        return ManifestMetadata('unknown', 'invalid_url')
    finally:
        if timer is not None:
            timer.cancel()
        if response is not None:
            response.close()
        if connection is not None:
            connection.close()
