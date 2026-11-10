import json,sys,pickle,collections,re,torch,time
sys.path.insert(0,'/home/user/exner-ime/tools/cajal')
from reader_train import Reader, prepare
from lattice import load_mozc
from transformers import AutoTokenizer
base,wt,N,out=sys.argv[1],sys.argv[2],int(sys.argv[3]),sys.argv[4]
torch.set_num_threads(4)
rows=[json.loads(l) for l in open('up/code/reader/silver-180k.jsonl')][:N]
mozc=load_mozc(sys.argv[5])
tok=AutoTokenizer.from_pretrained(base); m=Reader(base); m.load_state_dict(torch.load(wt)); m.eval()
K=re.compile(r'[一-鿿々]'); res=[]; t0=time.time()
with torch.no_grad():
    for i in range(0,len(rows),64):
        data=prepare(rows[i:i+64],mozc)
        data.sort(key=lambda d:len(d['text']))
        keys,scs=m(tok,data)
        for (bi,wi),s in zip(keys,scs):
            b=data[bi]; p=torch.softmax(s,0); k=int(p.argmax()); sf=b['surf']
            pk=bool(wi>0 and K.fullmatch(sf[wi-1][-1:] or 'x')); nk=bool(wi+1<len(sf) and K.fullmatch(sf[wi+1][:1] or 'x'))
            res.append((sf[wi],b['cands'][wi][0],b['cands'][wi][k],round(float(p[k]),3),pk,nk,(sf[wi-1] if wi else '')+'['+sf[wi]+']'+(sf[wi+1] if wi+1<len(sf) else ''),b['text'] if k else ''))
        if i%3200==0: print(i,len(res),f'{time.time()-t0:.0f}s',flush=True)
pickle.dump(res,open(out,'wb')); print('DONE',len(res))
