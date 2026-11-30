"""label_words.py の Batch 版(半額)。python label_words_batch.py questions.jsonl out.jsonl
バッチを作って終わるまで待ち、結果を out.jsonl に書く。batch id は out.jsonl.batch に残す(再実行時はそれを待つ)。"""
import json,sys,os,time,anthropic
SYS=("日本語の文の中で【】で囲んだ語の読みを答える。各問は、文、語、読みの候補。"
"その文のその位置で実際に読まれる読みを、ひらがなで答える。答えるのは【】の中の字の分だけ(例: 【行っ】なら いっ か おこなっ、【方】なら ほう か かた か がた)。"
"候補は参考で、どれも違えば正しい読みを書く。連濁や促音化はその文での形で書く。固有名詞などで決めようがなければ ? と答える。"
'出力は JSON だけ: {"r": ["かた", …]} (問の順、問の数と同じ長さ)。')
client=anthropic.Anthropic()
Q=[json.loads(l) for l in open(sys.argv[1])]; chunks=[Q[i:i+20] for i in range(0,len(Q),20)]
bf=sys.argv[2]+".batch"
if os.path.exists(bf): bid=open(bf).read().strip()
else:
    reqs=[]
    for ci,ch in enumerate(chunks):
        q="\n".join(f"{i+1}. 文: {x['marked']} / 語: {x['surf']} / 候補: {'、'.join([x['ojt']]+x['alts'])}" for i,x in enumerate(ch))
        reqs.append({"custom_id":"c%d"%ci,"params":{"model":"claude-opus-5-5","max_tokens":4000,"output_config":{"effort":"low"},"system":SYS,"messages":[{"role":"user","content":q}]}})
    b=client.messages.batches.create(requests=reqs); bid=b.id; open(bf,"w").write(bid)
print("batch",bid,len(chunks),flush=True)
while True:
    b=client.messages.batches.retrieve(bid)
    print(time.strftime("%H:%M:%S"),b.processing_status,b.request_counts,flush=True)
    if b.processing_status=="ended": break
    time.sleep(60)
use=[0,0]; bad=0; n=0
with open(sys.argv[2],"w") as out:
    for r in client.messages.batches.results(bid):
        ch=chunks[int(r.custom_id[1:])]
        try:
            m=r.result.message; use[0]+=m.usage.input_tokens; use[1]+=m.usage.output_tokens
            t="".join(x.text for x in m.content if x.type=="text"); L=json.JSONDecoder().raw_decode(t[t.find("{"):])[0]["r"]
            assert len(L)==len(ch)
            for x,a in zip(ch,L): out.write(json.dumps({"id":x["id"],"r":a},ensure_ascii=False)+"\n"); n+=1
        except Exception as e: bad+=1
print("DONE 答え",n,"失敗した束",bad,"入力トークン",use[0],"出力トークン",use[1])
