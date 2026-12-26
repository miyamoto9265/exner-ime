"""登録した語(辞書にない語を、読みと組にして覚えたもの)と、分割入力の組み立ての検出。

目当ての語が候補に出ないとき、人は読みを分けて変換したり、別の語を確定して後ろを消したりして組み立てる。
その出来上がりを読みと組にして覚え、次から同じ読みで候補に出す。検出する形は 3 つ:

  A: 読み R で変換して消す(または共通の頭だけ残して打ち直す)。続けて分割確定や「確定 → 後ろを消す」で組み立てる。
     例: たいし→対し を消す、胎児→胎、脂肪→胎脂 / さいこう を消す、さい→再 + こう→校。R と組にする。
  B: 確定した語の末尾の漢字を消し、同じ読みの漢字に打ち直す。
     例: 第一項→第一、稿 → 第一稿。小脳各→小脳、核。読みは元の文節の読み(だいいっこう)。
  C: 1 回の変換の中で区切り直したり、分かれた単漢字の文節を選び直したりして漢字語を組み立てる。
     例: さいこう → さい|こう → 再|校、しょうのうかく → 小脳|各 → 小脳|核。
"""
import json
import logging
import os
import re
import threading
import time

from . import symbols

log = logging.getLogger(__name__)

KANJI = re.compile(r"^[㐀-鿿豈-﫿々〆ヶ]+$")
NUMERAL_KANJI = set("〇一二三四五六七八九十百千万億兆")
WINDOW = 60.0      # 組み立ての 1 歩と次の 1 歩の間の長さの上限(秒)
MAX_FAILED = 5     # 覚えておく、変換して消した読みの数
MAX_WORD = 8       # 登録する語の長さの上限(文字)
MIN_READING = 2
TOP_AT = 2         # この回数から先頭に出す(それまでは 2 番目)


def is_kanji(s):
    return bool(s) and bool(KANJI.match(s))


# 五段活用の語尾表: 終止 → (未然a, 連用i, 音便, 仮定/命令e, 意志o, 音便が濁音か)
_GODAN_ROWS = {
    "う": ("わ", "い", "っ", "え", "お", False),
    "く": ("か", "き", "い", "け", "こ", False),
    "ぐ": ("が", "ぎ", "い", "げ", "ご", True),
    "す": ("さ", "し", None, "せ", "そ", False),
    "つ": ("た", "ち", "っ", "て", "と", False),
    "ぬ": ("な", "に", "ん", "ね", "の", True),
    "ぶ": ("ば", "び", "ん", "べ", "ぼ", True),
    "む": ("ま", "み", "ん", "め", "も", True),
    "る": ("ら", "り", "っ", "れ", "ろ", False),
}


def inflected_forms(reading, word, pos):
    """用言(五段動詞・一段動詞・形容詞)として登録された (reading, word) から活用形の組 [(読み, 表記)] を生成する。"""
    if not pos or len(reading) < 2 or len(word) < 2:
        return [(reading, word)]
    out = [(reading, word)]
    if pos == "五段動詞" and reading[-1] in _GODAN_ROWS and reading[-1] == word[-1]:
        end = reading[-1]
        rs, ws = reading[:-1], word[:-1]
        a, i_row, onbin, e_row, o_row, voiced = _GODAN_ROWS[end]
        for sfx in (a, i_row, e_row, o_row):
            out.append((rs + sfx, ws + sfx))
        if onbin:
            if reading in ("いく", "ゆく") and word.endswith("く"):
                out.append((rs + "っ", ws + "っ"))
            out.append((rs + onbin, ws + onbin))
            for t_sfx in (("だ", "で", "だり", "だら") if voiced else ("た", "て", "たり", "たら")):
                out.append((rs + onbin + t_sfx, ws + onbin + t_sfx))
        for a_sfx in ("ない", "ず", "ぬ", "れる", "せる"):
            out.append((rs + a + a_sfx, ws + a + a_sfx))
        for i_sfx in ("ます", "ました", "ません", "たい", "たく"):
            out.append((rs + i_row + i_sfx, ws + i_row + i_sfx))
        if end == "す":
            for s_sfx in ("た", "て", "たり", "たら"):
                out.append((rs + "し" + s_sfx, ws + "し" + s_sfx))
        out.append((rs + e_row + "ば", ws + e_row + "ば"))
        out.append((rs + o_row + "う", ws + o_row + "う"))
    elif pos == "一段動詞" and reading.endswith("る") and word.endswith("る"):
        rs, ws = reading[:-1], word[:-1]
        out.append((rs, ws))
        for sfx in ("ない", "ず", "ます", "ました", "ません", "た", "て", "たり", "たら", "たい",
                    "れば", "ろ", "よ", "よう", "られる", "させる"):
            out.append((rs + sfx, ws + sfx))
    elif pos == "形容詞" and reading.endswith("い") and word.endswith("い"):
        rs, ws = reading[:-1], word[:-1]
        for sfx in ("く", "くない", "くて", "かった", "ければ", "さ", "そう"):
            out.append((rs + sfx, ws + sfx))
    seen, uniq = set(), []
    for pair in out:
        if pair not in seen and pair[0] and pair[1]:
            seen.add(pair)
            uniq.append(pair)
    return uniq


