"""Fixed read-only cabinet authentication probes. No raw credentials leave memory."""
import base64
from datetime import datetime, timezone
import json
import re
from email.utils import parsedate_to_datetime
from typing import Any
from zoneinfo import ZoneInfo

WB = ('wb_dmitrieva', 'wb_laser_master', 'wb_novokshenov')
OZ = ('ozon_dmitrieva', 'ozon_laser_master', 'ozon_novokshenov')
CABINETS = WB + OZ
RULE = 'MSP_CABINET_TOKEN_CHECKS_V1_20261130'

RETRYABLE = {'HTTP_408', 'HTTP_425', 'HTTP_429', 'HTTP_500', 'HTTP_502', 'HTTP_503', 'HTTP_504',
             'DNS_ERROR', 'CONNECTION_ERROR'}

class ProbeFailure(Exception):
    def __init__(self, code):
        self.code = code if code in RETRYABLE | {'TLS_CERTIFICATE_ERROR', 'BAD_RESPONSE', 'REQUEST_OUTCOME_UNKNOWN'} else 'TRANSPORT_OR_RESPONSE_ERROR'
        super().__init__(self.code)

def retry_after(value, now):
    if not isinstance(value, str) or len(value) > 128:return None
    try:
        if re.fullmatch(r'[0-9]{1,10}', value.strip()):seconds = int(value.strip())
        else:
            date = parsedate_to_datetime(value)
            if date.utcoffset() is None:return None
            seconds = max(0, int((date-now).total_seconds()) + 1)
        return min(86400, seconds)
    except (ValueError, TypeError, OverflowError):return None

def unique(pairs):
    result = {}
    for k,v in pairs:
        if k in result: raise ValueError('Duplicate JSON key')
        result[k] = v
    return result

def timestamp(value):
    try:
        if type(value) is not int or not 0 < value < 4133980800: return None
        return datetime.fromtimestamp(value, timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError): return None

def wb_expiry(token):
    try:
        parts = token.split('.')
        if len(parts) != 3 or len(token) > 16384: return None
        value = json.loads(base64.b64decode(parts[1] + '=' * (-len(parts[1]) % 4), altchars=b'-_', validate=True), object_pairs_hook=unique)
        return timestamp(value.get('exp')) if isinstance(value, dict) else None
    except (ValueError, TypeError): return None

def oz_expiry(value):
    try:
        if type(value) is not str or len(value) > 64: return None
        date = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if date.utcoffset() is None: return None
        return timestamp(int(date.timestamp()))
    except (ValueError, TypeError, OverflowError): return None

def probe(cabinet, cred, now, send):
    if cabinet not in CABINETS: raise ValueError('Unknown cabinet')
    market = 'wb' if cabinet in WB else 'ozon'
    row: dict[str, Any] = dict(cabinet=cabinet, auth='NOT_CHECKED', code='CREDENTIAL_MISSING', http_status=None,
               expires_at=None, expiry_source=None, checked_at=now.isoformat())
    keys = ('token',) if market == 'wb' else ('api_key', 'client_id')
    if not isinstance(cred, dict) or any(type(cred.get(k)) is not str or not cred[k] or cred[k] != cred[k].strip() or len(cred[k]) > 16384 or not cred[k].isascii() or any(ord(c) < 33 or ord(c) > 126 for c in cred[k]) for k in keys): return row
    if market == 'ozon' and not cred['client_id'].isdecimal(): return row
    if market == 'wb':
        row.update(expires_at=wb_expiry(cred['token']), expiry_source='wb_jwt_exp_unverified_signature')
    try:
        response = send(market, {k:cred[k] for k in keys})
        if not isinstance(response, tuple) or len(response) not in (2,3):raise ValueError('Response envelope')
        status, body = response[:2]
        if len(response)==3 and isinstance(response[2], dict):
            pause = retry_after(response[2].get('retry_after'), now)
            if pause is not None:row['retry_after_seconds'] = pause
        if type(status) is not int or not 100 <= status <= 599: raise ValueError('HTTP status')
        row['http_status'] = status
        if status == 401: row.update(auth='REJECTED', code='HTTP_401')
        elif status == 403: row.update(auth='FORBIDDEN', code='HTTP_403')
        elif status != 200: row.update(auth='UNKNOWN', code='HTTP_' + str(status))
        elif not isinstance(body, dict): row.update(auth='UNKNOWN', code='BAD_RESPONSE')
        elif market == 'wb' and body.get('Status') == 'OK': row.update(auth='ACCEPTED', code='OK')
        elif market == 'ozon' and isinstance(body.get('roles'), list) and all(isinstance(x,dict) for x in body['roles']):
            row.update(auth='ACCEPTED', code='OK', expires_at=oz_expiry(body.get('expires_at')), expiry_source='ozon_roles_expires_at')
        else: row.update(auth='UNKNOWN', code='BAD_RESPONSE')
    except ProbeFailure as exc:
        row.update(auth='UNKNOWN', code=exc.code)
    except Exception:
        # Never serialize exception text, server bodies, headers, IDs or key hashes.
        row.update(auth='UNKNOWN', code='TRANSPORT_OR_RESPONSE_ERROR')
    return row

