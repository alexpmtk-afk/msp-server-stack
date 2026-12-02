"""Owner-authorized recovery of OUR confirmed performance pauses only.

Invoked under the existing advertising lock, after the daily period/snapshot
preflight. All receipts/history stay in the shared signal registry. No scheduler,
model calls, independent vendor polling, historical imports or mutation retries.
"""
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
import fcntl
import json
import math
import os
from pathlib import Path
import sqlite3
import tempfile
from zoneinfo import ZoneInfo

POLICY = 'MSP_ADVERTISING_OWNED_RESUME_V1_20261202'
MSK = ZoneInfo('Europe/Moscow')
SCHEMA = '''
CREATE TABLE IF NOT EXISTS advertising_resume_watch (
 episode_id INTEGER PRIMARY KEY REFERENCES advertising_episodes(id),
 campaign_id INTEGER NOT NULL, cabinet TEXT NOT NULL, expected_blockid INTEGER NOT NULL,
 paused_at TEXT NOT NULL, enrolled_at TEXT NOT NULL, state TEXT NOT NULL,
 pause_snapshot_json TEXT NOT NULL, pause_receipt_json TEXT NOT NULL,
 last_checked_at TEXT, last_snapshot_json TEXT, result_json TEXT);
'''


def initialize(path):
    """Installer-only additive schema; never migrate inside the daily runtime."""
    if not Path(path).is_file():
        raise FileNotFoundError('Existing shared registry required')
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.executescript(SCHEMA)


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def instant(value):
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError('Explicit timezone required')
    return stamp


def numeric(value):
    return type(value) in (int, float) and math.isfinite(value)


