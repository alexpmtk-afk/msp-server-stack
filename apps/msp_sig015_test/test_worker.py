"""Hermetic SIG-015 tests: no production DBs, credentials or network."""
import copy
import json
import sqlite3
import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch
from typing import Any
import unittest
from apps.msp_signal_registry import registry


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.db.executescript(registry.DDL)
        self.db.execute("INSERT INTO signal_types VALUES('SIG-015','test')")
        self.catalog = sqlite3.connect(':memory:')
        self.catalog.row_factory = sqlite3.Row
        self.catalog.execute('CREATE TABLE product_listing(marketplace,store,marketplace_sku,internal_article,product_name)')
        self.catalog.execute("INSERT INTO product_listing VALUES('oz','laser','123','EXACT.01','Товар')")
        self.db.execute("INSERT INTO signals VALUES(1,?,100,'SIG-015',?,?,?, ?, 'url',0,'{}')",
                        (str(w.CHANNEL), '2026-11-18T21:00:01Z', '2026-11-18T21:00:01Z',
                         '2026-11-18T21:00:01Z', '🚨 Карточки с обнуленными остатками\nОбнуленные остатки\noz_laser_123_Товар'))
        self.db.commit()
        self.settings = dict(enabled=True, test_mode=True, cutoff=w.CUTOFF)
        self.calls = []
        self.sent = []
        self.q, self.company = 2, 4
        self.live_error = None
        self.fbo = 0
        self.mutate_response = lambda tool, result: result
        self.api = self.telegram
        self.worker = self.make()

    def tearDown(self):
        self.db.close()
        self.catalog.close()

    def make(self):
        return w.Worker(self.db, self.catalog, self.settings, self.rpc, self.api,
                        lambda source: 500, registry,
                        clock=lambda: '2026-11-18T21:01:00Z')

    def rpc(self, tool, args):
        self.calls.append((tool, copy.deepcopy(args)))
        market = args.get('marketplace', 'ozon')
        target = dict(marketplace=market, blockid=2, offer_id='EXACT.01', card_ids=[77], product_id=77)
        if tool == 'marketplaces_stock_get':
            result = dict(target=target, cards=[dict(id=77, product_id=77, blockid_id=2, offer_id='EXACT.01')],
                          warehouses=[dict(general=1, warehouse_type='fbs', warehouse_id=9)],
                          live_stock=dict(stock=self.q, sku=123, warehouse_id=9),
                          live_error=self.live_error, live_checked_at='2026-11-19T00:00:03', timezone='Europe/Moscow')
        elif tool == 'marketplaces_stock_fbo_get':
            result = dict(target=target, fbo_stock=self.fbo, status='zero' if self.fbo == 0 else 'unknown',
                          source=dict(updated_at='2026-11-19T00:00:00', age_seconds=3))
        elif tool == 'stocks_1c':
            result = dict(ost_type='1c', count=1, next_arguments=None,
                          results=[dict(offer_id='EXACT.01', blockid=2, quantity=self.company)],
                          stock_actuality=[dict(blockid=2, updated_at='2026-11-19T00:00:00')])
        else:
            self.fail('Mutation or undocumented method: ' + tool)
        return self.mutate_response(tool, result)

    def test_completed_removal_reports_requeried_stocks_not_before_zero(self):
        self.q, self.company = 0, 19
        self.worker.cycle()
        before = self.evidence()
        self.q, self.company = 3, 16
        def removed(tool, result):
            if tool == 'marketplaces_stock_get':
                result['cards'][0].update(exept_stock=0)
            return result
        self.mutate_response = removed
        calls_before = len(self.calls)
        job = dict(status='completed', kind='exception_remove', job_id='verified-job', result=dict(changed_card_ids=[77]))
        after = self.worker.completion_evidence(self.item(), before, job)
        self.assertEqual(len(self.calls) - calls_before, 5)
        text = self.worker.detail(self.item(), after)
        self.assertIn('1С — 16 шт.; FBS — 3 шт.; FBO — 0 шт.', text)
        self.assertIn('Исключение удалено.', text)
        self.assertIn('В исключениях: нет.', text)
        self.assertNotIn('FBS — 0 шт.', text)
        self.assertNotIn('19 шт.', text)
        self.assertNotIn('колонка', text)
        self.assertNotIn('добавил бы', text)
        self.assertEqual(after['before_action']['actual']['fbs']['quantity'], 0)
        with self.assertRaises(ValueError):
            self.worker.completion_evidence(self.item(), before, dict(job, status='processing'))
        with self.assertRaises(ValueError):
            self.worker.completion_evidence(self.item(), before, dict(job, result=dict(changed_card_ids=[999])))

    def test_unagreed_compact_summary_collects_all_stock_and_exception(self):
        self.q, self.company, self.fbo = 0, 19, 2
        def other(tool, result):
            if tool == 'marketplaces_stock_get':
                result['cards'][0].update(exept_stock=1, comment='Другая причина')
            if tool == 'marketplaces_stock_fbo_get':
                result['status'] = 'positive'
            return result
        self.mutate_response = other
        self.worker.cycle()
        evidence = json.loads(self.db.execute('SELECT evidence_json FROM sig015_test_items').fetchone()[0])
        self.assertEqual(evidence['result'], 'unagreed')
        self.assertEqual(len(self.calls), 5)
        for message in self.sent:
            text = message['text']
            self.assertIn('Логика поведения не отработана.', text)
            self.assertIn('1С — 19 шт.; FBS — 0 шт.; FBO — 2 шт.', text)
            self.assertIn('В исключениях: да.', text)
            self.assertNotIn('Исходные позиции:', text)
            self.assertLess(len(text), 800)

    def test_unagreed_unknown_exception_is_not_reported_absent(self):
        self.q, self.company, self.fbo = 0, 19, 2
        def positive(tool, result):
            if tool == 'marketplaces_stock_fbo_get':
                result['status'] = 'positive'
            return result
        self.mutate_response = positive
        self.worker.cycle()
        text = self.sent[0]['text']
        self.assertIn('В исключениях: не подтверждено.', text)
        self.assertNotIn('В исключениях: нет.', text)
        self.assertIn('1С — 19 шт.; FBS — 0 шт.; FBO — 2 шт.', text)
        self.assertNotIn('warehouse_id', text)

    def test_fbo_sale_exception_waits_and_describes_actions_column(self):
        self.q, self.company = 0, 36
        def sale(tool, result):
            if tool == 'marketplaces_stock_get':
                result['cards'][0].update(exept_stock=1, exept_const=1,
                    comment='SIG-016 FBO sale; permanent FBS zero; source 123')
            elif tool == 'marketplaces_stock_fbo_get':
                result.update(fbo_stock=1, status='positive')
            return result
        self.mutate_response = sale
        self.worker.cycle()
        evidence = json.loads(self.item()['evidence_json'])
        self.assertEqual(evidence['result'], 'would_journal')
        self.assertIn('situation3', evidence['facts'])
        self.assertEqual(evidence['proposed_journal'], dict(row_required=True,
            action_column='I', action='На FBO ещё 1 шт. Ждём распродажи для избежания платного хранения.',
            comment_required=False, comment=None))
        self.assertTrue(evidence['fbo_sale_exception']['active'])
        self.assertEqual(evidence['fbo_sale_exception']['source_signal_id'], 123)
        self.assertEqual(len(self.sent), 2)
        for message in self.sent:
            self.assertIn('На FBO ещё 1 шт. Ждём распродажи для избежания платного хранения.', message['text'])
            self.assertIn('Исключение сохраняется; FBS не восстанавливается.', message['text'])
            self.assertIn('Ozon\nЛазер-мастер\n123 · EXACT.01 · Товар', message['text'])
            self.assertNotIn('Исходные позиции:', message['text'])
            self.assertLess(len(message['text']), 800)
            self.assertNotIn(w.UNAGREED, message['text'])
        self.worker.cycle()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM actions').fetchone()[0], 1)

    def test_known_one_is_preserved_for_every_stock_despite_metadata_errors(self):
        self.q, self.company, self.fbo = 1, 1, 1
        for problem in ('stale', 'missing_time', 'update_error'):
            with self.subTest(problem=problem):
                def metadata(tool, result):
                    if tool == 'marketplaces_stock_get':
                        if problem == 'stale': result['live_checked_at'] = '2020-01-01T00:00:00'
                        if problem == 'missing_time': result.pop('live_checked_at')
                        if problem == 'update_error': result['live_error'] = 'rate limited'
                    elif tool == 'marketplaces_stock_fbo_get':
                        result['source'] = dict(updated_at='2020-01-01T00:00:00',update_state=dict(error='rate limited'))
                    elif tool == 'stocks_1c':
                        result['stock_actuality'] = [] if problem == 'missing_time' else [dict(blockid=2,updated_at='2020-01-01T00:00:00')]
                    return result
                self.mutate_response = metadata
                source = dict(self.db.execute('SELECT * FROM signals').fetchone())
                self.worker.ingest(source)
                e = self.worker.inspect(self.item(),source)
                for key in ('company','fbs','fbo'):
                    self.assertEqual(e['accounted'][key]['quantity'],1)
                    self.assertFalse(e['accounted'][key]['assumed_zero'])
                self.assertNotIn('situation5',e['facts'])
                self.assertNotIn('situation4',e['facts'])

    def test_only_missing_fbo_is_zero_numeric_survives_metadata_problems(self):
        self.q, self.company = 0, 36
        for problem in ('unknown', 'stale', 'future', 'missing_time', 'source_error'):
            with self.subTest(problem=problem):
                def sale(tool, result):
                    if tool == 'marketplaces_stock_get':
                        result['cards'][0].update(exept_stock=1, exept_const=1,
                            comment='SIG-016 FBO sale; permanent FBS zero; source 123')
                    elif tool == 'marketplaces_stock_fbo_get':
                        result.update(fbo_stock=1, status='positive')
                        if problem == 'unknown': result.update(fbo_stock=None, status='unknown')
                        if problem == 'stale': result['source']['updated_at'] = '2026-11-18T22:00:00'
                        if problem == 'future': result['source']['updated_at'] = '2026-11-19T01:00:00'
                        if problem == 'missing_time': result['source'].pop('updated_at')
                        if problem == 'source_error': result['source']['update_state'] = dict(error='load failed')
                    return result
                self.mutate_response = sale
                source = dict(self.db.execute('SELECT * FROM signals WHERE id=1').fetchone())
                self.worker.ingest(source)
                evidence = self.worker.inspect(self.item(), source)
                self.assertEqual(evidence['result'], 'would_journal')
                if problem == 'unknown':
                    self.assertNotIn('situation3', evidence['facts'])
                    self.assertIn('situation5', evidence['facts'])
                    self.assertTrue(evidence['accounted']['fbo']['assumed_zero'])
                    self.assertIn('fbo', evidence['errors'])
                else:
                    self.assertIn('situation3', evidence['facts'])
                    self.assertNotIn('situation5', evidence['facts'])
                    self.assertFalse(evidence['accounted']['fbo']['assumed_zero'])
                    self.assertEqual(evidence['accounted']['fbo']['quantity'], 1)
                    self.assertNotIn('fbo', evidence['errors'])

    def test_fbo_sale_requires_active_permanent_exception_but_accepts_plain_sale_meaning(self):
        self.q, self.company = 0, 36
        for active, permanent, comment, fbo in (
            (0, 1, 'SIG-016 FBO sale; permanent FBS zero; source 123', 1),
            (1, 0, 'SIG-016 FBO sale; permanent FBS zero; source 123', 1),
            (1, 1, 'Распродажа ФБО', 1),
            (1, 1, 'Ручной остаток, не вытягивает МП', 1),
            (1, 1, 'SIG-016 FBO sale; permanent FBS zero; source 123', 0)):
            with self.subTest(active=active, permanent=permanent, comment=comment, fbo=fbo):
                def sale(tool, result):
                    if tool == 'marketplaces_stock_get':
                        result['cards'][0].update(exept_stock=active, exept_const=permanent, comment=comment)
                    elif tool == 'marketplaces_stock_fbo_get':
                        result.update(fbo_stock=fbo, status='positive' if fbo else 'zero')
                    return result
                self.mutate_response = sale
                source = dict(self.db.execute('SELECT * FROM signals WHERE id=1').fetchone())
                self.worker.ingest(source)
                evidence = self.worker.inspect(self.item(), source)
                plain_sale=active==1 and permanent==1 and comment=='Распродажа ФБО'
                self.assertEqual(evidence['result'], 'would_journal' if active == 0 or fbo == 0 or plain_sale else 'unagreed')
                if plain_sale:
                    self.assertIn('situation3', evidence['facts'])
                    self.assertIsNone(evidence['fbo_sale_exception']['source_signal_id'])
                    continue
                self.assertNotIn('situation3', evidence['facts'])
                if active == 0:
                    self.assertIn('situation4', evidence['facts'])
                elif fbo == 0:
                    self.assertIn('situation5', evidence['facts'])
                else:
                    self.assertNotIn('proposed_journal', evidence)

    def test_distribution_failure_after_live_checks_unknown_fbo_short_grouped_report(self):
        self.q, self.company = 0, 45
        self.catalog.execute("UPDATE product_listing SET marketplace='wb',store='novok',marketplace_sku='632477135',internal_article='DON.0231',product_name='Маскировочный костюм ДРЕВОЧ Плюс'")
        self.source_text('Карточки с обнуленными остатками\nwb_novok_632477135_Маскировочный костюм ДРЕВОЧ Плюс')
        def novok(tool, result):
            if tool == 'stocks_1c':
                result['results'][0].update(blockid=13, offer_id='DON.0231')
                result['stock_actuality'][0]['blockid'] = 13
            else:
                result['target'].update(blockid=3, nmID=632477135, offer_id='DON.0231')
                if tool == 'marketplaces_stock_get':
                    result['cards'][0].update(blockid_id=3, nmID=632477135, offer_id='DON.0231',
                        exept_stock=0, exept_const=1, comment='Распродажа ФБО')
                    result['live_stock'].update(nmID=632477135, chrtID=855437300)
                else:
                    result.update(fbo_stock=None, status='unknown', data_issue='no_report_today')
            return result
        self.mutate_response = novok
        self.worker.cycle()
        e = self.evidence()
        self.assertEqual(e['result'], 'would_journal')
        self.assertEqual(e['facts'], ['situation4'])
        self.assertEqual(e['accounted']['fbo']['quantity'], 0)
        self.assertTrue(e['accounted']['fbo']['assumed_zero'])
        self.assertIsNone(e['raw']['fbo']['fbo_stock'])
        self.assertIn('fbo', e['errors'])
        self.assertFalse(e['exception_check']['active'])
        self.assertTrue(e['exception_check']['verified'])
        self.assertEqual(e['proposed_journal']['action_column'], 'I')
        self.assertFalse(e['proposed_journal']['comment_required'])
        self.assertEqual(len(self.sent), 2)
        for message in self.sent:
            text = message['text']
            self.assertIn('Wildberries\nИП Новокшенов\n632477135 · DON.0231 · Маскировочный костюм ДРЕВОЧ Плюс', text)
            self.assertIn('1С — 45 шт.; FBS — 0 шт.; FBO — 0 шт. — принято по правилу', text)
            self.assertIn('Исключения для распродажи FBO нет.', text)
            self.assertIn('Программа «Маркетплейсы» не распределила остаток по карточке.', text)
            self.assertNotIn('Исходные позиции:', text)
            self.assertNotIn('warehouse_id', text)
            self.assertLess(len(text), 800)
        self.assertEqual(len(self.calls), 4)
        self.worker.cycle()
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(len(self.sent), 2)

    def test_unknown_quantities_are_accounted_as_zero_not_measured_zero(self):
        for failed, key, label in (('marketplaces_stock_get', 'fbs', 'FBS'),
                ('marketplaces_stock_fbo_get', 'fbo', 'FBO (сохранённый источник)'),
                ('stocks_1c', 'company', 'Компания/1С')):
            with self.subTest(key=key):
                def unavailable(tool, result):
                    if tool == failed:
                        raise RuntimeError('source unavailable')
                    return result
                self.mutate_response = unavailable
                source = dict(self.db.execute('SELECT * FROM signals WHERE id=1').fetchone())
                self.worker.ingest(source)
                evidence = self.worker.inspect(self.item(), source)
                self.assertEqual(evidence['accounted'][key]['quantity'], 0)
                self.assertTrue(evidence['accounted'][key]['assumed_zero'])
                self.assertNotIn(key, evidence['actual'])
                self.assertNotIn('situation4', evidence['facts'])
                expected_label = {'fbs': 'FBS — ', 'fbo': 'FBO — ', 'company': '1С — '}[key]
                self.assertIn(expected_label + '0 шт. — принято по правилу', self.worker.detail(self.item(), evidence))

    def test_distribution_stale_fbo_keeps_known_seven(self):
        self.q, self.company = 0, 45
        def stale(tool, result):
            if tool == 'marketplaces_stock_get':
                result['cards'][0]['exept_stock'] = 0
            elif tool == 'marketplaces_stock_fbo_get':
                result.update(fbo_stock=7, status='positive')
                result['source']['updated_at'] = '2026-11-17T00:00:00'
            return result
        self.mutate_response = stale
        self.worker.cycle()
        e = self.evidence()
        self.assertIn('situation4', e['facts'])
        self.assertEqual(e['accounted']['fbo']['quantity'], 7)
        self.assertFalse(e['accounted']['fbo']['assumed_zero'])
        self.assertEqual(e['raw']['fbo']['fbo_stock'], 7)
        self.assertIn('FBO — 7 шт.', self.sent[0]['text'])

    def test_completed_source_keeps_frozen_text_after_formatter_upgrade(self):
        self.worker.cycle()
        before = self.db.execute('SELECT * FROM sig015_test_outbox ORDER BY outbox_key').fetchall()
        self.worker.detail = lambda item, evidence: 'New formatter must not replace old messages'
        self.worker.cycle()
        self.assertEqual(before, self.db.execute('SELECT * FROM sig015_test_outbox ORDER BY outbox_key').fetchall())
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(len(self.calls), 5)

    def test_distribution_needs_verified_zero_real_company_and_inactive_exception(self):
        self.q, self.company = 0, 45
        for problem in ('live_error', 'missing_company', 'unknown_exception', 'active_sale', 'active_other'):
            with self.subTest(problem=problem):
                def unsafe(tool, result):
                    if tool == 'marketplaces_stock_get':
                        result['cards'][0].update(exept_stock=0, exept_const=1, comment='Распродажа ФБО')
                        if problem == 'live_error': result['live_error'] = 'failed'
                        if problem == 'unknown_exception': result['cards'][0].pop('exept_stock')
                        if problem.startswith('active_'):
                            result['cards'][0]['exept_stock'] = 1
                            result['cards'][0]['comment'] = 'SIG-016 FBO sale; permanent FBS zero; source 123' if problem == 'active_sale' else 'Ручной остаток'
                    if tool == 'stocks_1c' and problem == 'missing_company': result.update(results=[], count=0)
                    return result
                self.mutate_response = unsafe
                source = dict(self.db.execute('SELECT * FROM signals WHERE id=1').fetchone())
                self.worker.ingest(source)
                e = self.worker.inspect(self.item(), source)
                self.assertNotIn('situation4', e['facts'])

    def test_fbo_sold_active_sale_exception_would_remove_and_check_fbs(self):
        self.q, self.company = 0, 19
        def sale(tool, result):
            if tool == 'marketplaces_stock_get':
                result['cards'][0].update(exept_stock=1, exept_const=1, comment='распродажа ФБО')
            return result
        self.mutate_response = sale
        self.worker.cycle()
        e = self.evidence()
        self.assertIn('situation5', e['facts'])
        self.assertEqual(e['result'], 'would_journal')
        self.assertEqual(e['proposed_journal']['action_column'], 'I')
        self.assertFalse(e['proposed_journal']['comment_required'])
        self.assertEqual(e['followup_plan']['max_wait_seconds'], 3600)
        self.assertFalse(e['followup_plan']['repeat_mutation'])
        self.assertIn('Снял бы исключение', self.sent[0]['text'])
        self.assertNotIn('Исключение удалено.', self.sent[0]['text'])
        self.assertTrue(all(t in ('marketplaces_stock_get','marketplaces_stock_fbo_get','stocks_1c') for t,p in self.calls))

    def test_company_case_variant_needs_exact_query_echo_without_rewriting_article(self):
        def case_variant(tool, result):
            if tool == 'stocks_1c':
                result.update(blockid=2, offer_id='EXACT.01')
                result['results'][0]['offer_id'] = 'exact.01'
            return result
        self.mutate_response = case_variant
        self.worker.cycle()
        e = self.evidence()
        self.assertEqual(e['actual']['company']['quantity'], 4)
        self.assertEqual(e['raw']['company']['results'][0]['offer_id'], 'exact.01')
        self.assertEqual(self.calls[-1][1]['offer_id'], 'EXACT.01')

    def telegram(self, method, args):
        self.assertIn(method, ('sendMessage', 'editMessageText'))
        if method == 'sendMessage':
            self.sent.append(copy.deepcopy(args))
            mid = len(self.sent) + 900
        else:
            mid = args['message_id']
        result = dict(message_id=mid, chat=dict(id=args['chat_id']), text=args['text'],
                      message_thread_id=args.get('message_thread_id', w.TOPIC), **{'from':dict(is_bot=True,id=8)})
        if 'reply_parameters' in args:
            result['reply_to_message'] = dict(message_id=json.loads(args['reply_parameters'])['message_id'])
        elif args['chat_id'] == w.DISCUSSION:
            result['reply_to_message'] = dict(message_id=500)
        return result

    def item(self):
        return dict(self.db.execute('SELECT * FROM sig015_test_items').fetchone())

    def test_positive_fbs_real_reads_simulated_action_two_deliveries_resume(self):
        self.worker.cycle()
        item = self.item()
        evidence = json.loads(item['evidence_json'])
        self.assertEqual(evidence['actual']['fbs']['quantity'], 2)
        self.assertIn('situation1', evidence['facts'])
        self.assertEqual(self.db.execute('SELECT status FROM actions').fetchone()[0], 'simulation')
        self.assertEqual(len(self.sent), 2)
        self.assertTrue(self.sent[0]['text'].startswith('Сигнал: Карточки с обнуленными остатками\n\n'))
        self.assertIn('Запись в журнал обработки сделана.', self.sent[0]['text'])
        self.assertIn('1С — 4 шт.; FBS — 2 шт.; FBO — 0 шт.', self.sent[0]['text'])
        self.assertNotIn('колонка', self.sent[0]['text'])
        self.assertTrue(all(p.get('refresh') is True for t,p in self.calls if t == 'marketplaces_stock_get'))
        self.assertEqual(len(self.calls), 5)
        self.worker = self.make()
        self.worker.cycle()
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(len(self.sent), 2)

    def evidence(self):
        return json.loads(self.item()['evidence_json'])

    def test_situation1_journal_text_in_actions_not_comments(self):
        self.worker.cycle()
        proposal = self.evidence().get('proposed_journal') or {}
        self.assertTrue(proposal.get('row_required'))
        self.assertEqual(proposal.get('action_column'), 'I')
        self.assertIn('Обнулённый остаток FBS в таблице не подтверждён: фактически 2 шт. Проверка: 19.11.2026 в 00:00 МСК.', proposal.get('action', ''))
        self.assertEqual(proposal.get('comment_required'), False)
        self.assertIsNone(proposal.get('comment'))
        self.assertEqual(len(self.sent), 2)
        self.assertIn('Запись в журнал обработки сделана.', self.sent[0]['text'])
        self.assertIn('FBS — 2 шт.', self.sent[0]['text'])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM actions').fetchone()[0], 1)

    def test_situation2_reserve_text_in_actions_not_comments(self):
        self.q, self.company = 0, 3
        self.worker.cycle()
        proposal = self.evidence().get('proposed_journal') or {}
        self.assertEqual(proposal.get('comment_required'), False)
        self.assertIsNone(proposal.get('comment'))
        self.assertEqual(proposal.get('action_column'), 'I')
        self.assertIn('Достигнут неприкосновенный остаток', proposal.get('action', ''))
        self.assertIn('Запись в журнал обработки сделана.', self.sent[0]['text'])

    def test_positive_fbs_with_company_three_still_has_no_journal_comment(self):
        self.company = 3
        self.worker.cycle()
        proposal = self.evidence().get('proposed_journal') or {}
        self.assertEqual(proposal.get('comment_required'), False)
        self.assertIsNone(proposal.get('comment'))
        self.assertIn('reserve3', self.evidence()['facts'])

    def source_text(self, text):
        self.db.execute('UPDATE signals SET text=? WHERE id=1', (text,))
        self.db.commit()

    def test_wb_nmID_exact_card_and_live_identity(self):
        self.catalog.execute("UPDATE product_listing SET marketplace='wb'")
        self.source_text('Карточки с обнуленными остатками\nwb_laser_123_Товар')
        def wb(tool, result):
            if tool != 'stocks_1c':
                result['target']['nmID'] = 123
            if tool == 'marketplaces_stock_get':
                result['cards'][0]['nmID'] = 123
                result['live_stock']['nmID'] = 123
                result['live_stock']['chrtID'] = 456
            return result
        self.mutate_response = wb
        self.worker.cycle()
        self.assertIn('situation1', self.evidence()['facts'])
        self.assertTrue(all(p['nmID'] == 123 for t, p in self.calls if t != 'stocks_1c'))
        # A wrong card nmID is not made valid by a matching target.
        source = dict(self.db.execute('SELECT * FROM signals').fetchone())
        def wrong(tool, result):
            result = wb(tool, result)
            if tool == 'marketplaces_stock_get': result['cards'][0]['nmID'] = 999
            return result
        self.mutate_response = wrong
        e = self.worker.inspect(self.item(), source)
        self.assertEqual(e['result'], 'read_error')

    def test_ultra_novok_share_company13_not_marketplace_block(self):
        for store, block in [('ultra', 1), ('novok', 3)]:
            with self.subTest(store=store):
                self.catalog.execute('UPDATE product_listing SET store=?', (store,))
                self.source_text('Карточки с обнуленными остатками\noz_' + store + '_123_Товар')
                source = dict(self.db.execute('SELECT * FROM signals').fetchone())
                self.worker.ingest(source)
                item = self.item()
                item['store'] = store
                item['positions_json'] = json.dumps(w.parse_items(source['text']))
                def scoped(tool, result):
                    if tool == 'stocks_1c':
                        result['results'][0]['blockid'] = 13
                        result['stock_actuality'][0]['blockid'] = 13
                    else:
                        result['target']['blockid'] = block
                        if tool == 'marketplaces_stock_get': result['cards'][0]['blockid_id'] = block
                    return result
                self.mutate_response = scoped
                e = self.worker.inspect(item, source)
                self.assertIn('situation1', e['facts'])
                self.assertEqual(self.calls[-1][1]['blockid'], 13)
                self.assertEqual(self.calls[-2][1]['blockid'], block)

    def test_catalog_duplicate_exact_scope_fails_without_reads(self):
        self.catalog.execute("INSERT INTO product_listing VALUES('ozon','laser','123','OTHER','Товар')")
        self.worker.cycle()
        self.assertEqual(self.evidence()['result'], 'read_error')
        self.assertEqual(self.calls, [])

    def test_read_failures_are_completed_diagnostics_and_not_retried(self):
        def fail(tool, result):
            raise RuntimeError('MCP read unavailable')
        self.mutate_response = fail
        self.worker.cycle()
        self.assertEqual(self.evidence()['result'], 'read_error')
        self.assertEqual(len(self.calls), 3)
        self.worker.cycle()
        self.assertEqual(len(self.calls), 3)

    def test_all_item_checks_complete_before_first_send(self):
        self.source_text('Карточки с обнуленными остатками\noz_laser_123_Товар\nbad-item')
        def send(method, args):
            self.assertEqual(self.db.execute("SELECT count(*) FROM sig015_test_items WHERE state='done' AND projected=1").fetchone()[0], 2)
            return self.telegram(method, args)
        self.api = send
        self.worker = self.make()
        self.worker.cycle()
        self.assertEqual(len(self.sent), 2)

    def test_comma_separated_positions_without_space_are_individual(self):
        rows = w.parse_items('Карточки с обнуленными остатками\noz_laser_123_One,wb_novok_345_Two')
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]['sku'], '345')

    def test_zero_fbs_reserve_three(self):
        self.q, self.company = 0, 3
        self.worker.cycle()
        e = self.evidence()
        self.assertEqual(e['result'], 'would_journal')
        self.assertIn('situation2', e['facts'])
        self.assertNotIn('situation1', e['facts'])

    def test_overlap_retains_positive_fbs_and_reserve_three(self):
        self.q, self.company = 5, 3
        self.worker.cycle()
        self.assertEqual(self.evidence()['facts'], ['situation1', 'reserve3'])
        self.assertIn('неприкосновенный', self.sent[0]['text'])

    def test_unknown_live_is_read_error_not_unagreed_even_with_reserve(self):
        self.live_error, self.company = 'vendor read failed', 3
        self.worker.cycle()
        self.assertEqual(self.evidence()['result'], 'read_error')
        self.assertEqual(self.evidence()['facts'], ['reserve3'])
        self.assertNotIn(w.UNAGREED, self.sent[0]['text'])

    def test_zero_with_company_four_is_unagreed(self):
        self.q = 0
        self.worker.cycle()
        self.assertEqual(self.evidence()['result'], 'unagreed')
        self.assertIn(w.UNAGREED, self.sent[0]['text'])

    def test_missing_fbo_is_unknown_not_zero_and_does_not_erase_situation1(self):
        self.fbo = None
        self.worker.cycle()
        e = self.evidence()
        self.assertNotIn('fbo', e['actual'])
        self.assertIn('fbo', e['errors'])
        self.assertIn('situation1', e['facts'])

    def test_missing_company_row_is_unknown_not_reserve(self):
        self.q = 0
        def missing(tool, result):
            if tool == 'stocks_1c':
                result.update(results=[], count=0)
            return result
        self.mutate_response = missing
        self.worker.cycle()
        self.assertNotIn('company', self.evidence()['actual'])
        self.assertNotIn('reserve3', self.evidence()['facts'])
        self.assertEqual(self.evidence()['result'], 'read_error')
        self.assertNotIn(w.UNAGREED, self.sent[0]['text'])

    def test_reserve_requires_known_recent_company_actuality(self):
        self.q, self.company = 0, 3
        def stale(tool, result):
            if tool == 'stocks_1c':
                result['stock_actuality'] = [dict(blockid=2, updated_at='2026-11-17T00:00:00')]
            return result
        self.mutate_response = stale
        self.worker.cycle()
        self.assertNotIn('situation2', self.evidence()['facts'])
        self.assertEqual(self.evidence()['result'], 'read_error')

    def test_source_cutoff_historical_future_and_wrong_channel_excluded(self):
        for updates in [dict(received_at='2026-11-18T20:59:59Z'), dict(historical=1),
                        dict(received_at='2026-11-20T00:00:00Z'), dict(chat_id='123')]:
            with self.subTest(updates=updates):
                for field, value in updates.items():
                    self.db.execute('UPDATE signals SET ' + field + '=? WHERE id=1', (value,))
                self.db.commit()
                self.worker.cycle()
                self.assertEqual(self.db.execute('SELECT count(*) FROM sig015_test_items').fetchone()[0], 0)
                self.assertEqual(self.calls, [])
                self.db.execute("UPDATE signals SET received_at='2026-11-18T21:00:01Z',historical=0,chat_id=?", (str(w.CHANNEL),))
                self.db.commit()

    def test_current_time_gate_blocks_even_future_original_in_archive(self):
        self.worker.clock = lambda: '2026-11-18T20:59:59Z'
        self.assertEqual(self.worker.cycle()['guard'], 'before_cutoff')
        self.assertEqual(self.calls, [])
        self.assertEqual(self.sent, [])

    def test_cutoff_cannot_be_moved_before_authorization(self):
        self.settings['cutoff'] = '2026-11-17T21:00:00Z'
        with self.assertRaises(ValueError):
            self.make()

    def test_disabled_or_non_test_cannot_run(self):
        for key in ('enabled', 'test_mode'):
            self.settings[key] = False
            self.assertEqual(self.worker.cycle()['guard'], 'disabled')
            self.settings[key] = True
        self.assertEqual(self.calls, [])

    def test_bad_positions_kept_duplicate_source_positions_share_one_result(self):
        self.source_text('Карточки с обнуленными остатками\noz_laser_123_Один\noz_laser_123_Один\nwb_laser_bad_Товар\noz_other_12_Name')
        self.worker.cycle()
        rows = self.db.execute('SELECT * FROM sig015_test_items ORDER BY rowid').fetchall()
        self.assertEqual(len(rows), 3)
        self.assertEqual(len(json.loads(rows[0]['positions_json'])), 2)
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(self.db.execute('SELECT count(*) FROM actions').fetchone()[0], 3)
        self.assertEqual(json.loads(rows[1]['evidence_json'])['result'], 'unknown_diagnostic')

    def test_subjects_not_silently_dropped(self):
        self.db.execute("INSERT INTO subjects VALUES(1,'sku','777','wb','novok','test')")
        self.db.commit()
        self.worker.cycle()
        self.assertEqual(self.db.execute('SELECT count(*) FROM sig015_test_items').fetchone()[0], 2)
        self.assertIn('777', ''.join(x['text'] for x in self.sent))

    def test_wrong_live_identity_or_primary_warehouse_never_classifies_positive(self):
        # Fresh isolated item state for each case, no real effects.
        for field in ('sku', 'warehouse', 'block', 'offer', 'card', 'stale', 'multiple'):
            with self.subTest(field=field):
                def mismatch(tool, result):
                    if tool == 'marketplaces_stock_get':
                        if field == 'sku': result['live_stock']['sku'] = 999
                        if field == 'warehouse': result['live_stock']['warehouse_id'] = 999
                        if field == 'block': result['target']['blockid'] = 1
                        if field == 'offer': result['target']['offer_id'] = 'OTHER'
                        if field == 'card': result['cards'][0]['id'] = 999
                        if field == 'stale': result['live_checked_at'] = '2020-01-01T00:00:00'
                        if field == 'multiple': result['warehouses'] *= 2
                    return result
                self.mutate_response = mismatch
                self.worker.ingest(dict(self.db.execute('SELECT * FROM signals').fetchone()))
                item = dict(self.db.execute('SELECT * FROM sig015_test_items').fetchone())
                e = self.worker.inspect(item, dict(self.db.execute('SELECT * FROM signals').fetchone()))
                self.assertEqual(e['result'], 'read_error')
                self.assertNotIn('situation1', e['facts'])

    def test_catalog_missing_and_duplicate_fail_without_network(self):
        self.catalog.execute('DELETE FROM product_listing')
        self.worker.cycle()
        self.assertEqual(self.evidence()['result'], 'read_error')
        self.assertEqual(self.calls, [])
        text = self.sent[0]['text']
        self.assertIn('Ozon\nЛазер-мастер\n123', text)
        self.assertIn('Проверка не завершена: не найдено однозначное соответствие SKU.', text)
        self.assertIn('1С — 0 шт.', text)
        self.assertIn('FBS — 0 шт.', text)
        self.assertIn('FBO — 0 шт.', text)
        self.assertIn('В исключениях: не подтверждено.', text)
        self.assertNotIn('Исходные позиции:', text)
        self.assertNotIn('"identity"', text)
        self.assertLess(len(text), 900)

    def test_test_signal_metadata_is_not_a_product(self):
        rows = w.parse_items('🧪 Карточки с обнуленными остатками\nОбнуленные остатки\n'
            'oz_laser_3436475720_Вазон, oz_novok_6157530482_Кобура, '
            'oz_ultra_744064573_Плиобокс, wb_novok_632477135_ДРЕВОЧ, '
            'wb_novok_2003687287_Кобура\n@Mp_manger1 @larikse\n\nтестовое сообщение')
        self.assertEqual([r['sku'] for r in rows],
            ['3436475720', '6157530482', '744064573', '632477135', '2003687287'])

    def test_chunks_preserve_product_boundaries_and_content(self):
        blocks = ['Первый товар\n' + 'а' * 40, 'Второй товар\n' + 'б' * 40, 'Третий товар\n' + 'в' * 40]
        parts = w.chunks(blocks, 1, limit=280)
        bodies = [p.split('\n\n', 1)[1] for p in parts]
        self.assertEqual(''.join(bodies), '\n\n'.join(blocks))
        for block in blocks:
            self.assertTrue(any(block in body for body in bodies))

    def test_multipart_every_original_lossless_and_immutable(self):
        positions = ['bad-position-' + str(i) + '_' + '😀' * 300 for i in range(30)]
        self.source_text('Карточки с обнуленными остатками\n' + '\n'.join(positions))
        self.worker.cycle()
        owners = [r for r in self.sent if r['chat_id'] == w.OWNER]
        comments = [r for r in self.sent if r['chat_id'] == w.DISCUSSION]
        self.assertGreater(len(owners), 1)
        self.assertEqual([x['text'] for x in owners], [x['text'] for x in comments])
        payload = ''.join(x['text'].split('\n\n', 1)[1] for x in owners)
        for position in positions:
            self.assertIn(position, payload)
        self.assertTrue(all(w.utf16len(x['text']) < 3900 for x in self.sent))
        self.assertEqual(self.db.execute('SELECT count(*) FROM sig015_test_items').fetchone()[0], 30)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE sig015_test_outbox SET text='tampered'")
        self.db.rollback()

    def test_uncertain_send_never_replayed_or_remaining_parts_sent(self):
        self.source_text('Карточки с обнуленными остатками\n' + '\n'.join('bad' + str(i) for i in range(10)))
        def timeout(method, args):
            if method == 'sendMessage':
                self.sent.append(args)
                raise TimeoutError()
            self.fail('No readback expected')
        self.api = timeout
        self.worker = self.make()
        self.worker.cycle()
        self.worker = self.make()
        self.worker.cycle()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM sig015_test_outbox WHERE state='uncertain'").fetchone()[0], 1)

    def test_restart_sending_becomes_uncertain(self):
        self.worker.cycle()
        self.db.execute("UPDATE sig015_test_outbox SET state='sending' WHERE destination='owner'")
        self.db.commit()
        self.worker = self.make()
        self.worker.cycle()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.db.execute("SELECT state FROM sig015_test_outbox WHERE destination='owner'").fetchone()[0], 'uncertain')

    def test_parent_missing_retries_only_comment_not_checks_or_owner_send(self):
        self.worker.parent = lambda source: None
        self.worker.cycle()
        self.assertEqual(len(self.sent), 1)
        self.worker.parent = lambda source: 500
        self.worker.cycle()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(len(self.calls), 5)

    def test_send_or_readback_identity_mismatch_is_uncertain(self):
        def wrong(method, args):
            result = self.telegram(method, args)
            if method == 'editMessageText':
                result['text'] = 'wrong'
            return result
        self.api = wrong
        self.worker = self.make()
        self.worker.cycle()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.db.execute("SELECT state FROM sig015_test_outbox WHERE destination='owner'").fetchone()[0], 'uncertain')

    def test_completed_evidence_survives_projection_error_without_rechecks(self):
        class Broken:
            def record_action(*args, **kwargs):
                raise RuntimeError('Projection unavailable')
        self.worker.registry = Broken()
        with self.assertRaises(RuntimeError): self.worker.cycle()
        self.assertEqual(self.item()['state'], 'done')
        self.worker = self.make()
        self.worker.cycle()
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(self.db.execute('SELECT count(*) FROM actions').fetchone()[0], 1)


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        from apps.msp_sig015_test import runtime
        self.runtime = runtime
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR', '/home/hermes/.hermes/cache/scratch'))
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = self.root / 'settings.json'
        self.paths: dict[str, Any] = dict(enabled=True, test_mode=True, cutoff=w.CUTOFF,
            registry_db=str(self.root / 'registry.db'), catalog_db=str(self.root / 'catalog.db'),
            archive_db=str(self.root / 'archive.db'), registry_module=str(self.root / 'absent.py'),
            telegram_module=str(self.root / 'never.py'))
        self.config.write_text(json.dumps(self.paths))

    def cli(self, mode, when='2026-11-18T12:00:00Z'):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = self.runtime.main(['--settings', str(self.config), mode], clock=lambda: when)
        self.assertEqual(result, 0)
        return json.loads(output.getvalue())

    def test_worker_entry_supports_same_cli(self):
        result = subprocess.run([__import__('sys').executable, str(Path(w.__file__)), '--help'],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0)
        self.assertIn('--once', result.stdout)

    def test_check_and_before_cutoff_once_do_not_open_db_or_load_adapters(self):
        with patch.object(self.runtime.sqlite3, 'connect', side_effect=AssertionError('DB opened')), patch.object(
                self.runtime, 'load', side_effect=AssertionError('adapter loaded')):
            self.assertFalse(self.cli('--check')['active'])
            self.assertEqual(self.cli('--once')['guard'], 'before_cutoff')
        self.assertEqual(list(self.root.iterdir()), [self.config])

    def test_status_uses_readonly_and_does_not_migrate(self):
        path = self.paths['registry_db']
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE sentinel(value)')
        before = Path(path).read_bytes()
        result = self.cli('--status')
        self.assertFalse(result['sig015_test_items']['installed'])
        self.assertEqual(before, Path(path).read_bytes())
        self.assertFalse(Path(path + '.sig015-test.lock').exists())

    def test_parent_mapping_exact_automatic_sender_text_unique(self):
        path = self.paths['archive_db']
        source = dict(chat_id=str(w.CHANNEL), message_id=100, text='original')
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE discussion(message_id,channel_post_id,automatic,author_json,text)')
            db.execute('INSERT INTO discussion VALUES(500,100,1,?,?)', (json.dumps(dict(sender_chat_id=w.CHANNEL)), 'original'))
        self.assertEqual(self.runtime.parent_for(source, path), 500)
        self.assertIsNone(self.runtime.parent_for(dict(source, text='changed'), path))
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            db.execute('INSERT INTO discussion VALUES(501,100,1,?,?)', (json.dumps(dict(sender_chat_id=w.CHANNEL)), 'original'))
        self.assertIsNone(self.runtime.parent_for(source, path))

    def test_failed_mcp_read_redacts_stdout_stderr_and_unknown_error(self):
        def fail(*args, **kwargs):
            return type('Result', (), dict(returncode=1, stdout='SENSITIVE', stderr='SENSITIVE'))()
        with self.assertRaises(RuntimeError) as caught:
            self.runtime.real_mcp('stocks_1c', {}, run=fail)
        self.assertNotIn('SENSITIVE', str(caught.exception))

    def test_client_read_command_exact_and_no_retry(self):
        calls = []
        def run(argv, **kwargs):
            calls.append(argv)
            return type('Result', (), dict(returncode=0, stdout=json.dumps(dict(success=True, data=dict(results=[])))))()
        self.assertEqual(self.runtime.real_mcp('stocks_1c', dict(offer_id='00.1', blockid=13), run=run), dict(results=[]))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], '/home/hermes/.local/bin/hermes-qrsite')
        self.assertEqual(json.loads(calls[0][-1])['offer_id'], '00.1')

    def test_unwrap_envelopes_and_readonly_tool_allowlist(self):
        from apps.msp_sig015_test import runtime
        raw = dict(target={})
        self.assertEqual(runtime.unwrap(dict(success=True, data=dict(content=[dict(type='text', text=json.dumps(raw))]))), raw)
        with self.assertRaises(ValueError): runtime.real_mcp('marketplaces_stock_update', {})


from apps.msp_sig015_test import worker as w


class ParseTests(unittest.TestCase):
    def test_every_position_retained_and_name_not_split(self):
        text = '🚨 Карточки с обнуленными остатками\nОбнуленные остатки\noz_laser_001_Название с_пробелами\nwb_bad_broken\n@owner'
        rows = w.parse_items(text)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['sku'], '001')
        self.assertEqual(rows[0]['name'], 'Название с_пробелами')
        self.assertIsNotNone(rows[1]['diagnostic'])


if __name__ == '__main__':
    unittest.main()
