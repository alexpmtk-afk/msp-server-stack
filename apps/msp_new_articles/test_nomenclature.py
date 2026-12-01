import copy
import importlib.util
import tempfile
import unittest
from pathlib import Path
import json


class Planning(unittest.TestCase):
    def test_fresh_release_includes_nomenclature_and_enables_click_route(self):
        import release
        self.assertIn('nomenclature.py',release.FILES)
        self.assertIn('test_nomenclature.py',release.FILES)
        self.assertTrue(hasattr(release,'make_settings'))
        settings=release.make_settings(123,'2026-12-01T00:00:00+00:00')
        self.assertTrue(settings['nomenclature_enabled'])
        self.assertTrue(settings['writes_require_owner_click'])
        self.assertFalse(settings['model_calls_enabled'])
        self.assertEqual(settings['cutoff_message_id'],123)

    def test_comment_reports_only_verified_added_card_count(self):
        import nomenclature as n
        self.assertTrue(hasattr(n,'import_comment'),'compact comment formatter missing')
        self.assertEqual(n.import_comment({'verified':True,'added':items(),'already':[items()[0]]}),'Артикулы внесены в таблицу. Добавлено карточек: 2.')
        with self.assertRaises(ValueError):n.import_comment({'verified':False,'added':items()})
        with self.assertRaises(ValueError):n.import_comment({'verified':True,'added':[],'already':items()})

    def test_existing_zero_cell_is_not_overwritten(self):
        import nomenclature as n
        s=target_snapshot();s['rows'].append(['','','','',0])
        self.assertEqual(n.plan_items(items()[:1],s)['targets'][0]['row'],4)

    def test_strict_sku_and_exact_cabinet_identity(self):
        import nomenclature as n
        for bad in ('012345','-1','1e4','1234567890123456'):
            data=items();data[0]['sku']=bad
            with self.assertRaises(ValueError):n.plan_items(data,target_snapshot())
        s=target_snapshot();data=[{'marketplace':'oz','store':'novok','sku':'1','article':'OTHER'}]
        with self.assertRaises(ValueError):n.plan_items(data,s)
        data[0]['store']='laser'
        self.assertEqual(len(n.plan_items(data,s)['added']),1)

    def test_missing_template_warns_and_bounded_array_stops(self):
        import nomenclature as n
        s=target_snapshot();s['rows'][1][3]=''
        p=n.plan_items(items(),s)
        self.assertEqual(len(p['warnings']),2)
        self.assertFalse(any(x.get('copyPaste',{}).get('destination',{}).get('startColumnIndex')==3 for x in p['body']['requests']))
        s=target_snapshot();s['rows'][1][7]='=ARRAYFORMULA(IF(E2:E10="";"";"yes"))'
        with self.assertRaises(ValueError):n.plan_items(items(),s)

    def test_protected_ranges_and_column_reordering(self):
        import nomenclature as n
        s=target_snapshot();s['protected_ranges']=[{'range':{'startColumnIndex':0,'endColumnIndex':1},'requestingUserCanEdit':False}]
        with self.assertRaises(PermissionError):n.plan_items(items(),s)
        s=target_snapshot();order=[4,5,0,3,7,1,6,2]
        s['rows']=[[row[i] for i in order] for row in s['rows']]
        p=n.plan_items(items(),s)
        self.assertEqual(p['targets'][0]['columns'],{'sku':0,'marketplace':2,'store':5,'article':7})

    def test_readback_numeric_type_formulas_and_untouched_cells(self):
        import nomenclature as n
        self.assertTrue(hasattr(n,'verify_items'),'nomenclature readback missing')
        snap=target_snapshot();plan=n.plan_items(items(),snap)
        apply_fake(plan,snap)
        self.assertTrue(n.verify_items(plan,snap)['verified'])
        snap['rows'][2][0]='wb'
        with self.assertRaises(ValueError):n.verify_items(plan,snap)
        snap=target_snapshot();plan=n.plan_items(items(),snap);apply_fake(plan,snap)
        snap['rows'][1][3]='=OVERRIDDEN()'
        with self.assertRaises(ValueError):n.verify_items(plan,snap)

    def test_exact_four_fields_numeric_sku_and_formula_extension(self):
        self.assertIsNotNone(importlib.util.find_spec('nomenclature'), 'nomenclature extension missing')
        import nomenclature as n
        snap = target_snapshot()
        plan = n.plan_items(items(), snap)
        self.assertEqual(len(plan['added']), 2)
        self.assertEqual([x['row'] for x in plan['targets']], [3, 4])
        reqs = plan['body']['requests']
        self.assertEqual(reqs[0]['appendDimension']['length'], 1)
        updates = [x['updateCells'] for x in reqs if 'updateCells' in x]
        self.assertEqual(len(updates), 8)
        self.assertEqual({x['start']['columnIndex'] for x in updates}, {0, 1, 2, 4})
        skus = [x['rows'][0]['values'][0]['userEnteredValue'] for x in updates if x['start']['columnIndex']==4]
        self.assertEqual(skus, [{'numberValue': 12345}, {'numberValue': 23456}])
        fills = [x['copyPaste'] for x in reqs if 'copyPaste' in x]
        self.assertEqual(len(fills), 6)
        self.assertTrue(all(x['pasteType']=='PASTE_FORMULA' for x in fills))
        self.assertFalse(any(x['destination']['startColumnIndex']==7 for x in fills))
        self.assertEqual(n.shift_formula('=IF($E2="E2";\'Лист2\'!C2;SUM($C$2:C2))',1), '=IF($E3="E2";\'Лист2\'!C3;SUM($C$2:C3))')


