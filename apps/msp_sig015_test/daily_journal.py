"""Day-scoped Google journal upsert; internal history remains append-only.

Identity: Moscow day + marketplace + cabinet + literal SKU. New signal delivery
and stock operations are NOT deduplicated by this journal presentation policy.
"""
import json,re,math
from datetime import datetime
from decimal import Decimal,InvalidOperation
from zoneinfo import ZoneInfo
try:
    from .google_journal import GoogleJournal as LegacyJournal,CASE4_ACTION,_json,valid_case_action
except ImportError:
    from google_journal import GoogleJournal as LegacyJournal,CASE4_ACTION,_json,valid_case_action

class DailyGoogleJournal(LegacyJournal):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.db.execute('''CREATE TABLE IF NOT EXISTS sig015_google_daily_claims(
            item_key TEXT PRIMARY KEY,day TEXT NOT NULL,identity_json TEXT NOT NULL,
            state TEXT NOT NULL,payload_json TEXT NOT NULL,baseline_json TEXT NOT NULL,
            operation TEXT NOT NULL,target_range TEXT,receipt_json TEXT NOT NULL,evidence_json TEXT NOT NULL)''')
        self.db.commit()

    @staticmethod
    def day(value):
        for fmt in ('%d.%m.%y','%d.%m.%Y'):
            try:return datetime.strptime(str(value).strip(),fmt).date().isoformat()
            except ValueError:pass
        return None

    @staticmethod
    def same(left,right):
        if left[1:6]!=right[1:6] or left[9]!=right[9]:return False
        def amount(v):
            if v is None or v=='':return None
            try:return Decimal(str(v).replace(' ','').replace(',','.'))
            except InvalidOperation:return str(v)
        return all(amount(left[i])==amount(right[i]) for i in (6,7,8))

    def matching(self,rows,day,identity):
        return [(n,row) for n,row in enumerate(rows,1) if n>1 and self.day(row[0])==day and row[1:4]==identity]

    def row(self,item,evidence,action):
        identity=self._identity(item);cat=evidence.get('catalog',{})
        snapshot=evidence.get('source_snapshot',{}).get('sheet_snapshot',{})
        source=snapshot.get('values') if snapshot.get('state')=='matched' and snapshot.get('identity')==identity else None
        article=cat.get('internal_article') or (source[3] if source else item.get('article',''))
        name=cat.get('product_name') or (source[4] if source else item.get('name',''))
        result=[self._now().astimezone(ZoneInfo('Europe/Moscow')).strftime('%d.%m.%y'),*identity,article,name]
        for key,index in (('company',5),('fbs',6),('fbo',7)):
            known=evidence.get('accounted',{}).get(key) or evidence.get('actual',{}).get(key)
            # Source snapshot is audit context, never a substitute for final
            # observations after actions. Unknown final quantity uses accounted0.
            quantity=known.get('quantity') if known else 0
            if quantity not in ('',None) and (type(quantity) not in (int,float) or not math.isfinite(quantity)) and not isinstance(quantity,str):
                raise ValueError('Invalid journal quantity')
            result.append('' if quantity is None else quantity)
        result.append(action);return result

    def settle(self,key,state,reason,**extra):
        claim=self.db.execute('SELECT operation,target_range FROM sig015_google_daily_claims WHERE item_key=?',(key,)).fetchone()
        receipt=dict(state=state,reason=reason,operation=claim[0],target_range=claim[1],item_key=key,checked_at=self._now().isoformat(),**extra)
        with self._transaction():
            self.db.execute('UPDATE sig015_google_daily_claims SET state=?,receipt_json=? WHERE item_key=?',(state,_json(receipt),key))
            self._event(key,receipt)
        return receipt

    def append(self,item,evidence,action):
        item=dict(item);identity=self._identity(item)
        if not isinstance(action,str) or not action:return dict(state='failed',reason='Action required')
        if not valid_case_action(evidence,action):return dict(state='failed',reason='Noncanonical matrix action')
        expected=self.row(item,evidence,action);today=self.day(expected[0])
        for legacy_key,payload in self.db.execute("SELECT item_key,payload_json FROM sig015_google_journal WHERE state IN ('uncertain','conflict')"):
            prior=json.loads(payload)
            if self.day(prior[0])==today and prior[1:4]==identity:
                # Reconcile the old append protocol, never resend it or replace
                # its potentially existing row under a new daily claim.
                if super().reconcile(legacy_key)['state']!='confirmed':
                    return dict(state='uncertain',reason='Prior legacy journal write unresolved; no daily overwrite')
        old=self.db.execute('SELECT payload_json,state,receipt_json FROM sig015_google_daily_claims WHERE item_key=?',(item['item_key'],)).fetchone()
        if old:
            # Compare business contents, not date rendering or a later calendar day.
            if not self.same(json.loads(old[0]),expected):return dict(state='conflict',reason='Immutable intent differs; no repeat')
            return json.loads(old[2]) if old[1]=='confirmed' else self.reconcile(item['item_key'])
        # Unknown older write for this same business-day row must be reconciled first.
        pending=self.db.execute("SELECT item_key FROM sig015_google_daily_claims WHERE day=? AND identity_json=? AND state IN ('uncertain','conflict')",(today,_json(identity))).fetchall()
        for (key,) in pending:
            if self.reconcile(key)['state']!='confirmed':return dict(state='uncertain',reason='Prior daily-row write unresolved; no new write')
        try:
            self._layout();before=self._rows()
            if self.action_index!=9:raise ValueError('Daily policy requires approved J action column')
        except Exception as exc:return dict(state='failed',reason='Journal read/layout unavailable: '+type(exc).__name__)
        matches=self.matching(before,today,identity)
        target=None;n=None;current=None
        if matches:
            n,current=matches[-1];target=f"'журнал'!A{n}:J{n}"
            operation='unchanged' if self.same(current,expected) else 'update'
        else:operation='append'
        with self._transaction():
            receipt=dict(state='uncertain',operation=operation,target_range=target,reason='Durable intent before external write')
            self.db.execute('INSERT INTO sig015_google_daily_claims VALUES(?,?,?,?,?,?,?,?,?,?)',
                (item['item_key'],today,_json(identity),'uncertain',_json(expected),_json(before),operation,target,_json(receipt),_json(evidence)))
            self._event(item['item_key'],receipt)
        if operation=='unchanged':return self.reconcile(item['item_key'])
        try:
            if operation=='update':
                # Revalidate the full target and latest same-day row immediately before PUT.
                check=self._rows();again=self.matching(check,today,identity)
                if not again or again[-1][0]!=n or again[-1][1]!=current:return self.settle(item['item_key'],'conflict','Target changed before write; no update')
                response=self.transport.update(target,expected)
            else:response=self.transport.append(expected)
            update=response.get('updates',response)
            if update.get('updatedRows')!=1:raise ValueError('Expected one changed row')
            area=update.get('updatedRange','');m=re.fullmatch(r"(?:'журнал'|журнал)!A([1-9][0-9]*):J([1-9][0-9]*)",area)
            if not m or m[1]!=m[2]:raise ValueError('Unexpected changed range')
            reported=f"'журнал'!A{m[1]}:J{m[1]}"
            if target and target!=reported:raise ValueError('Update target mismatch')
            if operation=='append' and int(m[1])<=len(before):raise ValueError('Append was not after baseline')
            with self._transaction():self.db.execute('UPDATE sig015_google_daily_claims SET target_range=? WHERE item_key=?',(reported,item['item_key']))
        except Exception as exc:return self.settle(item['item_key'],'uncertain','Write response unavailable; only readonly reconciliation: '+type(exc).__name__)
        return self.reconcile(item['item_key'])

    def reconcile(self,item_key):
        key=item_key
        r=self.db.execute('SELECT * FROM sig015_google_daily_claims WHERE item_key=?',(key,)).fetchone()
        if not r:return dict(state='failed',reason='No daily claim')
        # Works with both tuple and sqlite3.Row connections.
        day,identity,state,expected,before,operation,target,receipt=r[1:9]
        if state in ('confirmed','conflict'):return json.loads(receipt)
        identity=json.loads(identity);expected=json.loads(expected);before=json.loads(before)
        try:
            rows=self._rows()
            if not target:
                matches=[n for n,row in enumerate(rows[len(before):],len(before)+1) if self.same(row,expected) and self.day(row[0])==day]
                if len(matches)>1:return self.settle(key,'conflict','Multiple new matching rows')
                if len(matches)!=1:return self.settle(key,'uncertain','Append not found; no repeat')
                target=f"'журнал'!A{matches[0]}:J{matches[0]}"
                with self._transaction():self.db.execute('UPDATE sig015_google_daily_claims SET target_range=? WHERE item_key=?',(target,key))
            readback=self.transport.get(target).get('values',[])
            if len(readback)!=1:return self.settle(key,'uncertain','Exact target missing')
            actual=self._padded(readback[0])
            if self.day(actual[0])!=day or not self.same(actual,expected):return self.settle(key,'uncertain','Exact target does not match desired facts; no repeat')
            return self.settle(key,'confirmed','Exact daily target readback verified',readback=readback)
        except Exception as exc:return self.settle(key,'uncertain','Readback unavailable: '+type(exc).__name__)
