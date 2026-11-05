"""入力の状態とキー処理。

アプリに読み込まれた入力方式 (tip/tip.cpp) から、名前付きパイプでキーが届く。
  TEST  … このキーを Exner IME が受け取るか(状態は変えない)
  KEY   … キーを処理し、「確定する文字」と「入力中の文字」を返す
  STATE … いまの状態を返す(並べ替えの結果が後から届いたとき、入力方式が取りに来る)
変換と並べ替えはワーカー、画面は UI スレッドで行う。
"""
import json
import logging
import os
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from . import local_lm
from .config import DICT_PATH
from .convlog import AFTER_KEYS, AFTER_TIMEOUT, DOC_CHARS, NullLog, app_of, key_name, now_iso, round_probs, window_title
from .romaji import Romaji, to_katakana

log = logging.getLogger(__name__)

VK_BACK, VK_TAB, VK_RETURN, VK_ESCAPE, VK_SPACE = 0x08, 0x09, 0x0D, 0x1B, 0x20
VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN, VK_F6, VK_F7, VK_F9 = 0x25, 0x26, 0x27, 0x28, 0x75, 0x76, 0x78
VK_OEM_3 = 0xC0
VK_DELETE, VK_Z = 0x2E, 0x5A
VK_HANKAKU = {0x19, 0xF3, 0xF4}  # 半角/全角キー(キーボードや状態で届くコードが違う)
SHIFT, CTRL, ALT, WIN, CAPS = 1, 2, 4, 8, 16
OEM_CHARS = {0xBD: "-", 0xBC: ",", 0xBE: ".", 0xBF: "/", 0xDB: "[", 0xDD: "]"}
SHIFT_CHARS = {0xBF: "?", 0x31: "!"}
CONTEXT_CHARS = 200


def escape(s):
    return s.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def unescape(s):
    out, i = [], 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            out.append({"t": "\t", "n": "\n", "r": "\r"}.get(s[i + 1], s[i + 1]))
            i += 2
        else:
            out.append(s[i])
            i += 1
    return "".join(out)

PAGE_SIZE = 9  # 候補ウィンドウの 1 ページの候補の数(数字キーで選ぶ)


class Segment:
    def __init__(self, reading, cands):
        self.reading, self.cands, self.idx = reading, list(cands), 0
        self.mozc = list(cands)  # 変換が出した順(覚えた変換・AI で並べ替える前)。記録用
        self.probs, self.touched, self.base_top, self.ai_moved = None, False, cands[0], False
        self.learned = False  # 選び直して覚えた変換がある

    @property
    def text(self):
        return self.cands[self.idx]


