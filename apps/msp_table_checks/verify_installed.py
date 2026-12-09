"""Read-only release/live comparison; optional exact replay against private backups.

No network, source collection, model invocation or Telegram operations.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[2]
APP = Path(__file__).resolve().parent
MANIFEST = REPO / 'deploy/table-checks/release.json'


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ValueError('MODULE_SPEC')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def verify_payload(manifest):
    for relative, expected in manifest['payload_sha256'].items():
        if sha(REPO / relative) != expected:
            raise ValueError('PUBLIC_PAYLOAD_DRIFT: ' + relative)


def replay_reviews(manifest, baseline):
    for item in manifest['private_review_patches']:
        source = baseline / item['baseline']
        if sha(source) != item['before_sha256']:
            raise ValueError('PRIVATE_BASELINE_DRIFT: ' + item['target'])
        with tempfile.TemporaryDirectory(prefix='table-review-replay-') as tmp:
            target = Path(tmp) / item['target']
            target.write_bytes(source.read_bytes())
            subprocess.run(['git', 'apply', '--unidiff-zero', str(REPO / item['patch'])],
                           cwd=tmp, check=True, capture_output=True)
            if sha(target) != item['after_sha256']:
                raise ValueError('PATCH_REPLAY_MISMATCH: ' + item['target'])


def verify_live(manifest, day=None):
    for item in manifest['installed_files']:
        if sha(item['target']) != item['sha256']:
            raise ValueError('INSTALLED_DRIFT: ' + item['target'])
    root = Path(manifest['state_root'])
    registry = json.loads((root / 'release/registry.json').read_text())
    example = json.loads((APP / 'registry.example.json').read_text())
    if len(registry['sources']) != len(example['sources']):
        raise ValueError('PRIVATE_REGISTRY_COVERAGE')
    for source, expected in zip(registry['sources'], example['sources']):
        expected['book'] = source['book']
        if source.get('kind') in ('latest_date', 'monthly_report', 'column_presence', 'economy_reports'):
            expected['gid'] = source['gid']
    if registry != example:
        raise ValueError('PRIVATE_REGISTRY_CONTRACT')
    pins = json.loads((root / 'release/integrations.json').read_text())
    for entry in pins.values():
        if sha(entry['path']) != entry['sha256']:
            raise ValueError('PRIVATE_HELPER_DRIFT')
    runtime = load('_published_table_runtime', root / 'release/runtime.py')
    result = runtime.verify(root, day)
    review_base = Path(manifest['review_root'])
    reviews = load('_published_review_schedule', review_base / 'verify_external.py')
    reviews.verify_schedule(SimpleNamespace(BASE=review_base),
                            json.loads((review_base / 'policy.json').read_text()))
    for unit, fragments in manifest['expected_user_timers'].items():
        props = subprocess.check_output(['systemctl', '--user', 'show', unit,
                 '-p', 'ActiveState', '-p', 'UnitFileState', '-p', 'TimersCalendar'], text=True)
        if not all(fragment in props for fragment in fragments):
            raise ValueError('TIMER_DRIFT: ' + unit)
    finance = subprocess.check_output(['systemctl', 'show', 'msp-report-api-collect.timer',
                                       '-p', 'TimersCalendar'], text=True)
    if '09:00:00 Europe/Moscow' not in finance:
        raise ValueError('INDEPENDENT_FINANCIAL_SCHEDULE')
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--day')
    parser.add_argument('--review-baseline', type=Path)
    args = parser.parse_args()
    manifest = json.loads(MANIFEST.read_text())
    verify_payload(manifest)
    result = {'payload_verified': True}
    if args.review_baseline:
        replay_reviews(manifest, args.review_baseline)
        result['private_patches_replayed_exactly'] = True
    if args.live:
        result['live'] = verify_live(manifest, args.day)
        result['reviews_0910_verified'] = True
        result['independent_finance_0900_verified'] = True
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
