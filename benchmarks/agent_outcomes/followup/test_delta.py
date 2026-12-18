import unittest
from copy import deepcopy
from delta import pack, unpack, dumps
def box(file='a.py', start=1, content=None, **more):
 content=content if content is not None else '\n'.join(f"    y_{i} = recipe.compute_result({i}, sample, window, offset)" for i in range(40))
 return dict(context=[dict(file=file, lines=f"{start}-{start+len(content.split(chr(10)))-1}", content=content, source="search", **more)],metadata=dict(index_status="full",missing_context_warnings=[]))
def n(j):return len(j.encode())
S="a"*64
class Test(unittest.TestCase):
 def same(self,a,b):
  out=pack(a,b,S,S,n)
  self.assertNotEqual(out,b)
  self.assertEqual(unpack(a,out,S,S),b)
  return out
 def test_roundtrip_and_tampered_prior(self):
  a=box();b=deepcopy(a);b["metadata"]["missing_context_warnings"]=["do not ignore"]
  out=self.same(a,b)
  with self.assertRaises(ValueError):unpack(box(file='other'),out,S,S)
 def test_changed_middle_stays_verbatim(self):
  a=box();b=deepcopy(a);b['context'][0]['content']=b['context'][0]['content'].replace('y_19 =','y_π =')
  o=self.same(a,b);self.assertIn('y_π =',dumps(o));self.assertNotIn('y_19 =',dumps(o))
 def test_no_cross_path_no_shifted_lines(self):
  a=box();other=box(file="z.py");self.assertEqual(pack(a,other,S,S,n),other)
  shifted=box(start=107);self.assertEqual(pack(a,shifted,S,S,n),shifted)
 def test_overlap_and_provenance(self):
  a=box();b=box(start=20,content='\n'.join(a['context'][0]['content'].split('\n')[19:]))
  self.same(a,b)
 def test_changed_snapshot_no_reference(self):
  a=box();self.assertEqual(pack(a,a,S,"b"*64,n),a)
  self.assertEqual(pack(a,a,None,None,n),a)
 def test_newlines_unicode_empty_fragments(self):
  a=box();a['context'][0]['content'] += '\n\r\n🙃\n';a['context'][0]['lines']='1-43'
  self.same(a,a)
 def test_uncited_preview_never_elided(self):
  a=box();a['context'][0].update(lines=None,source='preview');self.assertEqual(pack(a,a,S,S,n),a)
 def test_empty_and_short(self):
  for p in [dict(context=[],metadata={}),box(content='a')]:self.assertEqual(pack(p,p,S,S,n),p)
 def test_malformed_or_stale_ref(self):
  a=box();o=self.same(a,a);fld=o['context'][0]['content_pieces'][0];fld[1]+=10
  with self.assertRaises(ValueError):unpack(a,o,S,S)
 def test_metadata_reordered_prior_wrong(self):
  a=box();b=self.same(a,a);a['metadata']['index_status']='partial'
  with self.assertRaises(ValueError):unpack(a,b,S,S)
 def test_union_two_prior_results_and_empty_literal(self):
  a=box();src=a['context'][0]['content'].split('\n');c=deepcopy(a['context'][0])
  a['context'][0].update(lines='1-19',content='\n'.join(src[:19]))
  c.update(lines='21-40',content='\n'.join(src[20:]));a['context'].append(c)
  b=box(content='\n'.join(src[:19]+['']+src[20:]));self.same(a,b)
 def test_preexisting_reserved_keys_preserved(self):
  a=box();a['context'][0]['content_pieces']=42;self.assertEqual(pack(a,a,S,S,n),a)
 def test_corrupt_span_count(self):
  a=box();a['context'][0]['lines']='1-39';self.assertEqual(pack(a,a,S,S,n),a)
if __name__=='__main__':unittest.main()

