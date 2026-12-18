"""Score preregistered, matched agent runs. Pure stdlib; receipts come from the runner, not the model."""
import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

ARMS = {"vektor", "codanna", "no_engine"}
HEX = re.compile(r"[a-f0-9]{64}")
COMMIT = re.compile(r"[a-f0-9]{40}")


class Invalid(ValueError):
    pass


def check(ok, why):
    if not ok:
        raise Invalid(why)


def integer(x):
    return type(x) is int and x >= 0


def number(x, field, minimum=0):
    check(integer(x) and x >= minimum, f"invalid {field}")
    return x


def digest(x, field):
    check(isinstance(x, str) and HEX.fullmatch(x), f"invalid {field} digest")
    return x


def nonempty(x, field):
    check(type(x) is str and bool(x.strip()), f"empty {field}")
    return x


def canonical(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def loads(s):
    def pairs(items):
        d = {}
        for k, v in items:
            check(k not in d, f"duplicate JSON key {k}")
            d[k] = v
        return d
    return json.loads(s, object_pairs_hook=pairs)


def validate_plan(p):
    check(p["schema"] == "vektor-outcome-plan/v1", "unsupported plan")
    for k in ["model", "provider", "tokenizer", "sampling"]:
        nonempty(p[k], k)
    for k in ["harness_sha256", "common_tools_sha256", "isolation_sha256"]:
        digest(p[k], k)
    for k in ["max_total_tokens", "max_model_calls", "max_tool_calls", "timeout_s"]:
        number(p[k], k, 1)
    arms = set(p["arms"])
    check(arms in (ARMS, ARMS | {"candidate"}), "bad arms")
    for arm, adapter in p["arms"].items():
        digest(adapter["adapter_sha256"], "adapter")
        if arm != "no_engine":
            check(isinstance(adapter["commit"], str) and COMMIT.fullmatch(adapter["commit"]), "unpinned engine")
    check(sorted(p["budgets"]) == [2000, 8000], "expected 2k and 8k")
    check(bool(p["seeds"]) and all(integer(s) for s in p["seeds"]) and
          len(set(p["seeds"])) == len(p["seeds"]), "bad seeds")
    check(bool(p["tasks"]), "empty task panel")
    for name, t in p["tasks"].items():
        nonempty(name, "task")
        for k in ["prompt_sha256", "tree_sha256", "grader_sha256"]:
            digest(t[k], k)
        for suite in ["f2p", "p2p"]:
            ids = t[suite]
            check(isinstance(ids, list) and bool(ids) and all(isinstance(i, str) and i for i in ids)
                  and len(set(ids)) == len(ids), f"bad {suite}")
        check(not (set(t["f2p"]) & set(t["p2p"])), "overlapping tests")
    return canonical(p)


def usage(turns):
    check(isinstance(turns, list), "turns must be a list")
    total = 0
    seen = set()
    for t in turns:
        rid = nonempty(t["response_id"], "provider response ID")
        check(rid not in seen, "duplicate response receipt")
        seen.add(rid)
        i = number(t["input_tokens"], "input tokens")
        o = number(t["output_tokens"], "output tokens")
        check(number(t["cached_input_tokens"], "cached tokens") <= i, "cached input not contained")
        check(number(t["reasoning_tokens"], "reasoning tokens") <= o, "reasoning not contained")
        check(number(t["total_tokens"], "reported total") == i + o, "usage does not reconcile")
        check(i > 0, "zero input")
        total += i + o
    return total


def score(p, runs):
    plan_id = validate_plan(p)
    expected = {(k, b, s, a) for k in p["tasks"] for b in p["budgets"]
                for s in p["seeds"] for a in p["arms"]}
    seen, responses = {}, set()
    for r in runs:
        key = (r["task"], r["budget"], r["seed"], r["arm"])
        number(r["budget"], "budget", 1); number(r["seed"], "seed")
        check(key in expected and key not in seen, "unexpected or duplicate run")
        check(r["plan_sha256"] == plan_id, "mismatched manifest")
        check(r["schema"] == "vektor-outcome-run/v1", "unsupported receipt")
        task = p["tasks"][r["task"]]
        status = r["status"]
        check(status in {"finished", "timeout", "token_cap", "call_cap", "infrastructure"}, "unknown status")
        check(r["usage_source"] == "provider" and r["complete_usage"] is True, "incomplete/unmetered run")
        # A prompt-packet cap is not a model-turn or full-trajectory token cap.
        check(isinstance(r["context_packet_tokens"], list) and
              all(integer(n) and n <= r["budget"] for n in r["context_packet_tokens"]), "context cap exceeded")
        n = usage(r["turns"])
        check(r["turns"] or status == "infrastructure", "empty model trajectory")
        for t in r["turns"]:
            check(t["response_id"] not in responses, "response shared across runs")
            responses.add(t["response_id"])
        digest(r["transcript_sha256"], "transcript")
        check(r["source_tree_sha256"] == task["tree_sha256"] and r["grader_sha256"] == task["grader_sha256"],
              "wrong source or grader")
        gr = r["grades"]
        if status == "finished":
            digest(r["patch_sha256"], "patch")
            for k in ("f2p", "p2p"):
                check(set(gr[k]) == set(task[k]) and all(type(v) is bool for v in gr[k].values()), "missing or invalid test result")
        else:
            check(gr is None, "failed run may not claim tests passed")
        tool_calls = number(r["tool_calls"], "tool call count")
        check(len(r["context_packet_tokens"]) <= tool_calls, "more packet receipts than tool calls")
        over = n > p["max_total_tokens"] or len(r["turns"]) > p["max_model_calls"] or tool_calls > p["max_tool_calls"]
        solved = status == "finished" and not over and all(v for k in ("f2p", "p2p") for v in gr[k].values())
        seen[key] = {"solved": solved, "tokens": n, "over_cap": over, "status": status}
    check(set(seen) == expected, "incomplete paired matrix")
    if any(v["status"] == "infrastructure" for v in seen.values()):
        raise Invalid("infrastructure error: no complete paired result; do not delete only the failed arm")
    report = {}
    for b in p["budgets"]:
        subset = {k: v for k, v in seen.items() if k[1] == b}
        arm_totals = {a: {"solved": sum(v["solved"] for k, v in subset.items() if k[3] == a),
                          "all_run_tokens": sum(v["tokens"] for k, v in subset.items() if k[3] == a),
                          "runs": sum(k[3] == a for k in subset),
                          "over_cap": sum(v["over_cap"] for k, v in subset.items() if k[3] == a)}
                      for a in p["arms"]}
        comparisons = {}
        for a in sorted(set(p["arms"]) - {"no_engine"}):
            for base in (["no_engine"] if a == "codanna" else
                         ["codanna", "no_engine"] if a == "vektor" else sorted(ARMS)):
                pairs = [(v, subset[(*k[:3], base)]) for k, v in subset.items() if k[3] == a]
                counts = Counter((x["solved"], y["solved"]) for x, y in pairs)
                comparisons[f"{a}_vs_{base}"] = {"wins": counts[True, False], "losses": counts[False, True],
                    "both_solved": counts[True, True], "neither": counts[False, False],
                    "all_run_token_delta": sum(x["tokens"] - y["tokens"] for x, y in pairs)}
        report[str(b)] = {"arms": arm_totals, "paired": comparisons}
    return {"plan_sha256": plan_id, "budgets": report}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("plan", type=Path)
    ap.add_argument("runs", type=Path)
    args = ap.parse_args()
    try:
        p = loads(args.plan.read_text())
        runs = [loads(s) for s in args.runs.read_text().splitlines() if s.strip()]
        print(json.dumps(score(p, runs), indent=2, sort_keys=True))
    except (KeyError, TypeError, ValueError) as e:
        ap.exit(2, f"invalid outcome evidence: {e}\n")


if __name__ == "__main__":
    main()