class Engine:
    def __init__(self, converter, settings, on_change, push=lambda client: None, convlog=None):
        """on_change(what): 画面を更新してほしいとき。push(client): 入力方式に状態を取りに来てほしいとき。
        convlog: 変換の記録 (convlog.ConvLog)。"""
        self.converter, self.settings, self.on_change, self.push = converter, settings, on_change, push
        self.convlog = convlog or NullLog()
        self.rec = None        # いま入力中のものの記録
        self.last = None       # 確定したが、確定後の手直しを見るために書き出しを待っている記録
        self.last_test = None  # 最後に TEST で届いたキー (vk, mods, 時刻)。続く KEY を二重に数えない
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(4, thread_name_prefix="exner")
        self.enabled = bool(settings["start_on"])  # 日本語入力か英字か
        self.context, self.client = "", None
        self.cache = OrderedDict()  # (読みのタプル, 文脈, 自動で区切るか) → 変換と AI の結果
        self.prefetch_timer = None
        self.rect = None  # 入力中の文字の画面上の位置 (左, 上, 右, 下)
        try:
            with open(DICT_PATH, encoding="utf-8") as f:
                self.learned = json.load(f)
        except (OSError, ValueError):
            self.learned = {}
        self.reset()

    @property
    def ai_enabled(self):
        return bool(self.settings["ai_enabled"])

    def reset(self):
        self.romaji = Romaji()
        self.segments, self.focus, self.key = None, 0, None
        self.waiting, self.commit_when_ready = False, False
        self.ai_note, self.hold_text, self.pending_commit = "", "", ""

    def composing(self):
        return self.segments is not None or self.waiting or not self.romaji.empty()

    # ---- 入力方式とのやりとり
    def handle(self, client, line):
        """パイプで届いた1行を処理して応答を返す。"""
        parts = line.split("\t")
        cmd = parts[0]
        with self.lock:
            if cmd == "TEST":
                vk, mods = int(parts[1]), int(parts[2])
                self.note_after(vk, mods, "test")
                return "1" if self.wants(vk, mods) else "0"
            if cmd == "KEY":
                vk, mods = int(parts[1]), int(parts[2])
                if client != self.client:  # 別のアプリ・入力欄から来た: 前の入力は打ち切る
                    self.end_input("client")
                    self.reset()
                    self.client, self.context = client, ""
                doc = None
                if not self.composing() and len(parts) > 3 and parts[3]:
                    doc = unescape(parts[3])
                    self.context = doc[-CONTEXT_CHARS:]  # 文書の実際の文章
                eat = self.logged_key(vk, mods, doc)
                return self.state(eat)
            if cmd == "STATE":
                return self.state(True) if client == self.client else "0\t\t"
            if cmd == "RECT":
                if client == self.client:
                    self.rect = tuple(int(v) for v in parts[1:5])
                    self.on_change("view")
                return "OK"
            if cmd in ("FOCUS", "ENDED"):
                if client == self.client:
                    self.end_input(cmd.lower())
                    self.reset()  # 入力中だった文字はアプリにそのまま残る
                    if cmd == "FOCUS":
                        self.context = ""
                    self.on_change("view")
                return "OK"
        return "OK"

    def state(self, eat):
        commit, self.pending_commit = self.pending_commit, ""
        self.on_change("view")
        return f"{1 if eat else 0}\t{escape(commit)}\t{escape(self.display_text())}"

    def display_text(self):
        if self.segments is not None:
            return "".join(s.text for s in self.segments)
        if self.waiting and self.hold_text:  # 文節の区切り直し中は前の表示のまま
            return self.hold_text
        return self.romaji.text()

    def view(self):
        """候補ウィンドウの中身。ひらがなを打っている間は出さない(普通の IME と同じ)。"""
        with self.lock:
            if not self.composing() or self.segments is None:
                return None
            seg = self.segments[self.focus]
            start = seg.idx // PAGE_SIZE * PAGE_SIZE  # 選んでいる候補のあるページを出す
            cands = [(i - start + 1, c, i == seg.idx, seg.ai_moved and i == 0)
                     for i, c in enumerate(seg.cands) if start <= i < start + PAGE_SIZE]
            segs = [(s.text, i == self.focus) for i, s in enumerate(self.segments)] if len(self.segments) > 1 else []
            return {"segs": segs, "cands": cands, "note": self.ai_note, "rect": self.rect,
                    "page": f"{seg.idx + 1}/{len(seg.cands)}"}

    # ---- オン/オフ
    def set_enabled(self, enabled):
        with self.lock:
            if enabled == self.enabled:
                return
            if self.composing():
                self.commit("toggle")
                if self.client:
                    self.push(self.client)
            self.enabled = enabled
        self.on_change("mode")

    # ---- キー
    @staticmethod
    def is_toggle(vk, mods):
        return vk in VK_HANKAKU or (vk == VK_OEM_3 and mods & ALT)  # 半角/全角、英語配列なら Alt+`

    def wants(self, vk, mods):
        """このキーを受け取るか。受け取らないキーはそのままアプリに届く。"""
        if self.is_toggle(vk, mods):
            return True
        if not self.enabled:
            return False
        if self.composing():
            return True  # 入力中のキーはすべてこちらで扱う
        if mods & (CTRL | ALT | WIN):
            return False
        if vk == VK_F9:
            return True
        ch = self.char_of(vk, mods)
        return ch is not None and not ch.isdigit() and not ch.isupper()  # 数字・大文字はそのまま英数で

    def on_key(self, vk, mods):
        if not self.wants(vk, mods):
            return False
        if self.is_toggle(vk, mods):
            self.set_enabled(not self.enabled)
            return True
        if vk == VK_F9:
            self.settings["ai_enabled"] = not self.ai_enabled
            self.on_change("mode")
            return True
        if mods & (CTRL | ALT | WIN):
            return True  # 入力中の Ctrl などは無視する(誤って確定・削除しない)
        if self.waiting and self.segments is None:  # 変換結果待ち
            if vk in (VK_RETURN, VK_TAB):
                self.commit_when_ready = True  # 届いたらそのまま確定(かなで確定しない)
            elif vk == VK_ESCAPE:
                self.waiting, self.key = False, None
            return True
        if self.segments is not None:
            self.on_key_converting(vk, mods)
            return True
        ch = self.char_of(vk, mods)
        if ch is not None:
            if ch.isupper():
                self.romaji.flush()
                self.romaji.kana += ch
            else:
                self.romaji.feed(ch)
            self.schedule_prefetch()
        elif vk == VK_BACK:
            self.romaji.backspace()
            self.schedule_prefetch()
        elif vk == VK_ESCAPE:
            self.reset()
        elif vk == VK_SPACE:
            self.start_conversion([self.romaji.flush()])
        elif vk in (VK_RETURN, VK_TAB):
            self.commit_text(self.romaji.flush(), "kana")
        elif vk == VK_F7:
            kana = self.romaji.flush()
            self.commit_text(to_katakana(kana), "katakana", kana)
        elif vk == VK_F6:
            self.commit_text(self.romaji.flush(), "hiragana")
        return True

    def on_key_converting(self, vk, mods):
        segs, seg = self.segments, self.segments[self.focus]
        shift = bool(mods & SHIFT)
        if vk in (VK_SPACE, VK_DOWN):
            seg.idx, seg.touched = (seg.idx + 1) % len(seg.cands), True
        elif vk == VK_UP:
            seg.idx, seg.touched = (seg.idx - 1) % len(seg.cands), True
        elif 0x31 <= vk <= 0x39 and seg.idx // PAGE_SIZE * PAGE_SIZE + vk - 0x31 < len(seg.cands) and not shift:
            seg.idx, seg.touched = seg.idx // PAGE_SIZE * PAGE_SIZE + vk - 0x31, True
            self.focus = min(self.focus + 1, len(segs) - 1)
        elif vk == VK_LEFT and shift:
            self.resize(-1)
        elif vk == VK_RIGHT and shift:
            self.resize(+1)
        elif vk == VK_LEFT:
            self.focus = max(0, self.focus - 1)
        elif vk == VK_RIGHT:
            self.focus = min(len(segs) - 1, self.focus + 1)
        elif vk in (VK_ESCAPE, VK_BACK):
            kana = "".join(s.reading for s in segs)
            self.reset()
            self.romaji.kana = kana
        elif vk in (VK_F6, VK_F7):
            target = seg.reading if vk == VK_F6 else to_katakana(seg.reading)
            if target not in seg.cands:
                seg.cands.append(target)
            seg.idx, seg.touched = seg.cands.index(target), True
        elif vk in (VK_RETURN, VK_TAB):
            self.commit()
        else:
            ch = self.char_of(vk, mods)
            if ch is not None:
                self.commit()  # 変換中に次の文字を打ったら確定して続ける
                if ch.isupper():
                    self.romaji.kana = ch
                else:
                    self.romaji.feed(ch)
                self.schedule_prefetch()

    @staticmethod
    def char_of(vk, mods):
        shift = bool(mods & SHIFT)
        if shift and vk in SHIFT_CHARS:
            return SHIFT_CHARS[vk]
        if 0x41 <= vk <= 0x5A:
            upper = shift != bool(mods & CAPS)
            return chr(vk) if upper else chr(vk).lower()
        if 0x30 <= vk <= 0x39 and not shift:
            return chr(vk)
        if vk in OEM_CHARS and not shift:
            return OEM_CHARS[vk]
        return None

    # ---- 変換と AI (結果はキャッシュし、先読みと共有する)
    def schedule_prefetch(self):
        if self.prefetch_timer:
            self.prefetch_timer.cancel()
        if self.romaji.pending or len(self.romaji.kana) < 2 or not self.ai_enabled:
            return
        self.prefetch_timer = threading.Timer(0.08, self.ensure, ([self.romaji.kana], self.context))
        self.prefetch_timer.daemon = True
        self.prefetch_timer.start()

    def ensure(self, readings, context, auto=True):
        """auto: 読みを自動で文節に区切る(Space での変換)。False なら readings の区切りのまま。"""
        # 日付や時刻の候補が古くならないように、分が変わったら作り直す
        key = (tuple(readings), context, auto, int(time.time() // 60))
        with self.lock:
            entry = self.cache.get(key)
            if entry is None:
                entry = {"cands": None, "ai": None, "ai_on": self.ai_enabled}
                self.cache[key] = entry
                while len(self.cache) > 300:
                    self.cache.popitem(last=False)
                self.pool.submit(self.fetch_job, key, entry, readings, context, auto)
            elif self.ai_enabled and not entry["ai_on"] and entry["cands"]:
                entry["ai_on"] = True
                self.pool.submit(self.ai_job, key, entry, context)
        return key, entry

    def fetch_job(self, key, entry, readings, context, auto):
        t = time.perf_counter()
        try:
            entry["cands"] = self.converter.convert(readings, auto)
        except Exception:
            log.exception("conversion failed")
            joined = "".join(readings)
            entry["cands"] = [(joined, [joined, to_katakana(joined)])]
        entry["conv_ms"] = round((time.perf_counter() - t) * 1000, 1)
        self.on_result(key)
        if entry["ai_on"]:
            self.ai_job(key, entry, context)

    def ai_job(self, key, entry, context):
        if local_lm.loading():  # 起動直後: 読み込みが終わってから、次に同じ変換をしたときに並べ替える
            entry["ai_on"] = False
            return
        t = time.perf_counter()
        try:
            entry["ai"] = local_lm.rerank(context, entry["cands"])
        except Exception:
            log.exception("rerank failed")
        entry["ai_ms"] = round((time.perf_counter() - t) * 1000, 1)
        self.on_result(key)

    def start_conversion(self, readings, auto=True):
        if not "".join(readings):
            return
        key, entry = self.ensure(readings, self.context, auto)
        self.key = key
        if self.rec is not None:
            self.rec["convs"].append({"in": list(readings), "auto": auto, "ready": bool(entry["cands"]),
                                      "at_ms": self.rec_ms()})
        if entry["cands"]:
            self.apply(entry)
        else:
            self.waiting = True

    def on_result(self, key):
        with self.lock:
            if key != self.key:
                return
            before = (self.display_text(), self.pending_commit)
            self.apply(self.cache[key])
            if self.commit_when_ready:
                self.commit()
            changed = (self.display_text(), self.pending_commit) != before
            client = self.client
        self.on_change("view")
        if changed and client:
            self.push(client)  # 入力中の文字が変わった: 入力方式に取りに来てもらう

    def apply(self, entry):
        """結果を今の変換に反映する。選び直した文節はそのまま残す。"""
        if self.segments is None or [s.reading for s in self.segments] != [r for r, _ in entry["cands"]]:
            self.segments = [Segment(r, c) for r, c in entry["cands"]]
            self.focus = min(self.focus, len(self.segments) - 1)
            if self.rec is not None and self.rec["convs"] and "out" not in self.rec["convs"][-1]:
                self.rec["convs"][-1]["out"] = [r for r, _ in entry["cands"]]
            for seg in self.segments:
                self.apply_learning(seg)
        self.waiting = False
        self.ai_note = ""
        if not self.ai_enabled:
            return
        if entry["ai"]:
            for seg, p in zip(self.segments, entry["ai"]):
                if p and seg.probs is None:
                    self.apply_ai(seg, p)
            if any(s.ai_moved for s in self.segments):
                self.ai_note = "文脈で並べ替えました"

    def apply_learning(self, seg):
        counts = self.learned.get(seg.reading)
        if counts:
            best = next(reversed(counts))  # 最後に選んだもの(選ぶたびに辞書の末尾へ移す)
            if best in seg.cands:
                seg.learned = True
                seg.cands.remove(best)
                seg.cands.insert(0, best)
        seg.base_top = seg.cands[0]

    @staticmethod
    def apply_ai(seg, p):
        current, base = seg.text, seg.base_top
        seg.cands.sort(key=lambda c: -p.get(c, 0))
        seg.probs = p
        if seg.learned:  # 覚えた変換はいつも先頭に残す
            seg.cands.remove(base)
            seg.cands.insert(0, base)
        seg.ai_moved = seg.cands[0] != base
        seg.idx = seg.cands.index(current) if seg.touched else 0

    def resize(self, delta):
        """注目中の文節を1文字縮める(-1)/伸ばす(+1)。"""
        readings = [s.reading for s in self.segments]
        f = self.focus
        if delta < 0 and len(readings[f]) > 1:
            moved = readings[f][-1]
            readings[f] = readings[f][:-1]
            if f + 1 < len(readings):
                readings[f + 1] = moved + readings[f + 1]
            else:
                readings.append(moved)
        elif delta > 0 and f + 1 < len(readings):
            readings[f] += readings[f + 1][0]
            readings[f + 1] = readings[f + 1][1:]
            if not readings[f + 1]:
                del readings[f + 1]
        else:
            return
        self.hold_text = self.display_text()
        self.segments = None
        self.focus = f
        self.start_conversion(readings, auto=False)

    # ---- 確定
    def commit(self, kind=None):
        if self.segments is None:
            self.commit_text(self.romaji.flush(), kind or "kana")
            return
        learned = False
        for s in self.segments:
            # 自分で選び直したものを覚える。覚えた語がある読みでは、先頭に戻して選んだときも覚え直す
            if s.touched and (s.idx != 0 or s.reading in self.learned):
                counts = self.learned.setdefault(s.reading, {})
                counts[s.text] = counts.pop(s.text, 0) + 1
                learned = True
        if learned:
            self.pool.submit(self.save_learned)
        self.commit_text("".join(s.text for s in self.segments), kind or "convert")

    def commit_text(self, text, kind="kana", reading=None):
        self.log_commit(text, kind, reading)
        self.reset()
        self.pending_commit = text
        if text:
            self.context = (self.context + text)[-CONTEXT_CHARS:]

    def save_learned(self):
        with self.lock:
            data = json.dumps(self.learned, ensure_ascii=False, indent=1)
        try:
            os.makedirs(os.path.dirname(DICT_PATH), exist_ok=True)
            with open(DICT_PATH, "w", encoding="utf-8") as f:
                f.write(data)
        except OSError:
            log.exception("could not save learned words")

    def clear_learned(self):
        with self.lock:
            self.learned = {}
        self.save_learned()

    # ---- 変換の記録 (convlog.py)
    def rec_ms(self):
        return round((time.monotonic() - self.rec["_t0"]) * 1000)

    def new_rec(self, doc):
        return {"kind": None, "id": self.convlog.next_id(), "t0": now_iso(), "_t0": time.monotonic(),
                "client": self.client, "app": app_of(self.client), "title": window_title(),
                "ctx": self.context, "ctx_src": "doc" if doc is not None else "own", "ai": self.ai_enabled,
                "keys": [], "convs": []}

    def logged_key(self, vk, mods, doc):
        """on_key を呼び、打ったキーと、入力の始まり・終わりを記録する。"""
        name = key_name(vk, mods, self.char_of(vk, mods))
        starts = (self.enabled and not self.composing() and self.wants(vk, mods) and not self.is_toggle(vk, mods)
                  and vk != VK_F9 and not mods & (CTRL | ALT | WIN))
        if starts:
            self.flush_last(doc, "next", name)
            self.rec = self.new_rec(doc)
        else:
            self.note_after(vk, mods, "key")
        if self.rec is not None:
            self.rec["keys"].append(name)
        waiting = "".join(self.key[0]) if self.waiting and self.segments is None and self.key else ""
        before = (self.romaji.text() or waiting, self.segments)  # Esc などで消える前の入力
        eat = self.on_key(vk, mods)
        if self.rec is None and self.composing():  # 変換中に次の文字を打って確定し、そのまま次を打ち始めた
            self.flush_last(None, "chain")
            self.rec = self.new_rec(None)
            self.rec["keys"].append(name)
        elif self.rec is not None and not self.composing():
            self.abandon("esc" if vk == VK_ESCAPE else "empty", *before)
        return eat

    def seg_info(self, s):
        return {"r": s.reading, "text": s.text, "rank": s.idx, "cands": s.cands, "mozc": s.mozc,
                "ai": round_probs(s.probs), "ai_moved": s.ai_moved, "learned": s.learned, "touched": s.touched}

    def log_commit(self, text, kind, reading):
        rec, self.rec = self.rec, None
        if not text:
            return
        if rec is None:
            rec = self.new_rec(None)
        rec.update(kind=kind, t=now_iso(), dur_ms=round((time.monotonic() - rec["_t0"]) * 1000), commit=text)
        if self.segments is not None:
            rec["reading"] = "".join(s.reading for s in self.segments)
            rec["segs"] = [self.seg_info(s) for s in self.segments]
            entry = self.cache.get(self.key) or {}
            rec["conv_ms"], rec["ai_ms"] = entry.get("conv_ms"), entry.get("ai_ms")
            rec["ai_ready"] = entry.get("ai") is not None
        else:
            rec["reading"] = reading or text
        self.flush_last(None, "next")
        rec["after"] = {"keys": [], "bs": 0, "del": 0, "undo": 0, "_t": time.monotonic()}
        self.last = rec

    def abandon(self, reason, text=None, segments=None):
        """確定せずに終わった入力を記録する。text, segments: 消える前の入力(省けば今のもの)。"""
        rec, self.rec = self.rec, None
        if rec is None:
            return
        if text is None:
            text, segments = self.romaji.text(), self.segments
        rec.update(kind="abandon", reason=reason, t=now_iso(), dur_ms=round((time.monotonic() - rec["_t0"]) * 1000))
        if segments is not None:
            rec["reading"] = "".join(s.reading for s in segments)
            rec["segs"] = [self.seg_info(s) for s in segments]
        else:
            rec["reading"] = text
        self.write_rec(rec)

    def end_input(self, reason):
        """入力欄が変わった・入力が終わった。"""
        if self.composing():
            self.abandon(reason)
        self.rec = None
        self.flush_last(None, reason)

    def note_after(self, vk, mods, src):
        """確定後に押したキーを数える (Backspace や Ctrl+Z は変換ミスの手がかり)。"""
        last = self.last
        if last is None:
            return
        now = time.monotonic()
        if now - last["after"]["_t"] > AFTER_TIMEOUT:
            self.flush_last(None, "timeout")
            return
        if src == "key" and self.last_test and self.last_test[:2] == (vk, mods) and now - self.last_test[2] < 1:
            self.last_test = None  # TEST で数えたキー
            return
        self.last_test = (vk, mods, now) if src == "test" else None
        a = last["after"]
        if len(a["keys"]) < AFTER_KEYS:
            a["keys"].append(key_name(vk, mods, self.char_of(vk, mods)))
        if vk == VK_BACK:
            a["bs"] += 1
        elif vk == VK_DELETE:
            a["del"] += 1
        elif vk == VK_Z and mods & CTRL:
            a["undo"] += 1

    def flush_last(self, doc, end, start_key=None):
        """確定後を待っていた記録を書き出す。doc: 次に打ち始めたときのカーソルの前の文章。"""
        last, self.last = self.last, None
        if last is None:
            return
        a = last["after"]
        if start_key and self.last_test and a["keys"] and a["keys"][-1] == start_key:
            a["keys"].pop()  # 打ち始めのキーは TEST で先に数えている
        self.last_test = None
        a["sec"] = round(time.monotonic() - a.pop("_t"), 1)
        a["end"] = end
        if doc is not None:
            a["doc"] = doc[-DOC_CHARS:]
            a["kept"] = doc.endswith(last["commit"])         # 確定した文字がカーソルの直前にそのまま残っている
            a["found"] = last["commit"] in doc[-DOC_CHARS:]  # どこかに残っている
        self.write_rec(last)

    def write_rec(self, rec):
        self.convlog.write({k: v for k, v in rec.items() if not k.startswith("_")})

    def shutdown(self):
        with self.lock:
            self.end_input("quit")
        self.convlog.flush()
