"""Authored controls only. No repository queries, native process or tokenizer."""

from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import verify


HERE = Path(__file__).resolve().parent
PIN = "b173307000387bfb6e506b54fcc3f2ca95e5665addaf8f93010ac0dbe24ff60e"
RAW = (HERE / "fixture.json").read_bytes()
TRACE = json.loads((HERE / "trace.json").read_bytes())


def encode(obj):
    return json.dumps(obj).encode()


def report(trace):
    return verify.verify(RAW, PIN, encode(trace))


def authored(spans, probes):
    """Independent numbered source. None of the verifier's splitters are used."""
    lines = [f"  source-{i}  " for i in range(1, 42)]
    raw = encode(dict(version=1, files={"x": "\r\n".join(lines)},
                      probes=[["x", n] for n in probes]))
    pin = sha256(raw).hexdigest()
    stages = {}
    for key, coords in zip(("scoped", "admitted", "prepack", "emitted"), spans):
        rows = [["x", a, b, "\n".join(lines[a-1:b])] for a, b in coords]
        stages[key] = dict(count=len(rows), rows=rows)
    return verify.verify(raw, pin, encode(dict(TRACE, stages=stages, manifest_sha256=pin)))


class LedgerTests(unittest.TestCase):
    def test_all_observations_reordering_and_unique_prefix(self):
        self.assertEqual(report(TRACE), dict(
            version=1, token_check="unknown", excluded_count=2,
            observations=["not_in_captured_scoped_candidates", "absent_after_admission",
                          "absent_before_pack", "emitted", "emitted", "prefix_omission",
                          "not_emitted"],
            origins=[dict(scoped=0, admitted=0, prepack=0, trimmed_lines=1)]))

    def test_same_output_three_histories(self):
        a, b = (1, 2), (4, 6)
        histories = [([a], [a], [a]), ([a, b], [a], [a]), ([a, b], [a, b], [a, b])]
        observed = [authored((*history, [a]), [5])["observations"][0] for history in histories]
        self.assertEqual(observed, ["not_in_captured_scoped_candidates",
                                    "absent_after_admission", "not_emitted"])

    def test_overlap_is_not_an_envelope(self):
        seq = [(1, 10), (4, 13), (7, 16)]
        got = authored((seq, seq, seq[:1], seq[:1]), [10, 12])
        self.assertEqual(got["observations"], ["emitted", "absent_before_pack"])

    def test_two_possible_prefix_origins(self):
        seq = [(20, 30), (20, 40)]
        for candidates in (seq, seq[::-1]):
            got = authored((seq, seq, candidates, [(20, 21)]), [21, 24])
            self.assertEqual(got["origins"], ["unknown"])
            self.assertEqual(got["observations"], ["emitted", "not_emitted"])

    def test_duplicate_occurrences_never_resolved_by_order(self):
        seq = [(1, 3), (1, 3)]
        for stages in [(seq,) * 4, (seq, seq[:1], seq[:1], seq[:1])]:
            got = authored(stages, [1])
            self.assertEqual(got["observations"], ["emitted"])
            self.assertEqual(got["origins"], ["unknown"] * len(stages[-1]))

    def test_impossible_order_count_or_nonprefix_rejected(self):
        seq = [(2, 4), (5, 7)]
        for stages in ((seq, seq[::-1], seq, seq), (seq, seq, seq, seq[::-1]),
                       (seq, seq, seq * 2, seq), (seq, seq, seq, seq * 2),
                       (seq, seq, seq, [(3, 4)])):
            with self.assertRaises(ValueError):
                authored(stages, [3])

    def test_explicit_zero_differs_from_missing_or_aggregate(self):
        empty = {k: dict(count=0, rows=[]) for k in TRACE["stages"]}
        got = report(dict(TRACE, stages=empty))
        self.assertEqual(got["observations"], ["not_in_captured_scoped_candidates"] * 7)
        for partial in ({}, dict(empty, scoped=None), dict(empty, scoped={"count": 0}),
                        dict(empty, admitted=dict(count=1, rows=[]))):
            self.assertEqual(report(dict(TRACE, stages=partial))["observations"], ["unknown"] * 7)

    def test_unsupported_scope_and_expansion(self):
        for trace in (dict(TRACE, full_index=False), dict(TRACE, related=True)):
            self.assertEqual(report(trace)["observations"], ["unknown"] * 7)

    def test_physical_line_lf_crlf_and_unicode(self):
        self.assertEqual(verify.physical("a\r\n\nb\rc\f\u2028\u2029\nz\r"),
                         ["a", "", "b\rc\f\u2028\u2029", "z\r"])
        self.assertEqual(verify.physical("a\n\n"), ["a", ""])
        self.assertEqual(verify.physical(""), [])

    def test_mismatch_and_partial_bytes(self):
        for key in TRACE["stages"]:
            for suffix in (" ", "\n", "\r"):
                trace = deepcopy(TRACE)
                trace["stages"][key]["rows"][0][3] += suffix
                with self.assertRaises(ValueError):
                    report(trace)
        trace = deepcopy(TRACE)
        trace["stages"]["emitted"]["rows"][0][3] = "// first emitted ✓\n// ne"
        with self.assertRaises(ValueError):
            report(trace)

    def test_blank_prefix_never_emitted(self):
        with self.assertRaises(ValueError):
            verify.rows(dict(count=1, rows=[["x", 1, 2, " \n\t"]]), {"x": [" ", "\t"]}, True)

    def test_outside_scope_and_malformed_manifest(self):
        for path in ("/tmp/test", "../x", "a/../x", "x//z", "a/./b", "a\\b", "x\n", "C:/x"):
            raw = encode(dict(version=1, files={path: "hi"}, probes=[[path, 1]]))
            with self.assertRaises(ValueError):
                verify.snapshot(raw, sha256(raw).hexdigest())
        with self.assertRaises(ValueError):
            verify.verify(RAW + b" ", PIN, encode(TRACE))
        for trace in (dict(TRACE, manifest_sha256="0" * 64), dict(TRACE, version=True),
                      dict(TRACE, excluded_count=-1), dict(TRACE, excluded_rows=["x"])):
            with self.assertRaises(ValueError):
                report(trace)
        for raw in (b'{"version":1,"version":1}', b" " * (verify.MAX_BYTES + 1)):
            with self.assertRaises(ValueError):
                verify.parse(raw)

    def test_cli_never_echoes_invalid_trace(self):
        trace = deepcopy(TRACE)
        trace["stages"]["scoped"]["rows"][0][0] = "secret-file.py"
        # Prove portable stdin actually parses valid records (exit 2 alone could
        # also mean there is no file named "-").
        cmd = [sys.executable, "-B", "verify.py", "--manifest", "fixture.json",
               "--pin", PIN, "--trace", "-"]
        ok = subprocess.run(cmd, cwd=HERE, input=encode(TRACE), capture_output=True)
        self.assertEqual(ok.returncode, 0)
        self.assertEqual(json.loads(ok.stdout), report(TRACE))
        run = subprocess.run(cmd, cwd=HERE, input=encode(trace), capture_output=True)
        message = b"invalid ledger input" + os.linesep.encode()
        self.assertEqual((run.returncode, run.stdout, run.stderr), (2, b"", message))


if __name__ == "__main__":
    unittest.main()
