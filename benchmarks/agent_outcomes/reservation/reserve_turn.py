#!/usr/bin/env python3
"""Backtest one reserved edit opportunity without running a model generation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess

FINAL = "This is your final action: submit a patch now."


def chat_template(messages):
    return "".join(
        f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n" for m in messages
    ) + "<|im_start|>assistant\n"


def forced(messages):
    if not messages or messages[-1]["role"] != "user":
        raise ValueError("a forced submit needs a final user message")
    if messages[-1]["content"].endswith(FINAL):
        return messages
    return messages[:-1] + [{**messages[-1], "content": messages[-1]["content"] + "\n" + FINAL}]


def available(spent, forced_input, total_cap, window, configured_output_max):
    # Keep the pilot's original input admission condition, including its
    # max-completion buffer, rather than admitting a longer context here.
    if forced_input + configured_output_max > window:
        return 0
    return max(0, min(configured_output_max, total_cap - spent - forced_input))


def states(run, count, settings):
    turns, transcript = run["turns"], run["transcript"]
    if len(transcript) != 2 + 2 * len(turns) and run["status"] != "submitted":
        raise ValueError("unexpected message count for this pilot")
    rows = []
    spent = 0
    has_next = len(transcript) >= 2 + 2 * len(turns)
    for index in range(len(turns) + has_next):
        messages = transcript[:2 + 2 * index]
        template = chat_template(messages)
        n = count(template)
        prefix = count(template.removesuffix("assistant\n"))
        observed = turns[index] if index < len(turns) else None
        if observed:
            assert observed["input_tokens"] == observed["template_input_tokens"] == n
            assert observed["total_tokens"] == n + observed["output_tokens"]
        forced_n = count(chat_template(forced(messages)))
        rows.append({"turn": index + 1, "input_tokens": n, "input_tokens_if_forced": forced_n,
                     "spent_before": spent, "observed_completion": bool(observed),
                     "next_input_prefix_floor": prefix,
                     "two_input_spend_floor": spent + n + prefix,
                     "available_output_if_forced": available(spent, forced_n, **settings)})
        if observed:
            spent += observed["total_tokens"]
    return rows


def crossings(rows, minimum, steps):
    for before, after in zip(rows, rows[1:]):
        if (before["turn"] < steps and before["observed_completion"]
                and before["available_output_if_forced"] >= minimum
                and after["available_output_if_forced"] < minimum):
            return {"submit_instead_of_exploring_at_turn": before["turn"],
                    "required_output_tokens": minimum,
                    "forced_turn_available": before["available_output_if_forced"],
                    "next_turn_available_on_original_trace": after["available_output_if_forced"]}
    return None


def tokenize(binary, model, library):
    env = dict(os.environ)
    if library:
        env["LD_LIBRARY_PATH"] = str(library)
    def count(text):
        proc = subprocess.run(
            [str(binary), "-m", str(model), "--stdin", "--ids", "--no-escape", "--log-disable"],
            input=text, text=True, capture_output=True, env=env, timeout=20, check=True,
        )
        return len(json.loads(proc.stdout))
    return count


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tokenizer", type=Path, required=True)
    p.add_argument("--model", type=Path, required=True)
    p.add_argument("--library", type=Path)
    p.add_argument("receipt", nargs="+", type=Path)
    args = p.parse_args()
    count = tokenize(args.tokenizer, args.model, args.library)
    cfg = dict(total_cap=20000, window=16384, configured_output_max=700)
    out = []
    for receipt in args.receipt:
        raw = receipt.read_bytes()
        run = json.loads(raw)
        assert run["arm"] == "vektor"
        # A killed first request isn't a turn and cannot yield a crossing.
        rows = states(run, count, cfg) if run["turns"] else []
        out.append({"retrieval_cap": run["budget"], "frozen_status": run["status"],
                    "existing_model_turns": len(run["turns"]),
                    "receipt_sha256": hashlib.sha256(raw).hexdigest(),
                    "submitted_in_frozen_run": bool(run["submitted"]), "states": rows,
                    "crossings": [crossings(rows, threshold, 8) for threshold in (160, 256)]})
    print(json.dumps({"schema": "final-turn-reservation-backtest/v1",
                      "settings": {**cfg, "max_turns": 8}, "rows": out}, indent=2))


if __name__ == "__main__":
    main()