class UserWords:
    """{読み: {語: {"n": 回数, "added": 日付, "last": 日付, "how": "auto" か "manual", "pos": 品詞}}} を JSON に保存する。"""

    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self.version = 0  # 変わるたびに増やす(変換の結果のキャッシュを作り直すため)
        try:
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}

    def suppressed(self, reading):
        """この読みで「抑制単語」として登録された表記の集合。"""
        with self.lock:
            words = self.data.get(reading) or {}
            return {w for w, v in words.items() if v.get("pos") == "抑制単語"}

    def all_suppressed_within(self, reading):
        """読みの中に含まれるすべての抑制単語 [(読み, 表記)]。"""
        with self.lock:
            return [(r, w) for r, ws in self.data.items() if r in reading
                    for w, v in ws.items() if v.get("pos") == "抑制単語"]

    def lookup(self, reading):
        """[(語, 回数)]。回数の多い順(抑制単語は含めない。用言の活用形も照合する)。"""
        with self.lock:
            out = {}
            words = self.data.get(reading) or {}
            for w, v in words.items():
                if v.get("pos") != "抑制単語":
                    out[w] = max(out.get(w, 0), v["n"])
            # 用言として登録された語の活用形照合
            for r, ws in self.data.items():
                if not reading.startswith(r[:-1]) or len(r) < 2:
                    continue
                for w, v in ws.items():
                    pos = v.get("pos")
                    if pos in ("五段動詞", "一段動詞", "形容詞"):
                        for rf, wf in inflected_forms(r, w, pos):
                            if rf == reading:
                                out[wf] = max(out.get(wf, 0), v["n"])
            return sorted(out.items(), key=lambda x: -x[1])

    def lookup_detail(self, reading):
        """[(候補語, 回数, 元の登録読み, 元の登録語)]。活用形も元の登録とひも付けて返す。"""
        with self.lock:
            out = []
            seen = set()
            words = self.data.get(reading) or {}
            for w, v in sorted(words.items(), key=lambda kv: -kv[1]["n"]):
                if v.get("pos") != "抑制単語":
                    seen.add(w)
                    out.append((w, v["n"], reading, w))
            for r, ws in self.data.items():
                if len(r) < 2 or not reading.startswith(r[:-1]):
                    continue
                for w, v in ws.items():
                    pos = v.get("pos")
                    if pos in ("五段動詞", "一段動詞", "形容詞"):
                        for rf, wf in inflected_forms(r, w, pos):
                            if rf == reading and wf not in seen:
                                seen.add(wf)
                                out.append((wf, v["n"], r, w))
            out.sort(key=lambda x: -x[1])
            return out

    def within(self, reading):
        """読みの中に現れる登録した語 [(読み, 語)](AI の候補の網に足す。抑制単語は除外、活用形も展開)。"""
        with self.lock:
            out = []
            seen = set()
            for r, ws in self.data.items():
                for w, v in ws.items():
                    pos = v.get("pos")
                    if pos == "抑制単語":
                        continue
                    forms = inflected_forms(r, w, pos) if pos in ("五段動詞", "一段動詞", "形容詞") else [(r, w)]
                    for rf, wf in forms:
                        if rf in reading and (rf, wf) not in seen:
                            seen.add((rf, wf))
                            out.append((rf, wf))
            return out

    def suggest(self, prefix, limit=5):
        """前方一致による予測候補 [(読み, 語, 回数)]。短縮よみや手動登録の長い語を優先する。"""
        if not prefix:
            return []
        with self.lock:
            hits = []
            for r, ws in self.data.items():
                if not r.startswith(prefix):
                    continue
                for w, v in ws.items():
                    if v.get("pos") == "抑制単語":
                        continue
                    exact = 1 if r == prefix else 0
                    manual = 1 if v.get("how") == "manual" else 0
                    hits.append((exact, manual, v.get("n", 1), -len(r), r, w))
            hits.sort(reverse=True)
            out, seen = [], set()
            for _ex, _mn, n, _lr, r, w in hits:
                if w not in seen:
                    seen.add(w)
                    out.append((r, w, n))
                    if len(out) >= limit:
                        break
            return out

    def how(self, reading, word):
        """登録のしかた: "auto"(組み立てを見て自動で)か "manual"(設定画面で手で)。"""
        with self.lock:
            return ((self.data.get(reading) or {}).get(word) or {}).get("how", "auto")

    def pos(self, reading, word):
        with self.lock:
            return ((self.data.get(reading) or {}).get(word) or {}).get("pos", "")

    def add(self, reading, word, how="auto", n=1, pos=None):
        """登録する。初めて登録した語なら True(登録済みの語は回数を足して False)。"""
        with self.lock:
            today = time.strftime("%Y-%m-%d")
            e = self.data.setdefault(reading, {}).get(word)
            if e is None:
                entry = {"n": n, "added": today, "last": today, "how": how}
                if pos and pos != "名詞":
                    entry["pos"] = pos
                self.data[reading][word] = entry
            else:
                e["n"] += n
                e["last"] = today
                if pos:
                    if pos == "名詞":
                        e.pop("pos", None)
                    else:
                        e["pos"] = pos
        self.save()
        return e is None

    def add_many(self, entries, how="manual", n=2):
        """[(読み, 語, 品詞 か None)] をまとめて登録する(ほかの IME の辞書の読み込み)。登録済みの語は重ねない。
        入れた数を返す。手で足した語と同じく初めから先頭に出す(n=2)。"""
        added = 0
        with self.lock:
            today = time.strftime("%Y-%m-%d")
            for reading, word, pos in entries:
                ws = self.data.setdefault(reading, {})
                if word in ws:
                    continue
                ws[word] = {"n": n, "added": today, "last": today, "how": how}
                if pos:
                    ws[word]["pos"] = pos
                added += 1
        if added:
            self.save()
        return added

    def bump(self, reading, word):
        """登録した語を候補から選んで確定した。"""
        with self.lock:
            e = (self.data.get(reading) or {}).get(word)
            if e is None:
                return
            e["n"] += 1
            e["last"] = time.strftime("%Y-%m-%d")
        self.save()

    def remove(self, reading, word):
        with self.lock:
            words = self.data.get(reading) or {}
            removed = words.pop(word, None) is not None
            if not words:
                self.data.pop(reading, None)
        if removed:
            self.save()
        return removed

    def clear(self):
        with self.lock:
            self.data = {}
        self.save()

    def items(self):
        """[(読み, 語, 情報)]。新しく登録した順。"""
        with self.lock:
            out = [(r, w, dict(v)) for r, ws in self.data.items() for w, v in ws.items()]
        return sorted(out, key=lambda x: (x[2]["added"], x[0]), reverse=True)

    def save(self):
        with self.lock:
            self.version += 1
            data = json.dumps(self.data, ensure_ascii=False, indent=1)
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(data)
            os.replace(tmp, self.path)
        except OSError:
            log.exception("could not save user words")


