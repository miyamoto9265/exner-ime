"""入力の状態とキー処理。

キー処理はフックのスレッドで短く済ませ、AI の通信はワーカー、画面は UI スレッドで行う。
未確定の文字はアプリに仮に打っておき、変わった部分だけ BackSpace で消して打ち直す。
"""
import json
import logging
import os
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from . import ai, win32
from .config import DICT_PATH
from .romaji import Romaji, to_katakana
from .win32 import (VK_BACK, VK_CONTROL, VK_DOWN, VK_ESCAPE, VK_F6, VK_F7, VK_F9, VK_HANKAKU, VK_LEFT, VK_LWIN,
                    VK_MENU, VK_RETURN, VK_RIGHT, VK_RWIN, VK_SHIFT, VK_SPACE, VK_TAB, VK_UP, CURSOR_KEYS, key_down)

log = logging.getLogger(__name__)

OEM_CHARS = {0xBD: "-", 0xBC: ",", 0xBE: ".", 0xBF: "/", 0xDB: "[", 0xDD: "]"}
SHIFT_CHARS = {0xBF: "?", 0x31: "!"}
CONTEXT_CHARS = 200


class Segment:
    def __init__(self, reading, cands):
        self.reading, self.cands, self.idx = reading, list(cands), 0
        self.probs, self.touched, self.base_top, self.ai_moved = None, False, cands[0], False

    @property
    def text(self):
        return self.cands[self.idx]


