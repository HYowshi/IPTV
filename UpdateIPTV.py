#!/usr/bin/env python3
"""Update channel catalogs without fetching provider media bodies."""
import argparse
from pathlib import Path

from iptv_updater.pipeline import run_update


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('.'))
    parser.add_argument('--config', type=Path, default=Path('iptv_sources.json'))
    parser.add_argument('--report-dir', type=Path, default=Path('.iptv-update'))
    parser.add_argument('--check', choices=('head', 'none'), default='head')
    parser.add_argument('--workers', type=int, default=12)
    parser.add_argument('--timeout', type=float, default=6)
    parser.add_argument('--probe-limit', type=int, default=400)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    root = args.root.resolve()
    config = args.config if args.config.is_absolute() else root / args.config
    directory = args.report_dir if args.report_dir.is_absolute() else root / args.report_dir
    report = run_update(root, config, directory, check=args.check, workers=args.workers,
                        timeout=args.timeout, probe_limit=args.probe_limit, dry_run=args.dry_run)
    print(f"IPTV update: {report['status']}; catalogs={report['sources_ok']}/{report['sources_total']}; HEAD={report['probes']['checked']}")
    if report['reasons']:
        print('Reasons: ' + ', '.join(report['reasons']))
    return 2 if report['status'] == 'blocked' else 0


if __name__ == '__main__':
    raise SystemExit(main())
