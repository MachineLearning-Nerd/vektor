"""Validate all matched rows; show line, packet and transport totals separately."""
import json
from pathlib import Path

if not __debug__:
    raise RuntimeError("Run this benchmark with Python assertions enabled.")


def records(name):
    frozen = json.loads(Path("freeze.json").read_text())
    tasks = frozen["tasks"]
    data = {}
    for line in Path(name).read_text().splitlines():
        row = json.loads(line)
        key = row["id"], row["cap"]
        assert key not in data and "error" not in row, key
        assert row["packet_tokens"] <= row["cap"] and row["calls"] == 1
        task = tasks[row["id"]]
        assert row["kind"] == task["kind"] and row["project"] == task["project"]
        got = set()
        for start,end in row["ranges"]:
            assert 1 <= start <= end
            got.update(range(start,end+1))
        targets = task["targets"]
        gold = set(range(targets[0][1], targets[0][2]+1)) if len(targets)==1 else set()
        assert row["hits"] == len(got & gold) and row["needed"] == len(gold)
        assert row["returned"] == len(got)
        assert row["complete"] == (bool(gold) and gold <= got)
        assert row["exact"] == (bool(gold) and row["ranges"] == [targets[0][1:]])
        data[key] = row
    assert set(data) == {(idx,b) for idx,t in enumerate(tasks)
                         for b in frozen["budgets"]
                         if not (name == "codanna.jsonl" and t["kind"] == "unanchored")}
    return data

if __name__ == "__main__":
    arms = {name:records(name+".jsonl") for name in ["stock","trial","codanna"]
            if name != "codanna" or Path("codanna.jsonl").exists()}
    for k,row in arms["trial"].items():
        if row["kind"] == "unanchored":
            assert row["packet_sha256"] == arms["stock"][k]["packet_sha256"]
        else:
            assert row["success"] is True, k
    for cap in [2000,8000]:
        for name,data in arms.items():
            rows = [r for r in data.values() if r["kind"]=="qualified" and r["cap"]==cap]
            keys = ["hits","needed","returned","complete","exact","packet_tokens","calls"]
            keys += (["reader_calls","cli_json_tokens","argv_tokens"] if name=="codanna"
                     else ["request_tokens","reply_tokens","trimmed"])
            totals = {k:sum(r[k] for r in rows) for k in keys}
            print(cap, name, len(rows), totals)
            print("Misses:", {r["id"]:r["needed"]-r["hits"] for r in rows if not r["complete"]})
