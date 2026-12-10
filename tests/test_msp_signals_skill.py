"""Static, no-network Hermes MSP signal skill contract tests."""
import re
import subprocess
import sys
import unittest
from pathlib import Path
from datetime import date
from apps.msp_signal_notify.notify import identify, price_advice

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'apps/hermes/msp_signals_skill/SKILL.md'
RULES = ROOT / 'docs/signals/REVIEWED_RULES_2026-10-05.md'
SIM = ROOT / 'docs/signals/SIMULATED_NOTIFICATIONS.md'
INSTALLER = ROOT / 'scripts/deploy/install-msp-signals-skill.sh'

class SignalSkillContractTests(unittest.TestCase):
    def test_sig016_recovery_and_error_envelope_offline(self):
        for path in (ROOT/'docs/signals/SIG016_RECOVERY_10X60.md',SKILL,
                     ROOT/'config/msp-data/semantics/sig016_recovery.json'):
            self.assertIn('SIG016_RECOVERY_10X60_V1_20261210',path.read_text())
        result=subprocess.run([sys.executable,str(ROOT/'scripts/run_sig016_offline.py')],
                              cwd=ROOT,capture_output=True,text=True,timeout=120)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_sig015_override_scope_regressions_and_rule_mirrors(self):
        canonical = ROOT/'docs/signals/SIG015_ZERO_STOCK_CARDS.md'
        reference = ROOT/'apps/hermes/msp_signals_skill/references/sig015-zero-stock-cards.md'
        rule = 'SIG015_OVERRIDE_SCOPE_V1_20261210:'
        self.assertEqual([line for line in canonical.read_text().splitlines() if line.startswith(rule)],
                         [line for line in reference.read_text().splitlines() if line.startswith(rule)])
        for path in (canonical, SKILL, ROOT/'config/msp-data/semantics/sig015_zero_stock_cards.json'):
            self.assertIn('SIG015_OVERRIDE_SCOPE_V1_20261210', path.read_text())
        # Exercise the actual lifecycle regression from the existing CI job,
        # in a child with production data/credentials and network denied.
        probe = ('from scripts.run_sig015_offline import GUARD; exec(GUARD, {}); '
                 'import unittest; '
                 'suite=unittest.defaultTestLoader.loadTestsFromName("apps.msp_sig015_test.test_override_scope"); '
                 'result=unittest.TextTestRunner().run(suite); '
                 'raise SystemExit(0 if result.wasSuccessful() else 1)')
        result = subprocess.run([sys.executable, '-c', probe], cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)

    def test_skill_frontmatter_and_manual_dispatch_terms(self):
        skill = SKILL.read_text(encoding='utf-8')
        self.assertTrue(skill.startswith('---\nname: msp-signals\n'))
        self.assertIn('обработай сигналы', skill)
        self.assertIn('Поднять цену', skill)
        self.assertIn('references/reviewed-rules.md', skill)
        self.assertIn('НЕ ПОДНИМАТЬ', skill)

    def test_missing_production_date_contract_matches_notifier(self):
        skill = SKILL.read_text(encoding='utf-8')
        rules = RULES.read_text(encoding='utf-8')
        sim = SIM.read_text(encoding='utf-8')
        for title in (skill, rules, sim):
            self.assertIn('production', title.lower())
        # The current skill explicitly rejects the old inference from an
        # absent signal date; notifier parsing below remains a legacy test.
        self.assertIn('«нет даты → нет заказа»', skill)
        self.assertIn('устарели', skill)
        self.assertIn('Без даты в самом Telegram **не значит** нет заказа.', rules)
        self.assertIn('no production/inbound date', sim)
        sample = 'Поднять цену\nТовар (123456789) _6 '
        self.assertEqual(identify(sample)[0], 'SIG-002')
        a = price_advice(sample, date(2026,10,9))
        self.assertEqual(len(a),1)
        self.assertIn('РЕКОМЕНДУЕТСЯ поднять цену', a[0])
        self.assertIn('не заказан на производство', a[0])

    def test_multiline_real_telegram_format_skill_matches_notifier(self):
        signal = (
            '🔥 Поднять цену\n'
            '📦 Товар 1: Гамаши от телевизора_6_\n'
            '(Арт. 2791038373) → нужно повысить?\n'
            '📦 Товар 2: Шапка для купания\n'
            'кошек_9_26.10.26 (Арт. 985847424) → нужно повысить?'
        )
        result = price_advice(signal, date(2026, 10, 12))
        self.assertEqual(len(result), 2)
        self.assertTrue(all('РЕКОМЕНДУЕТСЯ поднять цену' in x for x in result))
        self.assertIn('SKU 2791038373', result[0])
        self.assertIn('SKU 985847424', result[1])
        self.assertIn('26.10.2026', result[1])
        skill=SKILL.read_text(encoding='utf-8')
        self.assertIn('SKU/магазин/маркетплейс',skill)
        self.assertIn('Число `_N` уже рассчитано',skill)
        self.assertIn('не пересчитывать FBS, FBO',skill)
        rule=RULES.read_text(encoding='utf-8')
        self.assertIn('каждый блок `Товар N:` анализировать отдельно, включая переносы строк', rule)
    def test_valid_and_invalid_dates_keep_original_semantics(self):
        text = 'товар (123456789) _3 12.10.2026\nтовар (987654321) _3 11.10.2026\nтовар (112233445) _3 32.10.2026'
        out=price_advice(text,date(2026,10,8))
        self.assertIn('РЕКОМЕНДУЕТСЯ поднять цену', out[0])
        self.assertIn('НЕ поднимать цену', out[1])
        self.assertIn('недостаточно данных', out[2])

    def test_all_six_reviewed_types_preserve_action_authorization(self):
        skill=SKILL.read_text(encoding='utf-8')
        for sig in ('SIG-002','SIG-016','SIG-015','SIG-021','SIG-022','SIG-032'):
            self.assertIn(sig,skill)
            self.assertIn(sig,RULES.read_text(encoding='utf-8'))
        # SIG015 has its own authorized live worker. Unapproved types remain
        # disabled; a broad obsolete "everything is off" assertion is wrong.
        self.assertIn('Для типов без отдельно разрешённого исполнителя **фактические действия отключены**',skill)
        self.assertIn('не менять цены, остатки, кампании и размеры',skill)
        self.assertIn('не отменяет отдельно разрешённую процедуру SIG015 по её точному канону',skill)
        self.assertIn('SIG015_LIVE_AUTOMATION_V1_20261120',skill)
        self.assertIn('Для рекламыSIG021/022 действует отдельное разрешение30.11.2026',skill)
        self.assertIn('Цены/остатки/размеры в рекламном маршруте не менять',skill)
        self.assertIn('только paused',skill)
        self.assertIn('отключена временно',skill)

        self.assertIn('Не отправляй повторные уведомления',skill)

    def test_installer_does_not_restart_services_or_read_secrets(self):
        txt=INSTALLER.read_text(encoding='utf-8')
        self.assertIn('--check',txt)
        self.assertIn('/home/hermes/.hermes/skills/productivity',txt)
        self.assertNotIn('systemctl restart',txt)
        self.assertNotIn('getUpdates',txt)
        self.assertNotIn('TELEGRAM_BOT_TOKEN',txt)

if __name__ == '__main__':
    unittest.main()
