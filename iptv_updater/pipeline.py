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
from .catalog import parse_source_catalog
from .cleanup import coverage_preserved, deduplicate_transports
from .curated import (APP_PLAYLIST, APP_STATUS, HEALTH_STATE, build_feed, json_bytes,
                      load_health, previous_entries, request_key as health_request_key,
                      settings as feed_settings, update_health)
from .selection import channel_key, choose_candidate, same_channel
from .playlist import (Entry, Playlist, parse_playlist,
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
    header_mode: str = 'strict'
    legacy: bool = False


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
        settings['app_feed'] = feed_settings(settings.get('app_feed', {}))
        sources = []
        for item in settings['sources']:
            if not isinstance(item.get('enabled', True), bool):
                raise ValueError()
            if not item.get('enabled', True):
                continue
            source = Source(item['id'], item['url'], item.get('priority', 100),
                            item.get('allow_new', False), item.get('header_mode', 'strict'))
            if not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', source.id) or not _http_url(source.url):
                raise ValueError()
            if type(source.priority) is not int or not isinstance(source.allow_new, bool):
                raise ValueError()
            if source.header_mode not in ('strict', 'merge_preamble'):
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
                sources.append(Source(f'legacy-{number:03}', line.strip(), priority, False, legacy=True))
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
        playlist = parse_source_catalog(text, base_url=base_url, header_mode=source.header_mode)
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
    """Stage the complete publication and restore on a later write failure."""
    stage = Path(tempfile.mkdtemp(prefix='.iptv-update-stage-', dir=root))
    written = []
    preserve_recovery = False
    try:
        for name in proposed:
            (stage / name).parent.mkdir(parents=True, exist_ok=True)
            (stage / name).write_bytes(proposed[name])
            if originals[name] is not None:
                (stage / (name + '.backup')).write_bytes(originals[name])
        # A concurrent local edit must never be overwritten by a stale snapshot.
        if any(((root / name).read_bytes() if (root / name).exists() else None) != originals[name]
               for name in proposed):
            raise UpdateError('baseline_changed_during_update')
        for name in proposed:
            if proposed[name] != originals[name]:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                os.replace(stage / name, root / name)
                written.append(name)
    except OSError:
        for name in reversed(written):
            try:
                if originals[name] is None:
                    (root / name).unlink()
                else:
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
    if 'required_sources_total' in report:
        lines += [f"Publication source gate: {report['required_sources_ok']}/{report['required_sources_total']} configured catalogs parsed; legacy replacement sources are optional.", '']
    for name, counts in report['outputs'].items():
        lines.append(f"- {name}: {counts['before']} -> {counts['after']}; replaced={counts['replaced']}, added={counts['added']}, protected_retained={counts['protected_retained']}")
    if report['reasons']:
        lines += ['', 'Reasons: ' + ', '.join(report['reasons'])]
    failed = [s['id'] + ':' + s.get('reason', s['state']) for s in report['sources'] if s['state'] != 'ok']
    if failed:
        lines += ['', 'Failed source IDs: ' + ', '.join(failed)]
    if 'app_feed' in report:
        feed = report['app_feed']
        lines += ['', f"App catalog: {feed['channel_count']} channels; fresh={feed['fresh_channels']}, stale={feed['stale_channels']}, drop-guard-retained={feed['drop_guard_retained']}.",
                  'Confirmed unreachable and unsupported/protected transports are suppressed in the app catalog.']
    lines += ['', 'Existing entries are retained when unavailable or uncertain. No media body was downloaded.', '']
    (directory / 'summary.md').write_text('\n'.join(lines), encoding='utf-8')


def run_update(root, config_path, report_dir, *, client=None, check='head', workers=12,
               timeout=6, probe_limit=400, dry_run=False, quality_callback=None):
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
        feed_config = settings['app_feed']
        now = datetime.now(timezone.utc)
        if feed_config['enabled']:
            for name in (APP_PLAYLIST, APP_STATUS, HEALTH_STATE):
                path = root / name
                originals[name] = path.read_bytes() if path.exists() else None
            prior_feed = previous_entries(originals[APP_PLAYLIST])
            prior_health = load_health(root / HEALTH_STATE, now=now)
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
        client = client or CatalogClient(timeout=timeout, retries=1, per_host=2, head_redirects=5)
        report['sources_total'] = len(sources)
        with ThreadPoolExecutor(max_workers=workers) as executor:
            fetched = list(executor.map(lambda source: _fetch(source, client), sources))
        old_entries = [entry for name in OUTPUTS for entry in baselines[name].entries]
        old_names = {channel_key(entry) for entry in old_entries}
        candidates, index = [], defaultdict(list)
        for source, playlist, state, details in fetched:
            count = len(playlist.entries) if playlist else 0
            report['sources'].append({'id': source.id, 'state': state, 'entries': count, **details})
            if playlist is None:
                continue
            report['sources_ok'] += 1
            for entry in playlist.entries:
                if not channel_key(entry) or entry.protected or not _http_url(entry.url):
                    continue
                if channel_key(entry) not in old_names and not source.allow_new:
                    continue
                candidate = Candidate(entry, source)
                candidates.append(candidate)
                index[channel_key(entry)].append(candidate)
        # Legacy catalogs are optional replacement hints. A long obsolete
        # legacy list must not prevent healthy configured catalogs refreshing
        # the app, or allow legacy successes to mask all primary failures.
        required = [(source, playlist) for source, playlist, _, _ in fetched if not source.legacy]
        if not required:
            required = [(source, playlist) for source, playlist, _, _ in fetched]
        report['required_sources_total'] = len(required)
        report['required_sources_ok'] = sum(playlist is not None for _, playlist in required)
        if report['required_sources_ok'] / len(required) < settings.get('min_success_ratio', 0.2):
            raise UpdateError('source_success_below_threshold')
        for name in OUTPUTS:
            source = Source('existing-' + Path(name).stem, '', 100000, False)
            for entry in baselines[name].entries:
                if not entry.protected and _http_url(entry.url):
                    index[channel_key(entry)].append(Candidate(entry, source))
        probes = Probes(client, probe_limit, workers, check == 'head')
        app_todo = []
        priority_budget = probe_limit // 2
        if feed_config['enabled']:
            # Recheck the published app transports first, including those no
            # longer present upstream. Oldest-first persistence fairly rotates
            # catalogs larger than the daily reserve without starving a tail.
            app_todo = _unique_entries(prior_feed)
            app_todo.sort(key=lambda entry: (
                prior_health.get(health_request_key(entry, _headers), {}).get('checked_at_utc', ''),
                health_request_key(entry, _headers)))
            probes.run(app_todo, priority_budget)
        # Rotate the baseline window daily so a finite budget does not starve later entries.
        baseline_todo = _unique_entries(old_entries)
        baseline_budget = max(0, max(1, priority_budget) - len(probes.cache))
        if not feed_config['enabled']:
            baseline_budget = max(1, priority_budget)
        if baseline_todo:
            offset = (int(time.time() // 86400) * max(1, baseline_budget)) % len(baseline_todo)
            baseline_todo = baseline_todo[offset:] + baseline_todo[:offset]
        probes.run(baseline_todo, baseline_budget)
        replacement_todo = []
        for old in old_entries:
            if not old.protected and probes.get(old).state in ('reachable', 'unreachable'):
                replacement_todo.extend(c.entry for c in index[channel_key(old)]
                                        if same_channel(old, c.entry))
        if feed_config['enabled']:
            # A healthy app alternative does not authorize an archive edit.
            replacement_todo.extend(c.entry for c in candidates if channel_key(c.entry) in old_names)
        # Reserve room for newly discovered channels even when old feeds have many variants.
        probes.run(replacement_todo, max(1, probe_limit // 4), rotate=True)
        new_candidates = [c for c in candidates if c.source.allow_new and channel_key(c.entry) not in old_names]
        probes.run((c.entry for c in new_candidates), rotate=True)
        report['new_candidate_names'] = len({channel_key(c.entry) for c in new_candidates})
        proposed = {}
        for name in OUTPUTS:
            baseline = baselines[name]
            entries, replaced, upgraded = [], 0, 0
            for old in baseline.entries:
                chosen = old
                selection = choose_candidate(old, (c.entry for c in index[channel_key(old)]), probes.get,
                                             quality_callback=quality_callback)
                if selection.entry.lines != old.lines:
                    chosen = old.with_transport(selection.entry)
                    replaced += int(chosen.lines != old.lines)
                    upgraded += int(selection.reason == 'upgrade_declared_quality' and chosen.lines != old.lines)
                entries.append(chosen)
            added = 0
            if name == SUPPLEMENT:
                seen_names = set(old_names)
                for candidate in new_candidates:
                    entry = candidate.entry
                    if channel_key(entry) in seen_names or probes.get(entry).state != 'reachable':
                        continue
                    entries.append(entry)
                    seen_names.add(channel_key(entry))
                    added += 1
            entries, duplicates_removed = deduplicate_transports(entries)
            report['outputs'][name] = {
                'before': len(baseline.entries), 'after': len(entries),
                'replaced': replaced, 'added': added,
                'quality_upgraded': upgraded, 'duplicates_removed': duplicates_removed,
                'header_repaired': header_repairs[name],
                'protected_retained': sum(e.protected for e in baseline.entries),
            }
            if not coverage_preserved(baseline.entries, entries):
                raise UpdateError('channel_coverage_dropped')
            text = render_playlist(Playlist(baseline.header, tuple(entries)))
            if len(parse_playlist(text).entries) != len(entries):
                raise UpdateError('invalid_staged_playlist')
            # A no-op must preserve original bytes, including BOM/newline style.
            proposed[name] = (originals[name] if not replaced and not added and not duplicates_removed and not header_repairs[name]
                              else text.encode('utf-8'))
        states = Counter(result.state for result in probes.cache.values())
        report['probes'] = {'checked': len(probes.cache), 'limit': probe_limit, **dict(states),
                            'app_deferred': sum(_probe_key(e) not in probes.cache for e in app_todo),
                            'baseline_deferred': sum(_probe_key(e) not in probes.cache for e in _unique_entries(old_entries)),
                            'replacement_deferred': sum(_probe_key(e) not in probes.cache for e in _unique_entries(replacement_todo)),
                            'new_deferred': sum(_probe_key(e) not in probes.cache for e in _unique_entries(c.entry for c in new_candidates))}
        if report['outputs'][SUPPLEMENT]['added'] > settings.get('max_added_channels', 200):
            raise UpdateError('new_channel_limit_exceeded')
        if feed_config['enabled']:
            pool = [c.entry for c in candidates] + old_entries + list(prior_feed)
            observed = [(entry, probes.cache[_probe_key(entry)]) for entry in _unique_entries(pool)
                        if _probe_key(entry) in probes.cache]
            current_health = update_health(prior_health, observed, headers=_headers, now=now)
            feed, feed_status = build_feed(pool, prior_feed, current_health, supported=_probeable,
                                          headers=_headers, now=now, config=feed_config,
                                          quality=quality_callback)
            proposed[APP_PLAYLIST] = feed
            proposed[APP_STATUS] = json_bytes(feed_status)
            proposed[HEALTH_STATE] = json_bytes({'version': 1, 'entries': current_health})
            report['app_feed'] = feed_status
        changed = any(originals[name] != proposed[name] for name in proposed)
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
