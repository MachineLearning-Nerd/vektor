import unittest
from anchors import anchor_terms,candidate_window,canonical,lexical_order,prefix,relocate
from score import Span,pack

class Anchors(unittest.TestCase):
    def test_prefix_parent_parity_nonoverlap(self):
        source={"a.py":[f"x {i}" for i in range(20)],"b.rs":["y"]}
        ranked=[Span("a.py",1,15),Span("a.py",8,18),Span("b.rs",1,1)]
        got,ranks=prefix(source,ranked,45)
        want,_=pack(source,ranked,45)
        self.assertEqual(got,want["spans"])
        self.assertTrue(all(ranked[i].start<=s.start<=s.end<=ranked[i].end for i,s in zip(ranks,got)))

    def test_only_viable_source_slot_moves(self):
        source={"a.py":["    1", "    2", "    3", "    4", "    5", "    6", " probe_me"]}
        original=[Span("a.py",1,5)]
        parent=[Span("a.py",1,7)]
        pr=anchor_terms("probe_me",source,parent)
        new,counts=relocate(source,parent,original,[0],pr,canonical(source,original))
        self.assertEqual(counts["changed"],1)
        self.assertTrue(new[0].start>original[0].start)
        self.assertIn(("a.py",7),new[0].lines())
        self.assertLessEqual(canonical(source,new),canonical(source,original))
        self.assertLessEqual(len(new[0].lines()),len(original[0].lines()))

    def test_zero_or_in_placed_signal_exact_fallback(self):
        source={"a.py":[" probe_me"," filler"],"b.py":["other"]}
        ranked=[Span("a.py",1,2),Span("b.py",1,1)]
        for q in ("not found","probe_me"):
            base=[Span("a.py",1,1)]
            anchors=anchor_terms(q,source,ranked)
            got,c=relocate(source,ranked,base,[0],anchors,canonical(source,base))
            self.assertEqual(base,got)
            self.assertEqual(c["changed"],0)

    def test_lexical_order_only_reorders_existing_rows(self):
        source={"a.py":[" filler"],"b.py":[" tool_query"],"c.py":[" ambiguous"]}
        ranks=[Span("a.py",1,1),Span("b.py",1,1),Span("c.py",1,1)]
        score=anchor_terms("tool_query",source,ranks)
        self.assertEqual(lexical_order(ranks,score),[ranks[1],ranks[0],ranks[2]])

if __name__=="__main__":
    unittest.main()