MSK = ZoneInfo('Europe/Moscow')
NAMES = ('ИП Дмитриева', 'Лазер-мастер', 'ИП Новокшенов')
REASONS = {'HTTP_401':'ключ отклонён; требуется проверить или заменить ключ', 'HTTP_403':'проверка недоступна: недостаточно прав ключа',
           'HTTP_429':'проверка не подтверждена: сервис временно ограничил обращения', 'BAD_RESPONSE':'проверка не подтверждена: сервис вернул неожиданный ответ',
           'TRANSPORT_OR_RESPONSE_ERROR':'проверка не подтверждена: не получен достоверный ответ сервиса', 'CREDENTIAL_MISSING':'ключ отсутствует или имеет неверный формат',
           'CREDENTIAL_SOURCE_ERROR':'защищённый источник ключей недоступен',
           'INTERRUPTED':'проверка была прервана; результат не подтверждён',
           'BUDGET_EXHAUSTED':'проверку не удалось завершить в отведённое время',
           'DNS_ERROR':'проверка не подтверждена: не удалось определить адрес сервиса',
           'CONNECTION_ERROR':'проверка не подтверждена: соединение с сервисом не установлено',
           'REQUEST_TIMEOUT':'проверка не подтверждена: сервис не ответил вовремя',
           'REQUEST_OUTCOME_UNKNOWN':'проверка не подтверждена: ответ не получен, исход запроса неизвестен',
           'TLS_CERTIFICATE_ERROR':'проверка не подтверждена: не удалось проверить защищённое соединение'}

def render(doc, now):
    checked = datetime.fromisoformat(doc['checked_at'])
    if (doc.get('rule') != RULE or checked.utcoffset() is None or now.utcoffset() is None
            or doc['day'] != now.astimezone(MSK).date().isoformat()
            or checked.astimezone(MSK).date().isoformat() != doc['day']
            or not -60 <= (now-checked).total_seconds() <= 7200):
        raise ValueError('Stale or wrong token-check source')
    rows = doc['items']
    if len(rows) != 6 or {r['cabinet'] for r in rows} != set(CABINETS): raise ValueError('Cabinet coverage')
    by = {r['cabinet']:r for r in rows}
    lines = ['Токены кабинетов · ' + checked.astimezone(MSK).strftime('%d.%m.%Y %H:%M МСК')]
    for market, ids in (('Wildberries',WB),('Ozon',OZ)):
        lines += ['',market]
        for cab,name in zip(ids,NAMES):
            row = by[cab]
            if row['auth'] not in ('ACCEPTED','UNKNOWN','REJECTED','FORBIDDEN','NOT_CHECKED'): raise ValueError('Unknown auth state')
            expiry = oz_expiry(row.get('expires_at'))
            end = datetime.fromisoformat(expiry) if expiry else None
            left = (end-checked).total_seconds() if end else None
            icon = '❌' if row['auth'] == 'REJECTED' else '⚪'
            reason = REASONS.get(row['code'], 'проверка не подтверждена')
            if row['code'] not in REASONS and re.fullmatch(r'HTTP_[1-5][0-9]{2}',row['code']):
                reason = ('проверка не подтверждена: сервис временно недоступен' if row['code'] in RETRYABLE
                          else 'проверка не подтверждена: сервис отклонил запрос')
            if row['auth'] == 'ACCEPTED':
                if row.get('http_status') != 200 or row['code'] != 'OK': raise ValueError('Conflicting acceptance')
                icon,reason = ('✅','ключ принят') if left is not None and left > 7*86400 else ('⚠️','ключ принят')
                if left is not None and left <= 0: reason = 'API принял ключ, но указан истёкший срок; требуется сверка'
            elif row['auth'] == 'FORBIDDEN': icon='❌'
            elif row['code'] == 'HTTP_429': icon='⚠️'
            suffix = ('срок действия не подтверждён' if row['auth']!='ACCEPTED' else 'срок не установлен') if end is None else 'до ' + end.astimezone(MSK).strftime('%d.%m.%Y %H:%M МСК')
            if left is not None:
                suffix += ' (срок истёк)' if left <= 0 else (' (менее суток)' if left < 86400 else ' (осталось '+str(int(left//86400))+' дн.)')
            lines.append(icon+' '+name+' — '+reason+'; '+suffix)
    text = '\n'.join(lines)
    if len(text.encode('utf-16-le'))//2 > 3900: raise ValueError('Never truncate')
    return text
