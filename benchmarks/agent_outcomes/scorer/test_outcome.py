import copy
import unittest

from outcome import Invalid, canonical, loads, score, validate_plan

H="a"*64
C="c"*40


def sample():
    plan={"schema":"vektor-outcome-plan/v1","model":"fake-only/test","provider":"fixture","tokenizer":"fixture",
          "sampling":"seeded temperature=0", "common_tools_sha256":H, "isolation_sha256":H,
          "harness_sha256":H, "max_total_tokens":1000, "timeout_s":120, "max_model_calls":3, "max_tool_calls":5,
          "budgets":[2000,8000],"seeds":[1],"arms":{a:{"adapter_sha256":H,"commit":C}
           for a in ["vektor","codanna","no_engine","candidate"]},
          "tasks":{"cal":{"tree_sha256":H,"prompt_sha256":H,"grader_sha256":H,"f2p":["target"],"p2p":["control"]}}}
    rows=[]
    for budget in plan["budgets"]:
        for k,(arm,meta) in enumerate(plan["arms"].items()):
            i=100+10*k
            rows.append({"schema":"vektor-outcome-run/v1","plan_sha256":canonical(plan),"task":"cal",
              "seed":1,"arm":arm,"budget":budget,"source_tree_sha256":H,"grader_sha256":H,"patch_sha256":H,
              "transcript_sha256":H,"context_packet_tokens":[157], "tool_calls":1,"complete_usage":True,"usage_source":"provider",
              "turns":[{"response_id":f"fake-{budget}-{arm}", "input_tokens":i,"output_tokens":30,
                         "reasoning_tokens":20,"cached_input_tokens":16,"total_tokens":i+30}],
              "status":"finished","grades":{"f2p":{"target":arm!="codanna"},"p2p":{"control":True}}})
    return plan,rows


class Scoring(unittest.TestCase):
    def test_accounted(self):
        p,r=sample()
        x=score(p,r)["budgets"]["2000"]
        self.assertEqual(x["arms"]["vektor"]["all_run_tokens"],130)
        self.assertEqual(x["arms"]["codanna"]["all_run_tokens"],140)
        self.assertEqual(x["paired"]["vektor_vs_codanna"]["wins"],1)
        self.assertEqual(x["paired"]["vektor_vs_no_engine"]["all_run_token_delta"],-20)
    def test_fail_timeout_keeps_cost(self):
        p,r=sample(); r[0].update(status="timeout",grades=None)
        x=score(p,r)["budgets"]["2000"]["arms"]["vektor"]
        self.assertEqual((0,130),(x["solved"],x["all_run_tokens"]))
    def test_overcap_run_keeps_actual_cost_and_not_solved(self):
        p,r=sample();r[0]["turns"][0].update(input_tokens=1200,total_tokens=1230)
        x=score(p,r)["budgets"]["2000"]["arms"]["vektor"]
        self.assertEqual((0,1230,1),(x["solved"],x["all_run_tokens"],x["over_cap"]))
    def test_tool_cap(self):
        p,r=sample();r[0]["tool_calls"]=6
        x=score(p,r)["budgets"]["2000"]["arms"]["vektor"]
        self.assertEqual((0,1),(x["solved"],x["over_cap"]))
    def test_regression_not_solved(self):
        p,r=sample();r[0]["grades"]["p2p"]["control"]=False
        self.assertEqual(0,score(p,r)["budgets"]["2000"]["arms"]["vektor"]["solved"])
    def bad(self, mutation):
        p,r=sample();mutation(p,r)
        with self.assertRaises((Invalid, KeyError, TypeError)): score(p,r)
    def test_negative_controls(self):
        for name,fn in {
          "missing usage":lambda p,r:r[0].update(complete_usage=False),
          "approximate":lambda p,r:r[0].update(usage_source="local_estimate"),
          "missing arm":lambda p,r:r.pop(),
          "double counted total":lambda p,r:r[0]["turns"][0].update(total_tokens=999),
          "cached":lambda p,r:r[0]["turns"][0].update(cached_input_tokens=999),
          "reasoning":lambda p,r:r[0]["turns"][0].update(reasoning_tokens=999),
          "duplicate run":lambda p,r:r.append(copy.deepcopy(r[0])),
          "duplicate receipt":lambda p,r:r[1]["turns"][0].update(response_id=r[0]["turns"][0]["response_id"]),
          "unknown arm":lambda p,r:r[0].update(arm="mock_codanna"),
          "wrong snapshot":lambda p,r:r[0].update(source_tree_sha256="b"*64),
          "wrong grader":lambda p,r:r[0].update(grader_sha256="b"*64),
          "negative tool count":lambda p,r:r[0].update(tool_calls=-1),
          "more packets than calls":lambda p,r:r[0].update(tool_calls=0),
          "fraction budget":lambda p,r:r[0].update(budget=2000.0),
          "wrong plan":lambda p,r:r[0].update(plan_sha256="b"*64),
          "over packet":lambda p,r:r[0].update(context_packet_tokens=[2001]),
          "infra":lambda p,r:r[0].update(status="infrastructure",grades=None),
          "empty tests":lambda p,r:r[0].update(grades={"f2p":{}, "p2p":{}}),
          "missing controls":lambda p,r:r[0].update(grades={"f2p":{"target":True},"p2p":{}}),
          "f2p non-bool":lambda p,r:r[0]["grades"]["f2p"].update(target=1),
          "estimated input":lambda p,r:r[0]["turns"][0].update(input_tokens=100.2),
          "no measured turns":lambda p,r:r[0].update(turns=[]),
          "unlisted outcome":lambda p,r:r[0].update(status="done"),
        }.items():
            with self.subTest(name): self.bad(fn)
    def test_duplicate_keys(self):
        with self.assertRaises(Invalid): loads('{"x":1,"x":2}')
    def test_invalid_plan(self):
        for fn in [lambda p:p.update(budgets=[2000]), lambda p:p.update(seeds=[1,1]),
                   lambda p:p["arms"].pop("no_engine"), lambda p:p.update(max_model_calls=False),
                   lambda p:p["arms"]["vektor"].update(commit="main"),
                   lambda p:p["tasks"]["cal"].update(p2p=["target"])]:
            p,_=sample();fn(p)
            with self.assertRaises(Invalid):validate_plan(p)

if __name__ == "__main__":
    unittest.main()
