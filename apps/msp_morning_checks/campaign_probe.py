"""One verified random campaign per day; durable read admission and vendor budget."""
from datetime import date
import fcntl
import json
import os
from pathlib import Path
import random
import sqlite3
import tempfile
import time

BLOCKS = {'UW': 1, 'LM': 2, 'НМБ': 3}
COOLDOWN = 3600


def atomic(path, value):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.probe-')
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def known_campaigns(day, db='/opt/mcp/data/msp/msp_signal_registry.sqlite3'):
    requested = date.fromisoformat(day)
    connection = sqlite3.connect('file:' + str(db) + '?mode=ro', uri=True)
    try:
        connection.execute('PRAGMA query_only=ON')
        latest = connection.execute('SELECT MAX(day) FROM advertising_daily_observations WHERE day<=?', (day,)).fetchone()[0]
        if latest is None or not 0 <= (requested - date.fromisoformat(latest)).days <= 7:
            return []
        rows = connection.execute('SELECT campaign_id,cabinet,snapshot_json FROM advertising_daily_observations WHERE day=?', (latest,)).fetchall()
    finally:
        connection.close()
    grouped, conflicted, active = {}, set(), set()
    for cid, cabinet, raw in rows:
        snapshot = json.loads(raw)
        blockid = BLOCKS.get(cabinet)
        if type(cid) is not int or not 1 <= cid <= 9223372036854775807 or blockid is None:
            if type(cid) is int:
                conflicted.add(cid)
            continue
        if snapshot.get('campaign_id') != cid or snapshot.get('expected_blockid') != blockid:
            conflicted.add(cid)
            continue
        grouped.setdefault(cid, set()).add(blockid)
        if snapshot.get('status') in ('активна', 'активна, без ФБО'):
            active.add(cid)
    return [{'campaign_id': cid, 'blockid': next(iter(blocks)), 'source_day': latest}
            for cid, blocks in sorted(grouped.items()) if len(blocks) == 1 and cid not in conflicted and (not active or cid in active)]


class CampaignProbe:
    def __init__(self, root, *, candidates=known_campaigns, call, clock=time.time, choose=None):
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.candidates, self.call, self.clock = candidates, call, clock
        self.choose = choose or random.SystemRandom().choice

    def _selection(self, day):
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError('Invalid day')
        path = self.root / (day + '.json')
        if path.exists():
            return path, json.loads(path.read_text())
        candidates = self.candidates(day)
        valid = [x for x in candidates if type(x.get('campaign_id')) is int and
                 1 <= x['campaign_id'] <= 9223372036854775807 and type(x.get('blockid')) is int and x['blockid'] in (1, 2, 3)]
        if not valid:
            raise ValueError('NO_VERIFIED_CAMPAIGN')
        selected = self.choose(valid)
        state = {'day': day, **selected, 'phase': 'SELECTED'}
        atomic(path, state)
        return path, state

    def arguments(self, day):
        with (self.root / 'probe.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            _, selected = self._selection(day)
            return {'campaign_id': selected['campaign_id']}

    def read(self, day, arguments):
        with (self.root / 'probe.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            path, selected = self._selection(day)
            if arguments != {'campaign_id': selected['campaign_id']}:
                raise ValueError('Probe identity mismatch')
            if 'response' in selected:
                return {**selected['response'], '_probe_reused': True}
            if selected['phase'] == 'STARTED':
                return {'structuredContent': {'status': 'blocked'}, '_probe_not_checked': 'CAMPAIGN_PREVIOUS_READ_UNCERTAIN'}
            budget_path = self.root / ('vendor-' + str(selected['blockid']) + '.json')
            stamp = self.clock()
            if budget_path.exists() and stamp < json.loads(budget_path.read_text())['next_at']:
                return {'structuredContent': {'status': 'blocked'}, '_probe_not_checked': 'CAMPAIGN_VENDOR_COOLDOWN'}
            atomic(budget_path, {'next_at': stamp + COOLDOWN + 720, 'day': day, 'campaign_id': selected['campaign_id'], 'phase': 'CLAIMED'})
            selected.update(phase='STARTED', checked_at=stamp)
            atomic(path, selected)  # Durable admission before any provider sender.
            result = self.call(selected['campaign_id'], expected_blockid=selected['blockid'])
            finished = self.clock()
            good = (result.get('status') in ('ready', 'completed', 'active', 'paused') and
                    result.get('campaign_id') == selected['campaign_id'] and result.get('blockid') == selected['blockid'] and
                    type(result.get('campaign_status_id')) is int and isinstance(result.get('status_label'), str))
            response = {'structuredContent': result, 'isError': not good,
                        '_probe_checked_at': finished, '_probe_reused': False,
                        '_probe_campaign_id': selected['campaign_id'], '_probe_blockid': selected['blockid']}
            selected.update(phase='COMPLETED', checked_at=finished, response=response)
            atomic(path, selected)
            retry = result.get('retry_after')
            delay = max(COOLDOWN, retry) if isinstance(retry, (int, float)) else COOLDOWN
            atomic(budget_path, {'next_at': finished + delay, 'day': day, 'campaign_id': selected['campaign_id'], 'phase': 'COMPLETED'})
            return response
