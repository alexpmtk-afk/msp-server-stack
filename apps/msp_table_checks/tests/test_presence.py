import importlib.util
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class PresenceTests(unittest.TestCase):
    def test_six_scopes_and_two_metrics_are_checked_independently(self):
        path = ROOT / 'checks.py'
        self.assertTrue(path.exists(), 'presence checker is not implemented')
        spec = importlib.util.spec_from_file_location('table_presence_checks', path)
        checks = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(checks)
        source = {
            'id': 'prices', 'book': 'x' * 24, 'gid': 0, 'tab': 'product_price',
            'label': 'Цены', 'group_columns': ['id_market', 'id_shop'],
            'scopes': [
                {'market': market, 'shop': shop, 'market_name': market, 'shop_name': shop}
                for market in ('wb', 'oz') for shop in ('ultra', 'laser', 'novok')
            ],
            'metrics': [
                {'id': 'price', 'field': 'price', 'label': 'Цены', 'min_values': 2},
                {'id': 'minimum', 'field': 'price_disc_min', 'label': 'Минимальные цены', 'min_values': 2},
            ],
        }
        rows = [['id_market', 'id_shop', 'price', 'price_disc_min']]
        for item in source['scopes']:
            rows.extend([[item['market'], item['shop'], 100, 50],
                         [item['market'], item['shop'], 100, 50],
                         [item['market'], item['shop'], '', '']])
        doc = checks.assess(source, rows)
        self.assertEqual(len(doc['items']), 12)
        self.assertTrue(all(item['status'] == 'OK' for item in doc['items']))
        self.assertTrue(all(item['count'] == 2 for item in doc['items']))
        rows[1][3] = ''
        doc = checks.assess(source, rows)
        bad = [item for item in doc['items'] if item['status'] != 'OK']
        self.assertEqual([(item['market'], item['shop'], item['field'], item['count']) for item in bad],
                         [('wb', 'ultra', 'price_disc_min', 1)])


if __name__ == '__main__':
    unittest.main()