def atomic(path, value):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.resume-budget-')
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class ResumeRunner:
    def __init__(self, store, google, call, config, *, budget_root, clock=None, quality_check=None):
        self.store, self.google, self.call = store, google, call
        self.config = dict(config)
        self.budget_root = Path(budget_root)
        self.clock = clock or (lambda: datetime.now(MSK))
        self.quality_check = quality_check

    def authorized(self):
        return (self.config.get('enabled') is True and self.config.get('mode') == 'live'
                and self.config.get('resume_enabled') is True
                and self.config.get('resume_policy') == POLICY
                and bool(self.config.get('resume_authorized_at')))

    def enroll(self):
        cutoff = instant(self.config['resume_authorized_at'])
        episodes = self.store.rows('''SELECT p.* FROM advertising_episodes p
            WHERE p.id=(SELECT MAX(q.id) FROM advertising_episodes q WHERE q.campaign_id=p.campaign_id)
            AND p.pause_state='paused' AND p.inactive_verified=1 AND p.google_state='verified'
            ORDER BY p.id''')
        for episode in episodes:
            if instant(episode['created_at']) < cutoff or not episode['finished_at']:
                continue
            snap = json.loads(episode['snapshot_json'])
            result = json.loads(episode['result_json'] or '{}')
            effects = self.store.rows("SELECT * FROM advertising_effects WHERE key=? AND kind='mcp_pause' AND state='done'", ('pause:'+str(episode['id']),))
            if len(effects) != 1:
                continue
            receipt = json.loads(effects[0]['receipt_json'] or '{}')
            if (receipt.get('status') != 'paused' or result.get('status') != 'paused'
                    or result.get('google_verified') is not True
                    or type(receipt.get('campaign_id')) is not int
                    or receipt['campaign_id'] != episode['campaign_id']
                    or type(receipt.get('blockid')) is not int
                    or receipt['blockid'] != snap.get('expected_blockid')
                    or snap.get('campaign_id') != episode['campaign_id']
                    or snap.get('status') not in ('активна', 'активна, без ФБО')
                    or snap.get('import_status') != 'активна'
                    or receipt.get('changed') is False
                    or not snap.get('cabinet')):
                continue
            with self.store.connect() as c:
                inserted = c.execute('''INSERT OR IGNORE INTO advertising_resume_watch
                    (episode_id,campaign_id,cabinet,expected_blockid,paused_at,enrolled_at,state,pause_snapshot_json,pause_receipt_json)
                    VALUES(?,?,?,?,?,?,?,?,?)''',
                    (episode['id'],episode['campaign_id'],snap['cabinet'],snap['expected_blockid'],
                     effects[0]['finished_at'],self.clock().isoformat(),'watching',dumps(snap),dumps(receipt))).rowcount
            if inserted:
                self.store.event(None, episode['campaign_id'], episode['id'], 'resume_watch_enrolled',
                                 {'policy':POLICY,'paused_at':effects[0]['finished_at'],'pause_snapshot':snap,'pause_receipt':receipt})

    def eligibility(self, watch, snapshot, day, month):
        old = json.loads(watch['pause_snapshot_json'])
        if day <= instant(watch['paused_at']).astimezone(MSK).date().isoformat():
            return 'wait_next_daily_analysis'
        if any(snapshot.get(k) != old.get(k) for k in ('campaign_id','cabinet','expected_blockid')):
            return 'identity_conflict'
        if snapshot.get('status') != 'отключена временно':
            return 'manual_or_external_status'
        if snapshot.get('resume_controls') != old.get('resume_controls') or not isinstance(snapshot.get('resume_controls'), dict):
            return 'manual_controls_changed_or_unknown'
        if snapshot.get('import_status') != 'на паузе':
            return 'import_pause_status_unconfirmed'
        fbo = snapshot.get('fbo_available')
        if old.get('status') == 'активна' and (not numeric(fbo) or fbo <= 0):
            return 'original_fbo_requirement_not_met'
        expected = f'{month[0]:04d}-{month[1]:02d}'
        if old.get('analysis_period_verified') is not True or snapshot.get('analysis_period_verified') is not True:
            return 'comparison_period_not_verified'
        if old.get('analysis_month') != expected or snapshot.get('analysis_month') != expected:
            return 'incomparable_month'
        if snapshot.get('sku') in (None,'') or old.get('sku') != snapshot.get('sku'):
            return 'incomparable_campaign_sku'
        if snapshot.get('drr_formula') != old.get('drr_formula'):
            return 'computation_base_changed'
        for field in ('drr','spend','orders_sum'):
            before = old.get('raw_cells',{}).get(field,{})
            after = snapshot.get('raw_cells',{}).get(field,{})
            if before.get('userEnteredValue',{}).get('formulaValue') != after.get('userEnteredValue',{}).get('formulaValue'):
                return 'computation_base_changed'
        if snapshot.get('error') or snapshot.get('errors') or snapshot.get('drr_error') or old.get('drr_error'):
            return 'source_error'
        if not all(numeric(snapshot.get(k)) for k in ('drr','spend','orders_sum')) or not numeric(old.get('drr')) or not numeric(old.get('spend')):
            return 'numeric_metrics_unconfirmed'
        drr, spend = snapshot['drr'], snapshot['spend']
        if drr < 0 or spend < 0 or snapshot['orders_sum'] <= 0:
            return 'metric_base_invalid'
        if (drr > .1 and spend > 3000) or (drr > .25 and spend > 1000):
            return 'threshold_still_exceeded'
        if drr >= old['drr'] or spend < old['spend']:
            return 'comparable_drr_improvement_not_confirmed'
        return None

    def save(self, watch, snapshot, result, state=None):
        with self.store.connect() as c:
            c.execute('''UPDATE advertising_resume_watch SET state=COALESCE(?,state),
                         last_checked_at=?,last_snapshot_json=?,result_json=? WHERE episode_id=?''',
                      (state,self.clock().isoformat(),dumps(snapshot),dumps(result),watch['episode_id']))
        self.store.event(None,watch['campaign_id'],watch['episode_id'],'resume_daily_result',result)
        return dict(result, campaign_id=watch['campaign_id'], cabinet=watch['cabinet'])

    def process(self, watch, day, month):
        cid, eid = watch['campaign_id'], watch['episode_id']
        snapshot = self.google.snapshot(cid)
        reason = self.eligibility(watch,snapshot,day,month)
        if reason:
            terminal = reason in ('identity_conflict','manual_or_external_status','manual_controls_changed_or_unknown')
            return self.save(watch,snapshot,{'status':'held','reason':reason},'manual_hold' if terminal else None)
        try:
            quality = (self.quality_check(snapshot,day,self.clock()) if callable(self.quality_check)
                       else {'fresh':False,'issues':['quality context unavailable']})
        except Exception as exc:
            quality = {'fresh':False,'issues':['quality context unavailable'],'error_type':type(exc).__name__}
        # Context only: no invented causal link, threshold or automatic veto
        # based on a complaint/status observation date. Explicit manual holds
        # are enforced separately and cannot be waived by improving DRR.
        self.store.event(None,cid,eid,'resume_quality_context',quality)
        key = 'resume:'+str(eid)
        # Same lock and files as the 06:30 read probe. Resume includes a vendor
        # status read; never spend its budget as though this were only a write.
        self.budget_root.mkdir(mode=0o700,parents=True,exist_ok=True)
        with (self.budget_root/'probe.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            budget = self.budget_root/('vendor-'+str(watch['expected_blockid'])+'.json')
            stamp = self.clock().timestamp()
            if budget.exists() and stamp < json.loads(budget.read_text())['next_at']:
                return self.save(watch,snapshot,{'status':'held','reason':'vendor_cooldown'})
            fresh = self.google.snapshot(cid)
            reason = self.eligibility(watch,fresh,day,month)
            if reason:
                return self.save(watch,fresh,{'status':'held','reason':reason})
            if any(fresh.get(k) != snapshot.get(k) for k in ('drr','spend','orders_sum','analysis_month','sku')):
                return self.save(watch,fresh,{'status':'held','reason':'metrics_changed_before_resume'})
            if not self.store.claim(key,'mcp_resume'):
                return self.save(watch,fresh,{'status':'unknown','reason':'previous_resume_claim_no_replay'},'unknown')
            atomic(budget,{'next_at':stamp+4320,'day':day,'campaign_id':cid,'phase':'RESUME_CLAIMED'})
            self.save(watch,fresh,{'status':'submitting','policy':POLICY},'submitting')
            try:
                response = self.call(cid,expected_blockid=watch['expected_blockid'],authorized=True)
            except Exception as exc:
                response = {'status':'unknown','error_type':type(exc).__name__}
            self.store.receipt(key,'done',response)
            retry = response.get('retry_after')
            delay = max(3600,float(retry)) if isinstance(retry,(int,float)) and not isinstance(retry,bool) and math.isfinite(retry) and retry >= 0 else 3600
            atomic(budget,{'next_at':self.clock().timestamp()+delay,'day':day,'campaign_id':cid,'phase':'RESUME_COMPLETED'})
        status = response.get('status')
        good = (type(response.get('campaign_id')) is int and response['campaign_id'] == cid
                and type(response.get('blockid')) is int and response['blockid'] == watch['expected_blockid']
                and (status == 'resumed' or (status == 'active' and response.get('changed') is False)))
        if not good:
            final = status if status in ('failed','unchanged') else 'unknown'
            return self.save(watch,fresh,{'status':final,'response':response},final)
        result = {'status':'resumed' if status == 'resumed' else 'already_active','response':response,
                  'before_drr':json.loads(watch['pause_snapshot_json'])['drr'],'drr':fresh['drr'],
                  'spend':fresh['spend'],'orders_sum':fresh['orders_sum'],'analysis_month':fresh['analysis_month'],
                  'google_verified':False}
        # Save confirmed WB outcome before any Google operation. A Google
        # failure or process death can never authorize another resume.
        self.save(watch,fresh,result,'resumed')
        gkey = 'resume-google:'+str(eid)
        target = json.loads(watch['pause_snapshot_json'])['status']
        try:
            if self.store.claim(gkey,'google_resume_status'):
                raw = self.google.apply_resume(cid,fresh,target)
                self.store.receipt(gkey,'sent',{'raw':raw})
            checked = self.google.snapshot(cid)
            ok = (checked.get('campaign_id') == cid and checked.get('expected_blockid') == watch['expected_blockid']
                  and checked.get('cabinet') == watch['cabinet'] and checked.get('status') == target)
            self.store.receipt(gkey,'verified' if ok else 'unknown',{'readback':checked})
            result['google_verified'] = ok
        except Exception as exc:
            result['google_error'] = type(exc).__name__
            self.store.receipt(gkey,'unknown',{'error_type':type(exc).__name__})
        return self.save(watch,fresh,result,'resumed')

    def run(self, day, month):
        if not self.authorized():
            return {'status':'disabled','counts':{},'items':[]}
        stamp = instant(self.clock().isoformat()).astimezone(MSK)
        yesterday = stamp.date()-timedelta(days=1)
        if day != stamp.date().isoformat() or tuple(month) != (yesterday.year,yesterday.month) or (stamp.hour,stamp.minute) < (9,45):
            return {'status':'blocked','reason':'daily_context_mismatch','counts':{},'items':[]}
        self.enroll()
        rows = self.store.rows("SELECT * FROM advertising_resume_watch WHERE state='watching' ORDER BY paused_at,episode_id")
        items = []
        for watch in rows:
            # Never revive an older pause after a newer episode or unknown command.
            latest = self.store.rows('SELECT MAX(id) AS id FROM advertising_episodes WHERE campaign_id=?',(watch['campaign_id'],))[0]['id']
            if latest != watch['episode_id']:
                items.append(self.save(watch,{}, {'status':'held','reason':'superseded_pause'},'manual_hold'))
                continue
            try:
                items.append(self.process(watch,day,month))
            except Exception as exc:
                # A claim is irreversible even when receipt persistence fails.
                claimed = self.store.rows('SELECT key FROM advertising_effects WHERE key=?',('resume:'+str(watch['episode_id']),))
                items.append(self.save(watch,{}, {'status':'unknown' if claimed else 'held','error_type':type(exc).__name__},'unknown' if claimed else None))
        return {'status':'completed','counts':dict(Counter(i['status'] for i in items)),'items':items}