class Engine:
    def __init__(self, converter, settings, on_change):
        self.converter, self.settings, self.on_change = converter, settings, on_change
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(4, thread_name_prefix="sakiyomi")
        self.enabled = False
        self.context, self.last_hwnd = "", None
        self.cache = OrderedDict()  # (読みのタプル, 文脈) → 変換と AI の結果
        self.prefetch_timer = None
        self.shown = ""  # アプリに仮に打ってある未確定の文字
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
        self.ai_note, self.hold_text = "", ""

    def composing(self):
        return self.segments is not None or self.waiting or not self.romaji.empty()

    # ---- オン/オフ
    def set_enabled(self, enabled):
        with self.lock:
            if enabled == self.enabled:
                return
            if self.composing():
                self.commit()
            self.enabled = enabled
            self.reset()
        if not enabled:  # オフにしたら Windows の IME に戻す
            self.pool.submit(win32.windows_ime, win32.user32.GetForegroundWindow(), True)
        self.on_change("mode")

    def guard_windows_ime(self):
        """オンの間、手前のウィンドウの Windows IME をオフに保つ(オンだと送った文字が化ける)。"""
        while True:
            if self.enabled and not win32.foreground_is_own_process():
                try:
                    hwnd = win32.user32.GetForegroundWindow()
                    if win32.windows_ime(hwnd):
                        win32.windows_ime(hwnd, False)
                except Exception:
                    log.exception("IME guard failed")
            time.sleep(0.25)

    # ---- 仮表示
    def display_text(self):
        if not self.enabled:
            return ""
        if self.segments is not None:
            return "".join(s.text for s in self.segments)
        if self.waiting and self.hold_text:  # 文節の区切り直し中は前の表示のまま
            return self.hold_text
        return self.romaji.text()

    def sync(self):
        """アプリ内の未確定の文字を display_text() に合わせる。変わった部分だけ消して打ち直す。"""
        target, shown = self.display_text(), self.shown
        p = 0
        while p < min(len(shown), len(target)) and shown[p] == target[p]:
            p += 1
        if p < len(shown) or p < len(target):
            win32.send_text(target[p:], backspaces=len(shown) - p)
            self.shown = target

    def refresh(self):
        with self.lock:
            self.sync()
        self.on_change("view")

    def view(self):
        """候補ウィンドウの中身。ひらがなを打っている間は出さない(普通の IME と同じ)。"""
        with self.lock:
            if not self.enabled or not self.composing():
                return None
            if self.segments is None:
                return {"typing": True} if not self.waiting else {"segs": [], "cands": [], "note": ""}
            seg = self.segments[self.focus]
            cands = [(i + 1, c, i == seg.idx, seg.ai_moved and i == 0) for i, c in enumerate(seg.cands[:9])]
            segs = [(s.text, i == self.focus) for i, s in enumerate(self.segments)] if len(self.segments) > 1 else []
            return {"segs": segs, "cands": cands, "note": self.ai_note,
                    "page": f"{seg.idx + 1}/{len(seg.cands)}"}

    # ---- キー入力 (戻り値 True = アプリに渡さない)
    def on_key(self, vk):
        ctrl, shift, alt = key_down(VK_CONTROL), key_down(VK_SHIFT), key_down(VK_MENU)
        win = key_down(VK_LWIN) or key_down(VK_RWIN)
        if win32.foreground_is_own_process():  # 設定画面などでは素通し
            return False
        if (ctrl and shift and vk == VK_SPACE) or (vk in VK_HANKAKU and self.settings["hankaku_toggle"]
                                                     and not (ctrl or alt or win)):
            self.set_enabled(not self.enabled)
            return True
        if not self.enabled:
            return False
        if vk == VK_F9:
            self.settings["ai_enabled"] = not self.ai_enabled
            self.on_change("mode")
            self.refresh()
            return True
        hwnd = win32.user32.GetForegroundWindow()
        if hwnd != self.last_hwnd:
            with self.lock:
                # 別のウィンドウに移った: 仮表示の文字は前のウィンドウにそのまま残し、確定扱いにする
                self.shown = ""
                self.reset()
            self.context, self.last_hwnd = "", hwnd
            self.on_change("view")
        with self.lock:
            composing = self.composing()
            if ctrl or alt or win:
                if composing:
                    self.commit()
                self.context = ""  # 貼り付けなどで文章が変わるかもしれない
                return False
            if self.waiting and self.segments is None:  # 変換結果待ち
                if vk in (VK_RETURN, VK_TAB):
                    self.commit_when_ready = True  # 届いたらそのまま確定(かなで確定しない)
                elif vk == VK_ESCAPE:
                    self.waiting, self.key = False, None
                self.refresh()
                return True
            if self.segments is not None:
                return self.on_key_converting(vk, shift)
            ch = self.char_of(vk, shift)
            if ch is not None and (composing or not (ch.isdigit() or ch.isupper())):
                if ch.isupper():
                    self.romaji.flush()
                    self.romaji.kana += ch
                else:
                    self.romaji.feed(ch)
                self.schedule_prefetch()
                self.refresh()
                return True
            if not composing:
                # 文脈を実際の文章に合わせる
                if vk == VK_BACK:
                    self.context = self.context[:-1]
                elif vk == VK_RETURN:
                    self.context += "\n"
                elif vk in CURSOR_KEYS:
                    self.context = ""
                return False
            if vk == VK_BACK:
                self.romaji.backspace()
                self.schedule_prefetch()
            elif vk == VK_ESCAPE:
                self.reset()
            elif vk == VK_SPACE:
                self.start_conversion([self.romaji.flush()])
            elif vk in (VK_RETURN, VK_TAB):
                self.commit_text(self.romaji.flush())
            elif vk == VK_F7:
                self.commit_text(to_katakana(self.romaji.flush()))
            elif vk == VK_F6:
                self.commit_text(self.romaji.flush())
            else:
                return True
            self.refresh()
            return True

    def on_key_converting(self, vk, shift):
        segs, seg = self.segments, self.segments[self.focus]
        if vk in (VK_SPACE, VK_DOWN):
            seg.idx, seg.touched = (seg.idx + 1) % len(seg.cands), True
        elif vk == VK_UP:
            seg.idx, seg.touched = (seg.idx - 1) % len(seg.cands), True
        elif 0x31 <= vk <= 0x39 and vk - 0x31 < len(seg.cands):
            seg.idx, seg.touched = vk - 0x31, True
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
            ch = self.char_of(vk, shift)
            if ch is None:
                return True
            self.commit()  # 変換中に次の文字を打ったら確定して続ける
            self.romaji.feed(ch)
            self.schedule_prefetch()
        self.refresh()
        return True

    @staticmethod
    def char_of(vk, shift):
        if shift and vk in SHIFT_CHARS:
            return SHIFT_CHARS[vk]
        if 0x41 <= vk <= 0x5A:
            return chr(vk) if shift else chr(vk).lower()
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
        key = (tuple(readings), context, auto)
        with self.lock:
            entry = self.cache.get(key)
            if entry is None:
                entry = {"cands": None, "ai": None, "ai_error": None, "ai_on": self.ai_enabled}
                self.cache[key] = entry
                while len(self.cache) > 300:
                    self.cache.popitem(last=False)
                self.pool.submit(self.fetch_job, key, entry, readings, context, auto)
            elif self.ai_enabled and not entry["ai_on"] and entry["cands"]:
                entry["ai_on"] = True
                self.pool.submit(self.ai_job, key, entry, context)
        return key, entry

    def fetch_job(self, key, entry, readings, context, auto):
        try:
            entry["cands"] = self.converter.convert(readings, auto)
        except Exception:
            log.exception("conversion failed")
            joined = "".join(readings)
            entry["cands"] = [(joined, [joined, to_katakana(joined)])]
        self.on_result(key)
        if entry["ai_on"]:
            self.ai_job(key, entry, context)

    def ai_job(self, key, entry, context):
        try:
            entry["ai"] = ai.rerank(context, entry["cands"])
        except Exception as e:
            entry["ai_error"] = "AI に接続できません" if isinstance(e, OSError) else "AI を使えません"
            log.warning("rerank failed: %s", e)
        self.on_result(key)

    def start_conversion(self, readings, auto=True):
        if not "".join(readings):
            return
        key, entry = self.ensure(readings, self.context, auto)
        self.key = key
        if entry["cands"]:
            self.apply(entry)
        else:
            self.waiting = True

    def on_result(self, key):
        with self.lock:
            if key != self.key:
                return
            self.apply(self.cache[key])
            if self.commit_when_ready:
                self.commit()
        self.refresh()

    def apply(self, entry):
        """結果を今の変換に反映する。選び直した文節はそのまま残す。"""
        if self.segments is None or [s.reading for s in self.segments] != [r for r, _ in entry["cands"]]:
            self.segments = [Segment(r, c) for r, c in entry["cands"]]
            self.focus = min(self.focus, len(self.segments) - 1)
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
        elif entry["ai_error"]:
            self.ai_note = entry["ai_error"]

    def apply_learning(self, seg):
        counts = self.learned.get(seg.reading)
        if counts:
            best = max(counts, key=counts.get)
            if best in seg.cands and seg.cands[0] != best:
                seg.cands.remove(best)
                seg.cands.insert(0, best)
        seg.base_top = seg.cands[0]

    @staticmethod
    def apply_ai(seg, p):
        current, base = seg.text, seg.base_top
        seg.cands.sort(key=lambda c: -p.get(c, 0))
        seg.probs = p
        top = seg.cands[0]
        # 自信がないときは元の1位を残す(例: 「電話があって」を「会って」にしてしまう)
        if top != base and (p.get(top, 0) < ai.MIN_PROB or p.get(top, 0) - p.get(base, 0) < ai.MIN_MARGIN):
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
    def commit(self):
        if self.segments is None:
            self.commit_text(self.romaji.flush())
            return
        learned = False
        for s in self.segments:
            if s.touched and s.idx != 0:  # 自分で選び直したものを覚える
                counts = self.learned.setdefault(s.reading, {})
                counts[s.text] = counts.get(s.text, 0) + 1
                learned = True
        if learned:
            self.pool.submit(self.save_learned)
        self.commit_text("".join(s.text for s in self.segments))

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

    def commit_text(self, text):
        """仮表示を text に合わせ、そのまま確定する(打ち直しはしない)。"""
        self.reset()
        self.hold_text, self.waiting = text, True  # display_text() を text にするため
        self.sync()
        self.reset()
        self.shown = ""
        if text:
            self.context = (self.context + text)[-CONTEXT_CHARS:]
