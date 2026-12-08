"""Portable, synthetic cross-layer checks; no credentials, imports or delivery."""
import ast
import importlib.util
import os
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WoodCrossLayerTests(unittest.TestCase):
    def test_static_inventory_can_read_all_three_importer_definitions(self):
        inventory = load('wood_inventory', 'apps/msp_google_source_checks/inventory.py')
        _, definitions = inventory.constants(ROOT / 'apps/msp_production_sync/sync.py')
        self.assertEqual(set(definitions['SOURCES']), {'sewing', 'metal', 'wood'})
        self.assertEqual(len(definitions['SOURCES']['wood']['headers']), 24)

    def test_actual_production_inventory_loop_ignores_unnamed_auxiliary_headers(self):
        inventory = load('wood_inventory', 'apps/msp_google_source_checks/inventory.py')
        _, definitions = inventory.constants(ROOT / 'apps/msp_production_sync/sync.py')
        tree = ast.parse((ROOT / 'apps/msp_google_source_checks/inventory.py').read_text())
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'inventory')
        loop = next(n for n in function.body if isinstance(n, ast.For) and isinstance(n.target, ast.Tuple))
        items = []
        def add(id, sid, tab, gid, headers, key, origin, **kwargs):
            items.append(dict(id=id, sid=sid, tab=tab, gid=gid, headers=headers,
                              key=key, origin=origin, **kwargs))
        environment = dict(p=definitions, os=os, add=add)
        with patch.dict(os.environ, {'MSP_PRODUCTION_WOOD_SHEET_ID': 'SYNTHETIC_SOURCE_IDENTIFIER'}):
            exec(compile(ast.Module(body=[loop], type_ignores=[]), '<reviewed-inventory-loop>', 'exec'), environment)
        wood = next(s for s in items if s['id'] == 'production_wood')
        self.assertEqual(wood['tab'], 'Загрузка ')
        self.assertTrue(all(any(alias.strip() for alias in aliases) for aliases in wood['headers']))
        self.assertEqual(wood['projection'], list(range(24)))
        checks = load('wood_checks', 'apps/msp_google_source_checks/checks.py')
        row = [''] * 24
        row[2] = 'SYNTHETIC/Я'
        self.assertEqual(checks.assess(wood, [list(definitions['SOURCES']['wood']['headers']), row])['code'], 'OK')

    def test_wood_has_no_employee_route_and_remains_table_only(self):
        tree = ast.parse((ROOT / 'apps/msp_sig002_production_live/engine.py').read_text())
        definitions = {n.targets[0].id: n.value for n in tree.body
                       if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)}
        table_only = definitions['TABLE_ONLY_SOURCES']
        self.assertIsInstance(table_only, ast.Call)
        assert isinstance(table_only, ast.Call)
        self.assertIn('wood', ast.literal_eval(table_only.args[0]))
        self.assertNotIn('wood', ast.literal_eval(definitions['ROUTES']))
        text = (ROOT / 'docs/data-sources/PRODUCTION_WOOD_SOURCE_CONTRACT.md').read_text()
        self.assertIn('пока не кому', text)
        self.assertIn('без ЛС', text)

    def test_timer_is_explicit_moscow_without_catch_up_and_registry_is_additive(self):
        timer = (ROOT / 'systemd/user/msp-production-wood.timer').read_text()
        self.assertIn('07:05:00 Europe/Moscow', timer)
        self.assertIn('Persistent=false', timer)
        catalog = (ROOT / 'config/msp-data/semantics/catalog.yaml').read_text()
        for name in ('production_wood_order', 'production_sewing', 'production_metal', 'product_cost'):
            self.assertIn(name, catalog)


if __name__ == '__main__':
    unittest.main()
