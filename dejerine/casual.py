"""文書の「話し言葉らしさ」の点数(Dejerine v3 の web_casual 出典を Web から選ぶのに使う)。

点数は、文書の文のうち話し言葉らしい終わり方をする文の割合。話し言葉らしい終わり方:
  - 終助詞・くだけた言い切り(よね・じゃん・かな・だよ・っす・けど など)
  - 笑い・顔文字の印(（笑）・ｗｗ・^^ など。「！」は店の告知にも多いので数えない)
敬体の会話調(ですよね・ますね)も数える。書き言葉の終わり方(である・だ・た・です・ます で終わる)は数えない。
規則だけの簡単なもので、学習した分類器ではない。しきい値はレシピ(min_casual)で決める。
"""
import re

from .text import sentences

TRAIL = re.compile(r"[。．.！!？?…‥〜～ー―\s」』）)]+$")
# 文末(句読点や「！」を除いた後)が話し言葉らしいか
CASUAL_END = re.compile(
    r"(よね|よな|じゃん|じゃね|じゃない|だよ|だね|だな|だぞ|だぜ|だわ|かな|かも|かよ|でしょ|だろ|っす|ッス|"
    r"っけ|けど|けどね|のに|もん|もの|んだ|のさ|わよ|わね|ぞ|ぜ|よ|ね|な|わ|さ|って|かぁ|なぁ|ねぇ|よぉ|"
    r"笑|ｗ+|w+|草)$")
# 笑い・顔文字の印。「！」は店の告知や見出しにも多いので数えない
EMOTE = re.compile(r"(（笑）|\(笑\)|ｗｗ|ww|＾＾|\^\^|\(\^|（＾|´|｀|；|\(;|ｗ$|w$)")
LISTY = re.compile(r"^\s*([-・●■◆▼▶※*]|\d+[.)．])")


def casual_score(text, max_sentences=200):
    """(点数 0〜1, 数えた文の数)。箇条書きや見出しのような短い行が多い文書は 0。"""
    lines = [x for x in text.split("\n") if x.strip()]
    if not lines:
        return 0.0, 0
    listy = sum(1 for x in lines if len(x.strip()) < 12 or LISTY.match(x))
    if listy / len(lines) > 0.5:
        return 0.0, 0
    n = hit = 0
    for s in sentences(text)[:max_sentences]:
        s = s.strip()
        if len(s) < 4:
            continue
        n += 1
        core = TRAIL.sub("", s)
        if CASUAL_END.search(core) or EMOTE.search(s):
            hit += 1
    return (hit / n if n else 0.0), n
