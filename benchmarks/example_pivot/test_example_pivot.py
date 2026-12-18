import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import example_pivot as ep

BASE=b'def render(value):\r\n    """Units: width and height."""\r\n    return str(value)\r\n'
DOC=b'### Measured width and height\n\n>>> import box\n>>> box.render(10)\n'
QUERY='measured width height'


class Bench(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.put('src/box/__init__.py',b'from .units import render\n')
        self.put('src/box/units.py',BASE)
        self.put('README.md',DOC)

    def put(self,p,data):
        dest=self.root/p;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(data)

    def cmd(self,*args):
        return subprocess.run([sys.executable,'-B',str(Path(ep.__file__)),'--repo',str(self.root),'--query',QUERY,*args],
                              capture_output=True,check=True).stdout

    def git(self,*args):
        return subprocess.check_output(['git','-c','user.name=Bench','-c','user.email=bench@example.invalid',*args],
                                       cwd=self.root).decode().strip()

    def result(self,*args):return json.loads(self.cmd(*args))

    def test_exact_digest_and_newlines_for_both_paths(self):
        for mode in ('pivot','lexical'):
            got=self.result('--mode',mode); self.assertFalse(got['fallback'])
            self.assertEqual(got['blocks'],[dict(path='src/box/units.py',start=1,end=3,
                sha256=hashlib.sha256(BASE).hexdigest(),text=BASE.decode())])
        self.assertEqual('README.md',self.result('--mode','example-only')['blocks'][0]['path'])

    def test_import_alias(self):
        self.put('README.md',b'width and height reference\n')
        self.put('tests/test_render.py',b'from box import render as prep\ndef test_measured_height_width():\n    assert prep(1)\n')
        self.assertFalse(self.result()['fallback'])

    def test_ambiguous_calls(self):
        self.put('README.md',DOC+b'>>> box.square(14)\n')
        self.put('src/box/__init__.py',b'from .units import render, square\n')
        self.put('src/box/units.py',BASE+b'def square(value):return value*value\n')
        self.assertEqual('ambiguous',self.result()['status'])

    def test_lexical_shadowing(self):
        self.put('README.md',b'measured width and height\n>>> import box\n>>> box = other()\n>>> box.render(1)\n')
        self.assertTrue(self.result()['fallback'])

    def test_no_second_reexport(self):
        self.put('src/box/__init__.py',b'from .nested import render\n')
        self.put('src/box/nested.py',b'from .units import render\n')
        self.assertTrue(self.result()['fallback'])

    def test_no_star_or_conditional_binding(self):
        for src in (b'from .units import *',b'if True:\n    from .units import render\n',
                    b'from .units import render\nrender = alternative\n'):
            self.put('src/box/__init__.py',src)
            self.assertTrue(self.result()['fallback'])

    def test_dirty_changed_and_untracked_git(self):
        self.git('init','-q');self.git('add','.');self.git('commit','-qm','fixture');sha=self.git('rev-parse','HEAD')
        self.assertFalse(self.result('--expected-head',sha)['fallback'])
        self.assertTrue(self.result('--expected-head','f'*40)['fallback'])
        self.put('extra.md',b'a')
        self.assertTrue(self.result('--expected-head',sha)['fallback'])
        (self.root/'extra.md').unlink()
        self.put('src/box/units.py',BASE.replace(b'str',b'int'))
        self.assertTrue(self.result('--expected-head',sha)['fallback'])

    def test_hidden_ignored_or_symlink(self):
        for dot in ('.ignore','.gitignore','.rgignore'):
            self.put(dot,b'src/box/units.py\n')
            self.assertTrue(self.result()['fallback'])
            (self.root/dot).unlink()
        file=self.root/'src/box/units.py'; file.unlink();file.symlink_to(self.root/'README.md')
        self.assertTrue(self.result()['fallback'])

    def test_content_filter_and_no_source_on_miss(self):
        self.put('src/box/units.py',BASE+b'# password="dddddddddmmmmmmmmm"\n')
        got=self.result();self.assertEqual([],got['blocks']);self.assertNotIn('dddddd',str(got))

    def test_stale_read_same_length(self):
        store=ep.Store(self.root);p='src/box/units.py';store.read(p)
        st=(self.root/p).stat()
        self.put(p,BASE.replace(b'str',b'int'))
        os.utime(self.root/p,ns=(st.st_atime_ns,st.st_mtime_ns))
        self.assertFalse(store.unchanged([p]))

    def test_ambiguous_modules_and_binding(self):
        self.put('box.py',b'from box.units import render\n')
        self.assertTrue(self.result()['fallback'])

    def test_exact_unicode_and_size_bound(self):
        self.put('src/box/units.py',('units="café\u2028xx"\n\n'+'def render(value):\n'+'    # 🦔 height\n'*60+'    return value\n').encode())
        raw=self.cmd('--max-bytes','350'); self.assertLessEqual(len(raw),350)
        rec=json.loads(raw)['blocks'][0]
        data=(self.root/rec['path']).read_bytes().decode()
        self.assertEqual(rec['text'],''.join(ep.physical_lines(data)[rec['start']-1:rec['end']]))
        self.assertGreaterEqual(rec['start'],3)

    def test_unknown_or_unknown_dynamic_call(self):
        self.put('README.md',b'measured width height\n>>> widget.render(1)\n')
        self.assertTrue(self.result()['fallback'])

    def test_symlinked_directory(self):
        p=self.root/'src/box';p.rename(self.root/'other');p.symlink_to(self.root/'other',target_is_directory=True)
        self.assertTrue(self.result()['fallback'])

    def test_overlong_single_line(self):
        self.put('src/box/units.py',b'def render(arg):' + b' '*6000+b'return "width height"\n')
        got=self.result('--max-bytes','350'); self.assertTrue(got['fallback'])


    def test_second_supporting_example_is_the_no_pivot_control(self):
        self.put('README.md',b'width height measured\n>>> print(1)\n')
        self.put('guide.md',b'width height detail for engineering measured boxes of many units and types\n>>> import box\n>>> box.render(1)\n')
        store=ep.Store(self.root)
        self.assertEqual([r[0] for r in ep.rank(ep.examples(store),QUERY)],['README.md','guide.md'])
        self.assertEqual(self.result('--mode','example-only')['blocks'][0]['path'],'guide.md')

    def test_lexical_control_also_matches_snake_case(self):
        self.put('README.md',b'no relevant material')
        self.put('tests/test_math.py',b'from box import render\ndef test_measured_width_height():\n    assert render(3)\n')
        self.assertEqual(self.result('--mode','lexical')['status'],'ok')

    def test_unicode_physical_boundaries(self):
        for sep in ('\u2028','\f'):
            src=('# note'+sep+'section\r\ndef render(v):\r\n    return str(v)\r\n').encode()
            self.put('src/box/units.py',src)
            block=self.result()['blocks'][0]
            self.assertEqual((block['start'],block['end'],block['text']),
                             (2,3,'def render(v):\r\n    return str(v)\r\n'))

    def test_token_cap_full_packet(self):
        try:
            import tiktoken
        except ImportError:
            self.skipTest('optional tiktoken not installed')
        if not os.environ.get('TIKTOKEN_CACHE_DIR'):
            self.skipTest('offline token cache not configured')
        enc=tiktoken.get_encoding('cl100k_base')
        self.put('src/box/units.py',('def render(value):\n'+'    # width height 🦔\n'*30+'    return value\n').encode())
        raw=self.cmd('--token-budget','150')
        self.assertLessEqual(len(enc.encode_ordinary(raw.decode())),150)
        self.assertFalse(json.loads(raw)['fallback'])

if __name__=='__main__':unittest.main()