def is_hiragana(s):
    return bool(s) and all("ぁ" <= c <= "ゖ" or c == "ー" for c in s)


def reading_fits(target, pieces):
    """pieces: [(読み, 後ろを消したか)] をつないで target の読みをちょうど作れるか。
    消していない確定はその読み全体、消した確定は読みの頭の一部(1 字以上)が使われている。"""
    def fits(rest, i):
        if i == len(pieces):
            return rest == ""
        r, trimmed = pieces[i]
        if not trimmed:
            return bool(r) and rest.startswith(r) and fits(rest[len(r):], i + 1)
        return any(rest.startswith(r[:m]) and fits(rest[m:], i + 1) for m in range(1, len(r)))

    return fits(target, 0)


def suffix_reading_ok(reading, pieces):
    """B の確かめ: 打ち直した部分の読みで、元の文節の読みの末尾を作れるか。
    pieces: [(読み, 後ろを消したか)]。消した確定は読みの頭の一部(1 字以上)だけが使われている。"""
    return any(reading_fits(reading[k:], pieces) for k in range(1, len(reading)))


VOICED = dict(zip("かきくけこさしすせそたちつてとはひふへほ", "がぎぐげござじずぜぞだぢづでどばびぶべぼ"))
HALF_VOICED = dict(zip("はひふへほ", "ぱぴぷぺぽ"))


