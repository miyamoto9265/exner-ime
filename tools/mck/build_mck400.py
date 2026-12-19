import json,glob,re,collections,unicodedata
S='/tmp/claude-0/-home-user/5c0f5994-1012-551a-9862-4a226354dcd5/scratchpad'
def rd(f):
    d=json.load(open(f)); return d.get('data',d) if isinstance(d.get('data'),dict) and 'status' not in d else d
out=[]
for l in open('/mnt/project-files/mck/MCK-p1/items.jsonl'):
    it=json.loads(l); it['source_batch']=it.get('source_batch') or 'p1'; it['phase']=1; out.append(it)
def add(items,revs,phase,batch):
    sets=collections.defaultdict(list)
    for it in items:
        if it.get('superseded_by'): continue
        r=revs.get(it['id'])
        if not r or r.get('status') not in('accepted','edited'): continue
        sets[it['set_id']].append((it,r))
    n=0
    for sid,l in sets.items():
        if len(l)<2: continue
        n+=1
        for it,r in l:
            ans=[a for a in (r.get('answers') or [r['text']]) if a]
            if r['text'] not in ans: ans=[r['text']]+ans
            ans=[r['text']]+[a for a in ans if a!=r['text']]
            o={"id":it['id'],"set_id":sid,"genre":it['genre'],"kind":"set","seed_word":it.get('seed_word'),"set_words":it.get('set_words') or it.get('seed_pair'),
               "context":r.get('context',it['context']),"reading":r.get('reading',it['reading']),"answers":ans,"tags":r.get('tags') or it.get('tags') or [],
               "review":r['status'],"source_batch":batch,"model":it.get('model'),"phase":phase}
            if it.get('set_type'): o['set_type']=it['set_type']
            out.append(o)
    return n
p2=[json.load(open(f)) for f in glob.glob(S+'/rev4/items_p2/*')]
r2={f.split('/')[-1][:-5]:rd(f) for f in glob.glob(S+'/rev4/reviews_p2/*')}
p3=[json.load(open(f)) for f in glob.glob('/home/user/p3d/*.json')]
r3={f.split('/')[-1][:-5]:rd(f) for f in glob.glob('/home/user/rev6/reviews_p3/*')}
print('p2 sets',add(p2,r2,2,'p2'),'p3 sets',add(p3,r3,3,'p3'))
sets=collections.defaultdict(list)
for o in out: sets[o['set_id']].append(o)
print(len(sets),len(out),collections.Counter(l[0]['genre'] for l in sets.values()))
print(collections.Counter(len(l) for l in sets.values()))
# checks
def hira(s): return ''.join(chr(ord(c)-0x60) if 'ァ'<=c<='ヶ' else c for c in s)
def subseq(text,reading):
    i=0
    for c in hira(text):
        if not re.match(r'[ぁ-ゖー]',c): continue
        j=hira(reading).find(c,i)
        if j<0: return c
        i=j+1
seen=collections.Counter((o['context'],o['answers'][0]) for o in out)
for k,v in seen.items():
    if v>1: print('DUP',k)
for o in out:
    for a in o['answers']:
        b=subseq(a,o['reading'])
        if b: print('READ?',o['source_batch'],o['genre'],a,'|',o['reading'],'|',b)
    if len(o['answers'])>1: pass
    if not o['reading'] or re.search(r'[一-龥]',o['reading']): print('KANJI-IN-READING',o['reading'])
for sid,l in sets.items():
    a=[o['answers'][0] for o in l]
    if len(set(a))<len(a): print('SAMEANS',a)
json.dump(out,open('all.json','w'),ensure_ascii=False)
multi=[(o['answers']) for o in out if len(o['answers'])>1]; print('multi-answer',len(multi))
for m in multi: print('  ',m)
