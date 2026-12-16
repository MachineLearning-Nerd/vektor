"""Score fresh or frozen Vektor traces and the pinned ARB rankers on shared paths."""
import argparse
import hashlib
import json
from pathlib import Path

from live import (BUDGETS, MODEL, SPACES, SPLITS, Span, arb_rows, check_manifest, check_span,
                  pack, sha, snapshot, tasks, validate_packet)
from score import supplied
from agent_retrieval_bench import baseline, corpus, repomap_eval


def verify_evaluator():
    directory = Path(baseline.__file__).parent
    digest = hashlib.sha256()
    for f in sorted(directory.glob("*.py")):
        digest.update(f.name.encode() + b"\0" + hashlib.sha256(f.read_bytes()).digest())
    if (digest.hexdigest() != "be29e1c8cff6fb844e02e24c53569c3e43efb9c61c498933f0139c0296197a6f"
            or any(Path(m.__file__).parent != directory for m in (corpus, repomap_eval))):
        raise ValueError("Expected ARB 9e4d689 source tree")


def file_ranks(query, rows, candidates, common):
    filtered = [s for s in rows if s["path"] in common]
    bm25 = baseline.rank_chunks_for_ranker(query, filtered, "bm25")
    index = repomap_eval.build_repomap_index(filtered)
    sample = {"task_type": "trace2code", "query": json.loads(query)}
    ranked = repomap_eval.rank_files_for_sample(sample, query, index, common, 0.65, 0.25, 0.10)
    return {
        "vektor": list(dict.fromkeys(s.file for s in candidates if s.file in common)),
        "bm25": baseline.unique_ranked_paths(bm25),
        "repomap": [p for p, _, _ in ranked],
    }


def locate(query, source, common):
    # Each arm uses the same top-20 file reader. Within each file choose
    # 24-line windows by BM25. Visit the best window of each file in rank
    # order before visiting second windows; no supplied/gold mask in ranking.
    windows = []
    for p in sorted(common):
        lines = source[p]
        for start in range(0, len(lines), 24):
            windows.append(dict(path=p, text="\n".join(lines[start:start+24]),
                                chunk_id=f"{start:09d}", start=start+1, end=min(start+24, len(lines))))
    ranked = baseline.rank_chunks_for_ranker(query, windows, "bm25")
    by_file = {p: [] for p in common}
    for w in ranked:
        by_file[w["path"]].append(Span(w["path"], w["start"], w["end"]))
    return by_file


def common_reader(by_file, paths):
    return [by_file[p][i] for i in range(2) for p in paths[:20] if i < len(by_file[p])]


def lines_for(spans, source):
    result = set()
    for row in spans:
        span = Span(*row)
        check_span(span, source)
        result.update(span.lines())
    return result


def metrics(lines, needed, shown):
    novel = lines - shown
    hits = len(novel & needed)
    return dict(hits=hits, unseen=len(novel), recall=hits / len(needed),
                precision=hits / len(novel) if novel else 0.0)


def decode_candidates(raw, space, binary):
    if (raw["model"] != MODEL or raw["embedding_space"] != space
            or raw["binary_sha256"] != binary or len(binary) != 64):
        raise ValueError("Wrong model, embedding space or executable")
    if any(type(i) is not int or not 0 <= i < len(raw["eligible"])
           for i, _, _ in raw["ranked_spans"]):
        raise ValueError("Invalid candidate path index")
    return [Span(raw["eligible"][i], a, b) for i, a, b in raw["ranked_spans"]]


def full_chunks(repo, commit, files, eligible):
    chunks = []
    for path in sorted(eligible):
        content = files[path].decode(errors="replace")
        chunks.extend(corpus.chunks_for_file(repo, commit, path, content, max_chunk_chars=len(content)))
    return chunks


