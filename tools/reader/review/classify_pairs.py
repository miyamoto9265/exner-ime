import json,sys,pickle,collections,anthropic,concurrent.futures as cf
client=anthropic.Anthropic()
d=pickle.load(open('m30/data.pkl','rb'))
pair=collections.Counter(); tot=collections.Counter(); exs={}
for r in d:
    if not r['gold']: continue
    for s,cs,g in zip(r['surf'],r['cands'],r['gold']):
        if len(cs)<2: continue
        tot[(s,cs[0])]+=1
        if g!=0:
            k=(s,cs[0],cs[g]); pair[k]+=1; exs.setdefault(k,[]).append(r['text'])
items=[{"surf":s,"a":o,"b":c,"n":n,"tot":tot[(s,o)],"ex":exs[(s,o,c)][:3]} for (s,o,c),n in pair.most_common() if n>=2]
print(len(items),sum(i['n'] for i in items),sum(pair.values()))
SYS=("日本語の語の読みを分類する。各問は、語(表記)、読み A(形態素解析器の読み)、読み B(別の読み手がその例文で選んだ読み)、例文。"
"次のどれかに分類する。yure = 同じ文脈・同じ意味でどちらの読みも正しい揺れ(例: 日本 にほん/にっぽん、良い よい/いい、その他 そのた/そのほか、行く いく/ゆく、研究所 けんきゅうじょ/けんきゅうしょ)。"
"context = 語の意味や文脈で読みが決まり、例文では B が正しい(例: 方 ほう/かた、行った いった/おこなった、町 まち/ちょう、連濁や助数詞の音変化)。"
"a_wrong = A はこの表記の読みとしてほぼ常に誤り(例: 有難う ありがたう)。b_wrong = 例文では A が正しく B が誤り。"
'出力は JSON だけ: {"labels": ["yure", …]} (問の順)。')
def ask(ch):
    q="\n".join(f"{i+1}. 語: {x['surf']} / A: {x['a']} / B: {x['b']} / 例文: {x['ex'][0][:60]}" for i,x in enumerate(ch))
    for _ in range(3):
        try:
            r=client.beta.messages.create(model="claude-opus-5-5",max_tokens=8000,betas=["server-side-fallback-2026-07-01"],fallbacks="default",output_config={"effort":"medium"},system=SYS,messages=[{"role":"user","content":q}])
            t="".join(b.text for b in r.content if b.type=="text"); L=json.JSONDecoder().raw_decode(t[t.find("{"):])[0]["labels"]
            if len(L)==len(ch): return L
        except Exception as e: print("retry",repr(e)[:100],file=sys.stderr)
    return ["?"]*len(ch)
chunks=[items[i:i+25] for i in range(0,len(items),25)]
with cf.ThreadPoolExecutor(6) as ex:
    for ch,L in zip(chunks,ex.map(ask,chunks)):
        for x,l in zip(ch,L): x["label"]=l
json.dump(items,open('wordpairs.json','w',encoding='utf-8'),ensure_ascii=False)
c=collections.Counter(); 
for x in items: c[x['label']]+=x['n']
print(collections.Counter(x['label'] for x in items), c)
print([ (x['surf'],x['a'],x['b'],x['n']) for x in items if x['label']=='yure'][:60])
