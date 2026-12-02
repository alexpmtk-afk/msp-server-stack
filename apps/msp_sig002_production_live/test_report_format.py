"""Approved message contract; hermetic, no network or model."""
from copy import deepcopy
import unittest
from report_format import owner_report

class ReportFormatTests(unittest.TestCase):
    def case(self):
        return {'source_mid':2848, 'article':'DON.0125', 'product_name':'Маск/халат-пончо НАФАНЯ Осень/Весна',
                'sku':'278959452','boundary':'2026-11-16','decision':'RAISE','route':None,
                'evidence':{'days':6,'listings':[{'marketplace':'wb'}],
                    'catalogs':[{'source':'sewing','fresh':True},{'source':'metal','fresh':True}],
                    'rows':[{'source':'sewing','assessment':'completed','remaining_qty':'0','requested_qty_decimal':'50','delivered_qty_decimal':'50'}]}}

    def test_exact_approved_absent_order_card(self):
        text=owner_report(self.case())
        for field in ['Сигнал: Поднять цену','Товар: Маск/халат-пончо НАФАНЯ Осень/Весна',
                      'Наш артикул: DON.0125','SKU WB: 278959452','Исходный сигнал: https://t.me/c/3375632914/2848',
                      'Запас: 6 дней — до 16.11.2026.','Заказ производству: товар не заказан.',
                      'Запрос производству: не отправлялся — нет запланированной партии для согласования более ранней передачи.',
                      'Решение: ПОДНЯТЬ ЦЕНУ. Заказа производству нет, ожидаемая передача отсутствует. Повышение — после твоего подтверждения.']:
            self.assertIn(field,text)
        for forbidden in ['50','completed','UNKNOWN','Orgobot','Ответ производства:', 'Лазер-Мастер']:
            self.assertNotIn(forbidden,text)

    def test_order_number_belongs_to_displayed_party_not_invoice_or_completed_order(self):
        c=self.case();c['decision']='NO_RAISE'
        c['evidence']['rows'] += [
            {'source':'metal','assessment':'qualifying','remaining_qty':'76','confirmed_date':'2026-11-15','order_number':'ЛУУН-000298/1','invoice_number':'INVOICE-WRONG'},
            {'source':'metal','assessment':'after_boundary','remaining_qty':'20','confirmed_date':'2026-11-23','order_number':'LATER-WRONG'}]
        text=owner_report(c)
        self.assertIn('заказ № ЛУУН-000298/1',text)
        self.assertIn('передача 15.11.2026 — 76 шт.',text)
        self.assertNotIn('INVOICE-WRONG',text)
        self.assertNotIn('LATER-WRONG',text)

    def test_same_date_orders_keep_their_own_numbers_and_quantities(self):
        c=self.case();c['decision']='NO_RAISE'
        c['evidence']['rows']=[
            {'source':'metal','assessment':'qualifying','remaining_qty':'76','confirmed_date':'2026-11-15','order_number':'ЛУУН-000298'},
            {'source':'metal','assessment':'qualifying','remaining_qty':'12','confirmed_date':'2026-11-15','order_number':'000299/1'}]
        text=owner_report(c)
        self.assertIn('заказ № ЛУУН-000298; передача 15.11.2026 — 76 шт.',text)
        self.assertIn('заказ № 000299/1; передача 15.11.2026 — 12 шт.',text)

    def test_missing_order_number_is_explicit_but_does_not_invent_absent_order(self):
        c=self.case();c['decision']='NO_RAISE'
        c['evidence']['rows']=[{'source':'sewing','assessment':'qualifying','remaining_qty':'20','confirmed_date':'2026-11-15','order_number':''}]
        text=owner_report(c)
        self.assertIn('номер заказа в таблице не указан',text)
        self.assertIn('Решение: НЕ ПОДНИМАТЬ ЦЕНУ.',text)
        self.assertNotIn('товар не заказан',text)

    def test_only_unconfirmed_party_does_not_claim_absent_order_or_require_date(self):
        c=self.case()
        c['evidence']['rows']=[{'source':'metal','assessment':'unconfirmed_date','remaining_qty':'36','confirmed_date':None,'order_number':'ORDER-1'}]
        text=owner_report(c)
        self.assertIn('срок не подтверждён',text)
        self.assertIn('Решение: ПОДНЯТЬ ЦЕНУ.',text)
        self.assertIn('Нет партий с подтверждённым сроком передачи.',text)
        self.assertNotIn('товар не заказан',text)
        self.assertNotIn('требуют уточнения',text)

    def test_outside_window_confirmed_party_and_unconfirmed_party_raise_with_clear_reason(self):
        c=self.case();c['boundary']='2026-11-29'
        c['evidence']['rows']=[{'source':'metal','assessment':'after_boundary','remaining_qty':'36','confirmed_date':'2026-12-15','order_number':None},
                              {'source':'metal','assessment':'unconfirmed_date','remaining_qty':'36','confirmed_date':None,'order_number':None}]
        text=owner_report(c)
        self.assertIn('передача 15.12.2026 — 36 шт.',text)
        self.assertIn('Партии без подтверждённого срока не учитываются.',text)
        self.assertIn('Решение: ПОДНЯТЬ ЦЕНУ.',text)
        self.assertNotIn('УТОЧНИТЬ',text)

    def test_positive_batch_and_no_unnecessary_request(self):
        c=self.case();c['decision']='NO_RAISE'
        c['evidence']['rows']=[{'source':'metal','assessment':'qualifying','remaining_qty':'25','confirmed_date':'2026-11-15'}]
        text=owner_report(c)
        self.assertIn('передача 15.11.2026 — 25 шт.',text)
        self.assertIn('Лазер-Мастер',text)
        self.assertNotIn('ГЗП Маскировка',text)
        self.assertIn('не отправлялся — передача запланирована до границы запаса.',text)
        self.assertIn('Решение: НЕ ПОДНИМАТЬ ЦЕНУ.',text)
        self.assertNotIn('Ответ производства:',text)

    def test_wood_without_contacts_uses_table_only_and_does_not_claim_outside_window(self):
        c=self.case();c['article']='SYNTH.WOOD';c['product_name']='Учебное деревянное изделие'
        c['evidence']['rows']=[{'source':'wood','assessment':'after_boundary','remaining_qty':'40',
            'confirmed_date':'2026-11-18','order_number':None,'production_site':'Учебное производство'}]
        text=owner_report(c)
        self.assertIn('ИП Таранов, ИП Шалаев',text)
        self.assertIn('передача 18.11.2026 — 40 шт.',text)
        self.assertIn('контакты деревянного производства пока не определены',text)
        self.assertIn('Решение: ПОДНЯТЬ ЦЕНУ.',text)
        self.assertNotIn('вне условия переноса',text)
        self.assertNotIn('отправлен Насте',text)
        self.assertNotIn('Ответ производства:',text)

    def test_private_reply_d_plus_one_shows_both_dates_and_quantity(self):
        c=self.case();c.update(route='sewing',decision='NO_RAISE',responder='kezim3000',agreed_date='2026-11-17',agreed_quantity=500,result={'outcome':'confirmed'})
        text=owner_report(c,{'kezim3000':'Кирилл'})
        self.assertIn('Запрос производству: отправлен Любе и Кириллу;',text)
        self.assertIn('до 16.11.2026',text)
        self.assertIn('Ответ производства: Кирилл — передадут к 17.11.2026, 500 шт.',text)
        self.assertIn('допуск',text)
        self.assertIn('Решение: НЕ ПОДНИМАТЬ ЦЕНУ.',text)

    def test_refusal_is_not_an_invented_delivery(self):
        c=self.case();c.update(route='metal',responder='mvn_antlazer',result={'outcome':'refused'})
        c['evidence']['rows']=[{'source':'metal','assessment':'after_boundary','remaining_qty':'30','confirmed_date':'2026-11-18'}]
        text=owner_report(c,{'mvn_antlazer':'Настя'})
        self.assertIn('отправлен Насте и Егору',text)
        self.assertIn('Ответ производства: Настя — передать к запрошенному сроку не смогут.',text)
        self.assertIn('Решение: ПОДНЯТЬ ЦЕНУ.',text)
        self.assertNotIn('None',text)

    def test_unknown_never_claims_absent_order_when_schema_failed_mid_read(self):
        c=self.case();c['decision']='UNKNOWN';c['evidence']['rows']=[]
        c['evidence']['reason']='недостаточно данных: источник/схема недоступны или ошибочны; даты Telegram не используются вместо каталогов'
        text=owner_report(c)
        self.assertNotIn('товар не заказан',text)
        self.assertNotIn('Заказа производству нет',text)
        self.assertIn('не удалось проверить',text)
        self.assertIn('Не удалось прочитать таблицы производства.',text)

    def test_affected_order_unknown_shows_material_cause(self):
        c=self.case();c['decision']='UNKNOWN'
        c['evidence']['rows']=[{'source':'sewing','assessment':'missing_date','remaining_qty':'10'}]
        text=owner_report(c)
        self.assertIn('заказ есть',text)
        self.assertIn('УТОЧНИТЬ',text)
        self.assertNotIn('ПОДНЯТЬ ЦЕНУ',text)

if __name__=='__main__':
    unittest.main()
