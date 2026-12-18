import unittest
from pathlib import Path

from grounded_read import Source, declarations, evaluate, read


class GroundedReadTests(unittest.TestCase):
    def test_decorated_nested_definition_has_exact_boundary(self):
        source = Source("sample.py", b"class A:\n    @wrap\n    async def f(self):\n        return 1\n")
        self.assertEqual(declarations(source, "A.f"), [(2, 4)])
        result = read(source, symbol="A.f", limit=128)
        self.assertEqual(result["lines"], [2, 4])
        self.assertTrue(result["text"].endswith("        return 1"))
        self.assertEqual(read(source, symbol="A.f", limit=result["utf8_bytes"]), result)
        self.assertEqual(read(source, symbol="A.f", limit=result["utf8_bytes"]-1)["status"],
                         "over_budget")

    def test_overloaded_lexical_name_asks_or_uses_explicit_point(self):
        source = Source("sample.py", b"def f():\n    return 1\ndef f():\n    return 2\n")
        options = read(source, symbol="f", max_choices=1, limit=100)
        self.assertEqual(options, {"status": "ambiguous", "choices": [[1, 2]], "truncated": True})
        result = read(source, symbol="f", line=4, limit=100)
        self.assertEqual(result["lines"], [3, 4])
        self.assertTrue(result["text"].endswith("    return 2"))

    def test_unicode_crlf_and_exact_header_byte_ceiling(self):
        source = Source("ç.go", "\t	alpha\r\né\u0085x\r\n\tomega\r\n".encode())
        self.assertEqual(len(source.lines), 3)
        shown = "ç.go:2-2\né\u0085x"
        size = len(shown.encode())
        one = read(source, line=2, limit=size)
        self.assertEqual(one, {"status": "resolved", "lines": [2, 2],
                               "text": shown, "utf8_bytes": size})
        self.assertEqual(read(source, line=2, limit=size-1)["status"], "over_budget")

    def test_large_adjacent_line_does_not_block_other_side(self):
        source = Source("t.go", ("a"*1024+"\npoint\nnext\nend\n").encode())
        result = read(source, line=2, limit=64, max_window=2)
        self.assertEqual(result["lines"], [2, 3])

    def test_unsupported_or_malformed_symbol_abstains(self):
        self.assertEqual(read(Source("t.go", b"foo"), symbol="foo", limit=100)["status"],
                         "unsupported")
        self.assertEqual(read(Source("t.py", b"def foo:"), symbol="foo", limit=100)["status"],
                         "unparseable")
        self.assertEqual(read(Source("t.py", b"foo"), line=1, limit=100)["status"],
                         "resolved")

    def test_full_fixture_replay_and_all_controls(self):
        base = Path(__file__).resolve().parent
        if not (base / "sources").exists():
            self.skipTest("hydrate pinned public source blobs with prepare_sources.py for the full replay")
        report = evaluate(base)
        self.assertEqual(len(report["rows"]), 48)
        self.assertEqual(len(report["controls"]), 8)
        self.assertEqual(sum(len(r["gold_seen"]) for r in report["rows"]
                             if r["arm"] == "focused" and r["cap"] == 1200), 58)


if __name__ == "__main__":
    unittest.main()

