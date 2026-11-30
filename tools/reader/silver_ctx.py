import json,sys,re,collections,pickle,multiprocessing as mp
sys.path.insert(0,'/home/user/exner-ime/tools/cajal')
K=re.compile(r'[一-鿿々]')
def work(l):
    from ojt_reading import ojt_words
    t=json.loads(l)['text']
    try: w=ojt_words(t)
    except Exception: return None
    if not w: return None
    out=[]
    for i,(s,r) in enumerate(w):
        if not K.search(s): continue
        p=bool(i>0 and K.fullmatch(w[i-1][0][-1:] or 'x')); n=bool(i+1<len(w) and K.fullmatch(w[i+1][0][:1] or 'x'))
        out.append((s,r,p,n,(w[i-1][0] if i else '')+'['+s+']'+(w[i+1][0] if i+1<len(w) else '')))
    return out
if __name__=='__main__':
    L=open('up/code/reader/silver-180k.jsonl').read().splitlines()
    c=collections.Counter(); ex={}
    with mp.Pool(4) as p:
        for res in p.imap_unordered(work,L,chunksize=500):
            if not res: continue
            for s,r,pk,nk,e in res:
                for ctx in ('any','prevK' if pk else 'prev-','nextK' if nk else 'next-',('P' if pk else '-')+('N' if nk else '-')):
                    c[(s,r,ctx)]+=1
                    x=ex.setdefault((s,r,ctx),[])
                    if len(x)<8: x.append(e)
    pickle.dump((c,ex),open('silver_ctx.pkl','wb')); print('done',len(c))
