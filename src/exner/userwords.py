"""登録した語(辞書にない語を、読みと組にして覚えたもの)と、分割入力の組み立ての検出。

目当ての語が候補に出ないとき、人は別の語を確定して後ろを消す操作を続けて 1 文字ずつ組み立てる。
その出来上がりを読みと組にして覚え、次から同じ読みで候補に出す。検出する形は 2 つ:

  A: 読み R で変換して、確定せずに(または確定してから全部)消す。続けて「確定 → 後ろを消す」で組み立てる。
     例: たいし→対し を消す、胎児→胎、脂肪→胎脂。R(たいし)と組にする。
  B: 確定した語の末尾の漢字を消し、同じ読みの漢字に打ち直す。
     例: 第一項→第一、稿 → 第一稿。小脳各→小脳、核。読みは元の文節の読み(だいいっこう)。

1 回目の登録は候補の 2 番目、2 回目(もう一度組み立てた・候補から選んだ)からは先頭に出す。
"""
import json
import logging
import os
import re
import threading
import time

log = logging.getLogger(__name__)

KANJI = re.compile(r"^[㐀-鿿豈-﫿々〆ヶ]+$")
WINDOW = 60.0      # 組み立ての 1 歩と次の 1 歩の間の長さの上限(秒)
MAX_FAILED = 3     # 覚えておく、変換して消した読みの数
MAX_WORD = 8       # 登録する語の長さの上限(文字)
MIN_READING = 2
TOP_AT = 2         # この回数から先頭に出す(それまでは 2 番目)


def is_kanji(s):
    return bool(s) and bool(KANJI.match(s))


class UserWords:
    """{読み: {語: {"n": 回数, "added": 日付, "last": 日付, "how": "auto" か "manual"}}} を JSON に保存する。"""

    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self.version = 0  # 変わるたびに増やす(変換の結果のキャッシュを作り直すため)
        try:
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}

    def lookup(self, reading):
        """[(語, 回数)]。回数の多い順。"""
        with self.lock:
            words = self.data.get(reading) or {}
            return sorted(((w, v["n"]) for w, v in words.items()), key=lambda x: -x[1])

    def within(self, reading):
        """読みの中に現れる登録した語 [(読み, 語)](AI の候補の網に足す)。"""
        with self.lock:
            return [(r, w) for r, ws in self.data.items() if r in reading for w in ws]

    def how(self, reading, word):
        """登録のしかた: "auto"(組み立てを見て自動で)か "manual"(設定画面で手で)。"""
        with self.lock:
            return ((self.data.get(reading) or {}).get(word) or {}).get("how", "auto")

    def add(self, reading, word, how="auto", n=1):
        with self.lock:
            today = time.strftime("%Y-%m-%d")
            e = self.data.setdefault(reading, {}).get(word)
            if e is None:
                self.data[reading][word] = {"n": n, "added": today, "last": today, "how": how}
            else:
                e["n"] += n
                e["last"] = today
        self.save()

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
            words.pop(word, None)
            if not words:
                self.data.pop(reading, None)
        self.save()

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


def suffix_reading_ok(reading, pieces):
    """B の確かめ: 打ち直した部分の読みで、元の文節の読みの末尾を作れるか。
    pieces: [(読み, 後ろを消したか)]。消した確定は読みの頭の一部(1 字以上)だけが使われている。"""
    targets = {reading[k:] for k in range(1, len(reading))}  # 先頭を残す(残した漢字にも読みがある)

    def fits(rest, i):
        if i == len(pieces):
            return rest == ""
        r, trimmed = pieces[i]
        if not trimmed:
            return rest.startswith(r) and fits(rest[len(r):], i + 1)
        return any(rest.startswith(r[:m]) and fits(rest[m:], i + 1) for m in range(1, len(r)))

    return any(fits(t, 0) for t in targets)


