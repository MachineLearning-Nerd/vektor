import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import shortlist as sh


class UsageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name, "repo")
        self.root.mkdir()
        self.git("init", "-q")
        self.paths = []

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), *args], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def add(self, name, source, track=True):
        p=self.root/name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(source.encode() if isinstance(source,str) else source)
        if track:
            self.git("add","-f","--",name)
        self.paths.append(name)
        return p

    def session(self, needle="hook", **kw):
        return sh.Session(self.root,needle,self.paths,**kw)

    def test_group_and_cite_two_separated_hits(self):
        src=("def make():\r\n    text = 'hook'\r\n" + "    pass\r\n"*96 +
             "    return hook()  # exact last anchor\r\n")
        self.add("m.py",src)
        s=self.session()
        row=json.loads(s.menu)["items"][0]
        self.assertEqual(row,{"k":1,"p":"m.py","o":"make","l":[2,99],"n":2})
        self.assertNotIn("exact last",s.menu)
        out=json.loads(s.read(1,2,1))
        self.assertEqual((out["start"],out["end"]),(98,99))
        self.assertEqual(out["source"],"".join(src.splitlines(True)[97:99]))

    def test_lexical_exact_and_qualified_duplicate_owners(self):
        self.add("m.py","previous_hook = 1\nhookless = 2\nclass Left:\n def run(self):\n"
                 "  return hook()\nclass Right:\n def run(self):\n  return hook()\n"
                 " def run(self):\n  return hook()\n")
        rows=json.loads(self.session().menu)["items"]
        self.assertEqual([(r["o"],r["l"]) for r in rows],
                         [("Left.run",[5]),("Right.run",[8]),("Right.run",[10])])
        self.assertEqual(json.loads(self.session("missing").menu)["items"],[])
        with self.assertRaises(ValueError):
            self.session("hook.*")

    def test_combining_mark_boundary_and_formfeed(self):
        self.add("m.py","def f():\n    café=1\n    hook\u0301=4\n    return café\f + hook")
        r=json.loads(self.session().read(1,radius=0))
        self.assertEqual((r["start"],r["end"],r["source"]),(4,4,"    return café\f + hook"))

    def test_recursive_decorator_and_same_line_deduplication(self):
        self.add("m.py","class A:\n @hook\n def method(self):\n  def child():\n"
                 "   return hook() + hook()\n  return child()\n")
        self.assertEqual([(r["o"],r["l"],r["n"]) for r in json.loads(self.session().menu)["items"]],
                         [("A.method",[2],1),("A.method.child",[5],1)])

    def test_owner_cap_and_visibility(self):
        self.add("a.py","".join(f"def f{i}():\n    return hook()\n" for i in range(7)))
        menu=json.loads(self.session().menu)
        self.assertEqual(len(menu["items"]),3)
        self.assertEqual(menu["omitted"],4)
        self.assertNotIn("return",json.dumps(menu))

    def test_oversize_first_owner_does_not_hide_compact_second(self):
        self.add("a.py","def "+"x"*150+"():\n    return hook()\ndef f():\n    return hook()\n")
        menu=json.loads(self.session(menu_budget=120).menu)
        self.assertEqual([r["o"] for r in menu["items"]],["f"])
        self.assertEqual(menu["omitted"],1)

    def test_stale_same_bytes_length_and_timestamp(self):
        p=self.add("q.py","def old():\n return hook()\n")
        s=self.session()
        st=p.stat()
        p.write_text("def new():\n return hook()\n")
        os.utime(p,ns=(st.st_atime_ns,st.st_mtime_ns))
        self.assertEqual(json.loads(s.read(1)),{"status":"stale"})

    def test_unrelated_file_edit_does_not_invalidate_read(self):
        self.add("q.py","v=hook()\n")
        other=self.add("r.py","foo=1\n")
        s=self.session()
        other.write_text("foo=2\n")
        self.assertEqual(json.loads(s.read(1))["source"],"v=hook()\n")

    def test_removal_rename_and_nested_live_ignore(self):
        for effect in ("unlink","rename",".gitignore",".ignore","untrack"):
            with self.subTest(effect=effect):
                name=f"case{len(self.paths)}/x.py"
                p=self.add(name,"v=hook()\n")
                s=sh.Session(self.root,"hook",[name])
                if effect=="unlink":
                    p.unlink()
                elif effect=="rename":
                    p.rename(p.with_suffix(".gone"))
                elif effect=="untrack":
                    self.git("rm","--cached","-f",name)
                else:
                    (p.parent/effect).write_text("x.py\n")
                self.assertEqual(json.loads(s.read(1)),{"status":"ineligible"})

    def test_no_symlink_escape(self):
        p=self.add("mod/q.py","v=hook()\n")
        s=self.session()
        p.unlink()
        outside=Path(self.tmp.name)/"outside.py"
        outside.write_text("outside_data=hook()\n")
        p.symlink_to(outside)
        self.assertEqual(json.loads(s.read(1)),{"status":"ineligible"})
        p.unlink()
        p.write_text("v=hook()\n")
        s=self.session()
        p.parent.rename(self.root/"old")
        (self.root/"mod").symlink_to(self.root/"old",target_is_directory=True)
        self.assertEqual(json.loads(s.read(1)),{"status":"ineligible"})

    def test_scope_and_skips(self):
        self.add("not/tracked.py","v=hook()\n",False)
        self.add("ignored.py","v=hook()\n")
        (self.root/".gitignore").write_text("ignored.py\n")
        self.add("build/x.py","v=hook()\n")
        self.add(".meta/x.py","v=hook()\n")
        self.add("b.py",b"q=hook()\x00")
        self.add("large.py",b"a"*(sh.MAX_FILE_BYTES+1))
        self.add("invalid.py","def (\n# hook\n")
        self.add("marker.py","# -----BEGIN PRIVATE KEY-----\nval = hook()\n")
        self.paths.extend(["../else.py","/etc/q.py"])
        menu=json.loads(self.session().menu)
        self.assertEqual((menu["items"],menu["skipped"]),([],4))
        self.assertFalse(any(c in self.session().menu for c in ("PRIVATE","ignore","else")))

    def test_no_partial_line_echo_if_one_line_too_large(self):
        self.add("m.py","v=hook() # "+"é"*1700+"\n")
        s=self.session()
        self.assertEqual(json.loads(s.read(1)),{"status":"line_does_not_fit"})

    def test_transcript_cap_and_one_shot(self):
        self.add("m.py","def f():\n"+"    pass     # café\n"*10+
                 "    return hook()\n")
        s=self.session(budget=260,menu_budget=130)
        result=s.read(1,1,64)
        v=json.loads(result)
        self.assertEqual(v["status"],"ok")
        self.assertLess(v["end"]-v["start"],11)
        self.assertLessEqual(s.cost(s.request,s.menu,s.read_request(1,1,64),result),260)
        with self.assertRaises(ValueError):
            s.read(1)

    def test_invalid_id_or_anchor_returns_no_source(self):
        self.add("a.py","v=hook()\n")
        for selection in [(0,1),(1,0),(1,2),(4,1)]:
            self.assertEqual(json.loads(self.session().read(*selection)),{"status":"invalid_selection"})

    def test_hard_manifest_and_scan_limits(self):
        self.add("a.py","v=hook()\n")
        with self.assertRaises(ValueError):
            sh.Session(self.root,"hook",["x.py"]*(sh.MAX_FILES+1))
        with patch.object(sh,"MAX_SCAN_BYTES",1),self.assertRaises(OverflowError):
            self.session()

    def test_live_interactive_cli_and_metadata_only_cli(self):
        p=self.add("a.py","def f():\n return hook()\n")
        manifest=Path(self.tmp.name,"manifest.txt")
        manifest.write_text("a.py\n")
        args=[sys.executable,"-B",sh.__file__,"--root",str(self.root),
              "--identifier","hook","--paths",str(manifest)]
        metadata=subprocess.check_output(args,text=True)
        self.assertEqual(len(metadata.splitlines()),1)
        self.assertNotIn("return",metadata)
        with subprocess.Popen([*args,"--interactive"],stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE,text=True) as proc:
            self.assertEqual(json.loads(proc.stdout.readline())["items"][0]["o"],"f")
            st=p.stat()
            p.write_text("def g():\n return hook()\n")
            os.utime(p,ns=(st.st_atime_ns,st.st_mtime_ns))
            out,_=proc.communicate('{"choice":1}\n',timeout=5)
            self.assertEqual(proc.returncode,0)
            self.assertEqual(json.loads(out),{"status":"stale"})


if __name__ == "__main__":
    unittest.main()
