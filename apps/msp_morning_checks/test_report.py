import unittest
import json
from pathlib import Path
from mcp_retry import format_report
from monitor import outcome


class SubblockReportTests(unittest.TestCase):
    def test_semantics_agree_with_approved_list_format(self):
        policy = json.loads((Path(__file__).resolve().parents[2] /
                             'config/msp-data/semantics/morning_resource_checks.json').read_text())
        report = policy.get('report', {})
        self.assertEqual(report.get('rule_id'), 'MSP_MORNING_SUBBLOCK_REPORT_V2_20261130')
        self.assertTrue(report.get('list_every_current_section'))
        self.assertFalse(report.get('visibility_is_functional_success', True))

    def test_current_catalog_is_listed_with_per_section_result(self):
        result = {'finished_at_msk': '2026-11-30T08:33:17+00:00',
                  'connection': {'status': 'OK'}, 'catalog_status': 'FRESH_DOCUMENTATION',
                  'sections': [{'title': 'Новый подблок', 'status': 'READ_OK'},
                               {'title': 'Другой подблок', 'status': 'ACCESS_403'}]}
        self.assertEqual(format_report(result).splitlines(), [
            'MCP QR-сайт', '30.11.2026, 11:33:17 МСК',
            '✅ Новый подблок', '❌ Другой подблок — HTTP 403: доступ запрещён.'])

    def test_structured_method_http_error_is_diagnosed_without_echoing_message(self):
        response = {'isError': True, 'structuredContent': {
            'error': {'http_status': 403, 'message': 'private-business-detail'}}}
        status = outcome(response)
        self.assertEqual(status, 'ACCESS_403')
        result = {'finished_at_msk': '2026-11-30T11:33:17+03:00',
                  'connection': {'status': 'OK'}, 'catalog_status': 'FRESH_DOCUMENTATION',
                  'sections': [{'title': 'Подблок', 'status': status}]}
        self.assertIn('HTTP 403: доступ запрещён.', format_report(result))
        self.assertNotIn('private-business-detail', format_report(result))

    def test_visibility_and_new_section_are_never_green(self):
        result = {'finished_at_msk': '2026-11-30T11:33:17+03:00', 'connection': {'status': 'OK'},
                  'catalog_status': 'FRESH_DOCUMENTATION', 'sections': [
                      {'title': 'Пауза рекламы', 'status': 'VISIBLE_ONLY'},
                      {'title': 'Неизвестный новый подблок', 'status': 'NOT_CHECKED',
                       'reason': 'NEW_SECTION_NO_REVIEWED_PROBE'}]}
        text = format_report(result)
        self.assertNotIn('✅', text)
        self.assertIn('⚪ Пауза рекламы —', text)
        self.assertIn('⚪ Неизвестный новый подблок —', text)

    def test_common_auth_failure_marks_each_section_unchecked(self):
        result = {'finished_at_msk': '2026-11-30T11:33:17+03:00', 'connection': {'status': 'AUTH_401'},
                  'catalog_status': 'FRESH_DOCUMENTATION', 'sections': [
                      {'title': title, 'status': 'NOT_CHECKED', 'reason': 'prerequisite:AUTH_401'}
                      for title in ('Первый', 'Второй', 'Третий')]}
        text = format_report(result)
        self.assertEqual(text.count('⚪'), 3)
        self.assertNotIn('❌', text)
        self.assertNotIn('✅', text)
        self.assertEqual(text.count('HTTP 401'), 3)

    def test_stale_catalog_is_not_reported_as_complete(self):
        result = {'finished_at_msk': '2026-11-30T11:33:17+03:00', 'connection': {'status': 'OK'},
                  'catalog_status': 'LAST_KNOWN_DOCUMENTATION', 'sections': []}
        self.assertIn('⚠️ Актуальность полного перечня подблоков не подтверждена.', format_report(result))


if __name__ == '__main__':
    unittest.main()
