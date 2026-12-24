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
import sys
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from . import exner_lm, local_lm, splits, symbols, typo, userwords
if sys.platform == "win32":
    from . import win32
else:
    win32 = None
from .config import DICT_PATH, TYPO_PATH, USER_WORDS_PATH
from .converter import FUNCTION_WORDS, is_kana, same_word
from .romaji import Romaji, to_full, to_half, to_hiragana, to_katakana
from .userwords import TOP_AT, Assembler, UserWords, is_kanji

log = logging.getLogger(__name__)

VK_BACK, VK_TAB, VK_RETURN, VK_ESCAPE, VK_SPACE = 0x08, 0x09, 0x0D, 0x1B, 0x20
VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN, VK_F6, VK_F7, VK_F9 = 0x25, 0x26, 0x27, 0x28, 0x75, 0x76, 0x78
VK_F8, VK_F10 = 0x77, 0x79
# 入力中・変換中の F6〜F10(普通の IME と同じ): ひらがな / 全角カタカナ / 半角カタカナ / 全角英数 / 半角英数。
# 値は確定の記録の kind
FKEYS = {VK_F6: "kana", VK_F7: "katakana", VK_F8: "halfkana", VK_F9: "fullalnum", VK_F10: "alnum"}


def fkey_forms(vk, reading, raw):
    """F6〜F10 で出す形の並び。F9・F10 は押すたびに 打ったまま → 小文字 → 大文字 → 先頭だけ大文字 と替わる。"""
    if vk == VK_F6:
        forms = [to_hiragana(reading)]
    elif vk == VK_F7:
        forms = [to_katakana(to_hiragana(reading))]
    elif vk == VK_F8:
        forms = [to_half(reading)]
    else:
        forms = [raw, raw.lower(), raw.upper(), raw.capitalize()]
        if vk == VK_F9:
            forms = [to_full(f) for f in forms]
    return list(dict.fromkeys(forms))
VK_OEM_3 = 0xC0
VK_SHIFTS = {0x10, 0xA0, 0xA1}  # Shift(左右を分けて届くこともある)
VK_HANKAKU = {0x19, 0xF3, 0xF4}  # 半角/全角キー(キーボードや状態で届くコードが違う)
SHIFT, CTRL, ALT, WIN, CAPS = 1, 2, 4, 8, 16
CONTEXT_CHARS = 200

_US_KEY_MAP = {
    (0x30, True): ")", (0x31, True): "!", (0x32, True): "@", (0x33, True): "#", (0x34, True): "$",
    (0x35, True): "%", (0x36, True): "^", (0x37, True): "&", (0x38, True): "*", (0x39, True): "(",
    (0xBA, False): ";", (0xBA, True): ":", (0xBB, False): "=", (0xBB, True): "+",
    (0xBC, False): ",", (0xBC, True): "<", (0xBD, False): "-", (0xBD, True): "_",
    (0xBE, False): ".", (0xBE, True): ">", (0xBF, False): "/", (0xBF, True): "?",
    (0xC0, False): "`", (0xC0, True): "~", (0xDB, False): "[", (0xDB, True): "{",
    (0xDC, False): "\\", (0xDC, True): "|", (0xDD, False): "]", (0xDD, True): "}",
    (0xDE, False): "'", (0xDE, True): '"', (0xE2, False): "\\", (0xE2, True): "_",
}


def key_char(vk, shift):
    """記号のキーの文字。キーボードの配列(JIS・US)で違うので、前面のアプリの配列で決める(テストでは差し替える)。"""
    if win32 is not None:
        return win32.key_char(vk, shift)
    return _US_KEY_MAP.get((vk, shift))


def is_symbol_key(vk):
    return 0xBA <= vk <= 0xC0 or 0xDB <= vk <= 0xDF or vk == 0xE2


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

LEARN_MIN_READING = 2  # これより短い読みは覚えない
LEARN_MIN_PICKS = 2    # 同じ候補をこの回数選んだら、次から先頭に出す(1 回だけの選び直しでは動かさない)
PINNED_KANA_PROB = 0.8   # AI がかなをこの確率以上で 1 位にしたとき、別品詞の覚えた漢字では先頭を上書きしない
PINNED_KANA_RATIO = 4.0  # かつ覚えた漢字の確率のこの倍率以上のときだけ抑える
PINNED_FORCE_PICKS = 2   # 2 位に控えた漢字をあえて選び直した純増回数がここに達したら、本人の表記方針として先頭を解禁する
USER_HOLD_PROB = 0.5     # 文脈があるとき、AI が別の一般語をこの確率以上・登録語の USER_HOLD_RATIO 倍以上で
USER_HOLD_RATIO = 1.5    # 推す場面(「大使が帰国した」「友人の村田健」など)では AI の順を尊重する

READY_BS, READY_COMMIT = 0.25, 0.5  # 組み立てた語が仕上がったとみて登録するまでの、手が止まった時間(秒)。後ろを消したあと / 確定のあと
BS_PAUSE = 0.4  # 確定のあとの BackSpace の間がこれ以上あいたら、そこで手を止めたとみなす(秒)

PAGE_SIZE = 9  # 候補ウィンドウの 1 ページの候補の数(数字キーで選ぶ)

LIVE_MIN_KANA = 2  # ライブ変換: これより短い読みはかなのまま見せる
# ライブ変換: 最後の文節(打っている最中の語)は、次の文節に進むか、最後のキーからこれだけ手が止まるまで
# かなで見せる(秒)。打ちかけの語を変換すると 変→変化→変換 と先走って変わる(同時翻訳の mask-k と同じ考え方)
LIVE_SETTLE = 0.3
# ライブ変換: 先頭の文節の変換がこの回数続けて同じで、その後ろに文節が 2 つ以上あれば、先頭を自動で確定する
# (長い入力で変換が遅くなるのを防ぐ。azooKey は 6〜16 回、既定 13 回。こちらは結果が届いた回で数える)
LIVE_HEAD_STABLE = 6

TYPO_NOTE, TYPED_NOTE = "打ち間違いを直した", "打ったまま"  # 打ち間違いを直した文節の候補の説明
TYPO_SAVE_EVERY = 200  # 打鍵の数はこれだけ数えるごとに保存する(打ち間違いを覚えたときはすぐ保存する)


