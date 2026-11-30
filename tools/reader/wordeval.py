import sys,pickle,hashlib,collections,torch
sys.path.insert(0,'/home/user/exner-ime/tools/cajal')
from reader_train import Reader
from transformers import AutoTokenizer
base='sbintuitions/modernbert-ja-130m'; torch.set_num_threads(4)
d=pickle.load(open('m30/data.pkl','rb'))
test=[r for r in d if r['gold'] and int(hashlib.md5(r['text'].encode()).hexdigest(),16)%10==0]
tok=AutoTokenizer.from_pretrained(base); m=Reader(base); m.load_state_dict(torch.load('m130/reader.pt')); m.eval()
st=collections.defaultdict(lambda:[0,0,0,0])  # n, ojt ok, model ok, n where gold!=ojt
tot=[0,0,0]
with torch.no_grad():
    for i in range(0,len(test),64):
        b=test[i:i+64]; keys,scs=m(tok,b)
        for (bi,wi),s in zip(keys,scs):
            r=b[bi]; g=r['gold'][wi]; k=int(s.argmax()); key=(r['surf'][wi],r['cands'][wi][0])
            x=st[key]; x[0]+=1; x[1]+=g==0; x[2]+=k==g; x[3]+=g!=0
            tot[0]+=1; tot[1]+=g==0; tot[2]+=k==g
print('全語',tot)
rows=sorted(st.items(),key=lambda kv:-kv[1][3])[:25]
for (s,a),(n,o,mm,w) in rows: print(s,a,'n',n,'OJT正',o,'モデル正',mm)
top=[kv for kv in st.items() if kv[1][3]>=3]
print('文脈依存の上位語(食い違い3以上)',len(top),'n',sum(v[0] for k,v in top),'OJT',sum(v[1] for k,v in top),'model',sum(v[2] for k,v in top))
