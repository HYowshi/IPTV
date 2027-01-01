"""Offline catalog comparison using supplied facts, with redacted reports.

No network clients are constructed here. Reachable means cached HEAD
reachability; quality is a declaration, never verified playback or media.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import csv
import hashlib
import json
import math
from pathlib import Path
import re
from urllib.parse import urlsplit

from .network import HealthResult
from .pipeline import _headers, _probeable
from .selection import Quality, channel_key, choose_candidate, declared_quality, same_channel

_STATES = frozenset(('reachable', 'unreachable', 'unknown'))
_SAFE_REASONS = frozenset(('ok', 'not_found', 'gone', 'unauthorized', 'forbidden',
    'method_not_allowed', 'rate_limited', 'server_error', 'http_error', 'timeout',
    'network_error', 'tls_error', 'invalid_url', 'unsupported_scheme',
    'invalid_headers', 'redirect', 'redirect_limit', 'unsafe_redirect',
    'not_checked', 'fixture', 'protected', 'unsupported_transport', 'cache_missing',
    'cache_stale', 'cache_invalid', 'callback_error', 'unknown_reason',
    'error_content', 'invalid_content_type'))
_URI = re.compile(r'(?i)\b[a-z][a-z0-9+.-]*://[^\s<>]*')
_SECRET = re.compile(r'(?i)\b(?:authorization|password|token|api[_-]?key|license[_-]?key)\s*[:=]\s*[^\s,;]+')


def _public(value):
    text = _SECRET.sub('[redacted]', _URI.sub('[redacted]', str(value)))
    return ''.join(character if ord(character) >= 32 and ord(character) != 127 else ' ' for character in text)


def request_key(entry):
    """Private cache identity, including the complete modeled HTTP headers."""
    payload = json.dumps([entry.url, sorted(_headers(entry).items())], ensure_ascii=True, separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf8')).hexdigest()


def _guard(entry):
    if entry.protected:
        return HealthResult('unknown', 'protected')
    if not _probeable(entry):
        return HealthResult('unknown', 'unsupported_transport')
    return None


def _health(value):
    state = getattr(value, 'state', None)
    reason = getattr(value, 'reason', None)
    status = getattr(value, 'status', None)
    if not isinstance(state, str) or state not in _STATES or (status is not None and (type(status) is not int or not 100 <= status <= 599)):
        return HealthResult('unknown', 'cache_invalid')
    if not isinstance(reason, str) or reason not in _SAFE_REASONS:
        return HealthResult('unknown', 'unknown_reason', status)
    return HealthResult(state, reason, status)


def cached_health(cache, *, now=None, max_age=timedelta(hours=12)):
    """Build a no-I/O callback; invalid, old, or missing facts stay unknown."""
    now = now or datetime.now(timezone.utc)
    def lookup(entry):
        guard = _guard(entry)
        if guard is not None:
            return guard
        value = cache.get(request_key(entry)) if isinstance(cache, dict) else None
        if value is None:
            return HealthResult('unknown', 'cache_missing')
        if not isinstance(value, dict):
            return HealthResult('unknown', 'cache_invalid')
        try:
            checked = datetime.fromisoformat(value['checked_at_utc'].replace('Z', '+00:00'))
            if checked.tzinfo is None or now.tzinfo is None:
                raise ValueError()
            age = now - checked
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            return HealthResult('unknown', 'cache_invalid')
        if age < timedelta(0) or age > max_age:
            return HealthResult('unknown', 'cache_stale')
        state, status = value.get('state'), value.get('status')
        if state == 'reachable' and (type(status) is not int or not 200 <= status <= 299):
            return HealthResult('unknown', 'cache_invalid')
        if state == 'unreachable' and status not in (404, 410):
            return HealthResult('unknown', 'cache_invalid')
        return _health(HealthResult(value.get('state'), value.get('reason'), value.get('status')))
    return lookup


def _quality(value, fallback):
    if not isinstance(value, Quality):
        return fallback
    height, fps, bitrate = value.height, value.fps, value.bitrate
    if height is not None and (type(height) is not int or not 144 <= height <= 8640):
        return fallback
    if fps is not None and (type(fps) not in (int, float) or not math.isfinite(fps) or not 1 <= fps <= 240):
        return fallback
    if bitrate is not None and (type(bitrate) is not int or not 10000 <= bitrate <= 200000000):
        return fallback
    codec = value.codec if value.codec in ('h264', 'hevc', 'av1', 'vp9', 'mpeg2', None) else None
    label = value.label if isinstance(value.label, str) and re.fullmatch(r'(?:unknown|SD|HD|FHD|UHD|4K|8K|[0-9]{3,4}p)', value.label) else 'unknown'
    evidence = value.evidence if value.evidence in ('unknown', 'catalog_metadata', 'name_label', 'manifest_metadata', 'hls_master_manifest', 'hls_manifest', 'cached_metadata') else 'cached_metadata'
    return Quality(height, fps, bitrate, codec, label, evidence)


def cached_quality(cache):
    """Use local publisher declarations when supplied, otherwise catalog labels."""
    def lookup(entry):
        fallback = declared_quality(entry)
        if entry.protected or not _probeable(entry):
            return fallback
        value = cache.get(request_key(entry)) if isinstance(cache, dict) else None
        if not isinstance(value, dict):
            return fallback
        try:
            quality = Quality(**{key: value.get(key) for key in ('height', 'fps', 'bitrate', 'codec', 'label', 'evidence')})
            return _quality(quality, fallback)
        except (TypeError, ValueError):
            return fallback
    return lookup


def load_cache(path):
    """Read local metadata only; accept a plain mapping or common wrapper keys."""
    try:
        path = Path(path)
        if path.stat().st_size > 64 * 1024 * 1024:
            return {}
        value = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, UnicodeError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    for key in ('entries', 'results', 'health', 'cache'):
        if isinstance(value.get(key), dict):
            value = value[key]
            break
    return {key: item for key, item in value.items() if re.fullmatch(r'[a-fA-F0-9]{64}', key)}


def _protocol(entry):
    try:
        scheme = urlsplit(entry.url).scheme.casefold()
    except ValueError:
        return 'invalid'
    return scheme if scheme in ('http', 'https', 'udp', 'rtp', 'rtsp', 'rtmp', 'rtmps', 'file') else 'other'


def _diagnostics(catalogs):
    transports, urls = defaultdict(list), defaultdict(list)
    for kind, name, playlist in catalogs:
        for index, entry in enumerate(playlist.entries, 1):
            transports[(entry.url, tuple(sorted(_headers(entry).items())))].append((kind, name, index, entry))
            urls[entry.url].append(entry)
    exact_groups, extra_entries, duplicate_pairs, conflict_groups, conflict_pairs = 0, 0, 0, 0, 0
    for entries in transports.values():
        duplicate_members, pairs = set(), 0
        for i, left in enumerate(entries):
            for j in range(i + 1, len(entries)):
                if same_channel(left[3], entries[j][3]):
                    pairs += 1
                    duplicate_members.update((i, j))
        if pairs:
            # Connected channel groups preserve all original rows; this is diagnostic only.
            distinct = []
            for i in sorted(duplicate_members):
                if not any(same_channel(entries[i][3], candidate) for candidate in distinct):
                    distinct.append(entries[i][3])
            exact_groups += len(distinct)
            extra_entries += len(duplicate_members) - len(distinct)
            duplicate_pairs += pairs
    for entries in urls.values():
        conflicts = sum(not same_channel(left, right)
                        for i, left in enumerate(entries) for right in entries[i + 1:])
        conflict_groups += bool(conflicts)
        conflict_pairs += conflicts
    cross = []
    for i, (left_kind, left_name, left) in enumerate(catalogs):
        left_index = defaultdict(list)
        for li, entry in enumerate(left.entries):
            left_index[channel_key(entry)].append((li, entry))
        for right_kind, right_name, right in catalogs[i + 1:]:
            pairs, matched_left, matched_right = 0, set(), set()
            for ri, entry in enumerate(right.entries):
                for li, other in left_index.get(channel_key(entry), ()):
                    if same_channel(other, entry):
                        pairs += 1
                        matched_left.add(li)
                        matched_right.add(ri)
            cross.append({'left': _public(left_name), 'left_kind': left_kind, 'right': _public(right_name),
                'right_kind': right_kind, 'matching_pairs': pairs,
                'matched_left_entries': len(matched_left), 'matched_right_entries': len(matched_right)})
    return {'cross_catalog_same_channel': cross,
        'exact_duplicates': {'groups': exact_groups, 'extra_entries': extra_entries, 'pairs': duplicate_pairs},
        'shared_url_conflicts': {'groups': conflict_groups, 'conflicting_pairs': conflict_pairs}}


def compare_catalogs(baselines, sources, health_callback, quality_callback=None):
    """Return every baseline row and conservative recommendations, without I/O.

    Source insertion order is the tie priority, followed by all baseline
    entries. No entry is added, deleted, modified, or considered playable.
    """
    health_values, quality_values = {}, {}
    def health(entry):
        if entry not in health_values:
            guard = _guard(entry)
            if guard is not None:
                health_values[entry] = guard
            else:
                try:
                    health_values[entry] = _health(health_callback(entry))
                except Exception:
                    health_values[entry] = HealthResult('unknown', 'callback_error')
        return health_values[entry]
    def quality(entry):
        if entry not in quality_values:
            fallback = declared_quality(entry)
            try:
                value = quality_callback(entry) if quality_callback and not entry.protected else fallback
                quality_values[entry] = _quality(value, fallback)
            except Exception:
                quality_values[entry] = fallback
        return quality_values[entry]
    catalogs = [('baseline', name, value) for name, value in baselines.items()]
    catalogs += [('source', name, value) for name, value in sources.items()]
    candidates, references = defaultdict(list), {}
    for kind, name, value in catalogs[len(baselines):] + catalogs[:len(baselines)]:
        for index, entry in enumerate(value.entries, 1):
            candidates[channel_key(entry)].append(entry)
            references.setdefault(id(entry), (name, index))
    rows = []
    for name, baseline in baselines.items():
        for index, entry in enumerate(baseline.entries, 1):
            before = health(entry)
            choice = choose_candidate(entry, candidates[channel_key(entry)], health, quality_callback=quality)
            chosen = choice.entry
            selected_name, selected_index = (name, index) if chosen is entry else references[id(chosen)]
            after = health(chosen)
            rows.append({'file': _public(name), 'index': index, 'channel': _public(entry.name),
                'canonical_key': _public(channel_key(entry)), 'health': before.state,
                'reason': before.reason, 'status': before.status, 'decision': choice.reason,
                'selected_source': _public(selected_name), 'selected_index': selected_index,
                'selected_channel': _public(chosen.name), 'selected_health': after.state,
                'selected_reason': after.reason, 'selected_status': after.status,
                'quality_before': asdict(quality(entry)), 'quality_after': asdict(quality(chosen)),
                'protected': entry.protected})
    descriptions = {'baseline': [], 'source': []}
    for kind, name, value in catalogs:
        descriptions[kind].append({'file' if kind == 'baseline' else 'id': _public(name),
            'entries': len(value.entries), 'canonical_channels': len({channel_key(e) for e in value.entries}),
            'protocols': dict(Counter(_protocol(e) for e in value.entries)),
            'health': dict(Counter(health(e).state for e in value.entries)),
            'unknown_reasons': dict(Counter(health(e).reason for e in value.entries if health(e).state == 'unknown')),
            'protected': sum(e.protected for e in value.entries)})
    return {'schema_version': 1, 'status': 'comparison_only',
        'generated_at_utc': datetime.now(timezone.utc).isoformat(),
        'scope': 'Offline metadata comparison; cached HEAD reachability and declared quality only. No playback verification.',
        'summary': {'baseline_entries': len(rows), 'source_entries': sum(len(v.entries) for v in sources.values()),
            'health': dict(Counter(row['health'] for row in rows)),
            'decisions': dict(Counter(row['decision'] for row in rows)),
            'unknown_reasons': dict(Counter(row['reason'] for row in rows if row['health'] == 'unknown')),
            'actionable_replacements': sum(row['decision'] in ('replace_unreachable', 'upgrade_declared_quality') for row in rows),
            'not_found_entries': sum(row['status'] == 404 for row in rows)},
        'baselines': descriptions['baseline'], 'sources': descriptions['source'],
        'diagnostics': _diagnostics(catalogs), 'rows': rows}


def _markdown(value):
    text = _public(value).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    return re.sub(r'([\\`*_{}\[\]()#+.!|~-])', r'\\\1', text)


def _csv_value(value):
    text = _public(value)
    return "'" + text if text.lstrip().startswith(('=', '+', '-', '@')) else text


def write_report(report, directory):
    """Write JSON, a full CSV, and reviewable Markdown; never write playlists."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    paths = {'json': directory / 'report.json', 'csv': directory / 'comparison.csv',
             'markdown': directory / 'summary.md'}
    paths['json'].write_text(json.dumps(report, ensure_ascii=True, indent=2) + '\n', encoding='utf-8')
    fields = ('file', 'index', 'channel', 'canonical_key', 'health', 'reason', 'status',
        'decision', 'selected_source', 'selected_index', 'selected_channel', 'selected_health',
        'selected_reason', 'selected_status', 'protected', 'quality_before', 'quality_after')
    with paths['csv'].open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in report['rows']:
            writer.writerow({key: _csv_value(json.dumps(row[key], ensure_ascii=True) if isinstance(row.get(key), dict)
                             else '' if row.get(key) is None else row.get(key, '')) for key in fields})
    summary = report['summary']
    lines = ['# Offline IPTV comparison', '', report['scope'], '',
        f"Baseline entries: {summary['baseline_entries']}; source entries: {summary['source_entries']}.",
        f"Actionable replacements: {summary['actionable_replacements']}; HTTP 404 entries: {summary['not_found_entries']}.", '',
        '## Health and decisions', '']
    for category in ('health', 'decisions', 'unknown_reasons'):
        lines.append(f"- {category}: " + (', '.join(f'{_markdown(key)}={value}' for key, value in summary[category].items()) or 'none'))
    lines += ['', '## Catalog diagnostics', '']
    for catalog in report['baselines'] + report['sources']:
        lines.append(f"- {_markdown(catalog.get('file', catalog.get('id')))}: {catalog['entries']} entries; protocols {_markdown(json.dumps(catalog['protocols']))}; health {_markdown(json.dumps(catalog['health']))}.")
    for key in ('exact_duplicates', 'shared_url_conflicts'):
        lines.append(f"- {key}: {_markdown(json.dumps(report['diagnostics'][key]))}")
    for item in report['diagnostics']['cross_catalog_same_channel']:
        lines.append(f"- {_markdown(item['left'])} / {_markdown(item['right'])}: {item['matching_pairs']} same-channel pairs ({item['matched_left_entries']} / {item['matched_right_entries']} entries).")
    def table(title, selected):
        lines.extend(['', '## ' + title, ''])
        if not selected:
            lines.append('None.')
            return
        lines.extend(['| File | Index | Channel | Health / HTTP | Decision | Selected source / index | Selected channel | Quality before / after |',
                      '| --- | ---: | --- | --- | --- | --- | --- | --- |'])
        for row in selected:
            values = [row['file'], row['index'], row['channel'], f"{row['health']} / {row['status'] or '-'}",
                row['decision'], f"{row['selected_source']} / {row['selected_index']}", row['selected_channel'],
                f"{row['quality_before']['label']} ({row['quality_before']['evidence']}) / {row['quality_after']['label']} ({row['quality_after']['evidence']})"]
            lines.append('| ' + ' | '.join(_markdown(value) for value in values) + ' |')
    table('Actionable replacements', [row for row in report['rows'] if row['decision'] in ('replace_unreachable', 'upgrade_declared_quality')])
    table('HTTP 404 rows', [row for row in report['rows'] if row['status'] == 404])
    table('Complete baseline coverage', report['rows'])
    lines += ['', 'All baseline rows are retained. Recommendations are for review; no catalog was modified.', '']
    paths['markdown'].write_text('\n'.join(lines), encoding='utf-8')
    return paths