class Segment:
    """1 つの文節。main は変換の候補(Mozc とモデルの順)、extras は差し込む記号・絵文字など(symbols.Extras)。
    cands は画面に出す並び(main に extras を差し込み、覚えた変換を先頭にしたもの)。"""

    def __init__(self, reading, cands, now=None):
        self.reading, self.main, self.idx = reading, list(cands), 0
        self.extras = symbols.extras(reading, now)
        self.pinned = None  # 覚えた変換(原則として先頭。別品詞のかなに AI が確信を持つ文脈では 2 番目)
        self.user = None    # 登録した語 (候補, 回数, 登録の読み, 登録の語, 説明)。回数が TOP_AT 未満なら 2 番目、以上なら先頭
        self.cands = self.extras.arrange(self.main)
        self.probs, self.touched, self.base_top, self.ai_moved = None, False, self.cands[0], False
        self.initial_top = self.cands[0]  # 人が候補を動かす前の 1 位(変換中の組み立て判定用)
        self.learned = False  # 選び直して覚えた変換がある
        self.forced = False   # AI のかな確信文脈でも繰り返し選び直されたので先頭に出す
        self.typed = None     # 打ち間違いを直した文節: 打ったままの読み(候補に入れて選べるようにする)
        self.held_back = False  # AI のかな確信により、覚えた漢字をこの変換で 2 番目に控えた
        self.ai_saw_user = False  # AI が登録した語も網に入れて採点したか(Exner LM のとき。GPT-2 の並べ替えは見ていない)
        self.has_context = False  # 前文脈または複数文節の文入力か(単語単体の変換では登録語を優先する)

    @property
    def text(self):
        return self.cands[self.idx]

    def note(self, cand):
        """候補の説明(記号の名前、[全]・[半]、自動登録など)。見れば分かる「ひらがな」「カタカナ」「絵文字」は出さない。"""
        note = self.extras.notes.get(cand, "")
        if note == "絵文字":
            note = ""
        if not note and self.user and cand == self.user[0]:
            note = self.user[4]  # 自動登録・手動登録
        if not note and self.typed is not None:
            note = TYPED_NOTE if cand == self.typed else TYPO_NOTE if cand == self.cands[0] else ""
        return note

    def pinned_fits(self):
        """覚えた変換をここで先頭に出してよいか。AI が文脈から高い確信でひらがな(副詞・助動詞・形式名詞など)を
        1 位にしたときは、別品詞の漢字(どう→同、しよう→使用・仕様、こと→事 など)で先頭を上書きせず 2 番目に置く。
        ただし同じ語の表記違い(おいしい→美味しい、きれい→綺麗 など)や、2 番目に控えた状態からさらに繰り返し
        選び直された漢字(為・等 などの本人の表記方針)は先頭に出す。"""
        if self.pinned is None or self.forced or self.probs is None or not self.main:
            return True
        top = self.main[0]
        if top == self.pinned or not is_kana(top) or not any(is_kanji(ch) for ch in self.pinned):
            return True
        p_top = self.probs.get(top, 0.0)
        if p_top < PINNED_KANA_PROB or p_top < PINNED_KANA_RATIO * self.probs.get(self.pinned, 0.0):
            return True
        return same_word(self.reading, top, self.pinned)

    def user_fits(self):
        """登録した語をここで前に出してよいか。変換の 1 位(AI があれば AI の 1 位、無ければ辞書の 1 位)が、
        この区間に漢字を当てているときだけ前に出す。1 位がかなのまま(「しようか」を動詞の「しよう+か」と
        読んだ)なら、「視葉か」は前に出さない。"""
        cand, _, key = self.user[:3]
        top = next((c for c in self.main if c != cand), "")
        rest = self.reading[len(key):]
        core = top[:len(top) - len(rest)] if rest and top.endswith(rest) else top
        return any(is_kanji(ch) for ch in core)

    def user_ai_holds_back(self):
        """Exner LM が文脈から別の候補に高い確信を持っているか。単語単体の変換(前文脈なし・1 文節・助詞なし)では
        文脈の手がかりが無いので抑えない。"""
        cand, _, key = self.user[:3]
        has_ctx = self.has_context or len(self.reading) > len(key)
        if not has_ctx or not self.probs:
            return False
        other = next((c for c in self.main if c != cand), None)
        if other is None:
            return False
        p_other = self.probs.get(other, 0.0)
        return p_other >= USER_HOLD_PROB and p_other >= USER_HOLD_RATIO * self.probs.get(cand, 0.0)

    def layout(self):
        fit = self.pinned_fits()
        out = self.extras.arrange(self.main, self.pinned if fit else None)
        self.held_back = not fit and self.pinned in out
        if self.held_back:
            out.remove(self.pinned)
            out.insert(1 if len(out) > 1 else 0, self.pinned)
        if self.user and self.user[0] in out:
            cand, n = self.user[:2]
            if self.probs is not None and self.ai_saw_user:
                if cand not in self.probs or not self.user_fits():
                    out.remove(cand)
                    out.append(cand)
                elif not self.user_ai_holds_back():
                    ai_top = self.main[0] == cand
                    out.remove(cand)
                    top = (n >= TOP_AT or ai_top) and (self.pinned is None or self.pinned == cand)
                    out.insert(0 if top or not out else 1, cand)
            elif not self.user_fits():
                out.remove(cand)
                out.append(cand)  # 選べるように後ろに残す
            else:
                out.remove(cand)
                top = n >= TOP_AT and (self.pinned is None or self.pinned == cand)
                out.insert(0 if top or not out else 1, cand)
        self.cands = out


