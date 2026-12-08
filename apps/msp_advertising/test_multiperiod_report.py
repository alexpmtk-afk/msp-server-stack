"""Owner rule: search every comparable interval, not daily-only alerts."""
import unittest
from test_daily_report import load,item


def frame(day,value,**kwargs):
 return dict(day=day,month='2026-12',period_verified=True,items=[item(spend=200,drr=value,**kwargs)])


class MultiperiodTests(unittest.TestCase):
 def test_material_growth_below_25_percent_is_not_silently_discarded(self):
  m=load();assert m
  report=m.analyse([item(spend=200,drr=.143)],
   [frame('2026-12-02',.076),frame('2026-12-05',.113)],day='2026-12-06',month='2026-12')
  self.assertEqual(len(report['selected']),1)
  row=report['selected'][0]
  self.assertEqual(row['reason'],'drr_up')
  self.assertEqual(row['baseline_day'],'2026-12-02')
  self.assertEqual(row['comparison_kind'],'multiperiod_observations')
  self.assertTrue(any(x['span_days']==4 and x['direction']=='worse' for x in row['anomalies']))
  self.assertIn('02.12',m.render(report))
  self.assertIn('06.12',m.render(report))

 def test_checks_every_available_span_up_to_29_days_in_both_directions(self):
  m=load();assert m
  history=[frame('2026-12-01',.07),frame('2026-12-09',.30),frame('2026-12-16',.21),frame('2026-12-23',.20),frame('2026-12-28',.14)]
  report=m.analyse([item(spend=200,drr=.15)],history,day='2026-12-30',month='2026-12')
  self.assertEqual(len(report['selected']),1)
  row=report['selected'][0]
  self.assertEqual({x['span_days'] for x in row['comparisons']},{29,21,14,7,2})
  self.assertEqual({x['direction'] for x in row['anomalies']},{'better','worse'})
  self.assertEqual(report['evaluations'][0]['comparisons'],row['comparisons'])

 def test_multiday_improvement_does_not_require_crossing_25_percent(self):
  m=load();assert m
  report=m.analyse([item(spend=200,drr=.08)],[frame('2026-12-02',.15)],day='2026-12-08',month='2026-12')
  row=report['selected'][0]
  self.assertEqual(row['reason'],'drr_down')
  self.assertEqual(row['baseline_day'],'2026-12-02')
  self.assertNotIn('diagnostic_request',row)

 def test_report_shows_conflicting_directions_on_different_intervals(self):
  m=load();assert m
  report=m.analyse([item(spend=200,drr=.13)],
   [frame('2026-12-02',.06),frame('2026-12-05',.30)],day='2026-12-06',month='2026-12')
  self.assertEqual(report['selected'][0]['reason'],'drr_down')
  text=m.render(report)
  self.assertIn('Другой интервал',text)
  self.assertIn('02.12',text)
  self.assertIn('6.0% → 13.0%',text)
  self.assertIn('Проверено активных РК: 1',text)

 def test_strict_display_boundary_and_identity_guards_apply_to_long_spans(self):
  m=load();assert m
  self.assertEqual(m.analyse([item(spend=200,drr=.12)],[frame('2026-12-02',.07)],day='2026-12-08',month='2026-12')['selected'],[])
  for changes in ({'sku':456},{'cabinet':'НМБ'},{'drr_basis':'raw-api'},{'drr_basis':None}):
   self.assertEqual(m.analyse([item(spend=200,drr=.15)],[frame('2026-12-02',.07,**changes)],day='2026-12-08',month='2026-12')['selected'],[])

 def test_absence_of_comparisons_is_not_a_claim_of_good_performance(self):
  m=load();assert m
  report=m.analyse([item(spend=200,drr=.10)],[],day='2026-12-06',month='2026-12')
  self.assertEqual(len(report['evaluations']),1)
  self.assertIn('нет сопоставимой',m.render(report))

 def test_repeated_campaign_spend_without_orders_is_visible_without_fake_drr(self):
  m=load();assert m
  history=[frame('2026-12-02',None,ad_spend=100,ad_orders=0,ad_orders_sum=0),
           frame('2026-12-04',None,ad_spend=150,ad_orders=0,ad_orders_sum=0)]
  report=m.analyse([item(spend=200,drr=None,ad_spend=250,ad_orders=0,ad_orders_sum=0)],history,day='2026-12-06',month='2026-12')
  self.assertEqual(len(report['selected']),1)
  row=report['selected'][0]
  self.assertEqual(row['reason'],'persistent_no_orders')
  self.assertEqual(row['baseline_day'],'2026-12-02')
  self.assertNotIn('baseline_drr',row)
  self.assertIn('250.00',m.render(report))
  self.assertIn('02.12',m.render(report))
  self.assertNotIn('рассмотреть паузу',m.render(report))

 def test_order_arrival_or_decreasing_counter_stops_persistent_zero_story(self):
  m=load();assert m
  for middle,current_cost in ((dict(ad_spend=150,ad_orders=1,ad_orders_sum=1000),250),(dict(ad_spend=300,ad_orders=0,ad_orders_sum=0),250)):
   history=[frame('2026-12-01',None,ad_spend=100,ad_orders=0,ad_orders_sum=0),
            frame('2026-12-02',None,**middle),frame('2026-12-03',None,ad_spend=200,ad_orders=0,ad_orders_sum=0)]
   result=m.analyse([item(spend=200,drr=None,ad_spend=current_cost,ad_orders=0,ad_orders_sum=0)],history,day='2026-12-06',month='2026-12')
   self.assertEqual(result['selected'],[])

 def test_shortlist_does_not_hide_every_improvement_behind_noncritical_alerts(self):
  m=load();assert m
  current=[item(cid,spend=200,drr=.15) for cid in range(1,7)]+[item(7,spend=100,drr=.10)]
  previous=[item(cid,spend=100,drr=.07) for cid in range(1,7)]+[item(7,spend=100,drr=.30)]
  report=m.analyse(current,[dict(day='2026-12-02',month='2026-12',period_verified=True,items=previous)],day='2026-12-06',month='2026-12')
  self.assertTrue(any(row['reason']=='drr_down' for row in report['selected']))
  self.assertEqual(report['improving_campaigns'],1)

 def test_quality_note_does_not_attribute_other_historical_skus_to_representative(self):
  m=load();assert m
  records=[dict(received_date='2026-10-05',mapped_sku='404',complaint='Ржавеет'),dict(received_date='2026-07-30',mapped_sku='614',complaint='Не подошло крепление')]
  note=m.quality_note(records,allowed_skus=['614'])
  self.assertNotIn('Ржавеет',note)
  self.assertIn('крепление',note)

 def test_prelaunch_zero_cost_snapshots_do_not_make_new_spend_persistent(self):
  m=load();assert m
  history=[frame('2026-12-02',None,ad_spend=0,ad_orders=0,ad_orders_sum=0),frame('2026-12-05',None,ad_spend=10,ad_orders=0,ad_orders_sum=0)]
  report=m.analyse([item(spend=200,drr=None,ad_spend=20,ad_orders=0,ad_orders_sum=0)],history,day='2026-12-06',month='2026-12')
  self.assertEqual(report['selected'],[])

 def test_semantics_and_implementation_have_the_same_approved_filter(self):
  import json
  from pathlib import Path
  m=load();assert m
  config=json.loads((Path(__file__).parents[2]/'config/msp-data/semantics/advertising_analysis.json').read_text())['daily_report']
  self.assertEqual(config['growth_and_decline_materiality_strictly_greater_pp'],int(m.SIGNIFICANT_CHANGE_PP))
  self.assertEqual(config['snapshot_lookback_calendar_days'],m.HISTORY_LOOKBACK_DAYS)

 def test_a_small_level_crossing_is_not_a_material_change_by_itself(self):
  m=load();assert m
  for previous,current in ((.249,.251),(.26,.24)):
   report=m.analyse([item(spend=200,drr=current)],[frame('2026-12-05',previous)],day='2026-12-06',month='2026-12')
   self.assertEqual(report['selected'],[])


if __name__=='__main__':unittest.main()
