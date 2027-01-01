"""Conservative catalog updates: retain channels, stage changes, publish together."""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urldefrag, urlsplit

from .network import CatalogClient, CatalogError, HealthResult
from .playlist import (Entry, Playlist, compatible_entries, parse_playlist,
                       render_playlist, repair_redundant_headers)

OUTPUTS = ('IPTV_Master.m3u', 'Vietnam_HBO_Final.m3u')
SUPPLEMENT = OUTPUTS[1]
UNKNOWN = HealthResult('unknown', 'not_checked', None)
HTTP_OPTIONS = {'http-user-agent': 'User-Agent', 'http-referrer': 'Referer',
                'http-referer': 'Referer', 'http-origin': 'Origin'}


class UpdateError(Exception):
    """Carries only a fixed public reason, never an upstream exception."""


@dataclass(frozen=True)
class Source:
    id: str
    url: str
    priority: int = 100
    allow_new: bool = False


@dataclass(frozen=True)
class Candidate:
    entry: Entry
    source: Source


def _http_url(url):
    try:
        parts = urlsplit(url)
        return parts.scheme in ('http', 'https') and bool(parts.hostname) and not (
            parts.username or parts.password or '|' in url or any(ord(c) < 32 for c in url))
    except ValueError:
        return False


def _settings(root, config_path):
    try:
        settings = json.loads(Path(config_path).read_text(encoding='utf-8-sig'))
        if settings.get('version') != 1:
            raise ValueError()
        ratio = settings.get('min_success_ratio', 0.2)
        limit = settings.get('max_added_channels', 200)
        if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not 0 < ratio <= 1:
            raise ValueError()
        if isinstance(limit, bool) or not isinstance(limit, int) or not 0 <= limit <= 2000:
            raise ValueError()
        sources = []
        for item in settings['sources']:
            if not isinstance(item.get('enabled', True), bool):
                raise ValueError()
            if not item.get('enabled', True):
                continue
            source = Source(item['id'], item['url'], item.get('priority', 100), item.get('allow_new', False))
            if not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', source.id) or not _http_url(source.url):
                raise ValueError()
            if type(source.priority) is not int or not isinstance(source.allow_new, bool):
                raise ValueError()
            sources.append(source)
        if not isinstance(settings.get('legacy_enabled', False), bool):
            raise ValueError()
        if settings.get('legacy_enabled', False):
            legacy = (root / settings.get('legacy_file', 'M3U_list.txt')).resolve()
            if not legacy.is_relative_to(root):
                raise ValueError()
            for number, line in enumerate(legacy.read_text(encoding='utf-8-sig').splitlines(), 1):
                line = line.strip()
                if not line or line.startswith('#'):
                    continue
                priority = 1000 + number
                if '|' in line:
                    line, suffix = line.rsplit('|', 1)
                    priority = int(suffix.strip())
                if not _http_url(line.strip()):
                    raise ValueError()
                sources.append(Source(f'legacy-{number:03}', line.strip(), priority, False))
        sources.sort(key=lambda s: (s.priority, s.id))
        unique, seen, ids = [], set(), set()
        for source in sources:
            if source.id in ids:
                raise ValueError()
            ids.add(source.id)
            url = urldefrag(source.url)[0]
            if url not in seen:
                unique.append(source)
                seen.add(url)
        if not unique or len(unique) > 256:
            raise ValueError()
        return settings, unique
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise UpdateError('invalid_source_config') from None


def _fetch(source, client):
    try:
        if callable(getattr(client, 'fetch_catalog_document', None)):
            document = client.fetch_catalog_document(source.url)
            text, base_url = document.text, document.base_url
        else:
            text, base_url = client.fetch_catalog(source.url), source.url
        playlist = parse_playlist(text, base_url=base_url)
        if not playlist.entries:
            return source, None, 'empty_catalog', {}
        return source, playlist, 'ok', {}
    except CatalogError as error:
        return source, None, 'catalog_fetch_failed', {'reason': error.reason, 'http_status': error.status}
    except (ValueError, UnicodeError):
        return source, None, 'invalid_catalog', {}
    except Exception:
        # Do not expose third party URLs, credentials or response bodies in CI.
        return source, None, 'catalog_fetch_failed', {}


