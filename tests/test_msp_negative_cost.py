import copy,unittest
from decimal import Decimal
from apps.msp_daily_reports import cost_guard


def rows():
    return [['экономика мп',*cost_guard.HEADERS],[],[],[],[],[],['СЕБЕСТОИМОСТЬ',*['100']*9]]

def evidence():
    return {'rule':'MSP_VERIFIED_RETURN_COGS_V1_20261202','source_id':'source','report_date':'2026-12-01','cells':{
        'D7':{'header':'WB Новокшенов','market':'wb','shop':'novok','basis':'себестоимось','period_month':'2026-12',
              'displayed':'-50','raw':'-50','chain_verified':True,
              'rows':[{'sku':'1','quantity':'2','unit_cost':'50'},{'sku':'2','quantity':'-3','unit_cost':'50'}]}}}

class VerifiedReturnsTests(unittest.TestCase):
    def test_named_month_column_can_move_past_z(self):
        from apps.msp_daily_reports.cost_returns import a1_column
        self.assertEqual([a1_column(i) for i in (0,25,26,30)],['A','Z','AA','AE'])

    def test_only_negative_with_matching_proof_is_allowed(self):
        data=rows();data[6][3]='-50'
        self.assertIn('D7',cost_guard.invalid_cost_cells(data,negative_evidence={},report_date='2026-12-01',source_id='source'))
        self.assertEqual(cost_guard.invalid_cost_cells(data,negative_evidence=evidence(),report_date='2026-12-01',source_id='source'),[])

    def test_proof_cannot_bypass_other_missing_cells(self):
        data=rows();data[6][3]='-50'
        for value in ('0','',None,'#REF!','NaN','Infinity',True):
            with self.subTest(value=value):
                changed=copy.deepcopy(data);changed[6][8]=value
                self.assertIn('I7',cost_guard.invalid_cost_cells(changed,negative_evidence=evidence(),report_date='2026-12-01',source_id='source'))

    def test_forged_incomplete_mismatched_and_other_period_evidence_is_rejected(self):
        data=rows();data[6][3]='-50'
        cases=[]
        for field,value in [('header','WB Дмитриева'),('shop','ultra'),('raw','-51'),('displayed','-51'),('period_month','2026-11'),('chain_verified',False),('rows',[])]:
            proof=evidence();proof['cells']['D7'][field]=value;cases.append(proof)
        for field,value in [('report_date','2026-11-30'),('source_id','other'),('rule','other')]:
            proof=evidence();proof[field]=value;cases.append(proof)
        for proof in cases:
            with self.subTest(proof=proof):
                self.assertIn('D7',cost_guard.invalid_cost_cells(data,negative_evidence=proof,report_date='2026-12-01',source_id='source'))

    def test_missing_or_negative_unit_cost_and_duplicate_sku_are_not_returns_proof(self):
        data=rows();data[6][3]='-50'
        for field,value in [('unit_cost',''),('unit_cost','-50'),('quantity',''),('quantity','NaN'),('quantity','-0.5'),('sku','1')]:
            proof=evidence();proof['cells']['D7']['rows'][1][field]=value
            self.assertIn('D7',cost_guard.invalid_cost_cells(data,negative_evidence=proof,report_date='2026-12-01',source_id='source'))

    def test_different_precision_is_verified_against_raw_not_rounded_net(self):
        data=rows();data[6][3]='-50'
        proof=evidence();proof['cells']['D7']['rows'][1]['unit_cost']='50.01';proof['cells']['D7']['raw']='-50.03'
        self.assertEqual(cost_guard.invalid_cost_cells(data,negative_evidence=proof,report_date='2026-12-01',source_id='source'),[])
        proof['cells']['D7']['raw']='-50.04'
        self.assertIn('D7',cost_guard.invalid_cost_cells(data,negative_evidence=proof,report_date='2026-12-01',source_id='source'))

    def test_aggregate_requires_reconciled_components_not_a_negative_flag(self):
        data=rows();data[6][1]='-50'
        proof=evidence();proof['cells']['B7']={'header':'ОБЩИЙ','raw':'-50','displayed':'-50','period_month':'2026-12','chain_verified':True,'components':{'C7':'100','D7':'-50','F7':'100','G7':'100','H7':'100','J7':'100'}}
        self.assertIn('B7',cost_guard.invalid_cost_cells(data,negative_evidence=proof,report_date='2026-12-01',source_id='source'))

    def test_negative_aggregate_and_leaf_are_allowed_only_together_with_full_chain(self):
        from apps.msp_daily_reports.cost_returns import SOURCE_MAP,TOTAL_PARTS
        data=rows();data[6][3]='-1000';proof=evidence()
        for cell in TOTAL_PARTS:
            header,market,shop,basis,_=SOURCE_MAP[cell]
            amount='-1000' if cell=='D7' else '100'
            detail=[{'sku':'1','quantity':'-10' if cell=='D7' else '1','unit_cost':'100'}]
            proof['cells'][cell]={'header':header,'market':market,'shop':shop,'basis':basis,'period_month':'2026-12','displayed':amount,'raw':amount,'chain_verified':True,'rows':detail}
        total=str(sum(Decimal(proof['cells'][c]['raw']) for c in TOTAL_PARTS));data[6][1]=total
        proof['cells']['B7']={'header':'ОБЩИЙ','raw':total,'displayed':total,'period_month':'2026-12','chain_verified':True,'components':{c:proof['cells'][c]['raw'] for c in TOTAL_PARTS}}
        self.assertEqual(cost_guard.invalid_cost_cells(data,negative_evidence=proof,report_date='2026-12-01',source_id='source'),[])

if __name__=='__main__':unittest.main()
