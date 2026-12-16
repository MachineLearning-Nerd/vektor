import io
import json
from types import SimpleNamespace
import unittest
from live import ENC, MODEL, Span, check_manifest, check_space, encode_record, measure, read_reply, validate_packet
from evaluate import (common_reader, compare, decode_candidates, file_ranks,
                      full_chunks, locate, metrics, lines_for)


class Tests(unittest.TestCase):
    def test_whole_lines_only(self):
        source = {"a.py": ["one", "two", "three"]}
        result = measure([dict(file="a.py", lines="1-2", content="one\nt")], source, 32)
        self.assertEqual(result["partial_lines"], 1)
        self.assertEqual(result["complete"], [Span("a.py", 1, 1)])
        self.assertGreater(result["rendered_tokens"], result["strict_replay"]["tokens"])

    def test_live_hash_and_rendered_cost_are_checked(self):
        source = {"a.py": ["one", "two"]}
        raw = measure([dict(file="a.py", lines="1-2", content="one\nt")], source, 32)
        packet = json.loads(json.dumps(dict(source_tokens=len(ENC.encode_ordinary("one\nt")), **raw)))
        validate_packet(packet, source, 32)
        for key, value in (("sha256", "changed"), ("rendered_tokens", 4), ("source_tokens", 0)):
            with self.assertRaises(ValueError):
                validate_packet({**packet, key: value}, source, 32)

    def test_cited_trailing_blank(self):
        source = {"a": ["one", ""]}
        measured = measure([dict(file="a", lines="1-2", content="one\n")], source, 32)
        self.assertEqual(measured["complete"], [Span("a", 1, 2)])

    def test_bad_citation_fails(self):
        with self.assertRaises(ValueError):
            measure([dict(file="a.py", lines="1-1", content="wrong")], {"a.py": ["one"]}, 32)

    def test_overhead(self):
        measured = measure([dict(file="a.py", lines="1-1", content="abc")], {"a.py": ["abc"]}, 2)
        self.assertGreater(measured["rendered_tokens"], 2)
        self.assertEqual(measured["strict_replay"]["tokens"], 0)

    def test_scope_no_padding_or_duplicate(self):
        candidates = [Span(p, 1, 1) for p in ("z.py", "z.py", "b.py", "x.py")]
        rows = [dict(path=p, kind="file", text="word") for p in ("z.py", "b.py", "x.py")]
        ranks = file_ranks('{"failure_excerpt": "word"}', rows, candidates, {"z.py", "b.py"})
        self.assertEqual(ranks["vektor"], ["z.py", "b.py"])
        for arm in ranks.values():
            self.assertEqual(set(arm), {"z.py", "b.py"})

    def test_file_rank_and_underfill(self):
        files = {f"a{i}.py": b"first" for i in range(21)}
        candidates = [Span(p, 1, 1) for p in files]
        source = {p: ["first"] for p in files}
        chunks = full_chunks("r", "base", files, files)
        for n, first, deficit in ((21, 21, 0), (3, None, 17)):
            scores = compare("{}", source, chunks, candidates[:n], set(files),
                             {"a20.py"}, {("a20.py", 1)}, set())
            self.assertEqual(scores["vektor"]["first_target"], first)
            self.assertEqual(scores["vektor"]["underfill"], deficit)
            self.assertEqual(scores["vektor"]["file_recall20"], 0.0)

    def test_reader_is_independent_of_neighbours(self):
        docs = {"a": ["one"]*24 + ["two"], "b": ["two"], "c": ["three"]}
        windows = locate("two", docs, docs)
        expected = [s for s in common_reader(windows, ["b", "a"]) if s.file == "a"]
        self.assertEqual(expected, [s for s in common_reader(windows, ["a", "c"]) if s.file == "a"])
        self.assertEqual(len(expected), 2)

    def test_reject_mixed_build_and_bad_index(self):
        provenance = dict(embedding_space="bge-mean", binary_sha256="a"*64)
        rows = [Span("b", 2, 3), Span("a", 1, 1)]
        blob = dict(model=MODEL, eligible=["a", "b"], ranked_spans=rows)
        raw = json.loads(encode_record(blob, provenance))
        self.assertEqual(decode_candidates(raw, "bge-mean", "a"*64), rows)
        with self.assertRaises(ValueError):
            decode_candidates(raw, "bge-cls", "a"*64)
        with self.assertRaises(ValueError):
            decode_candidates(raw, "bge-mean", "b"*64)
        raw["ranked_spans"][0][0] = -1
        with self.assertRaises(ValueError):
            decode_candidates(raw, "bge-mean", "a"*64)

    def test_space_matches_index_metadata(self):
        check_space({"model_name": MODEL}, "bge-mean")
        check_space({"model_name": MODEL + "#onnx-cls-v1"}, "bge-cls")
        with self.assertRaises(ValueError):
            check_space({"model_name": MODEL}, "bge-cls")

    def test_invalid_reply_does_not_log_raw_source(self):
        child = SimpleNamespace(stdout=io.StringIO("private"), poll=lambda: -9)
        with self.assertRaises(RuntimeError) as error:
            read_reply(child, "tools/call", 2000)
        self.assertNotIn("private", str(error.exception))
        self.assertIn("exit=-9", str(error.exception))

    def test_manifest_rejects_partially_filtered_files(self):
        stats = dict(files=3, changed=2, failed=0, skipped_secrets=1, embeddings=2)
        check_manifest(["a", "b"], stats)
        for bad in (dict(skipped_secrets=2), dict(failed=1), dict(changed=1), dict(embeddings=0)):
            with self.assertRaises(ValueError):
                check_manifest(["a", "b"], {**stats, **bad})
        with self.assertRaises(ValueError):
            check_manifest(["a", "a"], stats)

    def test_matched_source_is_not_truncated_or_unfiltered(self):
        files = {"a.py": b"#" * 8100 + b" sentry", "excluded": b"not indexed"}
        chunks = full_chunks("r", "base", files, {"a.py"})
        self.assertEqual({c["path"] for c in chunks}, {"a.py"})
        self.assertTrue(chunks[0]["text"].endswith(" sentry"))

    def test_mask_and_overlap(self):
        lines = lines_for([["a", 1, 2], ["a", 2, 3]], {"a": ["x", "y", "z"]})
        self.assertEqual(metrics(lines, {("a", 1), ("a", 4)}, {("a", 2)}),
                         dict(hits=1, unseen=2, recall=0.5, precision=0.5))


if __name__ == "__main__":
    unittest.main()