def _headers(entry):
    headers = {}
    for line in entry.lines:
        if line.upper().startswith('#EXTVLCOPT:') and '=' in line:
            key, value = line.split(':', 1)[1].split('=', 1)
            if key.strip().lower() in HTTP_OPTIONS and not any(ord(c) < 32 for c in value):
                headers[HTTP_OPTIONS[key.strip().lower()]] = value
    return headers


def _probeable(entry):
    if entry.protected or not _http_url(entry.url):
        return False
    for line in entry.lines:
        tag = line.lstrip().split(':', 1)[0].upper()
        if tag.startswith(('#HTTP', '#EXTHTTP', '#EXTHEADER')):
            return False
        if tag == '#EXTVLCOPT':
            payload = line.split(':', 1)[1] if ':' in line else ''
            option = payload.split('=', 1)[0].strip().lower()
            if option.startswith('http') and option not in HTTP_OPTIONS:
                return False
            if option in HTTP_OPTIONS and ('=' not in payload or any(
                    ord(c) < 32 or ord(c) == 127 for c in payload.split('=', 1)[-1])):
                return False
    return True


def _probe_key(entry):
    return entry.url, tuple(sorted(_headers(entry).items()))


def _unique_entries(entries):
    seen = set()
    result = []
    for entry in entries:
        if not _probeable(entry):
            continue
        key = _probe_key(entry)
        if key not in seen:
            seen.add(key)
            result.append(entry)
    return result