def items():
    return [{'marketplace':'oz','store':'novok','sku':'12345','article':'MR.25/1'}, {'marketplace':'wb','store':'novok','sku':'23456','article':'MR.25'}]


def target_snapshot():
    return {'rows': [['МП','Магазин','Артикул наш','артикул чистый','Артикул МП','Название','Расчёт','Флаг'], ['oz','novok','OLD','=C2',1,'=C2','=E2*2','=ARRAYFORMULA(IF(E2:E="";"";"yes"))']], 'sheet_id':77147754,'row_count':3,'can_edit':True,'formats':{},'types':{}}


def apply_fake(plan,snap):
    import nomenclature as n
    rows=snap['rows']
    for request in plan['body']['requests']:
        if 'appendDimension' in request:snap['row_count']+=request['appendDimension']['length'];continue
        if 'updateCells' in request:
            u=request['updateCells'];ri=u['start']['rowIndex'];ci=u['start']['columnIndex'];data=u['rows'][0]['values'][0]
            value=next(iter(data['userEnteredValue'].values()))
            snap['types'][f'{ri}:{ci}']=next(iter(data['userEnteredValue']))
            if 'userEnteredFormat' in data:snap['formats'][f'{ri}:{ci}']=data['userEnteredFormat']['numberFormat']
        else:
            p=request['copyPaste'];ri=p['destination']['startRowIndex'];ci=p['destination']['startColumnIndex'];sr=p['source']['startRowIndex'];value=n.shift_formula(rows[sr][ci],ri-sr)
        while len(rows)<=ri:rows.append([])
        while len(rows[ri])<=ci:rows[ri].append('')
        rows[ri][ci]=value


