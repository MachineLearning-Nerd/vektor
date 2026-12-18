import hashlib,unittest
from score_transfer import summarize,validate_native

class ScoreTests(unittest.TestCase):
    def test_wrong_query_on_same_root_fails(self):
        q=dict(id="a",base="one",tree="two",query="expected")
        n=dict(q,query_sha256=hashlib.sha256(b"wrong").hexdigest(),status="ok",trace=[],indexed_paths=[])
        with self.assertRaises(ValueError):validate_native(n,q)
        n['query_sha256']=hashlib.sha256(b"expected").hexdigest();validate_native(n,q)
        n['id']="b"
        with self.assertRaises(ValueError):validate_native(n,q)

    def test_per_case_regression_is_not_hidden_by_net_wins(self):
        def arm(ns,k):
            return dict(tokens=10,hit_count=len(ns),any=bool(ns),complete=len(ns)==k,hits=[["f",i] for i in ns])
        rows=[dict(project=x,id=i,arms=dict(stock=arm(s,g),candidate=arm(c,g))) for x,i,s,c,g in [
            ('A','i1',[],[1],1),('B','i2',[],[1],1),('C','i3',[1],[],1)]]
        v=summarize(rows)['candidate']
        self.assertEqual(v['lost_full'],['i3']);self.assertEqual(v['new_full'],['i1','i2']);self.assertEqual(v['wl'],[2,0,1]);self.assertFalse(v['passes'])
        v=summarize(rows[:2])['candidate'];self.assertTrue(v['passes'])

    def test_same_total_different_lines_not_equal_sets(self):
        def arm(i):return dict(tokens=1,complete=False,any=True,hit_count=1,hits=[["f",i]])
        r=summarize([dict(project='P',id='id',arms=dict(stock=arm(8),candidate=arm(9)))])['candidate']
        self.assertEqual([r['new_lines'],r['lost_lines'],r['wl']],[1,1,[0,1,0]])
if __name__=='__main__':unittest.main()
