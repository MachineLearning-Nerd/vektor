"""Standalone synthetic checks. Run: REF55=/path/to/benchmarks/example_pivot python -B -m unittest -v."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import source_windows as sw


class Windows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m, cls.sc = sw.helpers(Path(os.environ["REF55"]))

    def test_greedy_is_deterministic_and_disjoint(self):
        fs = {"a.py": [f"{i}\n" for i in range(100)]}
        out = sw.disjoint([(5,"a.py",1,24),(4,"a.py",13,36),(3,"a.py",25,48)], fs)
        self.assertEqual([(b["start"], b["end"]) for b in out], [(1,24),(25,48)])

    def test_partial_overlap_and_line_endings(self):
        b = dict(path="a.py",start=3,end=7,text="one\r\ntwo\u2028two\r\nthree\rfour\nfive")
        drop = [{"path":"a.py","start":4,"end":5}]
        self.assertEqual(sw.remove_previously_shown([b,b],drop),
                         [dict(path="a.py",start=3,end=3,text="one\r\n"),
                          dict(path="a.py",start=6,end=7,text="four\nfive")])

    def test_equal_common_pool_and_native_order(self):
        fs={"a.py":["x\n"]*120}
        ranks=[(8,"a.py",61,84),(7,"a.py",85,108),(4,"a.py",1,24)]
        trace=[dict(path="a.py",start=None,end=None),dict(path="a.py",start=5,end=8),
               dict(path="a.py",start=70,end=71)]
        b,n=sw.common_orders(ranks,trace,fs)
        self.assertEqual([r[2] for r in b],[61,1])
        self.assertEqual([r[2] for r in n],[1,61])
        with self.assertRaises(ValueError):sw.common_orders(ranks,[dict(path="a.py",start=2,end=300)],fs)

    def test_full_entrypoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            top=Path(tmp);root=top/"fixture";root.mkdir()
            data={}
            for f,term in [("primary.py","winter nebula"),("restricted.py","winter nebula"),
                           ("tests/test_ex.py","winter nebula"),("docs/helper.py","winter nebula")]:
                path=root/f;path.parent.mkdir(exist_ok=True)
                raw="".join(f"v{i} = {i}  # {term} " + ("ordinary symbol " * 7) + "\n" for i in range(180))
                path.write_text(raw);data[f]=raw
            (root/"large.py").write_text("v = 'giantkeyword " + "many words " * 2200 + "\n")
            def git(*args):
                return subprocess.check_output(["git","-C",str(root),*args]).decode().strip()
            git("init","-q");git("add",".");git("-c","user.email=a@example.invalid","-c","user.name=Test","commit","-qm","fixture")
            pin=git("rev-parse","HEAD")
            native={"query_sha256":hashlib.sha256(b"winter nebula").hexdigest(),"base":pin,"tree":git("rev-parse","HEAD^{tree}"),"id":"x","status":"ok","blocks":[
                dict(path="primary.py",start=1,end=100,text="".join(data["primary.py"].splitlines(True)[:100]))]}
            (top/"native.json").write_text(json.dumps(native))
            (top/"trace.json").write_text(json.dumps(dict(base=pin,id="x",ranges=[dict(path="primary.py",start=1,end=100)])))
            (top/"paths.json").write_text(json.dumps(["primary.py","tests/test_ex.py","docs/helper.py"]))
            args=[sys.executable,"-B",str(Path(sw.__file__).resolve()),"--ref55",os.environ["REF55"],"--repo",str(root),
                  "--expected-head",pin,"--query","winter nebula","--stock",str(top/"native.json"),
                  "--trace",str(top/"trace.json"),"--native-paths",str(top/"paths.json")]
            j=json.loads(subprocess.check_output(args))
            self.assertEqual(j["metrics"]["production_files"],1)
            self.assertEqual(set(j["arms"]),{"direct","stock","scoped_postfilter","mixed","common_bm25","common_stock"})
            for k,arm in j["arms"].items():
                rendered=self.sc.wire("",arm)
                self.assertLessEqual(self.sc.tok(rendered),2000)
                self.assertEqual(self.sc.tok(rendered),j["metrics"]["tokens"][k])
                for b in arm:
                    self.assertEqual(b["path"],"primary.py")
                    self.assertEqual(b["text"],"".join(data[b["path"]].splitlines(True)[b["start"]-1:b["end"]]))
            m=j["arms"]["mixed"]
            self.assertGreater(len(m),1)
            shown=[(b["path"],i) for b in m for i in range(b["start"],b["end"]+1)]
            self.assertEqual(len(shown),len(set(shown)))
            j0=json.loads(subprocess.check_output(args))
            self.assertEqual(j0,j)
            # A request binding mismatch with the same repository must be refused.
            mismatch = list(args); mismatch[mismatch.index("winter nebula")] = "giantkeyword"
            self.assertNotEqual(subprocess.run(mismatch,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode,0)
            native["query_sha256"] = hashlib.sha256(b"giantkeyword").hexdigest()
            (top/"native.json").write_text(json.dumps(native))
            (top/"paths.json").write_text(json.dumps(["large.py","primary.py"]))
            giant=json.loads(subprocess.check_output(mismatch))
            self.assertEqual(giant["arms"]["direct"],[])
            self.assertGreater(giant["metrics"]["tokens"]["stock"],1500)
            self.assertEqual(giant["arms"]["mixed"],giant["arms"]["stock"])
            (root/"primary.py").write_text("dirty\n")
            self.assertNotEqual(subprocess.run(args,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode,0)


if __name__ == "__main__":
    unittest.main()