def word_reads(word, reading, table=None):
    """漢字の読みの表で、word が reading と読めそうか(脆弱=ぜい＋じゃく、視葉=し＋よう)。連濁とつまる音も認める。
    表に無い漢字は何と読んでもよいことにする。"""
    table = symbols.kanji_readings() if table is None else table

    def reads(i, at):
        if i == len(word):
            return at == len(reading)
        known = {word[i]} if is_hiragana(word[i]) else table.get(word[i])
        if not known:
            return any(reads(i + 1, k) for k in range(at + 1, len(reading) + 1))
        for r in known:
            forms = {r, VOICED.get(r[0], r[0]) + r[1:], HALF_VOICED.get(r[0], r[0]) + r[1:]} if i else {r}
            if len(r) > 1:
                forms |= {f[:-1] + "っ" for f in forms}
            if any(reading.startswith(f, at) and reads(i + 1, at + len(f)) for f in forms):
                return True
        return False

    return reads(0, 0)


def pieces_read(reading, pieces):
    """A の部品 [(残した表記, 読み, 後ろを消したか, 消した表記)] の読みで、元の読みをちょうど作れるか。
    後ろを消した部品は、残した字か消した字の読みから、読みのどこで切れるかを確かめる
    (胎児 たいじ の 胎 は たい。た だけにして たし=胎脂 とはしない)。"""
    pairs = [(r, t) for _, r, t, _ in pieces]
    if not reading_fits(reading, pairs):
        return False
    if not any(t for _, t in pairs) or word_reads("".join(p[0] for p in pieces), reading):
        return True

    def fits(rest, i):
        if i == len(pieces):
            return rest == ""
        kept, r, trimmed, deleted = pieces[i]
        if not trimmed:
            return bool(r) and rest.startswith(r) and fits(rest[len(r):], i + 1)
        return any(rest.startswith(r[:m]) and fits(rest[m:], i + 1) for m in range(1, len(r))
                   if word_reads(kept, r[:m]) or (deleted and word_reads(deleted, r[m:])))

    return fits(reading, 0)


def doc_fits(doc, commit, bs):
    """カーソルの前の文章 doc が、commit を確定して bs 文字消したあととして合うか。分からない(空)なら合うとみなす。
    文章を何打鍵か遅れて渡すアプリもあるので、消し終わる前・確定する前の文章でも合うとする。
    確定する前の文章(commit["doc"])も遅れていて、その前に消した文字がまだ残っていることがある(末尾の数文字を除いて比べる)。"""
    if not doc:
        return True
    text, before = commit.get("text") or "", commit.get("doc") or ""
    if any(doc.endswith(text[:len(text) - k]) for k in range(bs + 1)):
        return True
    # アプリが渡す文章は長さに上限があるので、末尾だけを比べる
    return any(before[:len(before) - k][-8:] == doc[-8:] for k in range(min(MAX_WORD, len(before)) + 1))