class Engine:
    def __init__(self, converter, settings, on_change, push=lambda client: None, on_word=lambda reading, word: None):
        """on_change(what): 画面を更新してほしいとき。push(client): 入力方式に状態を取りに来てほしいとき。
        on_word(読み, 語): 自動ユーザー辞書登録で新しい語を覚えたとき(画面に知らせを出す)。"""
        self.converter, self.settings, self.on_change, self.push = converter, settings, on_change, push
        self.on_word = on_word
        # trace: いまの 1 回の入力(打ち始めから確定・取り消しまで)の状態。自動ユーザー辞書登録の組み立ての
        # 判定に使う。メモリの中だけで、ファイルには書かない
        self.trace, self.last_commit = None, {}
        self.last_test = None  # 最後に TEST で数えたキー (client, vk, mods, 時刻)。続く KEY で二重に数えない
        self.after = {}  # client → 確定のあとに押した BackSpace・Delete・Ctrl+Z の数(組み立ての判定用)
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(4, thread_name_prefix="exner")
        # 学習の保存は 4 本のワーカーで並ぶので、写しを取るところから書き終えるまでを 1 本ずつにする。
        # (古い写しが新しい写しの後に書かれて、選んだ回数が 1 つ戻ることがあった)
        self.save_lock = threading.Lock()
        self.enabled = bool(settings["start_on"])  # 日本語入力か英字か
        self.context, self.client = "", None
        self.cache = OrderedDict()  # (読みのタプル, 文脈, 自動で区切るか) → 変換と AI の結果
        self.prefetch_timer = None
        self.ready_timer = None  # 組み立てた語を、次の入力を待たずに登録するための待ち
        self.rect = None  # 入力中の文字の画面上の位置 (左, 上, 右, 下)
        self.shift_seen = False  # Shift だけが押された。次のキーが Shift なしならタップとみなす
        try:
            with open(DICT_PATH, encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            raw = {}
        force = raw.pop("_force", {}) if isinstance(raw, dict) else {}
        self.learned = raw if isinstance(raw, dict) else {}
        self.forced = {r: dict(cs) for r, cs in force.items() if isinstance(cs, dict)} if isinstance(force, dict) else {}
        self.user_words = UserWords(USER_WORDS_PATH)
        self.assembler = Assembler(self.on_assembled, on_pieces=self.forget_pieces,
                                   on_replaced=self.drop_early)
        self.commit_info = {}  # client → 最後の確定 {"text", "kind", "segs", "t"}(組み立ての検出用)
        self.last_segs = None
        self.last_undo = []
        # 打ち間違いを直す(typo.py)。Mozc のコストは自分の Tagger で測る(変換と同時に使うので)
        self.typo_model = typo.TypoModel(TYPO_PATH)
        self.corrector = typo.Corrector(self.typo_model, self.mozc_cost, self.lm_total)
        self.typo_lock = threading.Lock()
        self.typo_tagger = None
        self.reset()

    @property
    def ai_enabled(self):
        return bool(self.settings["ai_enabled"])

    @property
    def live_enabled(self):
        return bool(self.settings["live_conversion"])

    @property
    def typo_enabled(self):
        return bool(self.settings["typo_correction"])

    def reset(self):
        self.romaji = Romaji()
        self.resized = False  # 手で文節の区切りを動かしたか(変換中の組み立て判定用)
        self.segments, self.focus, self.key = None, 0, None
        self.waiting, self.commit_when_ready = False, False
        self.hold_text, self.pending_commit = "", ""
        # ライブ変換: 打っている読みを自動で変換した結果 (読み, 文節の並び)。live_key は待っている変換
        self.live, self.live_key = None, None
        self.live_settled = None  # 手が止まったときの読み: この読みの変換は最後の文節まで見せる
        self.live_heads = []       # 届いた結果ごとの先頭の文節 (読み, 表記)。先頭を自動で確定するかを見る
        # 区切り替え(Shift+Space): 元の区切りと案の並び、いま出している案の番号
        self.split_cycle = None
        self.split_want = None  # 区切り替えの案で選ぶ表記(変換が届いたら、その候補を選ぶ)
        # F6〜F10 で入力中の読みをひらがな・カタカナ・英数にして見せている (押したキー, 形の番号)。確定は Enter で
        self.kana_view = None
        # Shift で始めた英字の語(Push): 続く文字をローマ字にせず、打ったまま(半角)入れる。
        # Shift のタップか、大文字を 2 つ以上続けたあとの小文字でかなに戻る。確定・変換でも終わる
        self.english = False
        self.caps = 0  # 入力中に続けて打った大文字の数
        # 打ち間違い: BackSpace で消した形 {"before": 消す前のキー列, "cut": 消したあとの長さ, "retyped": 打ち直したか}
        self.typo_bs = None
        self.typo_off = False  # 直した変換を Esc で戻した: この入力では打ったまま変換する
        self.typo_fix = None   # いまの変換で直した打ち間違い(typo.Corrector の結果 + "from")
        self.live_fixed = False  # ライブ変換で、打ち間違いを直した変換を見せている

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
                ch = unescape(parts[3]) if len(parts) > 3 else None
                want = self.wants(vk, mods, ch)
                if not want and not self.composing():
                    self.note_after(client, vk, mods)
                    self.last_test = (client, vk, mods, time.monotonic())
                return "1" if want else "0"
            if cmd == "KEY":
                lt, self.last_test = self.last_test, None  # 比べるのは、すぐ前に来た TEST だけ
                exner_lm.touch()  # しばらく打たずに手放していたら、裏で読み直し始める
                if client != self.client:  # 別のアプリ・入力欄から来た: 前の入力は打ち切る
                    self.end_trace("abandon", "")
                    self.reset()
                    self.client, self.context = client, ""
                doc = unescape(parts[3]) if len(parts) > 3 else None
                ch = unescape(parts[4]) if len(parts) > 4 else None
                if not self.composing() and doc:
                    self.context = doc[-CONTEXT_CHARS:]  # 文書の実際の文章
                vk, mods = int(parts[1]), int(parts[2])
                if not self.composing() and not self.wants(vk, mods, ch):
                    # アプリにそのまま渡すキー。TEST を通らずに KEY だけ来るアプリ(Chrome など)があるので
                    # ここでも数える。直前の TEST で数えた同じキーは数えない
                    if not (lt and lt[:3] == (client, vk, mods) and time.monotonic() - lt[3] < 1.0):
                        self.note_after(client, vk, mods)
                if self.trace is None:
                    self.start_trace(client, doc)
                eat = self.on_key(vk, mods, ch)
                self.after_key(client, vk, mods)
                return self.state(eat)
            if cmd == "MODE":  # 日本語入力がオンか(入力方式が Windows のタスクバーの「あ/A」に知らせる)
                return "1" if self.enabled else "0"
            if cmd == "SETMODE":  # タスクバーの「あ/A」を押されたなど、Windows の側でオン/オフが変わった
                self.set_enabled(parts[1:2] == ["1"])
                return "OK"
            if cmd == "STATE":
                return self.state(True) if client == self.client else "0\t\t"
            if cmd == "RECT":
                if client == self.client:
                    self.rect = tuple(int(v) for v in parts[1:5])
                    self.on_change("view")
                return "OK"
            if cmd in ("FOCUS", "ENDED"):
                if client == self.client and not self.composing() and client in self.assembler.chain:
                    # 組み立ての直後に別の入力欄へ移った: ここまでで組み立ては終わり
                    # (組み立てが始まっていないときは commit_info を残し、アプリ内サジェスト等の FOCUS 直後の BackSpace を拾う)
                    self.observe_commit(client, None)
                    self.assembler.finish(client)
                if cmd == "FOCUS":
                    self.shift_seen = False
                if client == self.client:
                    self.end_trace("abandon", "")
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
        if self.kana_view is not None:
            return self.kana_view_text()
        if self.segments is not None:
            return "".join(s.text for s in self.segments)
        if self.waiting and self.hold_text:  # 文節の区切り直し中は前の表示のまま
            return self.hold_text
        if self.live_enabled and not self.waiting:
            return self.live_text()
        return self.romaji.text()

    def kana_view_text(self):
        vk, i = self.kana_view
        forms = fkey_forms(vk, self.romaji.kana, self.romaji.raw())
        return forms[i % len(forms)]

    def live_text(self):
        """ライブ変換の表示。今の読みの変換が出ていればそれを、まだなら前の変換のうち今も読みが合う文節を
        変換のまま見せ、残り(打ち足した分)はかなで見せる。打ち足すたびに最後の文節をかなに戻すと、
        変換→かな→変換 とちらつくので戻さない(変わるのは新しい変換が届いたときの 1 回だけ)。"""
        kana, pending = self.romaji.kana, self.romaji.pending
        if self.live is None:
            return kana + pending
        reading, segs = self.live
        if self.live_fixed and reading == kana:  # 打ち間違いを直した変換(手が止まってから出すので、最後の文節まで見せる)
            return "".join(s.text for s in segs) + pending
        done, at = [], 0
        for s in segs:
            if not kana.startswith(s.reading, at):
                break
            done.append(s)
            at += len(s.reading)
        # 最後の文節は打っている最中の語なので、手が止まる(その読みで落ち着く)まではかなで見せる。
        # 落ち着いて一度見せた変換は、打ち足しても(新しい結果が届くまで)そのまま見せる
        if done and len(done) == len(segs) and self.live_settled != reading:
            at -= len(done.pop().reading)
        return "".join(s.text for s in done) + kana[at:] + pending

    def view(self):
        """候補ウィンドウの中身。ひらがなを打っている間は出さない(普通の IME と同じ)。"""
        with self.lock:
            if not self.composing() or self.segments is None:
                return None
            seg = self.segments[self.focus]
            start = seg.idx // PAGE_SIZE * PAGE_SIZE  # 選んでいる候補のあるページを出す
            cands = [(i - start + 1, c, i == seg.idx, seg.ai_moved and i == 0, seg.note(c))
                     for i, c in enumerate(seg.cands) if start <= i < start + PAGE_SIZE]
            segs = [(s.text, i == self.focus) for i, s in enumerate(self.segments)] if len(self.segments) > 1 else []
            # note は空のまま残す(macOS の窓口が必ずある項目として読む)
            return {"segs": segs, "cands": cands, "note": "", "rect": self.rect,
                    "page": f"{seg.idx + 1}/{len(seg.cands)}"}

    # ---- オン/オフ
    def set_enabled(self, enabled):
        with self.lock:
            if enabled == self.enabled:
                return
            if self.composing():
                self.commit()
                if self.client:
                    self.push(self.client)
            self.enabled = enabled
        self.on_change("mode")

    # ---- キー
    @staticmethod
    def is_toggle(vk, mods):
        return vk in VK_HANKAKU or (vk == VK_OEM_3 and mods & ALT)  # 半角/全角、英語配列なら Alt+`

    def watch_shift(self, vk, mods):
        """Shift のタップ(Shift だけを押して離す)で英字の語を終える。1 回のキーで何度呼んでも同じになるように書く
        (Windows は TEST と KEY の両方でここを通る)。"""
        if vk in VK_SHIFTS:
            self.shift_seen = True
            return
        if self.shift_seen and not mods & SHIFT:
            self.english = False
        self.shift_seen = False

    def wants(self, vk, mods, explicit_ch=None):
        """このキーを受け取るか。受け取らないキーはそのままアプリに届く。"""
        if self.is_toggle(vk, mods):
            return True
        if not self.enabled:
            return False
        self.watch_shift(vk, mods)
        if self.composing():
            return True  # 入力中のキーはすべてこちらで扱う
        if mods & (CTRL | ALT | WIN):
            return False
        if vk == VK_F9:
            return True
        ch = self.char_of(vk, mods, explicit_ch)
        # Shift で打った大文字は英字の語の始まりとして受け取る(Push)。Caps Lock の大文字はアプリにそのまま渡す
        return ch is not None and not (ch.isupper() and mods & CAPS)

    def on_key(self, vk, mods, explicit_ch=None):
        if not self.wants(vk, mods, explicit_ch):
            return False
        if self.is_toggle(vk, mods):
            self.set_enabled(not self.enabled)
            return True
        if vk == VK_F9 and not self.composing():  # 入力中の F9 は全角英数(普通の IME と同じ)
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
            self.on_key_converting(vk, mods, explicit_ch)
            return True
        if self.kana_view is not None:
            self.on_key_kana_view(vk, mods, explicit_ch)
            return True
        ch = self.char_of(vk, mods, explicit_ch)
        if ch is not None:
            if self.live_enabled:
                self.commit_live_head()
            self.type_char(ch)
            self.schedule_prefetch()
        elif vk == VK_BACK:
            self.typo_before_bs()
            self.note_live_erased()
            self.romaji.backspace()
            if self.typo_bs is not None:
                self.typo_bs["cut"] = len(self.romaji.raw())
            self.live_heads = []
            self.schedule_prefetch()
        elif vk == VK_ESCAPE:
            self.note_live_erased()
            self.reset()
        elif vk == VK_SPACE:
            self.start_conversion([self.romaji.flush()])
        elif vk in (VK_RETURN, VK_TAB):
            if self.live_enabled and len(self.romaji.text()) >= LIVE_MIN_KANA:
                self.commit_live()
            else:
                self.commit_text(self.romaji.flush())
        elif vk in FKEYS:
            # その場では確定せず、ひらがな・カタカナ・英数にして見せる(普通の IME と同じ)。Enter で確定する
            self.romaji.flush()
            self.kana_view = (vk, 0)
            if self.prefetch_timer:
                self.prefetch_timer.cancel()
        return True

    def note_live_erased(self):
        """ライブ変換の表示を見て消し始めた: その読みを、変換して消した読みとして覚える。
        後ろから消していく途中の短い読み(たいし を消す間の たい)は、続けて届く変換があっても足さない。"""
        kana = self.romaji.kana
        if not (self.live_enabled and self.live is not None and self.live[0] == kana
                and len(kana) >= LEARN_MIN_READING and self.trace is not None):
            return
        convs = self.trace["convs"]
        if not (convs and "".join(convs[-1]).startswith(kana)):
            convs.append([kana])

    def on_key_kana_view(self, vk, mods, explicit_ch=None):
        """F6〜F10 でかな・カタカナ・英数にして見せている間のキー。同じキーをもう一度押すと次の形(英数の大小)。"""
        if vk in FKEYS:
            last, i = self.kana_view
            self.kana_view = (vk, i + 1 if vk == last else 0)
        elif vk in (VK_RETURN, VK_TAB):
            self.commit_text(self.kana_view_text(), FKEYS[self.kana_view[0]])
        elif vk == VK_SPACE:
            self.kana_view = None
            self.start_conversion([self.romaji.flush()])
        elif vk in (VK_ESCAPE, VK_BACK):
            self.kana_view = None  # ひらがなの入力に戻る
            self.schedule_prefetch()
        else:
            ch = self.char_of(vk, mods, explicit_ch)
            if ch is not None:
                self.commit_text(self.kana_view_text(), FKEYS[self.kana_view[0]])  # 次の文字を打ったら確定して続ける
                self.type_char(ch)
                self.schedule_prefetch()

    def on_key_converting(self, vk, mods, explicit_ch=None):
        segs, seg = self.segments, self.segments[self.focus]
        shift = bool(mods & SHIFT)
        if vk == VK_SPACE and shift:
            self.cycle_split()
        elif vk in (VK_SPACE, VK_DOWN):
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
            kana, romaji, fix = "".join(s.reading for s in segs), self.romaji, self.typo_fix
            self.reset()
            if romaji.kana == kana:
                self.romaji = romaji  # 打ったキー列も残す(F9・F10 で使う)
            elif fix and romaji.kana == fix["from"]:
                # 打ち間違いを直した変換を戻した: 打ったままに戻し、この入力ではもう直さない
                self.romaji, self.typo_off = romaji, True
                self.typo_rejected(fix)
            else:
                self.romaji.kana = kana
        elif vk in FKEYS:
            start = sum(len(s.reading) for s in segs[:self.focus])
            forms = fkey_forms(vk, seg.reading, self.romaji.raw(start, start + len(seg.reading)))
            target = forms[(forms.index(seg.text) + 1) % len(forms)] if seg.text in forms else forms[0]
            if target not in seg.cands:
                seg.main.append(target)
                seg.layout()
            seg.idx, seg.touched = seg.cands.index(target), True
        elif vk in (VK_RETURN, VK_TAB):
            self.commit()
        else:
            ch = self.char_of(vk, mods, explicit_ch)
            if ch is not None:
                self.commit()  # 変換中に次の文字を打ったら確定して続ける
                self.type_char(ch)
                self.schedule_prefetch()

    def type_char(self, ch):
        """打った文字を入力に足す。大文字で英字の語に入り、英字の語の間は打ったまま(半角)入れる。"""
        if ch.isupper():
            self.english = True
            self.caps += 1
        else:
            if ch.isalpha() and self.caps > 1:
                self.english = False  # IME のあとの no は の
            self.caps = 0
        if self.typo_bs is not None:
            self.typo_bs["retyped"] = True
        if self.english:
            self.romaji.add_letter(ch)
        else:
            self.romaji.feed(ch)
            if "a" <= ch <= "z":
                self.typo_model.count_keys(ch=ch)
                if self.typo_model.keys % TYPO_SAVE_EVERY == 0:
                    self.pool.submit(self.typo_model.save)

    @staticmethod
    def char_of(vk, mods, explicit_ch=None):
        """打った文字(半角)。英字・数字・記号のキーのほかは None。テンキーはそのままアプリに渡す。"""
        if explicit_ch:
            return explicit_ch if explicit_ch.isascii() and explicit_ch.isprintable() and explicit_ch != " " else None
        shift = bool(mods & SHIFT)
        if 0x41 <= vk <= 0x5A:
            upper = shift != bool(mods & CAPS)
            return chr(vk) if upper else chr(vk).lower()
        if 0x30 <= vk <= 0x39 and not shift:
            return chr(vk)
        if 0x30 <= vk <= 0x39 or is_symbol_key(vk):
            ch = key_char(vk, shift)
            return ch if ch and ch.isascii() and ch.isprintable() and ch != " " else None
        return None

    # ---- 変換と AI (結果はキャッシュし、先読みと共有する)
    def schedule_prefetch(self):
        if self.prefetch_timer:
            self.prefetch_timer.cancel()
        if self.live_enabled:
            self.schedule_live()
            return
        if self.romaji.pending or len(self.romaji.kana) < 2 or not self.ai_enabled:
            return
        self.prefetch_timer = threading.Timer(0.08, self.ensure, ([self.romaji.kana], self.context))
        self.prefetch_timer.daemon = True
        self.prefetch_timer.start()

    # ---- ライブ変換: 打つそばから読み全体を変換して見せる。Space で今までどおりの変換(候補・文節の選び直し)、
    # Enter で見えているとおりに確定する。変換の結果は Space の変換とキャッシュを共有する
    def schedule_live(self):
        kana = self.romaji.kana
        if len(kana) < LIVE_MIN_KANA:
            self.live, self.live_key = None, None
            return
        delay = max(0, int(self.settings["live_delay_ms"])) / 1000
        self.prefetch_timer = threading.Timer(delay, self.live_job, (kana,))
        self.prefetch_timer.daemon = True
        self.prefetch_timer.start()

    def live_job(self, kana):
        with self.lock:
            if self.segments is not None or self.waiting or self.kana_view or self.romaji.kana != kana:
                return  # もう打ち進めた・変換を始めた・F6/F7 でかなにした
            key, entry = self.ensure([kana], self.context)
            self.live_key = key
            ready = bool(entry["cands"])
        if ready:
            self.on_result(key)

    def show_live(self, entry):
        """変換の結果を、ライブ変換の表示にする(Space の変換と同じ候補の順・覚えた変換・AI の順)。"""
        fix = entry.get("typo")
        reading = fix["from"] if fix else "".join(r for r, _ in entry["cands"])
        if reading != self.romaji.kana:
            return
        self.live = (reading, self.make_segments(entry))
        self.live_fixed = bool(fix)
        segs = self.live[1]
        if len(segs) >= 2:
            self.live_heads.append((segs[0].reading, segs[0].text))
            del self.live_heads[:-LIVE_HEAD_STABLE]
        t = threading.Timer(LIVE_SETTLE, self.settle_live, (reading,))
        t.daemon = True
        t.start()

    def settle_live(self, kana):
        """手が止まった: 最後の文節も変換して見せる。"""
        with self.lock:
            if self.romaji.kana != kana or self.segments is not None or self.waiting or self.live is None \
                    or self.live[0] != kana or self.live_settled == kana:
                return
            before = self.display_text()
            self.live_settled = kana
            changed = self.display_text() != before
            client = self.client
        if changed and client:
            self.push(client)
        self.pool.submit(self.live_typo_job, kana)

    def live_typo_job(self, kana):
        """ライブ変換で手が止まった: 打ち間違いを直せるか調べ、直せたら直した変換を見せる。
        打っている最中は直さない(打ちかけの語を打ち間違いとみなさないため、また毎キーの計算を増やさないため)。"""
        with self.lock:
            if not self.typo_enabled or self.typo_off or self.segments is not None or self.waiting \
                    or self.kana_view or self.romaji.kana != kana or self.romaji.pending:
                return
            key, entry = self.ensure([kana], self.context, True, self.romaji.raw())
            self.live_key = key
            ready = bool(entry["cands"])
        if ready:
            self.on_result(key)

    def commit_live_head(self):
        """長く打ち続けている: 先頭の文節の変換が何度も変わらず、後ろに文節が 2 つ以上あれば、先頭だけ確定する
        (前の部分を固めて、変換し直す読みを短く保つ)。確定は Space→Enter と同じ道(覚えた変換・記録・組み立ての判定)。"""
        if self.live is None or self.live_fixed or self.romaji.pending or len(self.live_heads) < LIVE_HEAD_STABLE:
            return
        reading, segs = self.live
        if reading != self.romaji.kana or len(segs) < 3:
            return
        first = (segs[0].reading, segs[0].text)
        if any(h != first for h in self.live_heads[-LIVE_HEAD_STABLE:]):
            return
        rest, settled = reading[len(first[0]):], self.live_settled == reading
        if self.trace is not None:
            self.trace["live"] = True
        self.segments = [segs[0]]
        self.commit()  # pending_commit に入り、入力はいったん空になる
        self.romaji.kana = rest
        self.live = (rest, segs[1:])  # 残りは前の変換のまま見せておく(新しい結果が届くまで)
        if settled:
            self.live_settled = rest
        if self.client is not None:  # 残りは続きの入力として記録する(変換中に次の文字を打ったときと同じ)
            self.start_trace(self.client, None)
            self.trace["chained"] = True
            self.trace["started"] = True

    def commit_live(self):
        """ライブ変換中の Enter: 見えている変換で確定する。Space の変換と同じ道を通す(覚えた変換・
        自動ユーザー辞書登録の組み立て判定が同じに働く)。結果がまだなら届いてから確定する。"""
        shown = self.display_text()
        # 打ち間違いは、直した変換を見せているときだけ直して確定する(見えているとおりに確定する)
        fixed = self.live_fixed and self.live is not None and self.live[0] == self.romaji.kana and not self.romaji.pending
        self.start_conversion([self.romaji.flush()], typo=fixed)
        if self.segments is not None:
            self.commit()
        else:
            self.hold_text = shown
            self.commit_when_ready = True

    def ensure(self, readings, context, auto=True, typo_raw=None):
        """auto: 読みを自動で文節に区切る(Space での変換)。False なら readings の区切りのまま。
        typo_raw: 打ったキー列。渡すと、打ち間違いを直せるか調べてから変換する(typo.py)。"""
        # 日付や時刻の候補が古くならないように、分が変わったら作り直す
        key = (tuple(readings), context, auto, int(time.time() // 60), self.user_words.version, typo_raw)
        has_ctx = bool(context and context.strip())
        with self.lock:
            entry = self.cache.get(key)
            if entry is None:
                entry = {"cands": None, "ai": None, "ai_on": self.ai_enabled, "has_ctx": has_ctx, "t0": time.monotonic()}
                self.cache[key] = entry
                while len(self.cache) > 300:
                    self.cache.popitem(last=False)
                self.pool.submit(self.fetch_job, key, entry, readings, context, auto, typo_raw)
            elif self.ai_enabled and entry["cands"] and entry.get("engine") != "exner-lm" and exner_lm.ready() \
                    and entry.get("error") != "exner-lm":
                # AI を切っている間や Exner LM の読み込み中に作った結果: Exner LM で変換し直す
                entry = {"cands": None, "ai": None, "ai_on": True, "has_ctx": has_ctx, "t0": time.monotonic()}
                self.cache[key] = entry
                self.pool.submit(self.fetch_job, key, entry, readings, context, auto, typo_raw)
            elif self.ai_enabled and not entry["ai_on"] and entry["cands"]:
                entry["ai_on"] = True
                self.pool.submit(self.ai_job, key, entry, context)
        return key, entry

    def fetch_job(self, key, entry, readings, context, auto, typo_raw=None):
        model = exner_lm.ready() if entry["ai_on"] else None  # 読み直している間は Mozc で返す
        if typo_raw and len(readings) == 1:
            try:
                fix = self.corrector.correct(typo_raw, readings[0], context, use_lm=model is not None)
            except Exception:
                log.exception("typo correction failed")
                fix = None
            if fix:
                fix["from"] = readings[0]
                entry["typo"] = fix
                readings = [fix["to"]]
                log.info("typo fixed: %s (%.1f)", fix["op"].split(":")[0], fix["score"])
        if model:  # Exner LM: 区切りと候補の順をまとめて決める(並べ替えを後から足さない)
            try:
                # 登録した語も網に足して、文脈で採点させる(自動ユーザー辞書登録)
                extra = self.user_words.within("".join(readings))
                cands, entry["ai"] = model.convert(self.converter, context, readings, auto, extra)
                entry["engine"] = "exner-lm"
                entry["ai_ms"] = round((time.monotonic() - entry["t0"]) * 1000, 1)
                entry["cands"] = cands
            except Exception:
                log.exception("Exner LM failed")
                entry["error"] = "exner-lm"
        try:
            if not entry["cands"]:
                entry["cands"] = self.converter.convert(readings, auto)
        except Exception:
            log.exception("conversion failed")
            joined = "".join(readings)
            entry["cands"] = [(joined, [joined, to_katakana(joined)])]
            entry["error"] = "convert"
        entry["cands_ms"] = round((time.monotonic() - entry["t0"]) * 1000, 1)
        self.on_result(key)
        if entry["ai_on"] and entry.get("engine") != "exner-lm" and not exner_lm.get():
            self.ai_job(key, entry, context)  # Exner LM が無いときだけ、前の方式(GPT-2 で並べ替え)を使う

    def ai_job(self, key, entry, context):
        if local_lm.loading():  # 起動直後: 読み込みが終わってから、次に同じ変換をしたときに並べ替える
            entry["ai_on"] = False
            return
        t = time.monotonic()
        try:
            entry["ai"] = local_lm.rerank(context, entry["cands"])
        except Exception:
            log.exception("rerank failed")
            entry["error"] = "rerank"
        entry["ai_ms"] = round((time.monotonic() - t) * 1000, 1)
        self.on_result(key)

    def start_conversion(self, readings, auto=True, typo=True):
        """typo: 打ち間違いを直せるか調べる(自動で区切る変換で、打ったキー列が分かるときだけ)。"""
        if not "".join(readings):
            return
        self.typo_resolve()
        typo_raw = None
        if typo and auto and len(readings) == 1 and self.typo_enabled and not self.typo_off \
                and readings[0] == self.romaji.kana:
            typo_raw = self.romaji.raw()
        if self.client is not None and self.client in self.assembler.chain:
            # 組み立ての途中: 前の確定(最後の 1 歩)をここで見る。組み立てた語の読みを変換したなら(出るか試す)、
            # 組み立てを終えて登録してから候補を出す
            if self.trace is not None:
                self.observe_commit(self.client, self.trace["doc"], self.trace.get("counts"))
            self.assembler.converting(self.client, "".join(readings))
        key, entry = self.ensure(readings, self.context, auto, typo_raw)
        if self.trace is not None:
            self.trace["convs"].append(list(readings))
        self.key = key
        if entry["cands"]:
            self.apply(entry)
        else:
            self.waiting = True

    def on_result(self, key):
        with self.lock:
            if key == self.live_key and key != self.key:
                if self.segments is not None or self.waiting:
                    return
                before = self.display_text()
                self.show_live(self.cache[key])
                changed = self.display_text() != before
                client = self.client
                if changed and client:
                    self.push(client)
                return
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
            has_ctx = bool(entry.get("has_ctx")) or len(self.segments) > 1
            self.focus = min(self.focus, len(self.segments) - 1)
            for seg in self.segments:
                seg.has_context = has_ctx
                self.apply_learning(seg)
            want, self.split_want = self.split_want, None
            if want and len(want) == len(self.segments):
                for seg, w in zip(self.segments, want):
                    if w in seg.cands and seg.cands.index(w) != seg.idx:
                        seg.idx, seg.touched = seg.cands.index(w), True
            self.typo_fix = entry.get("typo")
        self.waiting = False
        self.apply_ai_all(self.segments, entry)
        if entry.get("typo"):
            self.mark_typo(self.segments, entry["typo"])

    def apply_ai_all(self, segments, entry):
        """AI の順を文節に反映する。AI が並べ替えた文節があれば True。"""
        if not self.ai_enabled or not entry["ai"]:
            return False
        has_ctx = bool(entry.get("has_ctx")) or len(segments) > 1
        for seg, p in zip(segments, entry["ai"]):
            seg.has_context = has_ctx
            if p and seg.probs is None:
                seg.ai_saw_user = entry.get("engine") == "exner-lm"
                self.apply_ai(seg, p)
        return any(s.ai_moved for s in segments)

    def make_segments(self, entry):
        segs = [Segment(r, c) for r, c in entry["cands"]]
        has_ctx = bool(entry.get("has_ctx")) or len(segs) > 1
        for seg in segs:
            seg.has_context = has_ctx
            self.apply_learning(seg)
        self.apply_ai_all(segs, entry)
        if entry.get("typo"):
            self.mark_typo(segs, entry["typo"])
        return segs

    # ---- 打ち間違い(typo.py)
    def mozc_cost(self, reading):
        """読み全体の Mozc の 1 位の道筋のコスト。"""
        with self.typo_lock:
            if self.typo_tagger is None:
                from .converter import tagger
                self.typo_tagger = tagger()
            node, cost = self.typo_tagger.parseToNode(reading), 0
            while node:
                cost = node.cost
                node = node.next
        return cost

    def lm_total(self, context, reading):
        """Exner LM の 1 位の道筋の点数の合計。変換と同じ引数で解析するので、元の読みの解析はキャッシュを使う。"""
        model = exner_lm.ready()
        if model is None:
            raise RuntimeError("Exner LM is not ready")
        return model.analyze(context, reading, self.user_words.within(reading)).total

    @staticmethod
    def mark_typo(segs, fix):
        """打ち間違いを直した文節に、打ったままの読みを候補として足す(選べば打ったまま確定できる)。"""
        orig, corr = fix["from"], fix["to"]
        p = 0
        while p < min(len(orig), len(corr)) and orig[p] == corr[p]:
            p += 1
        q = 0
        while q < min(len(orig), len(corr)) - p and orig[-1 - q] == corr[-1 - q]:
            q += 1
        at = 0
        for seg in segs:
            a, b = at, at + len(seg.reading)
            at = b
            if a <= p and b >= len(corr) - q:
                typed = orig[a:len(orig) - (len(corr) - b)]
                if typed and seg.typed is None:
                    seg.typed = typed
                    if typed not in seg.main:
                        seg.main.append(typed)
                    seg.layout()
                return

    def typo_before_bs(self):
        """BackSpace の前: 消す前のキー列を覚える(打ち直したあとに比べて、打ち間違いを覚える)。"""
        if self.typo_bs is not None and self.typo_bs["retyped"]:
            self.typo_resolve()
        if self.typo_bs is None:
            self.typo_bs = {"before": self.romaji.raw(), "cut": None, "retyped": False}

    def typo_resolve(self):
        """BackSpace で消して打ち直した形が、消した形と打ち間違い 1 つ違いなら覚える。"""
        bs, self.typo_bs = self.typo_bs, None
        if not bs or not bs["retyped"] or bs["cut"] is None or not self.typo_enabled:
            return
        before, cut, after = bs["before"], bs["cut"], self.romaji.raw()
        wrong = before[cut:]
        if not wrong or after[:cut] != before[:cut]:
            return
        lo = max(0, cut - 3)
        for d in (0, 1, -1):  # 隣のキー・入れ替え、抜け、余分 の順に試す
            end = cut + len(wrong) + d
            if end > len(after) or end <= cut:
                continue
            if self.typo_model.learn(before[lo:], after[lo:end]):
                self.pool.submit(self.typo_model.save)
                return

    def typo_rejected(self, fix):
        """直した変換を戻された・打ったままを選ばれた。"""
        self.typo_model.reject(op=fix.get("op"))
        self.pool.submit(self.typo_model.save)

    def apply_learning(self, seg):
        counts = self.learned.get(seg.reading) if len(seg.reading) >= LEARN_MIN_READING else None
        if counts:
            best = next(reversed(counts))  # 最後に選んだもの(選ぶたびに辞書の末尾へ移す)
            if best in seg.cands and counts[best] >= LEARN_MIN_PICKS:
                seg.learned = True
                seg.pinned = best
                seg.forced = self.forced.get(seg.reading, {}).get(best, 0) >= PINNED_FORCE_PICKS
                seg.layout()
        self.apply_user_word(seg)
        seg.base_top = seg.cands[0]
        seg.initial_top = seg.cands[0]

    def apply_user_word(self, seg):
        """登録した語を候補に入れる。文節の読みが登録の読みと同じか、後ろに助詞などが付いたもの。"""
        r = seg.reading
        for k in range(len(r), 1, -1):
            rest = r[k:]
            if rest and rest not in FUNCTION_WORDS:
                continue
            found = self.user_words.lookup(r[:k])
            if found:
                word, n = found[0]
                cand = word + rest
                if cand not in seg.main:
                    seg.main.append(cand)
                how = "手動登録" if self.user_words.how(r[:k], word) == "manual" else "自動登録"
                seg.user = (cand, n, r[:k], word, how)
                seg.layout()
                return

    @staticmethod
    def apply_ai(seg, p):
        current, base = seg.text, seg.base_top
        seg.main.sort(key=lambda c: -p.get(c, 0))
        seg.probs = p
        if seg.learned and seg.pinned is None:
            seg.pinned = base
        seg.layout()  # 記号・絵文字は決まった位置に、覚えた変換は先頭に残す
        seg.ai_moved = seg.cands[0] != base
        if not seg.touched:
            seg.initial_top = seg.cands[0]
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
        self.resized = True
        self.start_conversion(readings, auto=False)

    def cycle_split(self):
        """区切り替え: 今の区切りの近くの別の区切りに替える。押すたびに次の案に進み、案が尽きたら元の区切りに戻る。
        案が無ければ何もせず False。"""
        if self.segments is None or self.waiting:
            return False
        readings = [s.reading for s in self.segments]
        cyc = self.split_cycle
        if cyc is None or cyc["at"] != readings:  # 初めて押した・ほかの操作で区切りが変わった: 案を作り直す
            alts = self.split_alternatives(readings)
            if not alts:
                return False
            cyc = {"orig": (readings, [s.text for s in self.segments]), "alts": alts, "i": -1}
        cyc["i"] = (cyc["i"] + 1) % (len(cyc["alts"]) + 1)
        target, want = cyc["alts"][cyc["i"]] if cyc["i"] < len(cyc["alts"]) else cyc["orig"]
        cyc["at"] = list(target)
        self.split_cycle = cyc
        # 注目は、変わった最初の文節に
        f, pos = 0, 0
        old = {(sum(map(len, readings[:i])), len(r)) for i, r in enumerate(readings)}
        for i, r in enumerate(target):
            if (pos, len(r)) not in old:
                f = i
                break
            pos += len(r)
        self.hold_text = self.display_text()
        self.segments = None
        self.focus = f
        self.resized = True
        self.split_want = list(want)
        self.start_conversion(list(target), auto=False)
        return True

    def split_alternatives(self, readings):
        """区切り替えの案 [(文節の読みのリスト, 表記のリスト)]。今の変換が Exner LM なら同じ網の点数で、
        でなければ Mozc のコストで比べる。"""
        reading = "".join(readings)
        bounds, p = [], 0
        for r in readings:
            bounds.append((p, p + len(r)))
            p += len(r)
        shown = "".join(s.text for s in self.segments)
        entry = self.cache.get(self.key) if self.key is not None else None
        model = exner_lm.ready() if entry and entry.get("engine") == "exner-lm" else None
        if model:
            try:
                an = model.analyze(self.context, reading, self.user_words.within(reading))
                return splits.alternatives(reading, bounds, shown, an.bunsetsu_best)
            except Exception:
                log.exception("Exner LM failed (split)")
        return splits.alternatives(reading, bounds, shown, lambda a, b: self.converter.best(reading[a:b]))

    # ---- 確定
    def commit(self):
        if self.segments is None:
            self.commit_text(self.romaji.flush())
            return
        assembled = userwords.assemble_segments(
            [(s.reading, s.text, s.initial_top, s.touched) for s in self.segments],
            resized=self.resized, function_words=FUNCTION_WORDS,
        )
        piece_idxs = {idx for _, _, idxs in assembled for idx in idxs}
        learned = False
        undo = []  # この確定で覚えた変換の元の形(組み立ての部品だったら戻す)
        for i, s in enumerate(self.segments):
            if s.typed is not None and s.text == s.typed:
                # 打ち間違いを直した文節で、打ったままを選んだ: 直し違い。直した読みの変換としては覚えない
                if self.typo_fix:
                    self.typo_rejected(self.typo_fix)
                continue
            # 自分で選び直したものを覚える。組み立てた語の部品にした文節(小脳|核 の 核 など)はふだんの変換として覚えない
            if len(s.reading) < LEARN_MIN_READING or i in piece_idxs:
                if s.user and s.text == s.user[0] and (s.touched or s.idx == 0):
                    self.pool.submit(self.user_words.bump, s.user[2], s.user[3])
                continue
            if s.touched and (s.idx != 0 or s.reading in self.learned):
                old = self.learned.get(s.reading)
                old_f = self.forced.get(s.reading)
                undo.append((s.reading, dict(old) if old is not None else None,
                             dict(old_f) if old_f is not None else None))
                counts = self.learned.setdefault(s.reading, {})
                counts[s.text] = counts.pop(s.text, 0) + 1
                if s.held_back and s.text == s.pinned:
                    fc = self.forced.setdefault(s.reading, {})
                    fc[s.text] = fc.get(s.text, 0) + 1
                elif is_kana(s.text) and s.reading in self.forced:
                    self.forced.pop(s.reading, None)
                learned = True
            elif s.held_back and not s.touched and s.pinned:
                # 1 位のかなをそのまま確定した: たまの実質名詞修正が蓄積して解禁されないよう 1 減らす
                fc = self.forced.get(s.reading)
                if fc and fc.get(s.pinned, 0) > 0:
                    old = self.learned.get(s.reading)
                    undo.append((s.reading, dict(old) if old is not None else None, dict(fc)))
                    if fc[s.pinned] <= 1:
                        fc.pop(s.pinned, None)
                        if not fc:
                            self.forced.pop(s.reading, None)
                    else:
                        fc[s.pinned] -= 1
                    learned = True
            if s.user and s.text == s.user[0] and (s.touched or s.idx == 0):
                self.pool.submit(self.user_words.bump, s.user[2], s.user[3])  # 登録した語を使った
        if learned:
            self.pool.submit(self.save_learned)
        for r, w, _ in assembled:
            self.on_assembled(r, w)
        self.last_segs = [(s.reading, s.text) for s in self.segments]
        self.last_undo = undo
        self.commit_text("".join(s.text for s in self.segments), "convert")

    def commit_text(self, text, kind="kana"):
        """kind: 確定のしかた(convert: 変換して確定、kana: かなのまま、katakana: F7)。"""
        self.typo_resolve()
        doc = self.trace["doc"] if self.trace else None
        self.end_trace(kind if text else "cancel", text)
        segs, self.last_segs = self.last_segs, None
        undo, self.last_undo = self.last_undo, []
        if text and self.client is not None:
            self.commit_info[self.client] = {"text": text, "kind": kind, "segs": segs if kind == "convert" else [],
                                             "learned": undo if kind == "convert" else [], "t": time.monotonic(),
                                             "doc": doc}  # この入力を始めたときのカーソルの前の文章
            if len(self.commit_info) > 100:
                self.commit_info.pop(next(iter(self.commit_info)))
            if kind == "convert" and self.client in self.assembler.chain:
                self.wait_ready(self.client, READY_COMMIT)
        self.reset()
        self.pending_commit = text
        if text:
            self.context = (self.context + text)[-CONTEXT_CHARS:]

    def save_learned(self):
        with self.save_lock:
            with self.lock:
                payload = dict(self.learned)
                if self.forced:
                    payload["_force"] = {r: dict(cs) for r, cs in self.forced.items()}
                data = json.dumps(payload, ensure_ascii=False, indent=1)
            # 書いている途中のファイルを読まれないよう、横に書いてから置き換える
            # (途中で読むと空に見えて、学習が無いものとして起動してしまう)。
            tmp = DICT_PATH + ".tmp"
            try:
                os.makedirs(os.path.dirname(DICT_PATH), exist_ok=True)
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(data)
                for attempt in range(5):
                    try:
                        os.replace(tmp, DICT_PATH)
                        break
                    except PermissionError:  # Windows: ほかが読んでいる間は置き換えられない
                        if attempt == 4:
                            raise
                        time.sleep(0.05)
            except OSError:
                log.exception("could not save learned words")

    def clear_learned(self):
        with self.lock:
            self.learned = {}
            self.forced = {}
        self.save_learned()

    def forget_pieces(self, undo):
        """組み立ての部品として選んだ変換(第一稿 を作るために こう→稿 を選んだ など)は、ふだんの変換として
        覚えない: 覚える前の形に戻す。新しいものから順に戻す。"""
        with self.lock:
            for item in reversed(undo):
                reading, old = item[0], item[1]
                if old is None:
                    self.learned.pop(reading, None)
                else:
                    self.learned[reading] = old
                if len(item) > 2:
                    if item[2] is None:
                        self.forced.pop(reading, None)
                    else:
                        self.forced[reading] = item[2]
        self.pool.submit(self.save_learned)

    def on_assembled(self, reading, word):
        """分割入力で組み立てた語が見つかった。"""
        if self.settings["user_words_auto"]:
            if self.user_words.add(reading, word, "auto"):
                self.on_word(reading, word)
            self.on_change("dict")

    # ---- 1 回の入力の区切り(組み立ての判定用。メモリの中だけ)
    def start_trace(self, client, doc):
        after = self.after.get(client)
        counts = (after["bs"], after["del"] + after["undo"], after.get("bs_first")) if after else None
        self.trace = {"client": client, "doc": doc, "counts": counts, "convs": [], "started": False}

    def observe_commit(self, client, doc, counts=None):
        """前の確定とその後の BackSpace から、分割入力で組み立てた語を探す(userwords.Assembler)。
        次の入力が確定するか、変換してから消したときに呼ぶ(end_trace)。打ちかけて消しただけの入力や、
        アプリにそのまま渡すキー(KEY で届く BackSpace など)では呼ばない: その後にも BackSpace が続きうる。
        counts: 次の入力を始めたときの (BackSpace の数, Delete・Ctrl+Z の数)。None なら今の数。"""
        info = self.commit_info.get(client)
        prev, after = self.last_commit.get(client), self.after.get(client)
        if not info or after is None or prev is None or prev[0] != info["text"]:
            return
        del self.commit_info[client]
        bs, other, bs_first = counts or (after["bs"], after["del"] + after["undo"], after.get("bs_first"))
        self.assembler.observe(client, info, bs, other, doc, bs_first)

    def drop_early(self, reading, word):
        """組み立ての途中で早めに登録した語を取り消す。前から登録してあった語(回数が 2 以上)や手で足した語は残す。"""
        if self.user_words.how(reading, word) == "auto" and (word, 1) in self.user_words.lookup(reading):
            self.user_words.remove(reading, word)

    def wait_ready(self, client, delay):
        """手が止まったら、組み立てが仕上がっているかを見る(知らせを早く出すため)。"""
        if self.ready_timer:
            self.ready_timer.cancel()
        self.ready_timer = threading.Timer(delay, self.finish_ready, (client, self.commit_info.get(client)))
        self.ready_timer.daemon = True
        self.ready_timer.start()

    def finish_ready(self, client, info):
        with self.lock:
            after = self.after.get(client)
            if info is None or self.commit_info.get(client) is not info or after is None \
                    or client != self.client or self.composing():
                return
            wait = READY_BS if after["bs"] else READY_COMMIT
            if time.monotonic() - after.get("bs_t", info["t"]) < wait * 0.9:
                return  # 待っている間にまた BackSpace が押された(新しい待ちが見る)
            self.register_if_ready(client, paused=True)

    def register_if_ready(self, client, paused=False):
        """組み立てが仕上がっていれば登録して知らせる。手が止まったときと、次の入力を打ち始めたとき(after_key)に呼ぶ。"""
        info, after = self.commit_info.get(client), self.after.get(client)
        if not info or not after or after["del"] or after["undo"]:
            return
        if self.assembler.ready(client, info, after["bs"]):
            self.observe_commit(client, None)
            self.assembler.finish(client)
        elif after["bs"] or not paused:  # 確定のあと手が止まっただけなら、これから後ろを消すかもしれないので待つ
            self.assembler.early(client, info, after["bs"])

    def after_key(self, client, vk, mods):
        if self.trace is None:  # このキーで確定した
            if self.composing():  # 変換中に次の文字を打った: 続けて次の入力が始まった
                self.start_trace(client, None)
                self.trace["started"] = True
                self.register_if_ready(client)
        elif self.composing():
            if not self.trace["started"]:
                self.trace["started"] = True
                self.register_if_ready(client)  # 次の入力を打ち始めた: 手が止まるのを待たない
        elif not self.waiting:
            if self.trace["started"]:
                self.end_trace("cancel", "")  # Esc や BackSpace で全部消した
            else:
                self.trace = None  # 入力にならないキー(オン/オフなど)

    def end_trace(self, kind, text):
        t, self.trace = self.trace, None
        if t is None or (not t["started"] and not text):
            return
        counts = t.get("counts")
        # 打ちかけて消しただけの入力では、前の確定はまだ見ない(このあと BackSpace で消すかもしれない)。
        # ただし組み立ての途中なら、その入力を始めたときの数で見る(組み上げたあとで消しても組み立ては打ち消さない)
        if kind != "cancel" or t["convs"] or t["client"] in self.assembler.chain:
            self.observe_commit(t["client"], t["doc"], counts)
        if kind == "cancel" and t["convs"]:  # 変換したが確定せずに消した: 組み立ての始まりかもしれない
            for conv in t["convs"]:  # 打ち直しがあれば全部渡す(どれが元の読みかは、組み立てた語を見て決める)
                self.assembler.abandoned(t["client"], "".join(conv))
        elif kind == "convert" and len(t["convs"]) >= 2 and self.last_segs:
            # 変換してからかなに戻し、後ろだけ消して別の読みに打ち直して確定した(さいこう → さい+ど → 再度 など)
            final_r = "".join(r for r, _ in self.last_segs)
            for prev_conv in t["convs"][:-1]:
                prev_r = "".join(prev_conv)
                if prev_r != final_r:
                    self.assembler.abandoned(t["client"], prev_r)
        if text:
            self.last_commit[t["client"]] = (text, time.monotonic())
            self.after[t["client"]] = {"bs": 0, "del": 0, "undo": 0}
            if len(self.after) > 100:
                self.after.pop(next(iter(self.after)))
            if len(self.last_commit) > 100:
                self.last_commit.pop(next(iter(self.last_commit)))

    def note_after(self, client, vk, mods):
        """確定のあとに押したキーを数える。アプリにそのまま届くキーは、アプリによって TEST だけ・KEY だけ・両方が来る。"""
        a = self.after.get(client)
        if a is None:
            return
        if vk == VK_BACK:
            now = time.monotonic()
            # BackSpace の途中で手を止めた(見て確かめた)ところまでの数。組み立てた語をあとで全部消したときに使う
            if a["bs"] and a.get("bs_first") is None and now - a.get("bs_t", now) >= BS_PAUSE:
                a["bs_first"] = a["bs"]
            a["bs_t"] = now
            a["bs"] += 1
            if client in self.assembler.chain:
                self.wait_ready(client, READY_BS)
        elif vk == 0x2E:  # Delete
            a["del"] += 1
        elif vk == 0x5A and mods & CTRL:  # Ctrl+Z
            a["undo"] += 1
