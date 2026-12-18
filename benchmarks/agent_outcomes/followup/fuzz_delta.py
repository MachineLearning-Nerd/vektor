import random
from copy import deepcopy
from delta import pack,unpack
from ablate import restore
from test_delta import box,n,S
rng=random.Random(218031);references=0
for _ in range(1000):
 a=box();b=deepcopy(a);base=b['context'][0]['content'].split('\n')
 for j in rng.sample(range(40),rng.randint(0,8)):base[j]=rng.choice(['','\t','λ','=f("λ")','\r','!!!!'])
 l=rng.randrange(0,12);r=rng.randrange(28,40)+1;b['context'][0].update(lines=f'{l+1}-{r}',content='\n'.join(base[l:r]))
 d=pack(a,b,S,S,n);references+=d!=b
 assert unpack(a,d,S,S)==restore(a,d,S)==b and pack(None,b,None,None,n)==b and pack(a,b,S,'0'*64,n)==b
print('1000 seeded pairs verified by two decoders. Encoded:',references)

