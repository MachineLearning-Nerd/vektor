import unittest

from format_ablation import (
    clip_legacy, compact_prefix, complete_json_records, dump, native_blocks, render,
)


class FormatProjectionTests(unittest.TestCase):
    def test_exact_citation_render_and_source_whitespace(self):
        response = {"metadata": {"index_status": "full", "rendered_budget": {
            "format": "citation-lines-v1", "tokenizer": "cl100k_base"}},
            "context": [{"file": "src/example.rs", "lines": "7-9",
                         "content": "    a;  \n\t\n    c;"}]}
        text = render(native_blocks(response))
        self.assertEqual(text, "src/example.rs:7-9\n    a;  \n\t\n    c;")

    def test_context_is_untrusted_and_requires_complete_line_ranges(self):
        metadata = {"index_status": "full", "rendered_budget": {
            "format": "citation-lines-v1", "tokenizer": "cl100k_base"}}
        for file, span, content in [("a.py", "7-9", "one\ntwo"), ("a.py", None, "preview"),
                                    ("a.py\nb.py", "1-1", "one")]:
            response = {"metadata": metadata,
                        "context": [{"file": file, "lines": span, "content": content}]}
            with self.assertRaises(ValueError):
                native_blocks(response)

    def test_clipping_fallback_never_skips_rank_or_uses_partial_lines(self):
        blocks = [("a.py", 9, ["head", "keep", "x"*400]), ("b.py", 14, ["later"])]
        cap = len("a.py:9-10\nhead\nkeep")
        self.assertEqual(compact_prefix(blocks, cap, len, False), [])
        self.assertEqual(render(compact_prefix(blocks, cap, len, True)),
                         "a.py:9-10\nhead\nkeep")

    def test_reprices_final_citation_including_changed_end_line(self):
        blocks = [("s", 9, ["a", "b", "c"])]
        text = "s:9-10\na\nb"
        self.assertEqual(render(compact_prefix(blocks, len(text), len, True)), text)

    def test_does_not_assume_monotonic_tokenization(self):
        blocks = [("s", 1, ["a", "b", "c", "d"])]
        costs = {1: 15, 2: 8, 3: 14, 4: 20}
        def synthetic_bpe(text):
            return costs[len(text.splitlines())-1]
        self.assertEqual(render(compact_prefix(blocks, 10, synthetic_bpe, True)),
                         "s:1-2\na\nb")

    def test_incomplete_native_json_never_counts_citation(self):
        first = {"content": "ok", "file": "a.py", "lines": "1-1"}
        second = {"content": "x"*400, "file": "b.py", "lines": "1-1"}
        payload = dump({"context": [first, second]})
        self.assertEqual(complete_json_records(payload), (2, 2))
        trunc = clip_legacy(payload, 1 + len(dump({"context":[first]}))+45, len)
        self.assertEqual(complete_json_records(trunc), (1, 1))
        self.assertNotIn("b.py", trunc)


if __name__ == "__main__":
    unittest.main()
