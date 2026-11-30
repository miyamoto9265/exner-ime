"""少数の語だけの読み分けモデル: 【語】の読みを候補から選ぶ。reader_train.py の Reader をそのまま使う。
  python word_train.py questions.jsonl answers.jsonl outdir [--base ...] [--init reader.pt] [--epochs 3]
10 文に 1 文(文の md5)を評価に取り分け、語ごとの正解率を OpenJTalk(候補 0)・多数派・学習前・学習後で出す。"""
import json,sys,argparse,hashlib,collections,random,time,os
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__))+"/../cajal")
import torch,torch.nn as nn,torch.nn.functional as F
from transformers import AutoTokenizer
from reader_train import Reader
from ojt_reading import ojt_words
ap=argparse.ArgumentParser(); ap.add_argument("q"); ap.add_argument("a"); ap.add_argument("out")
ap.add_argument("--base",default="sbintuitions/modernbert-ja-130m"); ap.add_argument("--init"); ap.add_argument("--epochs",type=int,default=3)
ap.add_argument("--bs",type=int,default=32); ap.add_argument("--lr",type=float,default=3e-5); ap.add_argument("--threads",type=int,default=4)
a=ap.parse_args(); os.makedirs(a.out,exist_ok=True); torch.manual_seed(0); random.seed(0); torch.set_num_threads(a.threads)
Q=[json.loads(l) for l in open(a.q)]; A={json.loads(l)["id"]:json.loads(l)["r"] for l in open(a.a)}
cnt=collections.defaultdict(collections.Counter)
for q in Q:
    if q["id"] in A: cnt[(q["surf"],q["ojt"])][A[q["id"]]]+=1
CANDS={k:[k[1]]+[r for r,n in c.most_common() if r!=k[1] and n>=3 and r!="?"] for k,c in cnt.items()}
json.dump({k[0]+"\t"+k[1]:v for k,v in CANDS.items()},open(a.out+"/cands.json","w"),ensure_ascii=False)
data=[]
for q in Q:
    r=A.get(q["id"]); k=(q["surf"],q["ojt"])
    if r is None or r not in CANDS[k]: continue
    w=ojt_words(q["text"])
    if not w or q["pos"]>=len(w) or w[q["pos"]][0]!=q["surf"]: continue
    data.append({"text":q["text"],"surf":[s for s,_ in w],"cands":[CANDS[k] if i==q["pos"] else [rd] for i,(s,rd) in enumerate(w)],
                 "gold":[CANDS[k].index(r) if i==q["pos"] else 0 for i in range(len(w))],"pos":q["pos"],"key":k})
ist=lambda d:int(hashlib.md5(d["text"].encode()).hexdigest(),16)%10==0
test=[d for d in data if ist(d)]; train=[d for d in data if not ist(d)]
print("train",len(train),"test",len(test),flush=True)
tok=AutoTokenizer.from_pretrained(a.base); model=Reader(a.base)
if a.init: model.load_state_dict(torch.load(a.init))
def evaluate():
    model.eval(); st=collections.defaultdict(lambda:[0,0,0]); preds=[]
    with torch.no_grad():
        for i in range(0,len(test),64):
            b=test[i:i+64]; keys,scs=model(tok,b)
            pick={k:(int(s.argmax()),float(torch.softmax(s,0).max())) for k,s in zip(keys,scs)}
            for bi,d in enumerate(b):
                p,c=pick.get((bi,d["pos"]),(0,1.0)); g=d["gold"][d["pos"]]; x=st[d["key"]]; x[0]+=1; x[1]+=g==0; x[2]+=p==g
                preds.append({"text":d["text"],"surf":d["key"][0],"gold":d["cands"][d["pos"]][g],"pred":d["cands"][d["pos"]][p],"conf":round(c,3)})
    model.train(); return st,preds
maj={k:max(range(len(CANDS[k])),key=lambda i:sum(d["gold"][d["pos"]]==i for d in train if d["key"]==k)) for k in CANDS}
def show(tag,st):
    n=sum(v[0] for v in st.values()); print(tag,"全体 n",n,"OJT %.1f"%(100*sum(v[1] for v in st.values())/n),"モデル %.1f"%(100*sum(v[2] for v in st.values())/n),flush=True)
    return {k[0]+"("+k[1]+")":{"n":v[0],"ojt":v[1],"model":v[2],"majority":sum(d["gold"][d["pos"]]==maj[k] for d in test if d["key"]==k)} for k,v in st.items()}
res={"before":show("学習前",evaluate()[0])}
opt=torch.optim.AdamW([{"params":model.enc.parameters(),"lr":a.lr},{"params":[p for n,p in model.named_parameters() if not n.startswith("enc.")],"lr":1e-3}],weight_decay=0.01)
steps=a.epochs*(len(train)//a.bs); sched=torch.optim.lr_scheduler.OneCycleLR(opt,max_lr=[a.lr,1e-3],total_steps=steps,pct_start=0.1); step=0; t0=time.time()
for ep in range(a.epochs):
    train.sort(key=lambda d:len(d["text"])+random.random()*20); bat=[train[i:i+a.bs] for i in range(0,len(train)-a.bs+1,a.bs)]; random.shuffle(bat)
    for b in bat:
        keys,scs=model(tok,b)
        if not keys: continue
        loss=sum(F.cross_entropy(s.unsqueeze(0),torch.tensor([b[bi]["gold"][wi]])) for (bi,wi),s in zip(keys,scs))/len(keys)
        opt.zero_grad(); loss.backward(); nn.utils.clip_grad_norm_(model.parameters(),1.0); opt.step(); sched.step(); step+=1
        if step%50==0: print(f"ep {ep} step {step}/{steps} loss {loss.item():.4f} {time.time()-t0:.0f}s",flush=True)
    st,preds=evaluate(); res["ep%d"%ep]=show("ep%d"%ep,st)
    json.dump(res,open(a.out+"/result.json","w"),ensure_ascii=False,indent=1); json.dump(preds,open(a.out+"/pred.json","w"),ensure_ascii=False,indent=0)
torch.save(model.state_dict(),a.out+"/word_reader.pt"); print("DONE")
