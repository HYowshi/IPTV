"""Compare local IPTV catalogs using cached metadata; performs no network I/O."""
import argparse
from pathlib import Path
import sys

from iptv_updater.catalog import parse_source_catalog
from iptv_updater.comparison import cached_health, cached_quality, compare_catalogs, load_cache, write_report
from iptv_updater.pipeline import OUTPUTS
from iptv_updater.playlist import parse_playlist, repair_redundant_headers


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('.'))
    parser.add_argument('--source-path', type=Path, required=True)
    parser.add_argument('--source-id', default='all-in-one-http')
    parser.add_argument('--udp-source-path', type=Path)
    parser.add_argument('--health-cache', type=Path, default=Path('.iptv-update/channel-comparison/health.json'))
    parser.add_argument('--quality-cache', type=Path)
    parser.add_argument('--report-dir', type=Path, default=Path('.iptv-update/comparison-report'))
    args = parser.parse_args(argv)
    root = args.root.resolve()
    def local(path):
        return path if path.is_absolute() else root / path
    try:
        baselines = {name: parse_playlist(repair_redundant_headers((root / name).read_text(encoding='utf-8-sig'))) for name in OUTPUTS}
        sources = {args.source_id: parse_source_catalog(local(args.source_path).read_text(encoding='utf-8-sig'), header_mode='merge_preamble')}
        if args.udp_source_path:
            sources['all-in-one-udp'] = parse_source_catalog(local(args.udp_source_path).read_text(encoding='utf-8-sig'), header_mode='merge_preamble')
        report = compare_catalogs(baselines, sources, cached_health(load_cache(local(args.health_cache))),
                                 cached_quality(load_cache(local(args.quality_cache))) if args.quality_cache else None)
        paths = write_report(report, local(args.report_dir))
    except (OSError, UnicodeError, ValueError):
        print('Comparison failed: local catalog or report path is invalid.', file=sys.stderr)
        return 1
    summary = report['summary']
    print(f"Offline comparison: {summary['baseline_entries']} baseline entries; {summary['actionable_replacements']} actionable replacements; {summary['health'].get('unknown', 0)} unknown.")
    for kind, path in paths.items():
        print(f'{kind}: {path}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