def compare(query, source, rows, candidates, common, targets, needed, shown):
    ranks = file_ranks(query, rows, candidates, common)
    windows = locate(query, source, common)
    arms = {}
    for name, paths in ranks.items():
        reader = common_reader(windows, paths)
        packets = {}
        for cap in BUDGETS:
            packet, lines = pack(source, reader, cap)
            packets[cap] = dict(tokens=packet["tokens"], sha256=packet["sha256"],
                                **metrics(lines, needed, shown))
        first_target = next((i for i, path in enumerate(paths, 1) if path in targets), None)
        arms[name] = dict(top20=paths[:20], underfill=max(0, 20-len(paths)), first_target=first_target,
                          file_recall20=baseline.recall_at(targets, paths, 20),
                          reader=packets)
    return arms


def score(sample, query, raw, space, binary):
    if (raw["id"] != sample["id"] or raw["repo"] != sample["repo"]
            or raw["base_commit"] != sample["base_commit"]
            or raw["query_sha256"] != sha(query.encode())):
        raise ValueError("Trace and task differ")
    repo = sample["repo"]
    commit = sample["base_commit"]
    files = snapshot(repo, commit)
    source = {p: data.decode(errors="replace").splitlines() for p, data in files.items()}
    rows = arb_rows(f"corpus/v2_trace2code/{repo.replace('/', '__')}/{commit}.chunks.jsonl")
    released = {r["path"] for r in rows}
    eligible = set(raw["eligible"])
    common = released & eligible
    candidates = decode_candidates(raw, space, binary)
    check_manifest(raw["eligible"], raw["index"])
    if not common or not eligible <= files.keys():
        raise ValueError("Empty shared corpus or ineligible candidate")
    targets = set(baseline.target_gold_files(sample))
    gold = lines_for([(g["path"], g["start_line"], g["end_line"]) for g in sample["gold_spans"]], source)
    if not targets or {p for p, _ in gold} != targets:
        raise ValueError("Target paths do not match spans")
    shown = supplied(query, {p: source[p] for p in eligible | targets})
    needed = gold - shown
    if not needed:
        raise ValueError("No new annotated lines")
    # Matched input files: each ranker sees all Vektor-indexable files
    # from the base snapshot. Keep the released-chunks comparison separate.
    full = full_chunks(repo, commit, files, eligible)
    matched = compare(query, source, full, candidates, eligible, targets, needed, shown)
    released_arms = compare(query, source, rows, candidates, common, targets, needed, shown)
    live = {}
    allowed_source = {p: source[p] for p in eligible}
    for cap in BUDGETS:
        packet = raw["packets"][str(cap)]
        validate_packet(packet, allowed_source, cap)
        complete = [Span(*s) for s in packet["complete"]]
        replay = packet["strict_replay"]
        lines = lines_for(replay["spans"], allowed_source)
        live[cap] = dict(rendered_tokens=packet["rendered_tokens"],
                         source_tokens=packet["source_tokens"], over_cap=packet["rendered_tokens"] > cap,
                         complete_lines=metrics(lines_for(complete, source), needed, shown),
                         strict_replay=dict(tokens=replay["tokens"], **metrics(lines, needed, shown)))
    top20 = set(matched["vektor"]["top20"])
    covered = lines_for(candidates, allowed_source) & needed
    return dict(id=sample["id"], split=raw["split"], repo=repo, base_commit=commit,
                embedding_space=space, binary_sha256=binary,
                candidates=len(candidates), candidate_files=len({s.file for s in candidates}),
                eligible=len(eligible), released=len(released), shared=len(common),
                targets=len(targets), targets_outside_common=len(targets-common),
                needed=len(needed), exposed=len(gold & shown),
                targets_outside_eligible=len(targets-eligible),
                candidate_hits=len(covered), candidate_hits_in_top20=sum(p in top20 for p, _ in covered),
                matched=matched, released_arms=released_arms, live=live)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("captures", type=Path)
    p.add_argument("split", choices=SPLITS)
    p.add_argument("--space", required=True, choices=SPACES)
    p.add_argument("--binary-sha256", required=True)
    args = p.parse_args()
    verify_evaluator()
    for sample, query in tasks(args.split):
        raw = json.loads((args.captures / f"{sample['id']}.json").read_text())
        if raw["split"] != args.split:
            raise ValueError("Split mismatch")
        print(json.dumps(score(sample, query, raw, args.space, args.binary_sha256),
                         sort_keys=True))