class Workflow(unittest.TestCase):
    def test_import_verified_in_shared_registry(self):
        import engine,integrations as io,os
        candidate=io.load('new_articles_nom_journal_candidate',Path(os.environ.get('NEW_ARTICLES_TEST_JOURNAL','/opt/mcp/projects/msp-server-stack/apps/msp_signal_registry/journal.py')))
        from test_engine import FakeGoogle,FakeTelegram
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'registry.sqlite3';bridge=io.Bridge(path);store=engine.Store(path)
            r=engine.Runtime(store,FakeTelegram(),FakeGoogle,bridge,lambda p:555,{'enabled':True,'enabled_at':'2026-11-30T00:00:00+00:00','cutoff_message_id':99})
            token=r.admit({'chat_id':str(engine.CHANNEL),'message_id':100,'date_utc':'2026-12-01T01:00:00+00:00','text':'Новые артикулы - внести в таблицу:'})
            r.tick();case=store.case(token)
            bridge.record_import(case,'verified',{'verified':True,'operation':'nomenclature','verified_at':'2026-12-01T08:00:00+00:00','added':json.loads(case['items_json']),'already':[]})
            with store.connect() as c:
                candidate.refresh(c,catalog_path=None,receipt_root=None)
                rows=[dict(x) for x in c.execute("SELECT * FROM v_unified_signal_journal WHERE operation_kind='nomenclature_import'")]
                self.assertEqual(len(rows),1)
                self.assertEqual(rows[0]['sku'],'42')
                self.assertEqual(rows[0]['verification_state'],'sheet_readback')

    def test_import_only_after_click_and_independent_from_duplicates(self):
        self.exercise()

    def test_lost_write_response_and_restart_do_not_replay(self):
        self.exercise(lost=True,restart=True)

    def test_duplicates_first_keep_nomenclature_button(self):
        self.exercise(duplicates_first=True)

    def exercise(self,lost=False,restart=False,duplicates_first=False):
        import nomenclature as n
        import engine
        from test_engine import FakeGoogle,FakeTelegram,FakeBridge
        self.assertTrue(hasattr(n,'RuntimeMixin'),'import click workflow missing')
        class Google(FakeGoogle):
            def __init__(self):super().__init__();self.nom=target_snapshot();self.nom_writes=0
            def nom_snapshot(self):return copy.deepcopy(self.nom)
            def nom_apply(self,plan,claim):
                claim();self.nom_writes+=1;apply_fake(plan,self.nom)
                if lost:raise TimeoutError('response lost after sheet write')
                return {'ok':True}
            def nom_verify(self,plan):return n.verify_items(plan,self.nom)
        class Bridge(FakeBridge):
            def record_import(self,*args):self.records.append(args)
        class Runtime(n.RuntimeMixin,engine.Runtime):pass
        with tempfile.TemporaryDirectory() as tmp:
            store=engine.Store(Path(tmp)/'registry.sqlite3');g=Google();t=FakeTelegram();b=Bridge()
            r=Runtime(store,t,lambda:g,b,lambda post:555,{'enabled':True,'enabled_at':'2026-11-30T00:00:00+00:00','cutoff_message_id':99,'nomenclature_enabled':True})
            token=r.admit({'chat_id':str(engine.CHANNEL),'message_id':100,'date_utc':'2026-12-01T01:00:00+00:00','text':'Новые артикулы - внести в таблицу:'})
            r.tick();case=store.case(token)
            buttons=t.messages[case['mid']]['reply_markup']['inline_keyboard']
            self.assertEqual({row[0]['text'] for row in buttons},{'Внести дубли','Внести артикулы'})
            self.assertEqual(g.nom_writes,0)
            self.assertFalse(r.accept_import(token,1,engine.REMOTE,engine.TOPIC,case['mid'],'bad'))
            self.assertFalse(r.accept_import(token,engine.OWNER,engine.REMOTE,1214,case['mid'],'bad-topic'))
            self.assertFalse(r.accept_import(token,engine.OWNER,engine.REMOTE,engine.TOPIC,case['mid']+1,'bad-mid'))
            if duplicates_first:
                self.assertTrue(r.accept(token,engine.OWNER,engine.REMOTE,engine.TOPIC,case['mid'],'dups'))
                r.tick()
                self.assertEqual(t.messages[case['mid']]['reply_markup']['inline_keyboard'][0][0]['text'],'Внести артикулы')
            self.assertTrue(r.accept_import(token,engine.OWNER,engine.REMOTE,engine.TOPIC,case['mid'],'ok'))
            self.assertFalse(r.accept_import(token,engine.OWNER,engine.REMOTE,engine.TOPIC,case['mid'],'again'))
            if restart:r=Runtime(store,t,lambda:g,b,lambda post:555,r.config)
            r.tick()
            self.assertEqual(g.nom_writes,1)
            self.assertEqual(r.import_case(token)['state'],'done')
            receipt=json.loads(r.import_case(token)['result_json'])
            self.assertEqual(sum(m['chat']['id']==engine.DISCUSSION and m['text']==n.import_comment(receipt) for m in t.messages.values()),1)
            self.assertEqual(t.messages[case['mid']]['reply_markup']['inline_keyboard'],[] if duplicates_first else [[{'text':'Внести дубли','callback_data':engine.PREFIX+token}]])
            r.tick();self.assertEqual(g.nom_writes,1)
