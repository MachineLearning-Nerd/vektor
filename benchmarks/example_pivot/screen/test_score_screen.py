#!/usr/bin/env python3
import subprocess,tempfile,unittest
from pathlib import Path
import score_screen as s
class TestScreen(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory();self.root=Path(self.t.name)
        def call(*a):return subprocess.check_output(['git','-C',str(self.root),*a])
        call('init','-q');(self.root/'sample.py').write_bytes(b'  first\r\nsecond\n\x0c  third\nend\n');call('add','sample.py');call('-c','user.name=Screen','-c','user.email=screen@example.invalid','commit','-qm','fixture');self.base=call('rev-parse','HEAD').decode().strip()
    def tearDown(self):self.t.cleanup()
    def block(self,start,end,text):return {'path':'sample.py','start':start,'end':end,'text':text}
    def test_exact_physical_and_boundary(self):
        p=self.block(1,3,'first\r\nsecond\n\x0c  third\n')
        self.assertEqual(s.align(self.root,self.base,p),([2,3],[1],[1,2,3]))
    def test_bad_ranges_do_not_earn_credit(self):
        p=self.block(2,3,'  first\nsecond\n');score=s.score(self.root,self.base,[p],'',{('sample.py',2)})
        self.assertEqual((score['hit_count'],score['unaligned_blocks']),(0,1))
    def test_budget_counts_visible_fallback(self):
        a=self.block(1,4,'  first\r\nsecond\n\x0c  third\nend\n')
        cap=s.tok(s.wire('',[a]));out,txt,n=s.pack([a],'no match',cap=cap)
        self.assertLessEqual(s.tok(txt),cap);self.assertEqual(n,1);self.assertTrue(txt.startswith('no match'));self.assertNotEqual(out,[a])
    def test_unicode_separator_is_not_a_new_line(self):
        self.assertEqual(s.physical('A\u2028B\rC\r\nD'),['A\u2028B','C','D'])
if __name__=='__main__':unittest.main()
