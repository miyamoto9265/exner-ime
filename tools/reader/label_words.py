"""語ごとの読みを Claude に聞く: 【】で囲んだ語の、その文での読みだけを答えさせる。
  python label_words.py questions.jsonl out.jsonl [件数上限]
鍵は環境変数 ANTHROPIC_API_KEY。出力は 1 行 1 問 {"id","r"}。途中から再開できる。"""
import json,sys,os,anthropic,concurrent.futures as cf,threading
client=anthropic.Anthropic()
SYS=("日本語の文の中で【】で囲んだ語の読みを答える。各問は、文、語、読みの候補。"
"その文のその位置で実際に読まれる読みを、ひらがなで答える。答えるのは【】の中の字の分だけ(例: 【行っ】なら いっ か おこなっ、【方】なら ほう か かた か がた)。"
"候補は参考で、どれも違えば正しい読みを書く。連濁や促音化はその文での形で書く。固有名詞などで決めようがなければ ? と答える。"
'出力は JSON だけ: {"r": ["かた", …]} (問の順、問の数と同じ長さ)。')
Q=[json.loads(l) for l in open(sys.argv[1])]
if len(sys.argv)>3: Q=Q[:int(sys.argv[3])]
done={}
if os.path.exists(sys.argv[2]):
    for l in open(sys.argv[2]): r=json.loads(l); done[r['id']]=r
Q=[q for q in Q if q['id'] not in done]
lock=threading.Lock(); use=[0,0]; out=open(sys.argv[2],'a')
def ask(ch):
    q="\n".join(f"{i+1}. 文: {x['marked']} / 語: {x['surf']} / 候補: {'、'.join([x['ojt']]+x['alts'])}" for i,x in enumerate(ch))
    for _ in range(3):
        try:
            r=client.beta.messages.create(model="claude-opus-5-5",max_tokens=4000,betas=["server-side-fallback-2026-07-01"],fallbacks="default",output_config={"effort":"low"},system=SYS,messages=[{"role":"user","content":q}])
            t="".join(b.text for b in r.content if b.type=="text"); L=json.JSONDecoder().raw_decode(t[t.find("{"):])[0]["r"]
            if len(L)==len(ch):
                with lock:
                    use[0]+=r.usage.input_tokens; use[1]+=r.usage.output_tokens
                    for x,a in zip(ch,L): out.write(json.dumps({"id":x['id'],"r":a},ensure_ascii=False)+"\n")
                    out.flush()
                return
        except Exception as e: print("retry",repr(e)[:120],file=sys.stderr)
chunks=[Q[i:i+20] for i in range(0,len(Q),20)]
with cf.ThreadPoolExecutor(6) as ex: list(ex.map(ask,chunks))
print("問",len(Q),"入力トークン",use[0],"出力トークン",use[1])
