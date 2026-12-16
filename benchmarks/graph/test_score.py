import sqlite3
import unittest

from score import ENC, Span, Symbols, materialize, mix, one_hop, pack, render, stored, supplied


class PilotTests(unittest.TestCase):
    def test_citation_budget_counts_headers(self):
        source = {"a.py": ["one", "two"], "b.py": ["three"]}
        spans = [Span("a.py", 1, 2), Span("b.py", 1, 1)]
        cap = len(ENC.encode_ordinary("a.py:1-2\none\ntwo"))
        packet, lines = pack(source, spans, cap)
        self.assertEqual(packet["tokens"], cap)
        self.assertEqual(lines, {("a.py", 1), ("a.py", 2)})
        self.assertEqual(render(source, packet["spans"]), "a.py:1-2\none\ntwo")
        self.assertFalse(pack(source, spans, 1)[1])

    def test_duplicate_lines(self):
        a, b = Span("x.py", 1, 2), Span("x.py", 2, 3)
        packet, lines = pack({"x.py": ["a", "b", "c"]}, [a, b, a], 500)
        self.assertEqual(packet["spans"], [a, Span("x.py", 3, 3)])
        self.assertEqual(lines, a.lines() | b.lines())

    def test_links_and_definition_ambiguity(self):
        source = {"x.py": ["from y import abc", "abc()", "def d(): pass"],
                  "y.py": ["def abc():", "    pass", "def d(): pass"]}
        syms = Symbols(source)
        hit = Span("y.py", 1, 2)
        self.assertEqual(syms.exact("abc abc d"), [hit])
        seed = Span("x.py", 1, 2)
        with sqlite3.connect(":memory:") as db:
            materialize(syms, db)
            self.assertEqual(syms.on_demand(seed), stored(db, seed))
            self.assertEqual(one_hop([seed], lambda s: stored(db, s)), [hit])
        self.assertEqual(mix([seed], [], [hit]), [seed, hit])

    def test_mask_and_gold_union(self):
        source = {"x.py": ["a = 1", "b = 2", "c = 3", "d = 4", "pass"]}
        mask = supplied("a = 1\n  b = 2\n> c = 3\nx.py:4: AssertionError", source)
        self.assertEqual(mask, Span("x.py", 1, 4).lines())
        self.assertEqual(len(Span("x.py", 1, 5).lines() - mask), 1)


if __name__ == "__main__":
    unittest.main()