class Probes:
    def __init__(self, client, limit, workers, enabled):
        self.client, self.limit, self.workers = client, limit, workers
        self.enabled, self.cache = enabled, {}

    def get(self, entry):
        if not _probeable(entry):
            return UNKNOWN
        return self.cache.get(_probe_key(entry), UNKNOWN)

    def run(self, entries, limit=None, *, rotate=False):
        if not self.enabled:
            return
        available = max(0, self.limit - len(self.cache))
        if limit is not None:
            available = min(available, limit)
        todo = [entry for entry in _unique_entries(entries) if _probe_key(entry) not in self.cache]
        if rotate and todo and available:
            offset = (int(time.time() // 86400) * available) % len(todo)
            todo = todo[offset:] + todo[:offset]
        todo = todo[:available]

        def check(entry):
            try:
                return self.client.head(entry.url, headers=_headers(entry))
            except Exception:
                return HealthResult('unknown', 'probe_failed', None)

        with ThreadPoolExecutor(max_workers=self.workers) as executor:
            for entry, health in zip(todo, executor.map(check, todo)):
                self.cache[_probe_key(entry)] = health


def _publish(root, originals, proposed):
    """Stage/validate both files before replacing; restore on a later write failure."""
    stage = Path(tempfile.mkdtemp(prefix='.iptv-update-stage-', dir=root))
    written = []
    preserve_recovery = False
    try:
        for name in OUTPUTS:
            (stage / name).write_bytes(proposed[name])
            (stage / (name + '.backup')).write_bytes(originals[name])
        # A concurrent local edit must never be overwritten by a stale snapshot.
        if any((root / name).read_bytes() != originals[name] for name in OUTPUTS):
            raise UpdateError('baseline_changed_during_update')
        for name in OUTPUTS:
            if proposed[name] != originals[name]:
                os.replace(stage / name, root / name)
                written.append(name)
    except OSError:
        for name in reversed(written):
            try:
                os.replace(stage / (name + '.backup'), root / name)
            except OSError:
                preserve_recovery = True
        raise UpdateError('publish_recovery_required' if preserve_recovery else 'publish_failed_rolled_back') from None
    finally:
        if not preserve_recovery:
            shutil.rmtree(stage, ignore_errors=True)


def _write_report(report, directory):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'report.json').write_text(json.dumps(report, indent=2, ensure_ascii=True) + '\n', encoding='utf-8')
    lines = ['## IPTV update', '', f"Status: **{report['status']}**", '',
             f"Catalogs: {report.get('sources_ok', 0)}/{report.get('sources_total', 0)} parsed successfully.",
             f"Potential new channel names: {report.get('new_candidate_names', 0)} (not yet verified as playable).",
             f"HEAD probes: {report.get('probes', {}).get('checked', 0)} (reachability only; no playback guarantee).", '']
    for name, counts in report['outputs'].items():
        lines.append(f"- {name}: {counts['before']} -> {counts['after']}; replaced={counts['replaced']}, added={counts['added']}, protected_retained={counts['protected_retained']}")
    if report['reasons']:
        lines += ['', 'Reasons: ' + ', '.join(report['reasons'])]
    failed = [s['id'] + ':' + s.get('reason', s['state']) for s in report['sources'] if s['state'] != 'ok']
    if failed:
        lines += ['', 'Failed source IDs: ' + ', '.join(failed)]
    lines += ['', 'Existing entries are retained when unavailable or uncertain. No media body was downloaded.', '']
    (directory / 'summary.md').write_text('\n'.join(lines), encoding='utf-8')


def run_update(root, config_path, report_dir, *, client=None, check='head', workers=12,
               timeout=6, probe_limit=400, dry_run=False):
    root, report_dir = Path(root).resolve(), Path(report_dir).resolve()
    report = {'version': 1, 'checked_at_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
              'status': 'blocked', 'reasons': [], 'sources': [], 'outputs': {},
              'sources_total': 0, 'sources_ok': 0, 'probes': {'checked': 0}}
    try:
        if check not in ('head', 'none') or (check == 'none' and not dry_run):
            raise UpdateError('metadata_only_requires_dry_run')
        if not 1 <= workers <= 32 or not 1 <= timeout <= 30 or not 0 <= probe_limit <= 5000:
            raise UpdateError('invalid_limits')
        settings, sources = _settings(root, config_path)
        originals, baselines, header_repairs = {}, {}, {}
        for name in OUTPUTS:
            try:
                raw = (root / name).read_bytes()
                if len(raw) > 16 * 1024 * 1024:
                    raise ValueError()
                original_text = raw.decode('utf-8-sig')
                repaired = repair_redundant_headers(original_text)
                baseline = parse_playlist(repaired)
                if not baseline.entries:
                    raise ValueError()
                originals[name], baselines[name] = raw, baseline
                header_repairs[name] = repaired != original_text
            except (OSError, UnicodeError, ValueError):
                raise UpdateError('invalid_baseline') from None
        client = client or CatalogClient(timeout=timeout, retries=1, per_host=2)
        report['sources_total'] = len(sources)
        with ThreadPoolExecutor(max_workers=workers) as executor:
            fetched = list(executor.map(lambda source: _fetch(source, client), sources))
        old_entries = [entry for name in OUTPUTS for entry in baselines[name].entries]
        old_names = {entry.normalized_name for entry in old_entries}
        candidates, index = [], defaultdict(list)
        for source, playlist, state, details in fetched:
            count = len(playlist.entries) if playlist else 0
            report['sources'].append({'id': source.id, 'state': state, 'entries': count, **details})
            if playlist is None:
                continue
            report['sources_ok'] += 1
            for entry in playlist.entries:
                if not entry.normalized_name or entry.protected or not _http_url(entry.url):
                    continue
                if entry.normalized_name not in old_names and not source.allow_new:
                    continue
                candidate = Candidate(entry, source)
                candidates.append(candidate)
                index[entry.normalized_name].append(candidate)
        if report['sources_ok'] / len(sources) < settings.get('min_success_ratio', 0.2):
            raise UpdateError('source_success_below_threshold')
        probes = Probes(client, probe_limit, workers, check == 'head')
        # Rotate the baseline window daily so a finite budget does not starve later entries.
        baseline_todo = _unique_entries(old_entries)
        baseline_budget = max(1, probe_limit // 2)
        if baseline_todo:
            offset = (int(time.time() // 86400) * baseline_budget) % len(baseline_todo)
            baseline_todo = baseline_todo[offset:] + baseline_todo[:offset]
        probes.run(baseline_todo, baseline_budget)
        replacement_todo = []
        for old in old_entries:
            if not old.protected and probes.get(old).state == 'unreachable':
                replacement_todo.extend(c.entry for c in index[old.normalized_name]
                                        if compatible_entries(old, c.entry))
        # Reserve room for newly discovered channels even when old feeds have many variants.
        probes.run(replacement_todo, max(1, probe_limit // 4), rotate=True)
        new_candidates = [c for c in candidates if c.source.allow_new and c.entry.normalized_name not in old_names]
        probes.run((c.entry for c in new_candidates), rotate=True)
        report['new_candidate_names'] = len({c.entry.normalized_name for c in new_candidates})
        proposed = {}
        for name in OUTPUTS:
            baseline = baselines[name]
            entries, replaced = [], 0
            for old in baseline.entries:
                chosen = old
                if not old.protected and probes.get(old).state == 'unreachable':
                    for candidate in index[old.normalized_name]:
                        if compatible_entries(old, candidate.entry) and probes.get(candidate.entry).state == 'reachable':
                            chosen = old.with_transport(candidate.entry)
                            replaced += int(chosen.lines != old.lines)
                            break
                entries.append(chosen)
            added = 0
            if name == SUPPLEMENT:
                seen_names = set(old_names)
                for candidate in new_candidates:
                    entry = candidate.entry
                    if entry.normalized_name in seen_names or probes.get(entry).state != 'reachable':
                        continue
                    entries.append(entry)
                    seen_names.add(entry.normalized_name)
                    added += 1
            report['outputs'][name] = {
                'before': len(baseline.entries), 'after': len(entries),
                'replaced': replaced, 'added': added,
                'header_repaired': header_repairs[name],
                'protected_retained': sum(e.protected for e in baseline.entries),
            }
            if len(entries) < len(baseline.entries):
                raise UpdateError('channel_count_dropped')
            text = render_playlist(Playlist(baseline.header, tuple(entries)))
            if len(parse_playlist(text).entries) != len(entries):
                raise UpdateError('invalid_staged_playlist')
            # A no-op must preserve original bytes, including BOM/newline style.
            proposed[name] = (originals[name] if not replaced and not added and not header_repairs[name]
                              else text.encode('utf-8'))
        states = Counter(result.state for result in probes.cache.values())
        report['probes'] = {'checked': len(probes.cache), 'limit': probe_limit, **dict(states),
                            'baseline_deferred': sum(_probe_key(e) not in probes.cache for e in _unique_entries(old_entries)),
                            'replacement_deferred': sum(_probe_key(e) not in probes.cache for e in _unique_entries(replacement_todo)),
                            'new_deferred': sum(_probe_key(e) not in probes.cache for e in _unique_entries(c.entry for c in new_candidates))}
        if report['outputs'][SUPPLEMENT]['added'] > settings.get('max_added_channels', 200):
            raise UpdateError('new_channel_limit_exceeded')
        changed = any(originals[name] != proposed[name] for name in OUTPUTS)
        if dry_run:
            report['status'] = 'dry_run'
        elif changed:
            _publish(root, originals, proposed)
            report['status'] = 'updated'
        else:
            report['status'] = 'unchanged'
    except UpdateError as error:
        report['reasons'].append(str(error))
    except Exception:
        report['reasons'].append('unexpected_update_error')
    _write_report(report, report_dir)
    return report
