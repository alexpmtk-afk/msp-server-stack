#!/usr/bin/env python3
"""Passive six-signal Telegram notifier. NO marketplace writes or getUpdates polling.

Reads only the Hermes channel_archive SQLite database and reuses the existing
msp_data_sync outbound send_telegram(). For safety, test outcomes are explicitly
labeled simulated; only the price signal receives a conservative advisory.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from contextlib import closing
from pathlib import Path
from zoneinfo import ZoneInfo

# Candidate lives outside the installed V2 package; reuse its unchanged adapters.
sys.path.insert(0, '/home/hermes/.local/share/msp/sig002-production-v2-20261106')
from apps.msp_data_sync.run_with_alerts import send_telegram
from apps.msp_signal_notify.stock_report import format_stock_outcome
from apps.msp_signal_notify.production_advice import (
    evaluate as evaluate_production, explicit_date, DEFAULT_DB as PRODUCTION_DB,
)

CHANNEL_ID = "-1003375632914"
ARCHIVE_PATH = Path("/home/hermes/.hermes/channel-archive/messages.sqlite3")
SIG032_ROOT = Path("/home/hermes/.local/share/msp/sig032-approval")
STATE_PATH = Path("/opt/mcp/data/msp/msp_signal_notifications.sqlite3")
SIGNALS = (
    ("SIG-002", "Поднять цену", r"\bподнять\s+цен[уы]\b"),
    ("SIG-016", "Нужно обнулить FBS для распродажи FBO",
     r"\bнужно\s+обнулить\s+fbs\b"),
    ("SIG-015", "Карточки с обнулёнными остатками",
     r"\bкарточки\s+с\s+обнуленн\w*\s+остатк\w*"),
    ("SIG-021", "Превышен расход по РК",
     r"\bпревышен\s+расход\s+по\s+рк\b"),
    ("SIG-022", "Аномально высокий ДРР",
     r"\bаномально\s+высокий\s+дрр\b"),
    ("SIG-032", "Расхождение размеров или веса",
     r"\bрасхождени\w*\s+(?:в\s+)?размер\w*|\bрасхождени\w*.*\bвес\w*"),
)
SIMULATIONS = {


    "SIG-021": "Рекламная кампания поставлена на паузу (имитация).",
    "SIG-022": "Рекламная кампания поставлена на паузу (имитация).",
    "SIG-032": "Характеристики товаров обновлены (имитация).",
}
# Marketplace article may be "(123456789)" or "(Арт. 123456789)".
# A Telegram product block can wrap over multiple physical text lines.
SKU = re.compile(r"\(\s*(?:арт(?:икул)?\.?\s*[:№#]?\s*)?(\d{5,15})\s*\)", re.IGNORECASE)
COVER = re.compile(r"_(\d{1,3})(?!\d)")
# Consume complete DD.MM.YY/DD.MM.YYYY tokens; never read "26.10" out of "26.10.26".
DATE = re.compile(r"(?<![\d.])(?:\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}(?:\.\d{4}|\.\d{2})?)(?![\d.])")
ITEM_START = re.compile(r"(?i)(?<!\w)товар\s*(?:№\s*)?\d+\s*[:.)-]")
MSK = ZoneInfo("Europe/Moscow")


def advertising_live_owns(code, settings_path=Path('/home/hermes/.local/share/msp/advertising/settings.json')):
    """The dedicated campaign worker owns all live advertising reports.

    Read dynamically so its installation need not change other signal flags.
    An unreadable existing configuration is an error, never a simulated success.
    """
    if code not in ('SIG-021', 'SIG-022') or not settings_path.exists():
        return False
    settings = json.loads(settings_path.read_text())
    return settings.get('enabled') is True and settings.get('mode') == 'live'

def normalized(text: str) -> str:
    return text.lower().replace("ё", "е")


def identify(text: str):
    """Only six reviewed types, never the separate TEST/other unreviewed cards."""
    head = normalized(text[:1600])
    if re.search(r"\bтест\s+поднять\s+цен[уы]\b", head):
        return None
    for code, title, pattern in SIGNALS:
        if re.search(pattern, head, re.IGNORECASE | re.DOTALL):
            return code, title
    return None


def parse_date(raw: str, today: date):
    """Compatibility helper: no inferred year; not a production evidence source."""
    value = explicit_date(raw)
    return value if value is not None and value >= today else None


def price_records(text: str) -> list[str]:
    """Keep multi-line Telegram product blocks separate.

    Real signal example:
      Товар 1: Название_6_
      (Арт. 123456789) → нужно повысить?
      Товар 2: Название_9_26.10.26 (Арт. 987654321) → нужно повысить?
    If numbered markers are absent, retain the old one-item-per-line behavior.
    """
    starts = list(ITEM_START.finditer(text))
    if starts:
        return [
            " ".join(text[m.start():starts[i + 1].start() if i + 1 < len(starts)
                          else len(text)].split())
            for i, m in enumerate(starts)
        ]
    return [line.strip() for line in text.splitlines() if line.strip()]


def render_advice(evidence: list[dict]) -> list[str]:
    """Human-readable advice keeps its structured evidence in the local audit sink."""
    labels = {'RAISE': 'ПОДНЯТЬ (рекомендация)', 'NO_RAISE': 'НЕ ПОДНИМАТЬ',
              'UNKNOWN': 'УТОЧНИТЬ', 'EXCLUDED': 'ИСКЛЮЧЕНО'}
    rendered = []
    for item in evidence:
        sku = item.get('sku')
        prefix = f"SKU {sku}: " if sku else 'Товар: '
        text = prefix + labels[item['decision']] + '; ' + item['reason']
        if item.get('days') is not None:
            text += f"; запас {item['days']} дн."
        if item.get('boundary'):
            text += '; граница ' + date.fromisoformat(item['boundary']).strftime('%d.%m.%Y')
        qualifying = [r for r in item.get('rows',[]) if r.get('assessment') == 'qualifying']
        if qualifying and item['decision'] == 'NO_RAISE':
            party = qualifying[0]
            text += f"; непереданная партия {party['remaining_qty']} шт., подтверждённая плановая передача {party['confirmed_date']}, {party['catalog']}, строка {party['source_row']}"
        if item.get('catalogs'):
            text += '; каталоги: ' + ', '.join(
                f"{c['title']} / {c['tab']} (строк МП: {c['matched_count']}; срок {c['confirmed_column']}, комментарий {c['comment_column']})"
                for c in item['catalogs'])
        if item.get('exception_evidence'):
            text += '; ' + item['exception_evidence']
        rendered.append(text)
    return rendered


def price_advice(text: str, today=None, *, db_path=PRODUCTION_DB, evaluation_date=None) -> list[str]:
    """today is the ORIGINAL signal day/timestamp, never the current scan date."""
    return render_advice(evaluate_production(text, today, db_path=db_path, evaluation_date=evaluation_date))


def format_report(code: str, title: str, content: str, message_id: int, today=None, *, advice=None, catalog_db=PRODUCTION_DB, stock_results=None) -> str:
    if code == 'SIG-015':
        raise ValueError('SIG-015 results belong exclusively to the dedicated test executor')
    if code == 'SIG-016':
        return format_stock_outcome(content, message_id, stock_results, catalog_db)
    link = f"https://t.me/c/{CHANNEL_ID[4:]}/{message_id}"
    lines = [
        "МСП | SIG-002 | Рекомендация по производству" if code == 'SIG-002' else "МСП | ТЕСТОВАЯ ОТРАБОТКА СИГНАЛА",
        "Источник: Сигналы МП",
        f"Тип: {title} ({code})",
        f"Оригинал: {link}",
        ("Статус: анализ только чтением. Рекомендация не изменяет цену; без явного нажатия кнопки действий нет."
         if code == 'SIG-002' else "Статус: ИМИТАЦИЯ. Реальных действий на маркетплейсах нет."),
    ]
    if code == "SIG-002":
        lines.extend(["Рекомендация по товарам:"] + ["— " + x for x in (advice if advice is not None else price_advice(content, today))])

    else:
        lines.append("Действие: " + SIMULATIONS[code])
        excerpt = " ".join(content.split())
        if excerpt:
            lines.append("Исходное сообщение: " + excerpt[:1000])
    return "\n".join(lines)


REGISTRY_MODULE = Path('/home/hermes/.local/share/msp/signal-registry/registry.py')
REGISTRY_DB = Path('/opt/mcp/data/msp/msp_signal_registry.sqlite3')


def persist_recommendations(mid, original_date, content, fingerprint, evidence, *, registry_path=REGISTRY_DB):
    """Central ledger event, NOT action/feedback; exact source identity, no matching guesses.

    A persistence failure stops before sending. No replay of notifications or commands.
    The installed registry adapter is passive on import; tests inject a scratch DB.
    """
    import importlib.util
    spec = importlib.util.spec_from_file_location('msp_sig002_recommendation_registry', REGISTRY_MODULE)
    if spec is None or spec.loader is None:
        raise RuntimeError('Signal registry adapter missing')
    registry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(registry)
    payload = dict(source_message_id=mid, source_date_utc=original_date,
                   source_fingerprint=fingerprint, advice=evidence,
                   mode='read_only_advice', marketplace_execution=False)
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    key = 'sig002_recommendation:' + str(mid) + ':' + hashlib.sha256(serialized.encode()).hexdigest()
    with closing(registry.connect(registry_path)) as db, db:
        ids = registry.sid_for(db, mid, 'SIG-002')
        if not ids:
            registry.ingest_signal(db, {'message_id': mid, 'date_utc': original_date or '', 'text': content})
            ids = registry.sid_for(db, mid, 'SIG-002')
        if len(ids) != 1:
            raise RuntimeError('Exact SIG-002 registry identity missing')
        registry.event(db, key, 'sig002_recommendation', payload, sid=ids[0],
                       at=datetime.now(timezone.utc).isoformat(timespec='seconds'), chat=CHANNEL_ID, mid=mid)
        db.commit()
        saved = db.execute('SELECT signal_id,kind,payload_json FROM events WHERE key=?', (key,)).fetchone()
        if not saved or saved['signal_id'] != ids[0] or saved['kind'] != 'sig002_recommendation' or json.loads(saved['payload_json']) != payload:
            raise RuntimeError('Recommendation registry readback failed')
    return key


def connect_state(path: Path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=15)
    os.chmod(path, 0o600)
    db.execute("""CREATE TABLE IF NOT EXISTS meta (
      key TEXT PRIMARY KEY, value TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS notifications (
      chat_id TEXT NOT NULL, message_id INTEGER NOT NULL,
      fingerprint TEXT NOT NULL, telegram_message_id INTEGER NOT NULL,
      sent_utc TEXT NOT NULL, PRIMARY KEY (chat_id,message_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS sig002_deferred (
      chat_id TEXT NOT NULL, message_id INTEGER NOT NULL, fingerprint TEXT NOT NULL,
      enqueue_json TEXT NOT NULL, queued_utc TEXT NOT NULL,
      PRIMARY KEY(chat_id,message_id,fingerprint))""")
    db.commit()
    return db


def enqueue_production_signal(mid, original_date, content):
    # Durable adapter only: never construct Engine, evaluate or call a model here.
    import importlib.util
    name = 'sig002_production_live_ingress_adapter'
    module = sys.modules.get(name)
    if module is None:
        path = Path('/home/hermes/.local/share/msp/sig002-production-live/integration.py')
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules[name] = module
    return module.enqueue_signal(mid, original_date, content)


def connect_archive(path: Path):
    if not path.is_file():
        raise RuntimeError("Hermes signal archive missing")
    return sqlite3.connect("file:" + str(path) + "?mode=ro", uri=True, timeout=15)


def meta(db, key: str):
    row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(db, key, value):
    db.execute("INSERT INTO meta(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, str(value)))


def sig015_test_owns(source_date):
    """Only new dated SIG-015 sources belong to the separately authorized executor."""
    cutoff = os.getenv('MSP_SIG015_TEST_CUTOFF')
    if not cutoff or not source_date:
        return False
    try:
        original = datetime.fromisoformat(source_date.replace('Z', '+00:00'))
        boundary = datetime.fromisoformat(cutoff.replace('Z', '+00:00'))
        return original.tzinfo is not None and boundary.tzinfo is not None and original >= boundary
    except (ValueError, TypeError, AttributeError):
        return False


def run_once(archive_path=ARCHIVE_PATH, state_path=STATE_PATH, sender=None, today=None, *,
             production_db=PRODUCTION_DB, registry_path=REGISTRY_DB):
    """On first call baseline existing history, later send only new/revised posts."""
    sender = sender or send_telegram
    today = today or datetime.now(MSK).date()
    now = datetime.now(timezone.utc)
    stats = {"initialized": False, "recognized": 0, "sent": 0, "duplicate": 0, "support_suppressed": 0,
             "sig002_deferred": 0, "sig002_ignored": 0, "sig016_deferred": 0}
    with closing(connect_archive(Path(archive_path))) as archive, closing(connect_state(Path(state_path))) as state:
        baseline = meta(state, "baseline_message_id")
        if baseline is None:
            found = archive.execute("SELECT COALESCE(MAX(message_id),0) FROM messages WHERE chat_id=?", (CHANNEL_ID,)).fetchone()
            set_meta(state, "baseline_message_id", found[0])
            set_meta(state, "scan_utc", now.isoformat(timespec="seconds").replace("+00:00", "Z"))
            state.commit()
            stats["initialized"] = True
            return stats
        last_scan = meta(state, "scan_utc")
        assert last_scan, "state scan time missing"
        # Include a safety overlap to avoid losing inserts near a timestamp boundary.
        lower = (datetime.fromisoformat(last_scan.replace("Z", "+00:00")) -
                 timedelta(seconds=120)).isoformat(timespec="seconds").replace("+00:00", "Z")
        rows = archive.execute(
            "SELECT message_id,text,date_utc FROM messages WHERE chat_id=? AND message_id>? "
            "AND last_received_utc>=? ORDER BY message_id",
            (CHANNEL_ID, int(baseline), lower)).fetchall()
        for mid, content, original_date in rows:
            sig = identify(content)
            if sig is None:
                continue
            stats["recognized"] += 1
            if advertising_live_owns(sig[0]):
                stats['advertising_deferred'] = stats.get('advertising_deferred', 0) + 1
                continue
            if sig[0] == 'SIG-016' and os.getenv('MSP_SIG016_AUTO_ENABLED') == '1':
                # The durable executor reads the shared registry and owns its final outbox.
                # Never turn a missing result in this passive renderer into a failure notice.
                stats['sig016_deferred'] += 1
                continue
            if sig[0] == 'SIG-015':
                counter = 'sig015_deferred' if sig015_test_owns(original_date) else 'sig015_ignored'
                stats[counter] = stats.get(counter, 0) + 1
                continue
            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
            old = state.execute("SELECT fingerprint FROM notifications WHERE chat_id=? AND message_id=?",
                                (CHANNEL_ID, mid)).fetchone()
            deferred = state.execute('SELECT 1 FROM sig002_deferred WHERE chat_id=? AND message_id=? AND fingerprint=?',
                                     (CHANNEL_ID, mid, digest)).fetchone()
            if (old and old[0] == digest) or deferred:
                stats["duplicate"] += 1
                continue
            if sig[0] == 'SIG-002':
                if os.getenv('MSP_SIG002_PRODUCTION_LIVE') != '1':
                    raise RuntimeError('SIG002 durable chain disabled; legacy reporting prohibited')
                queued = enqueue_production_signal(mid, original_date, content)
                if not isinstance(queued, dict) or queued.get('accepted') is not True:
                    if isinstance(queued, dict) and queued.get('reason') == 'before_activation':
                        stats['sig002_ignored'] += 1
                        continue
                    # Do not advance scan time on a disabled/broken queue, do not
                    # fall through to the old sender or fake a Telegram receipt.
                    raise RuntimeError('SIG002 durable enqueue not confirmed')
                serialized = json.dumps(queued, ensure_ascii=False, sort_keys=True)
                state.execute('INSERT OR IGNORE INTO sig002_deferred VALUES(?,?,?,?,?)',
                              (CHANNEL_ID, mid, digest, serialized, now.isoformat(timespec='seconds')))
                state.commit()
                saved = state.execute('SELECT enqueue_json FROM sig002_deferred WHERE chat_id=? AND message_id=? AND fingerprint=?',
                                      (CHANNEL_ID, mid, digest)).fetchone()
                if not saved or saved[0] != serialized:
                    raise RuntimeError('SIG002 deferred readback failed')
                stats['sig002_deferred'] += 1
                continue
            evidence = None
            advice = None
            if sig[0] == 'SIG-002':
                evidence = evaluate_production(content, original_date, db_path=production_db, evaluation_date=today)
                advice = render_advice(evidence)
                persist_recommendations(mid, original_date, content, digest, evidence, registry_path=registry_path)
            report = format_report(*sig, content, mid, original_date, advice=advice)
            if sig[0] == "SIG-032":
                import importlib.util, sys
                sig032_root = str(SIG032_ROOT)
                if sig032_root not in sys.path: sys.path.insert(0, sig032_root)
                spec = importlib.util.spec_from_file_location("msp_sig032_notify", sig032_root + "/engine.py")
                module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
                delivered = module.notify(mid, content)
            elif sig[0] == "SIG-002" and os.getenv("MSP_PRICE_BUTTONS_ENABLED") == "1":
                # One Telegram message per SKU: the pair of buttons is directly
                # below that product rather than at the end of a multi-item report.
                from apps.msp_signal_notify.price_buttons import connect as button_db, reserve, bind_sent, markup
                delivered = None
                items = advice
                for detail, item in zip(evidence, items):
                    if detail.get('excluded'):
                        delivered = sender('МСП | SIG-002 | ' + item)
                        if not isinstance(delivered, int) or delivered <= 0:
                            raise RuntimeError('Telegram delivery confirmation missing')
                        continue
                    match = re.match(r"^SKU (\d{5,15}):", item)
                    if match is None:
                        delivered = sender('МСП | SIG-002 | ' + item)
                        if not isinstance(delivered, int) or delivered <= 0:
                            raise RuntimeError('Telegram delivery confirmation missing')
                        continue
                    sku = match.group(1)
                    with closing(button_db()) as bdb:
                        token, already_sent = reserve(bdb, mid, sku, fingerprint=digest)
                        if already_sent:
                            delivered = bdb.execute("SELECT sent_message_id FROM price_buttons WHERE token=?",
                                                    (token,)).fetchone()[0]
                            continue
                    original = next((record for record in price_records(content)
                                     if sku in SKU.findall(record)), "")
                    name = re.sub(r"(?i)^товар\s*(?:№\s*)?\d+\s*[:.)-]\s*", "", original)
                    name = re.split(r"_\d{1,3}(?!\d)", name, maxsplit=1)[0].strip()[:120]
                    text = ("МСП | SIG-002 | Решение по товару\n"
                            + ("Товар: " + name + "\n" if name else "")
                            + "Исходный сигнал: https://t.me/c/" + CHANNEL_ID[4:] + "/" + str(mid) + "\n"
                            + item + "\n"
                            "Кнопки: ваше явное решение; изменение цены не запускается без нажатия.\n"
                            "Очередь Orgobot требует отдельной проверки статуса.")
                    delivered = sender(text, markup(token))
                    if not isinstance(delivered, int) or delivered <= 0:
                        raise RuntimeError("Telegram delivery confirmation missing")
                    with closing(button_db()) as bdb:
                        bind_sent(bdb, token, delivered)
                if delivered is None:
                    delivered = sender(report)
            else:
                delivered = sender(report)
            support_suppressed = sig[0] == "SIG-032" and delivered == 0
            if not support_suppressed and (not isinstance(delivered, int) or delivered <= 0):
                raise RuntimeError("Telegram delivery confirmation missing")
            state.execute(
                "INSERT INTO notifications VALUES (?,?,?,?,?) "
                "ON CONFLICT(chat_id,message_id) DO UPDATE SET fingerprint=excluded.fingerprint,"
                "telegram_message_id=excluded.telegram_message_id,sent_utc=excluded.sent_utc",
                (CHANNEL_ID, mid, digest, delivered, now.isoformat(timespec="seconds")))
            state.commit()
            stats["support_suppressed" if support_suppressed else "sent"] += 1
        set_meta(state, "scan_utc", now.isoformat(timespec="seconds").replace("+00:00", "Z"))
        state.commit()
    return stats


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--once", action="store_true", help="single scan then exit")
    p.add_argument("--interval", type=int, default=5, help="poll delay in seconds")
    args = p.parse_args()
    if os.environ.get("MSP_SIGNAL_TEST_MODE") != "1":
        raise SystemExit("MSP_SIGNAL_TEST_MODE required; refusing to send")
    if not os.environ.get("MSP_ALERT_CHAT_ID") or not os.environ.get("MSP_ALERT_THREAD_ID"):
        raise SystemExit("Telegram destination not configured")
    if args.interval < 2:
        raise SystemExit("Minimum poll interval is 2 seconds")
    while True:
        try:
            stats = run_once()
            if os.environ.get("MSP_PRICE_LIVE_ENABLED") == "1":
                from apps.msp_signal_notify.price_buttons import refresh_commands
                stats["orgobot_completed"] = refresh_commands(send_telegram)
            print("SIGNAL_SCAN " + " ".join(f"{k}={v}" for k, v in stats.items()), flush=True)
        except Exception as e:
            # Telegram bot credentials and URLs must never appear in logs.
            print("SIGNAL_SCAN_ERROR=" + type(e).__name__, flush=True)
            if args.once:
                raise SystemExit(1) from None
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
