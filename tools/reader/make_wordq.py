"""語ごとの読み分け用の問題を作る: 対象の語(表記, OpenJTalk の読み)を含む文を集め、語の位置に印を付ける。
  python make_wordq.py sentences.jsonl ctxwords.json out.jsonl [語数=50]
出力 {"id","text","surf","ojt","alts","pos"(語の番号),"marked"(語を【】で囲んだ文)}"""
import json,sys,random,collections,multiprocessing as mp
sys.path.insert(0,'/home/user/exner-ime/tools/cajal')
TOP=int(sys.argv[4]) if len(sys.argv)>4 else 50
CW=json.load(open(sys.argv[2]))[:TOP]; KEY={(x['surf'],x['ojt']):x for x in CW}
def work(l):
    from ojt_reading import ojt_words
    t=json.loads(l)['text']
    try: w=ojt_words(t)
    except Exception: return []
    if not w or ''.join(s for s,_ in w)!=t: return []
    out=[]
    for i,(s,r) in enumerate(w):
        if (s,r) in KEY:
            out.append((t,s,r,i,''.join(x for x,_ in w[:i])+'【'+s+'】'+''.join(x for x,_ in w[i+1:])))
    return out
if __name__=='__main__':
    L=open(sys.argv[1]).read().splitlines(); by=collections.defaultdict(list)
    with mp.Pool(4) as p:
        for res in p.imap(work,L,chunksize=500):
            for t,s,r,i,m in res: by[(s,r)].append((t,i,m))
    rnd=random.Random(0); n=0
    with open(sys.argv[3],'w') as f:
        for rank,x in enumerate(CW):
            k=(x['surf'],x['ojt']); v=by[k]; rnd.shuffle(v)
            for t,i,m in v:
                f.write(json.dumps({"id":"q%d"%n,"rank":rank+1,"text":t,"surf":k[0],"ojt":k[1],"alts":[a for a,_ in x['alts']],"pos":i,"marked":m},ensure_ascii=False)+"\n"); n+=1
            print(rank+1,k,len(v))
