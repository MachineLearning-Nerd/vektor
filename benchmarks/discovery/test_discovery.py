import tempfile
import unittest
from pathlib import Path

from discovery import (Library, Ref, choose, deliver, fuse, tokens, distinct,
                       verify, words)


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.source = {
            'noise.py': ['def wrong():', '    return 2'],
            'legacy.py': ['def migrate():', '    return None'],
            'implementation.py': ['class Store:', '    @staticmethod',
                '    def write():', '        return "journal redelivery"'],
        }
        self.lib = Library(self.source)
        self.direct = Ref('noise.py',1,2)
        self.query = 'journal redelivery stopped'
        self.ranking = self.lib.rank_files(self.query)

    def test_red_retrieval_miss_and_rescue_without_path(self):
        dense = ['noise.py','legacy.py','implementation.py']
        self.assertEqual(self.ranking[0], 'implementation.py')
        baseline = choose(self.lib,self.query,['noise.py','legacy.py'],self.direct,2000)
        self.assertNotIn('implementation.py',baseline[0])
        files = fuse(self.ranking,dense)
        packet, refs = choose(self.lib,self.query,files,self.direct,2000)
        self.assertIn('implementation.py',packet)
        self.assertEqual(refs[0],self.direct)
        self.assertIn(Ref('implementation.py',2,4,'Store.write'),refs)

    def test_one_file_one_vote(self):
        self.assertEqual(distinct(['a','a','b']),['a','b'])
        self.assertEqual(fuse(['z','b'],['b','z']),['b','z'])
        self.assertEqual(fuse(['z','z','z','b'],['b','z']),['b','z'])

    def test_refuses_changed_and_unscoped_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'noise.py'
            p.write_text('\n'.join(self.source['noise.py']))
            verify(Path(tmp),self.lib,self.direct)
            p.write_text('def changed():\n    return 2')
            with self.assertRaises(ValueError):
                verify(Path(tmp),self.lib,self.direct)
            p.unlink()
            p.symlink_to(Path(tmp)/'not-present')
            with self.assertRaises(ValueError):
                verify(Path(tmp),self.lib,self.direct)
            with self.assertRaises(ValueError):
                verify(Path(tmp),self.lib,Ref('../noise.py',1,1))

    def test_bounded_packet_is_not_just_source(self):
        for cap in (1,20,61,2000,8000):
            menu,refs=choose(self.lib,self.query,self.ranking,self.direct,cap)
            text,returned=deliver(self.lib,menu,refs,cap)
            self.assertLessEqual(tokens(menu)+tokens(text),cap)
            if returned:
                self.assertEqual(returned[0],self.direct)
                self.assertIn('noise.py:1-2',text)
        raw=tokens(self.lib.block(self.direct))
        menu,refs=choose(self.lib,self.query,self.ranking,self.direct,raw-1)
        self.assertEqual(deliver(self.lib,menu,refs,raw-1),('',[]))

    def test_ambiguity_does_not_make_a_unique_symbol(self):
        lib=Library({'a.py':['def f(): return 1','def f(): return 2']})
        self.assertNotIn('f',[ref.name for ref in lib.catalog['a.py']])
        self.assertIn('transaction',words('retryTransaction'))
        self.assertIn('retry_transaction',words('retry_transaction'))

    def test_block_checks_line_and_scope(self):
        for ref in (Ref('noise.py',0,1),Ref('noise.py',1,4),Ref('ghost.py',1,1)):
            with self.assertRaises(ValueError): self.lib.block(ref)




class PhysicalLines(unittest.TestCase):
    def test_terminal_empty_is_not_a_citation(self):
        from discovery import physical_lines
        checks=[("",[]),("\n",[""]),("a",["a"]),("a\n",["a"]),
                ("a\n\n",["a",""]),("a\r\n\r\n",["a",""]),
                ("a\rb\u2028c\n",["a\rb\u2028c"]),("a\r",["a\r"])]
        for text,expected in checks:
            with self.subTest(text=text):
                self.assertEqual(physical_lines(text),expected)

    def test_window_must_stop_at_actual_line(self):
        from discovery import physical_lines
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=("line\r\n"*32+"last\r\n")
            (root/"a.py").write_bytes(source.encode("utf8"))
            lib=Library({"a.py":physical_lines(source)})
            self.assertEqual(max(r.end for r in lib.regions),33)
            self.assertEqual(verify(root,lib,Ref("a.py",33,33)),"a.py:33-33\nlast")
            with self.assertRaises(ValueError): verify(root,lib,Ref("a.py",33,34))

if __name__=='__main__': unittest.main()
