import json,sys,pickle
sys.path.insert(0,'/home/user/exner-ime/tools/cajal')
from lattice import load_mozc, align
from ojt_reading import ojt_words
mozc=load_mozc('/mnt/project-files/mck/mozcdic')
for name in sys.argv[1:]:
    rows=[json.loads(l) for l in open(f'dl/runs/reader-dec/{name}/pred.jsonl',encoding='utf-8')]
    n=hit=hyb=inl=inl_hit=oj=0
    for r in rows:
        w=ojt_words(r['text'])
        if not w: continue
        o="".join(x[1] for x in w); n+=1; hit+=r['pred']==r['claude']; oj+=o==r['claude']
        ok,_=align(w,r['pred'],mozc,None,span=3)
        inl+=ok; inl_hit+=ok and r['pred']==r['claude']
        hyb+=(r['pred'] if ok else o)==r['claude']
    print(name,'n',n,'free %.1f'%(100*hit/n),'ojt %.1f'%(100*oj/n),'in-lattice %.1f%% (acc %.1f)'%(100*inl/n,100*inl_hit/max(inl,1)),'hybrid %.1f'%(100*hyb/n))
