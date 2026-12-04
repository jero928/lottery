import copy
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from common import ROOT,TZ,read,write
from model import hit,any_theory,features,forecast
from update_data import validate,run,settle,verify_ledger,analysis_window,fetch_official
from confirm_publication import confirm

class SyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.rows=validate(read(ROOT/'data.json')['draws'])

    def test_any_selected_tail(self):
        self.assertTrue(hit([1,6],[1,11,21,31,5]))
        self.assertTrue(hit([1,6],[1,16,22,33,39]))
        self.assertFalse(hit([1,6],[2,3,4,5,7]))
        with self.assertRaises(ValueError):hit([1,1],[1,2,3,4,5])
        self.assertLess(any_theory([0,1]),any_theory([1,2]))
        self.assertTrue(.70<any_theory([1,2])<.71)

    def test_rule_migration_preserves_original_records(self):
        ledger=read(ROOT/'archive/predictions.json');pubs=read(ROOT/'archive/publications.json')
        original=copy.deepcopy(ledger)
        first=ledger[0]
        actual=dict(period=first['period'],date=first['targetDate'],numbers=[7,17,27,37,2])
        old=dict(predictionHash=first['hash'],rule='both-distinct-tails-v1',hit=False,eligible=True)
        results=settle(ledger,pubs,[actual],[old])
        self.assertEqual(results[0],old)
        self.assertEqual(len(results),2)
        self.assertTrue(results[1]['hit'])
        self.assertEqual(settle(ledger,pubs,[actual],results),results)
        self.assertEqual(ledger,original)

    def test_unconfirmed_publication_saves_hit_without_inflating_accuracy(self):
        ledger=read(ROOT/'archive/predictions.json')
        p=ledger[0];tail=p['tails'][0]
        matching=next(n for n in range(1,40) if n%10==tail)
        numbers=[matching]+[n for n in range(1,40) if n!=matching][:4]
        actual=dict(period=p['period'],date=p['targetDate'],numbers=numbers)
        original=copy.deepcopy(ledger)
        results=settle(ledger,[],[actual],[])
        self.assertTrue(results[0]['hit'])
        self.assertFalse(results[0]['eligible'])
        self.assertEqual(results[0]['reason'],'publication_unconfirmed')
        self.assertEqual(settle(ledger,[],[actual],results),results)
        self.assertEqual(ledger,original)

    def test_manual_draw_official_reconciliation(self):
        manual=dict(self.rows[-1],verificationStatus='user_provided_pending_official')
        official=dict(manual,source='official',rawSha256='test-hash',updatedAt='test')
        official.pop('verificationStatus')
        merged=validate([manual,official])
        self.assertEqual(merged[0]['verificationStatus'],'official_confirmed')
        self.assertEqual(merged[0]['source'],'official')
        official['numbers']=[1,2,3,4,6]
        with self.assertRaises(ValueError):validate([manual,official])

    def test_validation_and_preservation(self):
        r=copy.deepcopy(self.rows[:5]);self.assertEqual(len(validate(r+[r[0]])),5)
        bad=copy.deepcopy(r[0]);bad['numbers']=[1,1,2,3,4]
        with self.assertRaises(ValueError):validate([bad])
        bad['date']='2099-01-01'
        with self.assertRaises(ValueError):validate([bad])
        with self.assertRaises(ValueError):validate([r[0],r[2]])
        conflict=copy.deepcopy(r[0]);conflict['numbers']=[1,2,3,4,5]
        if conflict['numbers']==r[0]['numbers']:conflict['numbers']=[2,3,4,5,6]
        with self.assertRaises(ValueError):validate(r+[conflict])

    def test_half_year_boundary_and_fetch_scope(self):
        from urllib.parse import urlparse,parse_qs
        clock=dt.datetime(2026,11,1,9,tzinfo=TZ)
        rows=[r for r in self.rows if r["date"]<=clock.date().isoformat()]
        cutoff=clock.date()-dt.timedelta(days=179)
        chosen=analysis_window(rows,clock)
        self.assertTrue(chosen)
        self.assertTrue(all(cutoff.isoformat()<=r['date']<='2026-11-01' for r in chosen))
        self.assertLess(len(chosen),len(rows))
        requested=[]
        def fixture(url):
            month=parse_qs(urlparse(url).query)['month'][0];requested.append(month)
            rr=[dict(lotteryDate=r['date'],period=r['period'],drawNumberSize=r['numbers']) for r in rows if r['date'].startswith(month)]
            return json.dumps(dict(rtCode=0,content=dict(totalSize=len(rr),daily539Res=rr))).encode()
        with tempfile.TemporaryDirectory() as tmp:
            merged=fetch_official(Path(tmp),rows,clock,fixture)
        self.assertEqual(requested[0],rows[-1]['date'][:7])
        self.assertEqual(requested[-1],'2026-11')
        self.assertEqual(len(merged),len(rows),'Archived older draws must not be deleted')

    def test_incremental_fetch_reconciles_pending_and_catches_up(self):
        from urllib.parse import urlparse,parse_qs
        clock=dt.datetime(2026,12,3,9,tzinfo=TZ)
        rows=copy.deepcopy([r for r in self.rows if r['date']<='2026-11-30'])
        pending=next(r for r in rows if r['date'].startswith('2026-10'))
        pending['verificationStatus']='user_provided_pending_official'
        requested=[]
        def fixture(url):
            month=parse_qs(urlparse(url).query)['month'][0];requested.append(month)
            self.assertGreaterEqual(month,'2026-10','Must not request archived summer months')
            rr=[dict(lotteryDate=r['date'],period=r['period'],drawNumberSize=r['numbers']) for r in self.rows if r['date'].startswith(month) and r['date']<=clock.date().isoformat()]
            return json.dumps(dict(rtCode=0,content=dict(totalSize=len(rr),daily539Res=rr))).encode()
        with tempfile.TemporaryDirectory() as tmp:
            merged=fetch_official(Path(tmp),rows,clock,fixture)
        self.assertEqual(requested,['2026-10','2026-11','2026-12'])
        self.assertEqual(merged[-1]['period'],[r for r in self.rows if r['date']<=clock.date().isoformat()][-1]['period'])
        reconciled=next(r for r in merged if r['period']==pending['period'])
        self.assertEqual(reconciled['verificationStatus'],'official_confirmed')

    def test_bootstrap_fetches_half_year_when_history_is_short(self):
        from urllib.parse import urlparse,parse_qs
        clock=dt.datetime(2026,12,3,9,tzinfo=TZ);requested=[]
        def fixture(url):
            month=parse_qs(urlparse(url).query)['month'][0];requested.append(month)
            rr=[dict(lotteryDate=r['date'],period=r['period'],drawNumberSize=r['numbers']) for r in self.rows if r['date'].startswith(month) and r['date']<=clock.date().isoformat()]
            return json.dumps(dict(rtCode=0,content=dict(totalSize=len(rr),daily539Res=rr))).encode()
        with tempfile.TemporaryDirectory() as tmp:
            merged=fetch_official(Path(tmp),[r for r in self.rows if r['date']<=clock.date().isoformat()][-2:],clock,fixture)
        self.assertEqual(requested[0],'2026-06')
        self.assertEqual(requested[-1],'2026-12')
        self.assertGreater(len(merged),2)

    def test_no_future_leakage(self):
        rows=copy.deepcopy(self.rows[:70]);x,y=features(rows);a=forecast(x,y,60)
        # Isolated test fixture only, never written to official history.
        for r in rows[60:]:r['numbers']=[1,2,3,4,5]
        xx,yy=features(rows);np.testing.assert_array_equal(x[:61],xx[:61]);self.assertEqual(a,forecast(xx,yy,60))

    def test_full_loop_and_no_overwrite(self):
        rows=self.rows[:65]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);write(root/'data.json',dict(draws=rows[:60],fetchedAt='2026-01-01T00:00:00+08:00'))
            day=dt.date.fromisoformat(rows[60]['date']);clock=dt.datetime.combine(day,dt.time(18),TZ)
            with patch('update_data.fetch_official',return_value=rows[:60]):self.assertTrue(run(root,clock=clock))
            ledger=read(root/'archive/predictions.json');original=copy.deepcopy(ledger)
            with patch('update_data.fetch_official',return_value=rows[:60]),patch('update_data.analyze',side_effect=AssertionError('must not retrain unchanged data')):
                self.assertTrue(run(root,clock=clock+dt.timedelta(minutes=30)))
            self.assertEqual(original,read(root/'archive/predictions.json'))
            self.assertTrue(confirm(root,clock=clock+dt.timedelta(minutes=35),run_url='unit-test',commit='unit-test'))
            self.assertFalse(confirm(root,clock=clock+dt.timedelta(minutes=36)))
            after=clock.replace(hour=21)
            with patch('update_data.fetch_official',return_value=rows[:61]):self.assertTrue(run(root,clock=after))
            data=read(root/'data.json');self.assertEqual(data['ai']['liveSummary']['settled'],1)
            self.assertEqual(data['ai']['prediction']['afterPeriod'],rows[60]['period'])
            self.assertEqual(read(root/'archive/predictions.json')[0],original[0])
            result=read(root/'archive/settlements.json')[0]
            self.assertEqual(result['hit'],hit(original[0]['tails'],rows[60]['numbers']))
            prior=(root/'data.json').read_bytes();success=read(root/'status.json')['lastSuccessAt']
            with patch('update_data.fetch_official',side_effect=RuntimeError('unit-test source failure')):self.assertFalse(run(root,clock=after))
            self.assertEqual((root/'data.json').read_bytes(),prior)
            self.assertEqual(read(root/'status.json')['lastSuccessAt'],success)

    def test_late_publication_excluded_and_ledger_tamper_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);rows=self.rows[:61];day=dt.date.fromisoformat(rows[60]['date']);clock=dt.datetime.combine(day,dt.time(18),TZ)
            write(root/'data.json',dict(draws=rows[:60],fetchedAt=clock.isoformat()))
            with patch('update_data.fetch_official',return_value=rows[:60]):self.assertTrue(run(root,clock=clock))
            confirm(root,clock=clock.replace(hour=21))
            results=settle(read(root/'archive/predictions.json'),read(root/'archive/publications.json'),rows,[])
            self.assertFalse(results[0]['eligible'])
            ledger=read(root/'archive/predictions.json');ledger[0]['tails']=[0,1]
            with self.assertRaises(ValueError):verify_ledger(ledger)

if __name__=='__main__':unittest.main()
