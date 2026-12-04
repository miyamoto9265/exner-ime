"""Cajal の切り方: 読み付きの 1 文を、実際の入力に近い長さの (文脈に回す前の部分, 読み, 表記) に切り分ける。

文は「語|語|…」の表記と読みの組 (Dejerine の読み付きデータの sents の 1 要素)。
- 文節の切れ目 (付属語・句読点の前では切らない) を主に使い、一部の例では語の切れ目でも切る
- 例ごとに目標の長さを TARGET (読みの字数の分布) から引き、いちばん近い切れ目で切る
- 文を頭から順に全部使う (前の例の表記は次の例の文脈になる)
- 句読点は実際の入力ではほとんど変換に含まれない (記録で 7.6%) ので、P_PUNCT の割合でだけ例の末尾に残す

長さの配分は 1〜5 字 40%・6〜10 字 40%・11〜20 字 20% (2026-11-10 決定)。区間の中の形は
Exner の変換記録 3,085 件 (2026-11-06〜09) の字数ごとの件数に合わせる。
"""
import random
import re

MAX_READING = 20
P_PUNCT = 0.08      # 例の末尾に句読点を残す割合
P_WORD_CUT = 0.2    # 語の切れ目でも切ってよい例の割合
# 変換記録の読みの字数ごとの件数 (1〜20 字)
LOG_COUNTS = [14, 141, 317, 484, 478, 382, 323, 220, 216, 164, 92, 70, 57, 40, 21, 22, 14, 8, 10, 1]
BUCKETS = [(1, 5, 0.40), (6, 10, 0.40), (11, 20, 0.20)]

PUNCT = set("、。，．,.！？!?…‥・「」『』（）()［］[]【】〈〉《》“”\"'：；:;〜~―─-")
# 前の語にくっつく語 (助詞・助動詞・活用語尾など)。ひらがなだけの語のうちここに無いものは文節の頭とみなす
ATTACH = set("""
が を に へ と で や の は も か な ね よ わ ぞ ぜ さ て で ば し
から まで より ほど だけ しか ばかり など なり やら こそ さえ すら でも って けど けれど けれども のに ので たり だり
ながら つつ かも とも ては では には とは への での との からの までの という として による により において について
だ です ます でし まし でしょ ましょ だっ だろ なら たら
た て ない なかっ なく なけれ ぬ ん ず う よう まい たい たく たかっ
れ られ れる られる せ させ せる させる
い いる いた おり おる ある あっ あり いく き くる くれ くれる もらっ もらう しまっ しまう ちゃっ ちゃう
み みる おく おい
する し さ せ すれ しろ でき できる
そう らしい らしく みたい っぽい べき はず のみ
さん さま 様 ちゃん くん 君 氏 たち 達 ら 的 化 性 式 用 中 後 前 内 外 上 下 間 際 時 頃 等
""".split())
PREFIX = set("お ご 御 第 約 各 全 本 当 同 非 不 未 再 超".split())
HIRA = re.compile(r"^[ぁ-ゖー]+$")


def target_weights(buckets=BUCKETS, counts=LOG_COUNTS):
    """字数 1..MAX_READING の重み。区間の合計は buckets、区間の中の形は counts。"""
    w = [0.0] * (MAX_READING + 1)
    for lo, hi, share in buckets:
        tot = sum(counts[n - 1] for n in range(lo, hi + 1))
        for n in range(lo, hi + 1):
            w[n] = share * counts[n - 1] / tot
    return w


TARGET = target_weights()


def is_punct(s):
    return bool(s) and all(c in PUNCT for c in s)


def bunsetsu_starts(surf):
    """語 w が文節の頭なら True のリスト。品詞が無いので表記からの近似。"""
    out = []
    for w, s in enumerate(surf):
        if w == 0:
            out.append(True)
        elif is_punct(s):
            out.append(False)                      # 句読点は前にくっつく
        elif is_punct(surf[w - 1]):
            out.append(True)
        elif surf[w - 1] in PREFIX:
            out.append(False)
        elif s in ATTACH:
            out.append(False)
        else:
            out.append(True)
    return out


def cut_sentence(surf, read, rng, weights=TARGET, max_reading=MAX_READING, bad=(), starts=None):
    """[(head, reading, surface)] を返す。head は同じ文の中でこの例より前にある表記 (文脈に足す)。
    bad は読みが怪しい語の番号。その語は例に入れず、文脈にだけ回す。"""
    n = len(surf)
    if n != len(read) or n == 0:
        return []
    if starts is None:
        starts = bunsetsu_starts(surf)
    lens = list(range(1, max_reading + 1))
    out, i, head = [], 0, ""
    while i < n:
        if is_punct(surf[i]) or i in bad:           # 例の頭の句読点と、読みが怪しい語は文脈へ
            head += surf[i]
            i += 1
            continue
        want = rng.choices(lens, weights=weights[1:])[0]
        word_cut = rng.random() < P_WORD_CUT
        keep_punct = rng.random() < P_PUNCT
        best, best_gap, total, j = None, None, 0, i
        while j < n:
            if is_punct(surf[j]):
                if keep_punct and best == j and total + len(read[j]) <= max_reading:
                    best = j + 1                    # 句読点 1 つまで末尾に残す
                break                               # 句読点はまたがない
            if j in bad:
                break                               # 読みが怪しい語はまたがない
            total += len(read[j])
            if total > max_reading:
                break
            j += 1
            if j == n or is_punct(surf[j]) or j in bad or starts[j] or word_cut:
                gap = abs(total - want)
                if best is None or gap < best_gap or (gap == best_gap and rng.random() < 0.5):
                    best, best_gap = j, gap
        if best is None:                            # 1 語で上限を超える、など。その文節は文脈へ回す
            j = i + 1
            while j < n and not starts[j] and not is_punct(surf[j]):
                j += 1
            head += "".join(surf[i:j])
            i = j
            continue
        surface, reading = "".join(surf[i:best]), "".join(read[i:best])
        out.append((head, reading, surface))
        head += surface
        i = best
    return out


def calibrate(sentences, rng, goal=TARGET, rounds=6, sample=20000):
    """切れ目の都合で長さが目標からずれるので、引く側の重みを直して合わせる。
    sentences: [(surf のリスト, read のリスト)] か [(surf, read, bad, starts)]。直した重みを返す。"""
    w = list(goal)
    sents = sentences[:sample]
    for _ in range(rounds):
        got = [0] * (MAX_READING + 1)
        for surf, read, *rest in sents:
            bad, starts = rest if rest else ((), None)
            for _, r, _ in cut_sentence(surf, read, rng, w, bad=bad, starts=starts):
                got[len(r)] += 1
        tot = sum(got) or 1
        for k in range(1, MAX_READING + 1):
            have = got[k] / tot
            if goal[k] > 0 and have > 0:
                w[k] *= (goal[k] / have) ** 0.7
        s = sum(w)
        w = [x / s for x in w]
    return w
