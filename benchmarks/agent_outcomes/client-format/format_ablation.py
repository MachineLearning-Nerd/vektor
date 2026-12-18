#!/usr/bin/env python3
"""Replay Qwen model-visible serialization against pinned native Vektor packets."""
import argparse
import hashlib
import json
from pathlib import Path
from urllib import request

FORM = "citation-lines-v1"
TOKENIZER = "cl100k_base"


def dump(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"))


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def tokenizer(port):
    open_ = request.build_opener(request.ProxyHandler({})).open
    url = f"http://127.0.0.1:{port}/tokenize"
    def count(text):
        payload = {"content": text, "add_special": False, "parse_special": False}
        req = request.Request(url, data=dump(payload).encode(),
                              headers={"Content-Type": "application/json"})
        with open_(req, timeout=10) as response:
            return len(json.load(response)["tokens"])
    return count


def clip_legacy(text, cap, count):
    if count(text) <= cap:
        return text
    suffix = "\n[output truncated to budget]"
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if count(text[:mid] + suffix) <= cap:
            low = mid
        else:
            high = mid - 1
    return text[:low] + suffix


def native_blocks(response):
    met = response["metadata"]
    mode = met["rendered_budget"]
    if met["index_status"] != "full" or mode["format"] != FORM or mode["tokenizer"] != TOKENIZER:
        raise ValueError("expected full immutable ranked rendered packet")
    blocks = []
    for row in response["context"]:
        path, span, content = row["file"], row["lines"], row["content"]
        if not isinstance(path, str) or "\n" in path or "\r" in path or not span:
            raise ValueError("uncitable row")
        a, b = map(int, span.split("-"))
        lines = content.split("\n")
        if not 1 <= a <= b or len(lines) != b - a + 1:
            raise ValueError("source line/range mismatch")
        blocks.append((path, a, lines))
    return blocks


def render(blocks):
    return "\n\n".join(f"{path}:{a}-{a + len(lines) - 1}\n" + "\n".join(lines)
                       for path, a, lines in blocks)


def compact_prefix(blocks, cap, count, clip_lines):
    output = []
    for path, start, lines in blocks:
        full = output + [(path, start, lines)]
        if count(render(full)) <= cap:
            output = full
            continue
        if clip_lines:
            # Do not assume token count monotonically increases with source
            # length. Evaluate real final model-visible strings, in reverse
            # length order, stopping at the first measured fit.
            for n in range(len(lines) - 1, 0, -1):
                prefix = output + [(path, start, lines[:n])]
                if count(render(prefix)) <= cap:
                    output = prefix
                    break
        break  # Preserve native order. Never bypass a rank to make room.
    return output


def complete_json_records(text):
    first = '{"context":['
    if not text.startswith(first):
        return 0, 0
    offset = len(first)
    rows, lines = 0, 0
    while offset < len(text):
        try:
            row, offset = json.JSONDecoder().raw_decode(text, offset)
        except json.JSONDecodeError:
            break
        if not isinstance(row, dict) or not row.get("file") or not row.get("lines"):
            break
        lo, hi = map(int, row["lines"].split("-"))
        rows += 1
        lines += hi - lo + 1
        if text[offset:offset+1] != ",":
            break
        offset += 1
    return rows, lines


def audit(case, response, source, cap, count, actual=None):
    blocks = native_blocks(response)
    canonical = render(blocks)
    origin = dump(response)
    legacy = clip_legacy(origin, cap, count)
    intact = compact_prefix(blocks, cap, count, False)
    with_final_line_clip = compact_prefix(blocks, cap, count, True)
    legacy_ok = True
    try:
        json.loads(legacy)
    except json.JSONDecodeError:
        legacy_ok = False
    for kept, original in zip(with_final_line_clip, blocks):
        path, start, rows = kept
        original_path, original_start, original_lines = original
        assert (path, start, rows) == (original_path, original_start, original_lines[:len(rows)])

    def receipt(packet):
        total, matches = 0, 0
        for path, start, rows in packet:
            content = (source / path).read_bytes().decode("utf-8").replace("\r\n", "\n")
            live = content.split("\n")[start-1:start-1+len(rows)]
            assert len(live) == len(rows)
            total += len(rows)
            matches += sum(a == b for a, b in zip(rows, live))
        text = render(packet)
        return {"tokens": count(text), "records": len(packet), "source_lines": total,
                "snapshot_verbatim_lines": matches, "sha256": digest(text)}

    n, ln = complete_json_records(legacy)
    n_all, ln_all = complete_json_records(origin)
    assert n_all == len(blocks) and ln_all == sum(len(b[2]) for b in blocks)
    return {
        "case": case, "qwen_cap": cap, "native_budget": response["metadata"]["rendered_budget"],
        "native_full_json": {
            "tokens": count(origin), "records": n_all, "source_lines": ln_all,
            "sha256": digest(origin),
        },
        "legacy_json_after_clip": {
            "tokens": count(legacy), "all_json_valid": legacy_ok, "fully_cited_records": n,
            "fully_cited_source_lines": ln, "sha256": digest(legacy),
            "matches_saved_initial_packet": legacy == actual if actual is not None else None,
        },
        "canonical_unclipped": receipt(blocks),
        "canonical_records_at_qwen_cap": receipt(intact),
        "canonical_final_complete_lines_at_qwen_cap": receipt(with_final_line_clip),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("port", type=int)
    p.add_argument("--work", required=True, type=Path)
    p.add_argument("--candidate", required=True, type=Path)
    p.add_argument("--pilot", type=Path)
    args = p.parse_args()
    count = tokenizer(args.port)
    rows = []
    runs = sorted((args.work / "raw-exact").glob("*.json"))
    actual = None
    if args.pilot is not None:
        r0 = json.loads((args.pilot / "run-vektor-2000.json").read_bytes())
        actual = r0["transcript"][1]["content"].split(
            "Initial retrieval (you can use the tools to inspect further):\n", 1)[1]
    for row in runs:
        cap = int(row.stem)
        rows.append(audit("pilot-exact", json.loads(row.read_bytes()),
                          args.candidate / "roots/attrs-25.3.0", cap, count,
                          actual if cap == 2000 else None))
    for path in sorted((args.candidate / "outputs").glob("*.packets")):
        project, case, cap = path.stem.rsplit("-", 2)
        if project not in {"attrs-25.3.0", "walkdir-2.5.0", "csv-core-0.1.13"} or case != "0":
            continue
        packets = json.loads(path.read_bytes())
        for phase in ("first", "second"):
            rows.append(audit(f"{project}:{phase}", packets[phase],
                              args.candidate / "roots" / project, int(cap), count))
    for row in rows:
        cap = row["qwen_cap"]
        for packet in ("legacy_json_after_clip", "canonical_records_at_qwen_cap",
                       "canonical_final_complete_lines_at_qwen_cap"):
            assert row[packet]["tokens"] <= cap, row
    print(json.dumps({"schema": "source-format-ablation/v1", "rows": rows}, indent=2))


if __name__ == "__main__":
    main()

