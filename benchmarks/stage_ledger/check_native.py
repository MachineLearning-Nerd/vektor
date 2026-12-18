"""Replay the four synthetic Rust control receipts with the offline verifier."""

import json
from pathlib import Path
import re
import sys

from verify import require, unique, verify


PIN = "8e512b6e337e38b15c06357c49c0a8af86deb927837792a0c700656c300adca6"
MARKER = b"VEKTOR_STAGE_V1 "
OUTSIDE = "not_in_captured_scoped_candidates"
# (count, limit) for the pinned inputs under cl100k_base. Rust also recounts
# each actual rendered packet; replay does not invoke a tokenizer.
BUDGETS = {"equal": (31, 2000), "reject": (18, 2000), "full": (18, 2000), "clip": (13, 13)}
EXPECTED = {
    "equal": (1, ["emitted", "emitted", "emitted"], []),
    "reject": (1, ["emitted", "emitted", "absent_after_admission"],
               [["ThresholdRejected", "src/weak.rs", 1, 1, 0.6875, 1.0]]),
    "full": (0, ["emitted", "emitted", OUTSIDE], []),
    "clip": (0, ["emitted", "prefix_omission", OUTSIDE],
             [["RenderedPrefixClip", "src/strong.rs", 1, 2, 1]]),
}


def replay(lines):
    raw, = (line[len(MARKER):] for line in lines if line.startswith(MARKER))
    receipts = json.loads(raw, object_pairs_hook=unique)
    require(set(receipts) == set(EXPECTED))
    source = Path(__file__).with_name("native.json").read_bytes()
    for case, (excluded, observations, branches) in EXPECTED.items():
        receipt = receipts[case]
        require(set(receipt) == {"trace", "branches", "rendered_tokens", "limit", "response_sha256"})
        require(re.fullmatch("[0-9a-f]{64}", receipt["response_sha256"]))
        budget = receipt["rendered_tokens"], receipt["limit"]
        require(all(type(n) is int for n in budget) and budget == BUDGETS[case])
        report = verify(source, PIN, json.dumps(receipt["trace"], allow_nan=False).encode())
        require(report["excluded_count"] == excluded and report["observations"] == observations)
        require(report["origins"] != "unknown" and "unknown" not in report["origins"])
        # Python equality would accept true for 1 (and 1.0 for 1).
        require(json.dumps(receipt["branches"], allow_nan=False) == json.dumps(branches))


if __name__ == "__main__":
    try:
        replay(sys.stdin.buffer)
    except (ValueError, TypeError, KeyError, OSError, RecursionError):
        sys.exit("missing or invalid native control receipt")
    print("Verified all four native stage controls.")
