"""Deterministic daily advertising analysis, separate from Telegram signals."""
from datetime import datetime, timedelta, timezone
from collections import Counter
import fcntl
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import math
from zoneinfo import ZoneInfo

MOSCOW = ZoneInfo('Europe/Moscow')


def target_month(stamp):
    """The reporting month is that of yesterday, in Moscow (aware input only)."""
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError('Timestamp requires explicit timezone')
    yesterday = stamp.astimezone(MOSCOW).date() - timedelta(days=1)
    return yesterday.year, yesterday.month


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def classify(snapshot):
    """Numeric daily rules only; never use the event SIG-021 error branch."""
    reason = None
    cid, block = snapshot.get('campaign_id'), snapshot.get('expected_blockid')
    if type(cid) is not int or not 1 <= cid <= 9223372036854775807:
        reason = 'campaign identity not confirmed'
    elif snapshot.get('error') or snapshot.get('errors'):
        reason = 'source error: ' + str(snapshot.get('error') or snapshot.get('errors'))
    elif not snapshot.get('cabinet') or type(block) is not int or block <= 0:
        reason = 'cabinet identity not confirmed'
    elif snapshot.get('status') not in ('активна', 'активна, без ФБО',
                                       'отключена временно', 'отключена',
                                       'приостановлена, ожидает ФБО'):
        reason = 'campaign status not confirmed'
    elif snapshot.get('drr_error') or not number(snapshot.get('drr')):
        reason = 'numeric DRR not confirmed'
    elif not number(snapshot.get('spend')) or not number(snapshot.get('orders_sum')):
        reason = 'numeric spend/orders not confirmed'
    elif snapshot['spend'] < 0 or snapshot['drr'] < 0 or snapshot['orders_sum'] <= 0:
        reason = 'nonnegative metrics and positive order base required'
    if reason:
        return {'assessment': 'excluded', 'trigger_codes': [], 'reason': reason}
    spend, drr = snapshot['spend'], snapshot['drr']
    codes = []
    if drr > .1 and spend > 3000:
        codes.append('SIG-021')
    if drr > .25 and spend > 1000:
        codes.append('SIG-022')
    return {'assessment': 'triggered' if codes else 'acceptable',
            'trigger_codes': codes,
            'reason': 'numeric threshold exceeded' if codes else 'both daily predicates false'}


# Load the unchanged sibling engine without importing credentials or transports.
_spec = importlib.util.spec_from_file_location('msp_advertising_daily_engine', Path(__file__).with_name('engine.py'))
assert _spec is not None and _spec.loader is not None
e = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = e
_spec.loader.exec_module(e)

SCHEMA = '''
CREATE TABLE IF NOT EXISTS advertising_daily_runs (
 day TEXT PRIMARY KEY, target_year INTEGER NOT NULL, target_month INTEGER NOT NULL,
 state TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT, result_json TEXT);
CREATE TABLE IF NOT EXISTS advertising_daily_observations (
 day TEXT NOT NULL REFERENCES advertising_daily_runs(day), identity TEXT NOT NULL,
 campaign_id INTEGER, cabinet TEXT, expected_blockid INTEGER,
 target_year INTEGER NOT NULL, target_month INTEGER NOT NULL, observed_at TEXT NOT NULL,
 campaign_status TEXT, assessment TEXT NOT NULL, trigger_codes_json TEXT NOT NULL,
 reason TEXT NOT NULL, inventory_json TEXT NOT NULL, snapshot_json TEXT NOT NULL,
 result_json TEXT NOT NULL, episode_id INTEGER REFERENCES advertising_episodes(id),
 PRIMARY KEY(day,identity));
'''


def initialize(dbpath):
    """Installer-only additive schema; never called by the runtime."""
    if not Path(dbpath).is_file():
        raise FileNotFoundError('Existing shared registry required')
    connection = sqlite3.connect(dbpath)
    try:
        connection.executescript(SCHEMA)
        connection.commit()
    finally:
        connection.close()


