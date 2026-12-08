"""Pure renderer regressions: no imports/execution of production entrypoints.

MSP_GREETING_SOURCE_DIR selects exact installed/staged sources. Otherwise run on
sanitized renderer-only fixtures, applying the published change specification.
"""
import ast

import html
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
import unittest
from unittest.mock import Mock

from changes import CHANGES, transform

BASE = Path(__file__).resolve().parent
SOURCE = os.environ.get('MSP_GREETING_SOURCE_DIR')


def source(name):
    if SOURCE:
        return (Path(SOURCE) / name).read_text()
    return transform(name, (BASE / 'fixtures' / (name + '.txt')).read_text(), check_hash=False)


def function(name, function_name, namespace=None) -> Callable[..., Any]:
    tree = ast.parse(source(name))
    node = next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == function_name)
    code = ast.Module(body=[node], type_ignores=[])
    scope: dict[str, Any] = dict(namespace or {})
    exec(compile(ast.fix_missing_locations(code), '<renderer-only>', 'exec'), scope)
    return scope[function_name]


class Templates(unittest.TestCase):
    def dimensions(self, prompt=False):
        fields = ('length_cm', 'width_cm', 'height_cm', 'weight_g')
        labels = dict(zip(fields, ('длина', 'ширина', 'высота', 'вес')))
        render = function('sig032-workflow.py', 'dimensions_text', {'FIELDS': fields, 'dimensions': SimpleNamespace(LABELS=labels)})
        return render(['SAMPLE-A', 'SAMPLE-B'], prompt)

    def test_dimensions_card_nameless(self):
        text = self.dimensions()
        self.assertTrue(text.startswith('Привет! По этим артикулам'))
        self.assertNotIn('Алина,', text)
        self.assertIn('@Alinashest97', text)
        self.assertIn('Артикул: SAMPLE-A', text)
        self.assertIn('Артикул: SAMPLE-B', text)
        self.assertIn('Размеры в упаковке в сантиметрах, вес в упаковке в граммах.', text)

    def test_dimensions_confirmation_scope_unchanged(self):
        text = self.dimensions(True)
        self.assertTrue(text.startswith('Ответь на это сообщение фактическими данными каждого артикула.'))
        self.assertIn('Обновление — во всех связанных карточках WB и Ozon, без второго подтверждения.', text)
        self.assertIn('@Alinashest97', text)

    def support(self, kind):
        queue = []
        workflow = SimpleNamespace(cabinet_names={'2': 'SAMPLE-CABINET'}, support=SimpleNamespace(_comment=lambda c: 'SAVED CONTACT DATE'), clock=lambda: '2026-12-03T06:00:00+00:00', _queue=lambda *a, **k: queue.append((a, k)))
        connection = Mock()
        connection.execute.return_value.fetchone.return_value = None
        render = function('sig032-workflow.py', '_support_form', {'digest': lambda x: 'a'*64, 'js': lambda x: json.dumps(x, ensure_ascii=False), 'GROUP': -1004306291068})
        render(workflow, connection, {'token': 'sample-case', 'offer': 'SAMPLE-A'}, {'id': 'support', 'marketplace': 'oz', 'cabinet': '2', 'offer': 'SAMPLE-A'}, kind, 1, 0)
        return queue[0][0][3]

    def test_support_plan_nameless_and_button_preserved(self):
        args = self.support('support_plan')
        self.assertTrue(args['text'].startswith('Привет! Какие действия планируешь по SAMPLE-A, Ozon, SAMPLE-CABINET?'))
        self.assertIn('@Alinashest97', args['text'])
        self.assertEqual(json.loads(args['reply_markup'])['inline_keyboard'][0][0]['text'], 'Ответить')

    def test_support_followup_nameless_and_context_preserved(self):
        text = self.support('support_check')['text']
        self.assertTrue(text.startswith('Привет! Какая сейчас ситуация с обращением по '))
        self.assertIn('SAVED CONTACT DATE', text)
        self.assertNotIn('Алина,', text)

    def test_exception_prompt_nameless(self):
        tree = ast.parse(source('sig013-live.py'))
        assign = next(n for n in ast.walk(tree) if isinstance(n, ast.Assign) and any(isinstance(c, ast.Constant) and isinstance(c.value, str) and 'Подтверждённые SKU будут сразу добавлены' in c.value for c in ast.walk(n.value)))
        q = SimpleNamespace(from_user=SimpleNamespace(id=123, first_name='SAMPLE-NAME'))
        text = eval(compile(ast.Expression(assign.value), '<prompt-only>', 'eval'), {'q': q, 'html': html})
        self.assertTrue(re.sub(r'<[^>]+>', '', text).startswith('Привет! Какие SKU добавить в исключения?'))
        self.assertNotIn('SAMPLE-NAME', text)
        self.assertIn('<a href="tg://user?id=123">Привет!</a>', text)
        self.assertIn('Если исключений нет, напишите «нет».', text)
        self.assertIn('Подтверждённые SKU будут сразу добавлены в таблицу исключений', text)

    def test_complaint_nameless_and_mention_preserved(self):
        render = function('review-worker.py', 'group_summary', {'Hold': ValueError})
        for count, wording in [(1, 'поступила 1 рекламация'), (2, 'поступило 2 рекламации'), (5, 'поступило 5 рекламаций'), (11, 'поступило 11 рекламаций'), (21, 'поступила 21 рекламация')]:
            with self.subTest(count=count):
                text = render(count)
                self.assertTrue(text.startswith('Привет!\nЗа вчера ' + wording + '.'))
                self.assertNotIn('Стас,', text)
                self.assertIn('Посмотреть новые рекламации: ', text)
                self.assertTrue(text.endswith('\n\n@Mp_manger1'))

    def test_complaint_zero_and_unknown_stay_blocked(self):
        render = function('review-worker.py', 'group_summary', {'Hold': ValueError})
        for count in (0, -1, None, '1', True):
            with self.subTest(count=count), self.assertRaises(ValueError):
                render(count)

    def test_change_spec_rejects_source_drift(self):
        for name in CHANGES:
            with self.subTest(name=name), self.assertRaises(ValueError):
                transform(name, '# not the approved installed source\n')

    def test_change_spec_rejects_duplicate_or_missing_matches(self):
        for name in CHANGES:
            fixture = (BASE / 'fixtures' / (name + '.txt')).read_text()
            with self.subTest(name=name), self.assertRaises(ValueError):
                transform(name, fixture + fixture, check_hash=False)


if __name__ == '__main__':
    unittest.main()