class Assembler:
    """クライアント(アプリの入力欄)ごとに、確定とその後の BackSpace の流れを見て、組み立てた語を見つける。
    on_word(読み, 語) を呼んで知らせる。"""

    def __init__(self, on_word, clock=time.monotonic, on_pieces=None, on_replaced=None):
        """on_pieces(覚えた変換の元の形のリスト): 組み立ての部品にした確定で覚えた変換を戻す(engine)。
        on_replaced(読み, 語): 早めに登録した語が途中の形だったので取り消す。"""
        self.on_word, self.clock, self.on_pieces = on_word, clock, on_pieces
        self.on_replaced = on_replaced or (lambda reading, word: None)
        self.failed = {}  # client → [(読み, 変換した表記, 時刻, undo)]。新しいものを後ろに、MAX_FAILED 個まで
        self.chain = {}   # client → 組み立て中の状態

    def forget(self, client):
        self.failed.pop(client, None)
        self.finish(client)

    def abandoned(self, client, reading, text="", keep_chain=True, undo=()):
        """変換したが確定せずに消した(A の始まり)。組み立ての途中で候補を見て消したとき(かく→各 を消す など)は、
        組み立てを続ける。ただし途中でやめて新しく始めたのかもしれないので、読みは覚えておく(次の部品で決める: restarted)。"""
        ch = self.chain.get(client)
        if not (keep_chain and ch and self.clock() - ch["t"] <= WINDOW):
            self.finish(client)
        if len(reading) >= MIN_READING:
            now = self.clock()
            keep = [f for f in self.failed.get(client, []) if now - f[2] <= WINDOW and f[0] != reading]
            self.failed[client] = (keep + [(reading, text, now, list(undo))])[-MAX_FAILED:]

    def _recent_failed(self, client, now, reading):
        return [c for c in reversed(self.failed.get(client, [])) if now - c[2] <= WINDOW and c[0] != reading]

    def _start_a(self, client, f, now, kept, reading, trimmed, deleted, min_len, undo):
        """A の組み立てを始める。f: 元の読みとみなす消した読み。ほかの消した読みも、あとで選び直せるように持っておく。"""
        failed_undo = list(f[3]) if len(f) > 3 else []
        others = [c for c in self._recent_failed(client, now, reading) if c is not f]
        self.failed.pop(client, None)
        self.chain[client] = {
            "kind": "A", "reading": f[0], "failed": f[1], "word": kept,
            "pieces": [(kept, reading, trimmed, deleted)], "min_len": min_len, "t": now,
            "undo": failed_undo + list(undo), "undo_n": len(failed_undo), "others": others,
        }

    @staticmethod
    def choose_reading(ch, piece):
        """次の部品 piece まで組み立てたとき、元の読みとしていちばん合うものを、消した読みの中から選び直す
        (たいし を消したあと たいい や たし と打ち間違えて消し、胎児→胎、脂肪→脂 と組み立てたら たいし)。
        部品の読みで作れるものを先に、次に漢字の読みの表で読めるものを見る。どちらも無ければ今のまま。"""
        if ch["kind"] != "A":
            return
        pieces, word = ch["pieces"] + [piece], ch["word"] + piece[0]
        now = (ch["reading"], ch["failed"], ch["t"], ch["undo"][:ch["undo_n"]])
        cands = [now] + ch["others"]
        c = next((c for c in cands if pieces_read(c[0], pieces)), None) \
            or next((c for c in cands if word_reads(word, c[0])), now)
        if c is not now:
            undo = list(c[3]) if len(c) > 3 else []
            ch["undo"] = undo + ch["undo"][ch["undo_n"]:]
            ch["reading"], ch["failed"], ch["undo_n"] = c[0], c[1], len(undo)
            ch["others"] = [x for x in cands if x is not c]  # もっと長い語になったら、また選び直す

    def restarted(self, client, kept):
        """組み立ての途中で別の読みを消したあと、前の続きとしては読めない部品が来た: 新しく組み立て始めたとみなす
        (胎 まで作ってやめ、たいし を消して 胎児→胎 から始めたら、胎胎 ではなく 胎 の 1 歩目)。"""
        ch = self.chain.get(client)
        if not ch or ch["kind"] != "A" or not self.failed.get(client):
            return False
        word = ch["word"] + kept
        return not any(word_reads(word, r[:k]) for r in [ch["reading"]] + [c[0] for c in ch["others"]]
                       for k in range(len(word), len(r) + 1))

    def _pick_failed(self, client, now, reading, trimmed, deleted):
        """A の 1 歩目に合う「直前に消した読み」を新しい順に探す。
        - 後ろを消さずに確定した 1 歩目(さい→再 など): 元の読みがその読みで始まること(さいこう は さい で始まる)。
        - 後ろを消した 1 歩目(胎児→胎、脆い→脆 など): 読みの頭 1 字が合うものを優先し、無ければ送り仮名消し・連続削り用に
          文字数が収まる最新の読みを使う(最終的な成立は finish で確かめる)。"""
        cands = self._recent_failed(client, now, reading)
        if not cands:
            return None
        if not trimmed:
            for c in cands:
                if len(reading) < len(c[0]) and c[0].startswith(reading):
                    return c
            return None
        for c in cands:
            if c[0].startswith(reading[:1]):
                return c
        return cands[0]

    def observe(self, client, commit, bs, other_edits, doc, bs_first=None):
        """次の入力を始めたときに呼ぶ。commit: 前の確定 {"text", "kind", "segs": [(読み, 表記)]}。
        bs: 確定のあとに押した BackSpace の数。other_edits: Delete・Ctrl+Z など(あれば組み立てとみなさない)。
        bs_first: BackSpace の途中で手を止めたところまでの数(止めなければ None)。
        doc: カーソルの前の文章(分からなければ None か "")。時刻は確定した時刻(commit["t"])で見る。"""
        now = commit.get("t", self.clock())
        text = commit.get("text") or ""
        segs = commit.get("segs") or []
        reading = "".join(r for r, _ in segs)
        undo = commit.get("learned") or []
        ch = self.chain.get(client)
        if ch and now - ch["t"] > WINDOW:
            self.finish(client)
            ch = None
        if ch and not other_edits and commit.get("kind") == "convert" and segs:
            cut = len(text) - (bs if bs < len(text) else bs_first or 0)
            if 0 < cut and bs < len(text) and self.restarted(client, text[:cut]):
                self.finish(client)
                ch = None
            elif 0 < cut:
                self.choose_reading(ch, (text[:cut], reading, cut < len(text), text[cut:]))
        if ch and not other_edits and commit.get("kind") == "convert" and segs and bs >= len(text) \
                and bs_first and bs_first < len(text):
            # 組み立ての最後の 1 歩(脂肪→脂)を見て確かめたあと、組み立てた語ごと消した(すぐ たいし で試すため)
            if self.extend(ch, text[:len(text) - bs_first], reading, True, text[len(text) - bs_first:]):
                ch["undo"] += undo
                self.finish(client)
                return
        if not other_edits and commit.get("kind") == "kana" and text and bs >= len(text) \
                and is_hiragana(text):
            self.abandoned(client, text, text, keep_chain=False)  # かなのまま確定して全部消した(候補に無いので打ち直す)
            return
        if other_edits or commit.get("kind") != "convert" or not text or not segs:
            self.finish(client)
            return
        if bs >= len(text):  # 変換して確定した語を全部消した: A の始まり
            self.abandoned(client, reading, text, keep_chain=False, undo=undo)
            return
        if bs and not doc_fits(doc, commit, bs):
            self.finish(client)  # 消したはずの形と文章が合わない(マウスで動かしたなど)
            return
        if bs == 0:
            # 消さずに確定した: 進行中の組み立ての続きか、分割確定(さい→再 + こう→校)の 1 歩目
            if ch and self.extend(ch, text, reading, False, ""):
                ch["undo"] += undo
                ch["t"] = now
                if ch["kind"] == "B" or ch["min_len"] >= len(ch["reading"]):
                    self.finish(client)
                return
            self.finish(client)
            if is_kanji(text) and reading:
                f = self._pick_failed(client, now, reading, False, "")
                if f and len(text) < len(f[0]):
                    self._start_a(client, f, now, text, reading, False, "", len(reading), undo)
            return
        kept = text[:len(text) - bs]
        deleted = text[len(text) - bs:]
        if ch and self.extend(ch, kept, reading, True, deleted):
            ch["undo"] += undo
            ch["t"] = now
            if ch["kind"] == "B" and len(ch["word"]) - len(ch["stem"]) == ch["need"]:
                self.finish(client)
            return
        self.finish(client)
        # A の 1 歩目(後ろを消した確定)。同じ読みを打ち直しただけ(資格→視覚)は除外する
        f = self._pick_failed(client, now, reading, True, deleted) if is_kanji(kept) and reading[:1] else None
        if f:
            self._start_a(client, f, now, kept, reading, True, deleted, len(kept), undo)
            return
        # B: 末尾の漢字を消した。残した部分の末尾に続く漢字の文節(小脳|各 の 小脳)を語の頭にする
        b = self.start_b(segs, text, bs)
        if b:
            b["t"] = now
            b["undo"] = list(undo)
            self.chain[client] = b

    @staticmethod
    def start_b(segs, text, bs):
        if "".join(w for _, w in segs) != text:
            return None
        last_r, last_w = segs[-1]
        if bs > len(last_w) or not is_kanji(last_w[len(last_w) - bs:]):
            return None  # 消したのが最後の文節に収まらない・かなを消した
        stem, reading = last_w[:len(last_w) - bs], last_r
        if bs == len(last_w) or is_kanji(stem):  # 前の文節も漢字だけなら語の頭に含める
            for r, w in reversed(segs[:-1]):
                if not is_kanji(w) or len(stem) + len(w) + bs > MAX_WORD:
                    break
                stem, reading = w + stem, r + reading
        if not is_kanji(stem) or len(reading) < MIN_READING:
            return None
        deleted = last_w[len(last_w) - bs:]
        return {"kind": "B", "reading": reading, "word": stem, "stem": stem, "need": bs, "deleted": deleted,
                "pieces": []}

    def ready(self, client, commit, bs):
        """いまの確定と BackSpace で組み立てがちょうど仕上がっているか(次の入力を待たずに登録してよいか)。
        部品の読みで元の読みをちょうど作れるときだけ True。あいまいなものは今までどおり次の入力で決める。"""
        ch = self.chain.get(client)
        text, segs = commit.get("text") or "", commit.get("segs") or []
        if not ch or commit.get("kind") != "convert" or not segs or bs >= len(text) \
                or commit.get("t", self.clock()) - ch["t"] > WINDOW:
            return False
        kept, reading = text[:len(text) - bs], "".join(r for r, _ in segs)
        piece = (kept, reading, bs > 0, text[len(text) - bs:])
        self.choose_reading(ch, piece)
        if not is_kanji(kept) or len(ch["word"]) + len(kept) > MAX_WORD:
            return False
        if ch["kind"] == "A":
            return len(ch["word"]) + len(kept) <= len(ch["reading"]) \
                and pieces_read(ch["reading"], ch["pieces"] + [piece])
        pieces = [(p[1], p[2]) for p in ch["pieces"]] + [(reading, bs > 0)]
        have = sum(len(p[0]) for p in ch["pieces"])
        return have + len(kept) == ch["need"] and suffix_reading_ok(ch["reading"], pieces)

    def early(self, client, commit, bs):
        """ready ほど確かではないが、いま組み立てが終わったとすれば登録する語を、早めに登録して知らせる(視覚→視、葉っぱ→葉 で
        しよう=視葉 など、部品の読みが元の読みとずれるもの)。組み立ては終わりにせず、もっと長い語になったら finish で入れ替える。"""
        ch = self.chain.get(client)
        text, segs = commit.get("text") or "", commit.get("segs") or []
        if not ch or ch["kind"] != "A" or commit.get("kind") != "convert" or not segs or bs >= len(text) \
                or commit.get("t", self.clock()) - ch["t"] > WINDOW:
            return False
        trial = dict(ch, pieces=list(ch["pieces"]))
        kept = text[:len(text) - bs]
        if not self.extend(trial, kept, "".join(r for r, _ in segs), bs > 0, text[len(text) - bs:]):
            return False
        found = self.result(trial)
        # 漢字 1 字は 2 拍まで。読みがまだ余るなら、続きの部品がある(再＋校 で さいこうさい など)
        if not found or found == ch.get("early") \
                or len([c for c in found[0] if c not in "ぁぃぅぇぉゃゅょゎ"]) > 2 * len(found[1]):
            return False
        self.replace_early(ch, found)
        ch["early"] = found
        self.on_word(*found)
        return True

    def replace_early(self, ch, found):
        """早めに登録した語と、いま分かった語の一方が他方の途中の形なら、前のほうを取り消す。"""
        old = ch.get("early")
        if old and old != found and (found[1].startswith(old[1]) or old[1].startswith(found[1])):
            self.on_replaced(*old)

    def converting(self, client, reading):
        """組み立てた読みをもう一度変換しようとした(出るか試す): 組み立てはそこで終わり。"""
        ch = self.chain.get(client)
        if ch and ch["reading"] == reading:
            self.finish(client)

    def extend(self, ch, piece, reading, trimmed, deleted=""):
        """組み立ての続きなら足して True。"""
        if not is_kanji(piece):
            return False
        if ch["kind"] == "A":
            # 足した部分の読みの長さ(消したものは 1 字以上)が元の読みに収まること
            add_len = len(piece) if trimmed else len(reading)
            if ch["min_len"] + add_len > len(ch["reading"]) or len(ch["word"]) + len(piece) > MAX_WORD:
                return False
            ch["word"] += piece
            ch["pieces"].append((piece, reading, trimmed, deleted))
            ch["min_len"] += add_len
            return True
        have = sum(len(p) for p, _, _ in ch["pieces"])
        if have + len(piece) > ch["need"]:
            return False
        ch["pieces"].append((piece, reading, trimmed))
        ch["word"] += piece
        return True

    @staticmethod
    def _a_fits(reading, pieces):
        """A の成立条件:
        1. 分割した各部品の読みをつなぐと元の読みになる(さい+こう=さいこう、たい+脂肪[-1]=たいし など)
        2. 1 歩目が後ろ削りで元の読みと頭 1 字が一致する(しよう → 視覚[-1]+葉っぱ[-2] など)
        3. すべての部品で確定→後ろ削りを行った、または 1 歩目が訓読みの送り仮名削り(ぜいじゃく → 脆い[-1]+弱い[-1] など)
        2 と 3 は、漢字の読みの表でも元の読みになるときだけ(打ち間違えて消した たいい や たし で 胎脂 を覚えないように)。"""
        if pieces_read(reading, pieces):
            return True
        _, r0, t0, d0 = pieces[0]
        if not t0 or not word_reads("".join(p[0] for p in pieces), reading):
            return False
        if reading.startswith(r0[:1]):
            return True
        return all(t for _, _, t, _ in pieces) or is_hiragana(d0)

    def finish(self, client):
        """組み立てが終わった: 条件に合えば知らせる。"""
        ch = self.chain.pop(client, None)
        found = self.result(ch) if ch else None
        if not found:
            return
        if found != ch.get("early"):  # 早めに登録した語なら、もう一度は数えない
            self.replace_early(ch, found)
            self.on_word(*found)
        if self.on_pieces and ch.get("undo"):
            self.on_pieces(ch["undo"])

    def result(self, ch):
        """この組み立てで登録する (読み, 語)。条件に合わなければ None。"""
        word, reading = ch["word"], ch["reading"]
        if not (2 <= len(word) <= MAX_WORD) or len(reading) < MIN_READING:
            return None
        if ch["kind"] == "A":
            if len(ch["pieces"]) < 2 or word == ch["failed"] or len(word) > len(reading):
                return None
            if not self._a_fits(reading, ch["pieces"]):
                return None
        else:
            added = "".join(p for p, _, _ in ch["pieces"])
            if len(added) != ch["need"] or added == ch["deleted"]:
                return None
            if not suffix_reading_ok(reading, [(r, t) for _, r, t in ch["pieces"]]):
                return None
        return reading, word


