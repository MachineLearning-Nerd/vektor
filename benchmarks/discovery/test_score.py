import unittest
from score import gold


class GoldTest(unittest.TestCase):
    def test_numbered_supplied_lines_and_blanks(self):
        patch="--- a/a.py\n+++ b/a.py\n@@ -1,4 +1 @@\n-    familiar\n-\n-    new\n end\n"
        files={"a.py":["    familiar","","    new","end"]}
        paths,needed,stats=gold(patch,"> 234 | familiar",files)
        self.assertEqual(paths,{"a.py"})
        self.assertEqual(needed,{("a.py",3)})
        self.assertEqual((stats["blank"],stats["shown"]),(1,1))

    def test_no_free_insertion_credit(self):
        patch="--- a/a.py\n+++ b/a.py\n@@ -1 +1,2 @@\n a\n+extra\n"
        targets,needed,stats=gold(patch,"",{"a.py":["a"]})
        self.assertEqual(targets,{"a.py"})
        self.assertFalse(needed)
        self.assertTrue(stats["pure_insertion"])

    def test_changed_preimage_and_outside_scope(self):
        patch="--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-a\n+b\n"
        with self.assertRaises(ValueError): gold(patch,"",{"a.py":["b"]})
        targets,needed,stats=gold(patch,"",{})
        self.assertFalse(targets|needed)
        self.assertEqual(stats["out_of_scope"],1)