def safe(value):
    """Keep nonfinite raw inputs as explicit tagged values in strict JSON."""
    if type(value) is float and not math.isfinite(value):
        return {'nonfinite_number': repr(value)}
    if isinstance(value, dict):
        return {key: safe(v) for key, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [safe(v) for v in value]
    return value


def dumps(value):
    return e.dumps(safe(value))


class DailyWorker:
    """No scheduler, migration, Telegram admission or delivery.

    Google must implement prepare_period(month,store,run_key), inventory(),
    snapshot(cid), apply(cid,expected). Its snapshot/apply must revalidate the
    selected period and settled imports before returning or writing.
    """
    def __init__(self, store, google, pause, config, clock=None, transport=None, resume=None):
        self.store, self.google, self.pause = store, google, pause
        self.config = dict(config)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        # Accepted for the common entry-point signature; intentionally unused.
        self.transport = transport
        self.resume = resume

    def run(self):
        stamp = self.clock()
        month = target_month(stamp)
        day = stamp.astimezone(MOSCOW).date().isoformat()
        base = {'day': day, 'month': list(month)}
        if self.config.get('enabled') is not True or self.config.get('mode') != 'live':
            return dict(base, status='disabled')
        with open(str(self.store.path) + '.advertising.lock', 'a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return dict(base, status='busy')
            prior = self.store.rows('SELECT * FROM advertising_daily_runs WHERE day=?', (day,))
            if prior:
                return json.loads(prior[0]['result_json']) if prior[0]['result_json'] else dict(base, status='blocked', reason='unfinished daily run; manual reconciliation required')
            self.day, self.month, self.stamp = day, month, stamp.isoformat()
            self.run_key = 'advertising:daily:' + day
            with self.store.connect() as c:
                c.execute('INSERT INTO advertising_daily_runs(day,target_year,target_month,state,started_at) VALUES(?,?,?,?,?)', (day, *month, 'claimed', self.stamp))
            try:
                if self.config.get('resume_enabled') is True and not callable(self.resume):
                    raise ValueError('Owned-pause recovery stage required when enabled')
                self.google.prepare_period(month, self.store, self.run_key)
                inventory = self.google.inventory()
                if not isinstance(inventory, list) or not all(isinstance(s, dict) for s in inventory):
                    raise ValueError('complete inventory list required')
                frequencies = Counter(dumps(s.get('campaign_id')) for s in inventory)
                grouped = {}
                for snapshot in inventory:
                    identity = dumps([snapshot.get('expected_blockid'), snapshot.get('cabinet'), snapshot.get('campaign_id')])
                    grouped.setdefault(identity, []).append(snapshot)
                candidates = []
                for rows in grouped.values():
                    snapshot = rows[0]
                    if frequencies[dumps(snapshot.get('campaign_id'))] > 1:
                        snapshot = dict(snapshot, error='duplicate campaign identity in inventory', duplicate_rows=rows)
                    candidate = self.observe(snapshot)
                    if candidate:
                        candidates.append(candidate)
                for candidate in candidates:
                    self.process_candidate(*candidate)
                observations = self.store.rows('SELECT assessment,result_json FROM advertising_daily_observations WHERE day=?', (day,))
                counts = dict(Counter(o['assessment'] for o in observations))
                for status, count in Counter(json.loads(o['result_json'])['status'] for o in observations).items():
                    if status != 'observed':
                        counts[status] = count
                counts['observed'] = len(observations)
                result: dict = dict(base, status='completed', counts=counts)
                if self.config.get('resume_enabled') is True:
                    assert callable(self.resume)
                    result['resume'] = self.resume(day,month)
            except Exception as exc:
                result = dict(base, status='blocked', reason=str(exc), error=e.error_info(exc))
            with self.store.connect() as c:
                c.execute('UPDATE advertising_daily_runs SET state=?,finished_at=?,result_json=? WHERE day=?', (result['status'], self.clock().isoformat(), dumps(result), day))
            return result

    def observe(self, snapshot):
        classification = classify(snapshot)
        if classification['assessment'] == 'acceptable' and snapshot['status'] not in e.ACTIVE:
            classification = dict(classification, assessment='recovered_candidate',
                                  reason=('acceptable while paused; owned-pause list evaluated after complete inventory'
                                          if self.config.get('resume_enabled') is True else
                                          'acceptable while paused; observation only, never automatic resume'))
        cid = snapshot.get('campaign_id')
        valid_cid = cid if type(cid) is int and 1 <= cid <= 9223372036854775807 else None
        identity = dumps([snapshot.get('expected_blockid'), snapshot.get('cabinet'), cid])
        result = {'status': 'observed', 'detail': classification['reason']}
        if valid_cid is not None and snapshot.get('status') not in e.ACTIVE:
            episodes = self.store.rows('SELECT * FROM advertising_episodes WHERE campaign_id=? ORDER BY id DESC LIMIT 1', (cid,))
            if episodes:
                previous = episodes[0]
                result['prior_pause'] = {'episode_id': previous['id'], 'snapshot': json.loads(previous['snapshot_json']), 'result': json.loads(previous['result_json'] or '{}'), 'pause_state': previous['pause_state']}
            else:
                prior = self.orphan_pause(cid)
                if prior:
                    result['prior_pause'] = prior
        with self.store.connect() as c:
            c.execute('INSERT INTO advertising_daily_observations(day,identity,campaign_id,cabinet,expected_blockid,target_year,target_month,observed_at,campaign_status,assessment,trigger_codes_json,reason,inventory_json,snapshot_json,result_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                      (self.day, identity, valid_cid,
                       snapshot.get('cabinet'), snapshot.get('expected_blockid'), *self.month,
                       snapshot.get('observed_at') or self.stamp, snapshot.get('status'),
                       classification['assessment'], dumps(classification['trigger_codes']),
                       classification['reason'], dumps(snapshot), dumps(snapshot), dumps(result)))
        self.store.event(None, valid_cid, None,
                         'daily_observation', {'day': self.day, 'month': self.month,
                                               'snapshot': safe(snapshot), **classification})
        if classification['assessment'] == 'triggered' and snapshot['status'] in e.ACTIVE:
            return snapshot, identity, classification['trigger_codes'][0]
        return None

    def orphan_pause(self, cid):
        """Manual receipts have no engine episode; never bypass them by date."""
        episodes = {str(r['id']) for r in self.store.rows('SELECT id FROM advertising_episodes')}
        for effect in self.store.effect_states():
            if 'mcp_pause' not in effect['kind']:
                continue
            if effect['key'].startswith('pause:') and effect['key'][6:] in episodes:
                continue
            receipt = json.loads(effect['receipt_json'] or '{}')
            response = receipt.get('response') or {}
            manual_key = effect['key'].split(':')
            key_matches = len(manual_key) == 3 and manual_key[0] == 'manual-test' and manual_key[1] == str(cid)
            if receipt.get('campaign_id') == cid or response.get('campaign_id') == cid or key_matches:
                return effect
        return None

    def process_candidate(self, original, identity, code):
        blocker = self.orphan_pause(original['campaign_id'])
        if blocker:
            result = {'status': 'blocked', 'detail': 'manual/orphan pause requires explicit reconciliation', 'prior_pause': blocker}
            with self.store.connect() as c:
                c.execute('UPDATE advertising_daily_observations SET result_json=?,reason=? WHERE day=? AND identity=?', (dumps(result), result['detail'], self.day, identity))
            self.store.event(None, original['campaign_id'], None, 'daily_pause_blocked', result)
            return
        worker = self

        class GoogleGuard:
            first = None
            assessment = None

            def snapshot(self, cid):
                current = worker.google.snapshot(cid)
                if self.first is None:
                    self.first = current
                    self.assessment = classify(current)
                    if any(current.get(key) != original.get(key) for key in ('campaign_id', 'cabinet', 'expected_blockid')):
                        self.assessment = {'assessment': 'excluded', 'trigger_codes': [], 'reason': 'campaign/cabinet drift from inventory'}
                    if self.assessment['assessment'] == 'excluded':
                        raise ValueError(self.assessment['reason'])
                    if self.assessment['trigger_codes']:
                        source['signal_type'] = self.assessment['trigger_codes'][0]
                if any(current.get(key) != original.get(key) for key in ('campaign_id', 'cabinet', 'expected_blockid')):
                    raise ValueError('campaign/cabinet drift from inventory')
                return current

            def apply(self, cid, expected):
                return worker.google.apply(cid, expected)

        guard = GoogleGuard()

        class Runtime(e.Runtime):
            def finish_item(self, item, snapshot, result, episode=None):
                # No advertising_sources/items row exists; NULL update is a
                # deliberate no-op. Keep the engine's exact history behavior.
                snapshot = snapshot or guard.first or original
                super().finish_item(item, safe(snapshot), result, episode)
                classification = guard.assessment or {'assessment': 'excluded', 'trigger_codes': []}
                with worker.store.connect() as c:
                    c.execute('UPDATE advertising_daily_observations SET snapshot_json=?,result_json=?,episode_id=?,reason=?,assessment=?,trigger_codes_json=?,campaign_status=? WHERE day=? AND identity=?',
                              (dumps(snapshot), dumps(result), episode, result['detail'], classification['assessment'], dumps(classification['trigger_codes']), snapshot.get('status'), worker.day, identity))

        config = dict(self.config)
        config.setdefault('cutoff_at', self.stamp)
        runtime = Runtime(self.store, guard, self.pause, None, None, config)
        source = {'id': None, 'signal_type': code,
                  'source_json': dumps({'date_utc': self.stamp, 'daily_day': self.day})}
        item = {'source_id': None, 'campaign_id': original['campaign_id'], 'episode_id': None}
        runtime.process(source, item)
