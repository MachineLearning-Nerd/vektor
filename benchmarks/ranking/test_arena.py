import copy
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import arena
from arena import ENC, Span, check_packet, locked, read_files, report, source_lines


def observation(content, cap=100):
    text = "f:1-3\n" + content
    tokens = len(ENC.encode_ordinary(text))
    return ({"rendered_budget": dict(format="citation-lines-v1", tokenizer="cl100k_base",
                                     limit=cap, total_tokens=tokens), "files_included": 1},
            [dict(file="f", lines="1-3", content=content)])


class Arena(unittest.TestCase):
    def test_check_actual_wire_including_headers_and_blank_lines(self):
        source = {"f": ["  def f():", "    return 1", ""]}
        pair = observation("def f():\n    return 1\n")
        self.assertEqual(check_packet(*pair, source, 100)["normalized"], 1)
        for invalid in ["def f():\n    return 1", "def f():\n    return\n",
                        "def f():\nreturn 1\n", "def f():\n    return 2\n"]:
            with self.assertRaises(ValueError):
                check_packet(*observation(invalid), source, 100)
        for invalid, cap in [(observation("def f():\n    return 1\n", 1), 1), (pair, 101)]:
            with self.assertRaises(ValueError):
                check_packet(*invalid, source, cap)
        with self.assertRaises(ValueError):
            check_packet(*pair, {}, 100)
        pair[0]["rendered_budget"]["total_tokens"] -= 1
        with self.assertRaises(ValueError):
            check_packet(*pair, source, 100)

    def test_source_coordinates(self):
        self.assertEqual(source_lines(b"one\r\ntwo\x0cthree\n\n"), ["one", "two\x0cthree", ""])
        self.assertEqual(source_lines(b""), [])

    def test_reject_traversal_and_wrong_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "archive.tgz"
            for name in ("r-id/../outside", "r-id//outside", "wrong-ref/file", "r-id/a/./b"):
                with tarfile.open(path, "w:gz", pax_headers={"comment": "id"}) as f:
                    f.addfile(tarfile.TarInfo(name), io.BytesIO())
                with self.assertRaises(ValueError):
                    read_files(path, "id")

    def test_same_pool_and_distinct_unseen_evidence(self):
        span = Span("f", 1, 3)
        counts = {"raw": 0}

        def fake(exe, root, env, query, cap, **opts):
            self.assertEqual((opts["budget_mode"], opts["max_files"]), ("rendered", 16))
            meta, hits = observation("a\nb\nc", cap)
            meta.update(benchmark_selector=opts.get("benchmark_selector", "baseline"),
                        ranked_spans=[span], threshold_spans=[span], prepack_spans=[span])
            counts["raw"] += 1
            if counts["raw"] == 4:
                meta["prepack_spans"] = []
            return meta, hits

        def run(arms):
            with patch.object(arena, "context", fake):
                return arena.measure("exe", Path("/tmp"), "q", {"f": list("abc")},
                                     {("f", 2)}, {("f", 1)}, {"f"}, arms)

        packet = run(["baseline"])["baseline"]["packets"]["8000"]
        self.assertEqual((packet["hits"], packet["unseen"], packet["precision"]), (1, 2, .5))
        counts["raw"] = 0
        with self.assertRaises(ValueError):
            run(["baseline", "file"])

    def test_production_baseline_has_no_experimental_arguments(self):
        def fake(exe, root, env, query, cap, **opts):
            self.assertFalse(opts["trace_candidates"])
            self.assertNotIn("benchmark_selector", opts)
            return observation("a\nb\nc", cap)

        with patch.object(arena, "context", fake):
            result = arena.measure("exe", Path("/tmp"), "q", {"f": list("abc")},
                                   {("f", 2)}, set(), {"f"}, ("baseline",))
        self.assertNotIn("stages", result["baseline"])
        self.assertEqual(result["baseline"]["packets"]["8000"]["hits"], 1)

    def test_wire_cannot_claim_an_unranked_citation(self):
        def fake(exe, root, env, query, cap, **opts):
            meta, hits = observation("a\nb\nc", cap)
            one = [Span("f", 1, 1)]
            meta.update(benchmark_selector="baseline", ranked_spans=one,
                        threshold_spans=one, prepack_spans=one)
            return meta, hits

        with patch.object(arena, "context", fake), self.assertRaisesRegex(ValueError, "prepack"):
            arena.measure("exe", Path("/tmp"), "q", {"f": list("abc")},
                          {("f", 2)}, set(), {"f"}, ["baseline"])

    def test_rescue_is_bounded_disjoint_and_preserves_first(self):
        first = Span("f", 1, 3)
        addition = Span("f", 4, 4)

        def run(extra, old=.4, new=.6, reverse=False):
            def fake(exe, root, env, query, cap, **opts):
                meta, hits = observation("a\nb\nc", cap)
                selector = opts.get("benchmark_selector", "baseline")
                more = [extra] if selector == "rescue" else []
                order = [first] + more
                meta.update(benchmark_selector=selector, ranked_spans=[first, extra],
                            threshold_spans=order, prepack_spans=order[::-1] if reverse else order,
                            rescued_spans=[[*s, old, new] for s in more])
                return meta, hits

            with patch.object(arena, "context", fake):
                return arena.measure("exe", Path("/tmp"), "q", {"f": list("abcd")},
                                     {("f", 4)}, set(), {"f"}, ("baseline", "rescue"))

        result = run(addition)["rescue"]
        self.assertEqual(result["stages"]["rescued"]["count"], 1)
        self.assertEqual(result["packets"]["8000"]["hits"], 0)
        for extra, opts in [(addition, {"reverse": True}), (addition, {"old": .5}),
                            (addition, {"new": .49}), (Span("f", 2, 4), {})]:
            with self.assertRaises(ValueError):
                run(extra, **opts)

    def test_resume_rejects_mixed_protocol_model_and_arms(self):
        task = ("key", "org/repo", "base", "query", [])
        identity = dict(protocol=arena.PROTOCOL, binary_sha256="1", indexer_sha256="2",
                        embedding_space="bge-cls")
        manifest = dict(**identity, arms=["baseline", "rescue"])
        row = dict(id="key", repo="org/repo", base_commit="base", query_sha256=arena.sha(b"query"),
                   **identity, model=arena.MODEL, arms={"baseline": {}, "rescue": {}}, status="ok",
                   run_sha256=arena.sha(json.dumps(manifest, sort_keys=True).encode()))
        arena.verify_checkpoint(row, task, manifest)
        for change in [dict(protocol="old"), dict(arms={"baseline": {}, "file": {}}),
                       dict(model="other"), dict(run_sha256="wrong")]:
            with self.assertRaises(ValueError):
                arena.verify_checkpoint({**row, **change}, task, manifest)

    def test_gate_counts_missing_and_blocks_regressions(self):
        def run(score):
            return dict(packets={str(k): dict(recall=score, precision=.7) for k in arena.BUDGETS},
                        stages=dict(prepack_spans=dict(file_recall20=.5)))
        rows = [dict(**r, protocol=arena.PROTOCOL, model=arena.MODEL, embedding_space="bge-cls",
                     binary_sha256="a"*64, indexer_sha256="b"*64, status="ok",
                     arms=dict(baseline=run(.2), file=run(.3))) for r in locked()["tasks"]]
        self.assertTrue(report(rows, "file")["retrieval_gate_passed"])
        self.assertFalse(report(rows[:-1], "file")["retrieval_gate_passed"])
        with self.assertRaises(ValueError):
            report(rows + rows[:1], "file")
        failed = copy.deepcopy(rows)
        failed[0].update(status="unscored")
        result = report(failed, "file")
        self.assertFalse(result["retrieval_gate_passed"])
        self.assertAlmostEqual(result["utility_macro_delta"][0], .1 * 23/24)
        self.assertAlmostEqual(result["paired_macro_delta"][0], .1)
        failed[1].update(binary_sha256="incorrect")
        with self.assertRaises(ValueError):
            report(failed, "file")
        rows[0]["arms"]["file"]["packets"]["2000"]["precision"] = .6
        self.assertFalse(report(rows, "file")["retrieval_gate_passed"])


if __name__ == "__main__":
    unittest.main()