def assemble_segments(segs, resized=False, function_words=()):
    """C: 1 回の変換の中で組み立てた漢字語を見つける。
    segs: [(読み, 確定した表記, 元の 1 位の表記, 候補を動かしたか), ...]
    戻り値: [(読み, 語, 部品にした文節の番号のリスト), ...]"""
    if len(segs) < 2:
        return []
    parsed = []
    for i, (r, text, init_top, touched) in enumerate(segs):
        if is_kanji(text):
            parsed.append((i, r, text, init_top, touched, False))
            continue
        hit = None
        for k in range(len(r) - 1, 0, -1):
            rest = r[k:]
            if rest in function_words and text.endswith(rest):
                stem = text[:len(text) - len(rest)]
                if is_kanji(stem):
                    prev_stem = init_top[:len(init_top) - len(rest)] if init_top.endswith(rest) else init_top
                    hit = (i, r[:k], stem, prev_stem, touched, True)
                    break
        parsed.append(hit)

    out, run = [], []

    def flush():
        if len(run) < 2:
            return
        reading = "".join(item[1] for item in run)
        word = "".join(item[2] for item in run)
        if not (2 <= len(word) <= MAX_WORD) or len(reading) < MIN_READING or len(word) > len(reading):
            return
        if NUMERAL_KANJI.issuperset(word):
            return
        changed = any(item[4] and item[2] != item[3] for item in run)
        touched_any = any(item[4] for item in run)
        if resized:
            if not (touched_any or changed):
                return
        else:
            if not changed or not any(len(item[2]) == 1 for item in run):
                return
        out.append((reading, word, [item[0] for item in run]))

    for item in parsed:
        if item is None:
            flush()
            run = []
        else:
            run.append(item)
            if item[5]:  # 助詞が付いている文節で語の終わり
                flush()
                run = []
    flush()
    return out