class Assembler:
    """クライアント(アプリの入力欄)ごとに、確定とその後の BackSpace の流れを見て、組み立てた語を見つける。
    on_word(読み, 語) を呼んで知らせる。"""

    def __init__(self, on_word, clock=time.monotonic, on_pieces=None):
        """on_pieces(覚えた変換の元の形のリスト): 組み立ての部品にした確定で覚えた変換を戻す(engine)。"""
        self.on_word, self.clock, self.on_pieces = on_word, clock, on_pieces
        self.failed = {}  # client → [(読み, 変換した表記, 時刻)]。新しいものを後ろに、MAX_FAILED 個まで
        self.chain = {}   # client → 組み立て中の状態

    def forget(self, client):
        self.failed.pop(client, None)
        self.finish(client)

    def abandoned(self, client, reading, text="", keep_chain=True, undo=()):
        """変換したが確定せずに消した(A の始まり)。組み立ての途中で候補を見て消したとき(かく→各 を消す など)は、
        組み立てを続ける。"""
        ch = self.chain.get(client)
        if keep_chain and ch and self.clock() - ch["t"] <= WINDOW:
            return
        self.finish(client)
        if len(reading) >= MIN_READING:
            now = self.clock()
            keep = [f for f in self.failed.get(client, []) if now - f[2] <= WINDOW and f[0] != reading]
            self.failed[client] = (keep + [(reading, text, now, list(undo))])[-MAX_FAILED:]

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
        if ch and not other_edits and commit.get("kind") == "convert" and segs and bs >= len(text) \
                and bs_first and bs_first < len(text):
            # 組み立ての最後の 1 歩(脂肪→脂)を見て確かめたあと、組み立てた語ごと消した(すぐ たいし で試すため)
            if self.extend(ch, text[:len(text) - bs_first], reading, True):
                ch["undo"] += undo
                self.finish(client)
                return
        if not other_edits and commit.get("kind") == "kana" and text and bs >= len(text) \
                and all("ぁ" <= c <= "ゖ" or c == "ー" for c in text):
            self.abandoned(client, text, text, keep_chain=False)  # かなのまま確定して全部消した(候補に無いので打ち直す)
            return
        if other_edits or commit.get("kind") != "convert" or not text or not segs:
            self.finish(client)
            return
        if bs >= len(text):  # 変換して確定した語を全部消した: A の始まり
            self.abandoned(client, reading, text, keep_chain=False, undo=undo)
            return
        if doc and bs and not doc.endswith(text[:len(text) - bs]):
            self.finish(client)  # 消したはずの形と文章が合わない(マウスで動かしたなど)
            return
        if bs == 0:  # 消さずに続けた: 組み立ての最後の 1 歩か、組み立てとは関係のない確定
            if ch and self.extend(ch, text, reading, False):
                ch["undo"] += undo
            self.finish(client)
            return
        kept = text[:len(text) - bs]
        if ch and self.extend(ch, kept, reading, True):
            ch["undo"] += undo
            ch["t"] = now
            if ch["kind"] == "B" and len(ch["word"]) - len(ch["stem"]) == ch["need"]:
                self.finish(client)
            return
        self.finish(client)
        # A の 1 歩目は、残した部分の読み(確定した語の読みの頭)で元の読みが始まること(胎児→胎 は たいし の頭)。
        # 消した読みと同じ読みを打ち直しただけ(資格→視覚)なら、その読みの語を組み立てているとは限らないので使わない。
        # 消した読みは少し前のものまで覚えておき、合う中でいちばん新しいものを使う(しよう を消す、資格 を消す、視覚→視)
        f = None
        if is_kanji(kept) and reading[:1]:
            for c in reversed(self.failed.get(client, [])):
                if now - c[2] <= WINDOW and c[0].startswith(reading[:1]) and c[0] != reading:
                    f = c
                    break
        if f:
            self.failed.pop(client, None)
            self.chain[client] = {"kind": "A", "reading": f[0], "failed": f[1], "word": kept, "pieces": 1,
                                  "min_len": len(kept), "t": now,
                                  "undo": (f[3] if len(f) > 3 else []) + undo}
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

    def converting(self, client, reading):
        """組み立てた読みをもう一度変換しようとした(出るか試す): 組み立てはそこで終わり。"""
        ch = self.chain.get(client)
        if ch and ch["reading"] == reading:
            self.finish(client)

    def extend(self, ch, piece, reading, trimmed):
        """組み立ての続きなら足して True。"""
        if not is_kanji(piece):
            return False
        if ch["kind"] == "A":
            # 足した部分の読みの長さ(消したものは 1 字以上)が元の読みに収まること
            add_len = len(piece) if trimmed else len(reading)
            if ch["min_len"] + add_len > len(ch["reading"]) or len(ch["word"]) + len(piece) > MAX_WORD:
                return False
            ch["word"] += piece
            ch["pieces"] += 1
            ch["min_len"] += add_len
            return True
        have = sum(len(p) for p, _, _ in ch["pieces"])
        if have + len(piece) > ch["need"]:
            return False
        ch["pieces"].append((piece, reading, trimmed))
        ch["word"] += piece
        return True

    def finish(self, client):
        """組み立てが終わった: 条件に合えば知らせる。"""
        ch = self.chain.pop(client, None)
        if not ch:
            return
        word, reading = ch["word"], ch["reading"]
        if not (2 <= len(word) <= MAX_WORD) or len(reading) < MIN_READING:
            return
        if ch["kind"] == "A":
            if ch["pieces"] < 2 or word == ch["failed"] or len(word) > len(reading):
                return
        else:
            added = "".join(p for p, _, _ in ch["pieces"])
            if len(added) != ch["need"] or added == ch["deleted"]:
                return
            if not suffix_reading_ok(reading, [(r, t) for _, r, t in ch["pieces"]]):
                return
        self.on_word(reading, word)
        if self.on_pieces and ch.get("undo"):
            self.on_pieces(ch["undo"])
