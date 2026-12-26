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
import unicodedata
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from . import exner_lm, kana_input, local_lm, splits, symbols, userwords
if sys.platform == "win32":
    from . import win32
else:
    win32 = None
from .config import DICT_PATH, USER_WORDS_PATH
from .converter import FUNCTION_WORDS, is_kana, same_word
from .romaji import Romaji, is_symbols, to_full, to_half, to_hiragana, to_katakana
from .userwords import TOP_AT, Assembler, UserWords, is_kanji

log = logging.getLogger(__name__)

VK_BACK, VK_TAB, VK_RETURN, VK_ESCAPE, VK_SPACE = 0x08, 0x09, 0x0D, 0x1B, 0x20
VK_PRIOR, VK_NEXT, VK_END, VK_HOME = 0x21, 0x22, 0x23, 0x24
VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN = 0x25, 0x26, 0x27, 0x28
VK_DELETE = 0x2E
VK_F6, VK_F7, VK_F8, VK_F9, VK_F10 = 0x75, 0x76, 0x77, 0x78, 0x79
VK_CAPITAL = 0x14
VK_KANA, VK_CONVERT, VK_NONCONVERT = 0x15, 0x1C, 0x1D
VK_LALT, VK_RALT, VK_MENU = 0xA4, 0xA5, 0x12
VK_DBE_ALPHANUMERIC, VK_DBE_KATAKANA, VK_DBE_HIRAGANA = 0xF0, 0xF1, 0xF2

# 入力中・変換中の F6〜F10(普通の IME と同じ): ひらがな / 全角カタカナ / 半角カタカナ / 全角英数 / 半角英数。
# 値は確定の記録の kind
FKEYS = {VK_F6: "kana", VK_F7: "katakana", VK_F8: "halfkana", VK_F9: "fullalnum", VK_F10: "alnum"}
NONCONVERT_CYCLE = (VK_F7, VK_F8, VK_F10, VK_F9, VK_F6)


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


# テンキー。入力中でなければアプリにそのまま渡し、入力中は半角のまま入れる(0x92 は = 。Mac のテンキーにある)
NUMPAD = {**{0x60 + i: str(i) for i in range(10)},
          0x6A: "*", 0x6B: "+", 0x6C: ",", 0x6D: "-", 0x6E: ".", 0x6F: "/", 0x92: "="}
FULL_SPACE = "\u3000"
TAIL_FRESH = 2.0  # 秒。確定してからこの間は、アプリの知らせる文章より自分が入れた文字を信じる
UNDO_WINDOW = 60.0  # 秒。確定の取り消し(Ctrl+BackSpace)が効く時間


def is_half(c):
    """半角の文字か(英数字・記号・空白・半角カナ)。改行などは含めない。"""
    return bool(c) and c.isprintable() and unicodedata.east_asian_width(c) in ("Na", "H")


VK_OEM_3 = 0xC0
VK_SHIFTS = {0x10, 0xA0, 0xA1}  # Shift(左右を分けて届くこともある)
VK_ALTS = {VK_MENU, VK_LALT, VK_RALT}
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

# Shift 大文字英語入力の直後に助詞を続けて打ってしまったときの救済候補 (例: Pythonwo → Pythonを)
_EN_PARTICLES_TOP = (("wo", "を"),)
_EN_PARTICLES_ALT = (
    ("kara", "から"), ("made", "まで"), ("yori", "より"),
    ("wa", "は"), ("ga", "が"), ("ni", "に"), ("he", "へ"),
    ("to", "と"), ("de", "で"), ("no", "の"), ("mo", "も"),
)


def _english_particle_splits(reading):
    """'Pythonwo' のような先頭大文字英単語＋ローマ字助詞から (優先度1位か, 分割表記 'Pythonを') を返す。"""
    if len(reading) < 4 or not reading.isascii() or not reading[0].isupper() or not reading[1:].islower():
        return []
    out = []
    for rom, kana_p in _EN_PARTICLES_TOP:
        if reading.endswith(rom) and len(reading) - len(rom) >= 2:
            out.append((True, reading[:-len(rom)] + kana_p))
    for rom, kana_p in _EN_PARTICLES_ALT:
        if reading.endswith(rom) and len(reading) - len(rom) >= 3:
            out.append((False, reading[:-len(rom)] + kana_p))
    return out


def key_char(vk, shift):
    """記号のキーの文字。キーボードの配列(JIS・US)で違うので、前面のアプリの配列で決める(テストでは差し替える)。"""
    if win32 is not None:
        return win32.key_char(vk, shift)
    return _US_KEY_MAP.get((vk, shift))


_default_key_char = key_char


def is_us_keyboard():
    """現在の環境または前面アプリの配列が英語(US)配列か。テストで key_char を差し替えたときもそれに追従する。"""
    if key_char is not _default_key_char:
        return key_char(0x32, True) == "@"
    if win32 is not None:
        return win32.is_us_layout()
    return True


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
USER_FORCE_FREQ = 4      # 登録語を繰り返し使って使用回数がここに達したら、文脈ありでも先頭に出す

READY_BS, READY_COMMIT = 0.25, 0.5  # 組み立てた語が仕上がったとみて登録するまでの、手が止まった時間(秒)。後ろを消したあと / 確定のあと
BS_PAUSE = 0.4  # 確定のあとの BackSpace の間がこれ以上あいたら、そこで手を止めたとみなす(秒)

PAGE_SIZE = 9  # 候補ウィンドウの 1 ページの候補の数(数字キーで選ぶ)

LIVE_MIN_KANA = 2  # ライブ変換: これより短い読みはかなのまま見せる
# ライブ変換: 最後の文節(打っている最中の語)は、次の文節に進むか、最後のキーからこれだけ手が止まるまで
# かなで見せる(秒)。打ちかけの語を変換すると 変→変化→変換 と先走って変わる(同時翻訳の mask-k と同じ考え方)
LIVE_SETTLE = 0.3
# ライブ変換: 先頭の文節の変換がこの回数続けて同じで、その後ろに文節が 2 つ以上あれば、先頭を自動で確定する
# (通常の 1 文 25〜35 文字では途中で勝手な確定が起きないよう、長文入力時のみ働かせる)
LIVE_HEAD_STABLE = 14
LIVE_AUTO_COMMIT_MIN_KANA = 28


class Segment:
    """1 つの文節。main は変換の候補(Mozc とモデルの順)、extras は差し込む記号・絵文字など(symbols.Extras)。
    cands は画面に出す並び(main に extras を差し込み、覚えた変換を先頭にしたもの)。"""

    def __init__(self, reading, cands, now=None, calc_enabled=True, suppressed=()):
        self.reading = reading
        self.suppressed = set(suppressed) if suppressed else set()
        filtered = [c for c in cands if c not in self.suppressed] if self.suppressed else list(cands)
        self.main = filtered or [reading]
        for promote_top, sp_cand in _english_particle_splits(reading):
            if sp_cand not in self.main and sp_cand not in self.suppressed:
                if promote_top:
                    self.main.insert(0, sp_cand)
                else:
                    self.main.insert(min(1, len(self.main)), sp_cand)
        self.idx = 0
        self.extras = symbols.extras(reading, now, calc_enabled=calc_enabled)
        self.pinned = None  # 覚えた変換(原則として先頭。別品詞のかなに AI が確信を持つ文脈では 2 番目)
        self.user = None    # 登録した語 (候補, 回数, 登録の読み, 登録の語, 説明)。回数が TOP_AT 未満なら 2 番目、以上なら先頭
        self.cands = self._filter_suppressed(self.extras.arrange(self.main))
        self.probs, self.touched, self.base_top, self.ai_moved = None, False, self.cands[0], False
        self.initial_top = self.cands[0]  # 人が候補を動かす前の 1 位(変換中の組み立て判定用)
        self.learned = False  # 選び直して覚えた変換がある
        self.forced = False   # AI のかな確信文脈でも繰り返し選び直されたので先頭に出す
        self.held_back = False  # AI のかな確信により、覚えた漢字をこの変換で 2 番目に控えた
        self.ai_saw_user = False  # AI が登録した語も網に入れて採点したか(Exner LM のとき。GPT-2 の並べ替えは見ていない)
        self.has_context = False  # 前文脈または複数文節の文入力か(単語単体の変換では登録語を優先する)

    def _filter_suppressed(self, items):
        if not self.suppressed:
            return items
        out = [c for c in items if c not in self.suppressed]
        return out or [self.reading]

    @property
    def text(self):
        return self.cands[self.idx]

    def note(self, cand):
        """候補の説明(記号の名前、[全]・[半]、自動登録、異体字説明など)。見れば分かる「ひらがな」「カタカナ」「絵文字」は出さない。"""
        note = self.extras.notes.get(cand, "")
        if note == "絵文字":
            note = ""
        if not note and self.user and cand == self.user[0]:
            note = self.user[4]  # 自動登録・手動登録
        if not note:
            note = symbols.variant_note(cand)
        return note

    def pinned_fits(self):
        """覚えた変換をここで先頭に出してよいか。AI が文脈から高い確信でひらがな(副詞・助動詞・形式名詞など)を
        1 位にしたときは、別品詞の漢字(どう→同、しよう→使用・仕様、こと→事 など)で先頭を上書きせず 2 番目に置く。
        ただし辞書に漢字候補が 1 つもない未知語の読みや、同じ語の表記違い、繰り返し選び直された語は先頭に出す。"""
        if self.pinned is None or self.forced or self.probs is None or not self.main:
            return True
        top = self.main[0]
        if top == self.pinned or not is_kana(top) or not any(is_kanji(ch) for ch in self.pinned):
            return True
        user_cand = self.user[0] if self.user else None
        if not any(any(is_kanji(ch) for ch in c) for c in self.main if c != user_cand):
            return True
        p_top = self.probs.get(top, 0.0)
        if p_top < PINNED_KANA_PROB or p_top < PINNED_KANA_RATIO * self.probs.get(self.pinned, 0.0):
            return True
        return same_word(self.reading, top, self.pinned)

    def user_fits(self):
        """登録した語をここで前に出してよいか。辞書に同音の漢字候補がある読みで 1 位がひらがなのまま(「しようか」を
        動詞の「しよう+か」と読んだ場面など)のときだけ前に出さない。辞書にそもそも漢字候補がない未知語・造語・
        外来語・短縮よみや、単体の手動登録語は常に前に出す。"""
        cand, _, key = self.user[:3]
        how = self.user[4] if len(self.user) > 4 else ""
        if is_symbols(key):  # 記号の読み(・・・ → …)は漢字になりようがない。登録したとおりに出す
            return True
        rest = self.reading[len(key):]
        if not rest and how == "手動登録":
            return True
        if self.pinned == cand and self.forced:
            return True
        top = next((c for c in self.main if c != cand), "")
        core = top[:len(top) - len(rest)] if rest and top.endswith(rest) else top
        if any(is_kanji(ch) for ch in core) or any("\u30A1" <= ch <= "\u30FC" for ch in core):
            return True
        if not rest and not any(is_kanji(ch) for ch in cand):
            return True
        # 辞書側にこの区間の漢字候補が 1 つも無い(未知語・略語)なら、かな 1 位は単なる辞書未登録なので登録語を出す
        has_kanji_alt = any(
            any(is_kanji(ch) for ch in (c[:len(c) - len(rest)] if rest and c.endswith(rest) else c))
            for c in self.main if c != cand
        )
        return not has_kanji_alt

    def user_ai_holds_back(self):
        """Exner LM が文脈から別の候補に高い確信を持っているか。単語単体の変換(前文脈なし・1 文節・助詞なし)や、
        人が繰り返し使って頻度(n >= USER_FORCE_FREQ)が上がった語・学習で固定された語では抑えない。"""
        cand, n, key = self.user[:3]
        if n >= USER_FORCE_FREQ or self.pinned == cand:
            return False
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
        out = self._filter_suppressed(self.extras.arrange(self.main, self.pinned if fit else None))
        self.held_back = not fit and self.pinned in out
        if self.held_back:
            out.remove(self.pinned)
            out.insert(1 if len(out) > 1 else 0, self.pinned)
        if self.user and self.user[0] in out:
            cand, n = self.user[:2]
            if self.pinned == cand and fit:
                out.remove(cand)
                out.insert(0, cand)
            elif self.probs is not None and self.ai_saw_user and not is_symbols(self.user[2]):
                if cand not in self.probs or not self.user_fits():
                    out.remove(cand)
                    out.append(cand)
                elif self.user_ai_holds_back():
                    # 文脈で別候補が優位なときも末尾に埋めず 2 番目に置き、すぐ選べるようにする
                    out.remove(cand)
                    out.insert(1 if out else 0, cand)
                else:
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
        self.app_modes = {}  # client → bool (per_app_mode 有効時のアプリごとのオン/オフ状態)
        self.context, self.client = "", None
        self.cache = OrderedDict()  # (読みのタプル, 文脈, 自動で区切るか) → 変換と AI の結果
        self.prefetch_timer = None
        self.ready_timer = None  # 組み立てた語を、次の入力を待たずに登録するための待ち
        self.rect = None  # 入力中の文字の画面上の位置 (左, 上, 右, 下)
        self.shift_seen = False  # Shift だけが押された。次のキーが Shift なしならタップとみなす
        self.alt_tap_candidate = None  # 左右 Alt 単押し検出用 (vk, 時刻)
        self.undo_commit_info = None  # 直前の確定の取り消し用(Ctrl+BackSpace)
        self.pending_delete_back = 0  # フロントエンド側で直前の確定文字を消す文字数
        self.recent_surface_to_reading = OrderedDict()  # 再変換用のメモリ内逆引き (最大 64 件、ファイル保存なし)
        self.dict_prefill = ""  # Ctrl+F7 単語登録を開くときに「語」欄へあらかじめ入れる文字列
        self.tray_menu_pos = None  # タスクバーの「あ/A」右クリックメニューの表示座標 (x, y)
        try:
            with open(DICT_PATH, encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            raw = {}
        force = raw.pop("_force", {}) if isinstance(raw, dict) else {}
        self.learned = raw if isinstance(raw, dict) else {}
        self.forced = {r: dict(cs) for r, cs in force.items() if isinstance(cs, dict)} if isinstance(force, dict) else {}
        self.user_words = UserWords(USER_WORDS_PATH)
        # Space の幅を直前の文字に合わせるため: 最後に自分が入れた文字 (文字, 時刻)、アプリの知らせたカーソルの前の文章、
        # いまの Space を TEST で受け取ると答えたか
        self.tail, self.before, self.space_tested = None, "", False
        self.assembler = Assembler(self.on_assembled, on_pieces=self.forget_pieces,
                                   on_replaced=self.drop_early)
        self.commit_info = {}  # client → 最後の確定 {"text", "kind", "segs", "t"}(組み立ての検出用)
        self.last_segs = None
        self.last_undo = []
        self.reset()

    @property
    def ai_enabled(self):
        return bool(self.settings["ai_enabled"])

    @property
    def live_enabled(self):
        return bool(self.settings["live_conversion"])

    @property
    def kana_mode(self):
        """かな入力(JIS のかなの刻印どおり)。オフならローマ字入力。"""
        return bool(self.settings["kana_input"])

    @property
    def secret_mode(self):
        return bool(self.settings["secret_mode"])

    @property
    def suggest_enabled(self):
        return bool(self.settings["suggest_enabled"]) and not self.secret_mode

    @property
    def calc_enabled(self):
        return bool(self.settings["calc_enabled"])

    def reset(self):
        self.romaji = Romaji(settings=self.settings)
        self.resized = False  # 手で文節の区切りを動かしたか(変換中の組み立て判定用)
        self.segments, self.focus, self.key = None, 0, None
        self.waiting, self.commit_when_ready = False, False
        self.hold_text, self.pending_commit = "", ""
        self.live, self.live_key = None, None
        self.live_settled = None  # 手が止まったときの読み: この読みの変換は最後の文節まで見せる
        self.live_heads = []       # 届いた結果ごとの先頭の文節 (読み, 表記)。先頭を自動で確定するかを見る
        self.split_cycle = None
        self.split_want = None  # 区切り替えの案で選ぶ表記(変換が届いたら、その候補を選ぶ)
        self.kana_view = None
        self.english = False
        self.caps = 0  # 入力中に続けて打った大文字の数
        self.suggestions = []     # 予測候補 [(表記, 説明)]
        self.suggest_idx = -1     # 予測候補を選んでいる番号(-1 は未選択)

    def composing(self):
        return self.segments is not None or self.waiting or not self.romaji.empty()

    # ---- 入力方式とのやりとり
    def _switch_client(self, client):
        if client == self.client:
            return
        if self.settings["per_app_mode"] and self.client is not None:
            self.app_modes[self.client] = self.enabled
        self.end_trace("abandon", "")
        self.reset()
        self.client, self.context, self.tail = client, "", None
        self.undo_commit_info = None
        if self.settings["per_app_mode"]:
            want = self.app_modes.get(client, bool(self.settings["start_on"]))
            if want != self.enabled:
                self.enabled = want
                self.on_change("mode")

    def handle(self, client, line):
        """パイプで届いた1行を処理して応答を返す。"""
        parts = line.split("\t")
        cmd = parts[0]
        with self.lock:
            if cmd == "TEST":
                if self.settings["per_app_mode"] and client and client != self.client:
                    self._switch_client(client)
                vk, mods = int(parts[1]), int(parts[2])
                ch = unescape(parts[3]) if len(parts) > 3 else None
                self._track_alt_down(vk, mods)
                want = self.wants(vk, mods, ch, client=client)
                if vk == VK_SPACE:
                    self.space_tested = want
                if not want and not self.composing():
                    self.forget_tail(vk)
                    self.note_after(client, vk, mods)
                    self.last_test = (client, vk, mods, time.monotonic())
                return "1" if want else "0"
            if cmd in ("KEY", "KEY_EX"):
                lt, self.last_test = self.last_test, None  # 比べるのは、すぐ前に来た TEST だけ
                exner_lm.touch()  # しばらく打たずに手放していたら、裏で読み直し始める
                self._switch_client(client)
                doc = unescape(parts[3]) if len(parts) > 3 else None
                ch = unescape(parts[4]) if len(parts) > 4 else None
                if not self.composing() and doc:
                    self.context = doc[-CONTEXT_CHARS:]  # 文書の実際の文章
                self.before = doc or ""
                vk, mods = int(parts[1]), int(parts[2])
                self._track_alt_down(vk, mods)
                # macOS・Linux はキーの場所を JIS 配列の VK にして 6 つ目に付けて送る(かな入力で使う)
                self.key_pos = int(parts[5]) if len(parts) > 5 and parts[5].isdigit() else None
                if not self.composing() and not self.wants(vk, mods, ch, client=client):
                    self.forget_tail(vk)
                    if not (lt and lt[:3] == (client, vk, mods) and time.monotonic() - lt[3] < 1.0):
                        self.note_after(client, vk, mods)
                if self.trace is None:
                    self.start_trace(client, doc)
                eat = self.on_key(vk, mods, ch)
                self.after_key(client, vk, mods)
                self.space_tested = False
                return self.state_ex(eat) if cmd == "KEY_EX" else self.state(eat)
            if cmd == "MOD_UP":
                vk = int(parts[1]) if len(parts) > 1 and parts[1].lstrip("-").isdigit() else 0
                self._on_mod_up(vk)
                return "OK"
            if cmd == "RECONVERT":
                sel = unescape(parts[1]) if len(parts) > 1 else ""
                doc = unescape(parts[2]) if len(parts) > 2 else ""
                self._switch_client(client)
                ok = self.reconvert(sel, doc)
                return self.state_ex(ok)
            if cmd == "CLICK_CAND":
                idx = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else -1
                changed = self.click_candidate(idx)
                if changed and self.client:
                    self.push(self.client)
                return "1" if changed else "0"
            if cmd == "CLICK_SEG":
                idx = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else -1
                changed = self.click_segment(idx)
                if changed and self.client:
                    self.push(self.client)
                return "1" if changed else "0"
            if cmd == "PAGE":
                delta = int(parts[1]) if len(parts) > 1 and parts[1].lstrip("+-").isdigit() else 1
                changed = self.turn_page(1 if delta >= 0 else -1)
                if changed and self.client:
                    self.push(self.client)
                return "1" if changed else "0"
            if cmd == "OPEN_SETTINGS":
                self.on_change("open_settings")
                return "OK"
            if cmd == "OPEN_DICT":
                self.dict_prefill = unescape(parts[1]).strip() if len(parts) > 1 else ""
                self.on_change("open_dict")
                return "OK"
            if cmd == "TRAY_MENU":
                if len(parts) >= 3 and parts[1].lstrip("-").isdigit() and parts[2].lstrip("-").isdigit():
                    self.tray_menu_pos = (int(parts[1]), int(parts[2]))
                else:
                    self.tray_menu_pos = None
                self.on_change("tray_menu")
                return "OK"
            if cmd == "TOGGLE_SETTING":
                k = parts[1] if len(parts) > 1 else ""
                if k in ("ai_enabled", "live_conversion", "secret_mode", "kana_input"):
                    self.settings[k] = not bool(self.settings[k])
                    self.on_change("mode")
                return "OK"
            if cmd == "MODE":  # 日本語入力がオンか(入力方式が Windows のタスクバーの「あ/A」に知らせる)
                return "1" if self.enabled else "0"
            if cmd == "SETMODE":  # タスクバーの「あ/A」を押されたなど、Windows の側でオン/オフが変わった
                if self.settings["per_app_mode"] and client:
                    self.app_modes[client] = parts[1:2] == ["1"]
                self.set_enabled(parts[1:2] == ["1"])
                return "OK"
            if cmd == "STATE":
                return self.state(True) if client == self.client else "0\t\t"
            if cmd == "STATE_EX":
                return self.state_ex(True) if client == self.client else "0\t\t\t0\t0\t0"
            if cmd == "RECT":
                if client == self.client:
                    self.rect = tuple(int(v) for v in parts[1:5])
                    self.on_change("view")
                return "OK"
            if cmd in ("FOCUS", "ENDED"):
                if client == self.client and not self.composing() and client in self.assembler.chain:
                    self.observe_commit(client, None)
                    self.assembler.finish(client)
                if cmd == "FOCUS":
                    self.shift_seen = False
                    self.alt_tap_candidate = None
                    self.tail = None
                    self.undo_commit_info = None
                if client == self.client:
                    self.end_trace("abandon", "")
                    self.reset()  # 入力中だった文字はアプリにそのまま残る
                    if cmd == "FOCUS":
                        self.context = ""
                    self.on_change("view")
                elif cmd == "FOCUS" and self.settings["per_app_mode"] and client:
                    self._switch_client(client)
                return "OK"
        return "OK"

    def _caret_offset(self, disp):
        if not disp:
            return 0
        if self.segments is not None:
            return sum(len(s.text) for s in self.segments[:self.focus])
        if self.kana_view is not None or (self.live_enabled and self.live is not None) or self.suggest_idx >= 0:
            return len(disp)
        return min(len(disp), self.romaji.caret())

    def state(self, eat):
        commit, self.pending_commit = self.pending_commit, ""
        self.pending_delete_back = 0
        if commit:
            self.tail = (commit[-1], time.monotonic())
        self.on_change("view")
        return f"{1 if eat else 0}\t{escape(commit)}\t{escape(self.display_text())}"

    def state_ex(self, eat):
        commit, self.pending_commit = self.pending_commit, ""
        del_back, self.pending_delete_back = self.pending_delete_back, 0
        if commit:
            self.tail = (commit[-1], time.monotonic())
        disp = self.display_text()
        caret = self._caret_offset(disp)
        focus_len = len(self.segments[self.focus].text) if self.segments is not None else 0
        self.on_change("view")
        return f"{1 if eat else 0}\t{escape(commit)}\t{escape(disp)}\t{caret}\t{del_back}\t{focus_len}"

    def forget_tail(self, vk):
        """アプリに渡すキー(矢印・BackSpace・Enter など)で、カーソルの前の文字が変わりうる。"""
        if vk not in VK_SHIFTS and vk not in VK_ALTS:
            self.tail = None
            self.undo_commit_info = None

    def display_text(self):
        if self.kana_view is not None:
            return self.kana_view_text()
        if self.segments is not None:
            return "".join(s.text for s in self.segments)
        if self.waiting and self.hold_text:  # 文節の区切り直し中は前の表示のまま
            return self.hold_text
        if 0 <= self.suggest_idx < len(self.suggestions):
            return self.suggestions[self.suggest_idx][0]
        if self.live_enabled and not self.waiting:
            return self.live_text()
        return self.romaji.text()

    def kana_view_text(self):
        vk, i = self.kana_view
        forms = fkey_forms(vk, self.romaji.kana, self.romaji.raw())
        return forms[i % len(forms)]

    def live_text(self):
        """ライブ変換の表示。今の読みの変換が出ていればそれを、まだなら前の変換のうち今も読みが合う文節を
        変換のまま見せ、残り(打ち足した分)はかなで見せる。"""
        kana, pending = self.romaji.kana, self.romaji.pending
        if self.live is None or not self.romaji.at_end():
            return self.romaji.text()
        reading, segs = self.live
        done, at = [], 0
        for s in segs:
            if not kana.startswith(s.reading, at):
                break
            done.append(s)
            at += len(s.reading)
        if done and len(done) == len(segs) and self.live_settled != reading:
            at -= len(done.pop().reading)
        return "".join(s.text for s in done) + kana[at:] + pending

    def update_suggestions(self):
        """予測候補(サジェスト)を更新する。"""
        if not self.suggest_enabled or self.segments is not None or self.kana_view is not None or self.romaji.pending:
            self.suggestions, self.suggest_idx = [], -1
            return
        kana = self.romaji.kana
        if len(kana) < 2:
            self.suggestions, self.suggest_idx = [], -1
            return
        out, seen = [], set()
        for r, w, _n in self.user_words.suggest(kana, limit=5):
            if w not in seen:
                seen.add(w)
                note = "予測" if r != kana else ("手動登録" if self.user_words.how(r, w) == "manual" else "自動登録")
                out.append((w, note))
        if len(out) < 5:
            # 覚えた変換の前方一致(読みがまだ続きがあるものを補完候補に出す)
            learned_hits = []
            for r, counts in self.learned.items():
                if r.startswith(kana) and len(r) > len(kana) and counts:
                    best = next(reversed(counts))
                    if counts[best] >= LEARN_MIN_PICKS and best not in seen:
                        learned_hits.append((counts[best], -len(r), best))
            learned_hits.sort(reverse=True)
            for _cnt, _lr, w in learned_hits[:5 - len(out)]:
                seen.add(w)
                out.append((w, "予測"))
        if len(out) < 5:
            for w, note in symbols.date_time_candidates(kana)[:2]:
                if w not in seen:
                    seen.add(w)
                    out.append((w, note))
        self.suggestions = out[:5]
        if self.suggest_idx >= len(self.suggestions):
            self.suggest_idx = -1

    def view(self):
        """候補ウィンドウの中身。変換中、または予測候補があるときに出す。"""
        with self.lock:
            if not self.composing():
                return None
            if self.segments is None:
                if self.suggest_enabled and self.suggestions:
                    cands = [(i + 1, c, i == self.suggest_idx, False, note)
                             for i, (c, note) in enumerate(self.suggestions)]
                    return {"segs": [], "cands": cands, "note": "", "rect": self.rect,
                            "page": "Tab で予測選択", "suggest": True}
                return None
            seg = self.segments[self.focus]
            start = seg.idx // PAGE_SIZE * PAGE_SIZE  # 選んでいる候補のあるページを出す
            cands = [(i - start + 1, c, i == seg.idx, seg.ai_moved and i == 0, seg.note(c))
                     for i, c in enumerate(seg.cands) if start <= i < start + PAGE_SIZE]
            segs = [(s.text, i == self.focus) for i, s in enumerate(self.segments)] if len(self.segments) > 1 else []
            return {"segs": segs, "cands": cands, "note": "", "rect": self.rect,
                    "page": f"{seg.idx + 1}/{len(seg.cands)}"}

    # ---- マウス操作・ページ送り・再変換
    def click_candidate(self, page_offset):
        """候補ウィンドウの page_offset(0..8)番目をクリックした。"""
        if not (0 <= page_offset < PAGE_SIZE):
            return False
        if self.segments is None:
            if self.suggest_enabled and page_offset < len(self.suggestions):
                self.commit_text(self.suggestions[page_offset][0], "suggest")
                return True
            return False
        seg = self.segments[self.focus]
        i = seg.idx // PAGE_SIZE * PAGE_SIZE + page_offset
        if i >= len(seg.cands):
            return False
        already = (seg.idx == i)
        seg.idx, seg.touched = i, True
        if len(self.segments) == 1 or already or self.focus == len(self.segments) - 1:
            self.commit()
        else:
            self.focus += 1
            self.on_change("view")
        return True

    def click_segment(self, seg_idx):
        if self.segments is None or not (0 <= seg_idx < len(self.segments)):
            return False
        self.focus = seg_idx
        self.on_change("view")
        return True

    def turn_page(self, delta):
        """候補ページを前(-1)・次(+1)へめくる。"""
        if self.segments is None:
            return False
        seg = self.segments[self.focus]
        total = len(seg.cands)
        if total <= PAGE_SIZE:
            return False
        pages = (total + PAGE_SIZE - 1) // PAGE_SIZE
        cur_page = seg.idx // PAGE_SIZE
        nxt_page = (cur_page + delta) % pages
        seg.idx = min(nxt_page * PAGE_SIZE, total - 1)
        seg.touched = True
        self.on_change("view")
        return True

    def _known_reverse_readings(self):
        """再変換用: 既知の {表記: 読み} 逆引き表を作る(直近の確定・ユーザー辞書・学習辞書)。"""
        known = {}
        for r, counts in self.learned.items():
            for w in counts:
                known.setdefault(w, r)
        for r, w, info in self.user_words.items():
            if info.get("pos") != "抑制単語":
                known[w] = r
        known.update(self.recent_surface_to_reading)
        return known

    def reconvert(self, selected_text, before_doc=""):
        """選択された確定済み文字列 selected_text を読みに戻して再変換を始める。"""
        text = (selected_text or "").strip("\r\n")
        if not text or len(text) > 64:
            return False
        if self.composing():
            self.commit()
        reading = self.converter.estimate_reading(text, self._known_reverse_readings())
        if not reading:
            return False
        self.reset()
        if before_doc:
            self.context = before_doc[-CONTEXT_CHARS:]
        self.romaji.kana = reading
        self.start_conversion([reading], auto=True)
        return True

    def can_undo_commit(self, client):
        u = self.undo_commit_info
        if not u or u.get("client") != client or not u.get("text"):
            return False
        if time.monotonic() - u.get("t", 0) > UNDO_WINDOW:
            self.undo_commit_info = None
            return False
        after = self.after.get(client)
        if after and (after["bs"] or after["del"] or after["undo"]):
            return False
        return True

    def undo_last_commit(self):
        """Ctrl+BackSpace: 直前の確定を取り消して変換状態(または入力状態)に戻す。"""
        u, self.undo_commit_info = self.undo_commit_info, None
        if not u:
            return False
        text = u["text"]
        self.pending_delete_back = len(text)
        if u.get("learned_undo"):
            self.forget_pieces(u["learned_undo"])
        self.commit_info.pop(u["client"], None)
        self.context = u.get("prev_context", "")
        self.reset()
        readings = u.get("readings") or []
        if readings:
            self.romaji.kana = "".join(readings)
            if u.get("was_converted"):
                self.hold_text = text
                self.split_want = list(u.get("chosen") or ()) or None
                auto = len(readings) == 1 and not u.get("was_resized")
                self.start_conversion(readings, auto=auto)
            else:
                self.update_suggestions()
        return True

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
            if self.settings["per_app_mode"] and self.client:
                self.app_modes[self.client] = enabled
        self.on_change("mode")

    def _track_alt_down(self, vk, mods):
        if self.settings["alt_tap_mode"] != "alt":
            self.alt_tap_candidate = None
            return
        if vk in (VK_LALT, VK_RALT):
            if not (mods & (SHIFT | CTRL | WIN)):
                self.alt_tap_candidate = (vk, time.monotonic())
            else:
                self.alt_tap_candidate = None
        elif vk not in VK_ALTS:
            self.alt_tap_candidate = None

    def _on_mod_up(self, vk):
        if self.settings["alt_tap_mode"] != "alt" or not self.alt_tap_candidate:
            return
        cand_vk, t0 = self.alt_tap_candidate
        self.alt_tap_candidate = None
        if time.monotonic() - t0 > 0.6:
            return
        target = vk if vk in (VK_LALT, VK_RALT) else cand_vk
        if target == VK_LALT:
            self.set_enabled(False)
        elif target == VK_RALT:
            self.set_enabled(True)

    # ---- キー
    @staticmethod
    def is_toggle(vk, mods):
        return vk in VK_HANKAKU or (vk == VK_OEM_3 and bool(mods & ALT) and not bool(mods & (CTRL | WIN)))

    def mode_action(self, vk, mods):
        """オン/オフ切り替えキーなら 'toggle' / 'on' / 'off' を返す。該当しなければ None。"""
        if self.is_toggle(vk, mods):
            return "toggle"
        # Ctrl+Space
        if vk == VK_SPACE and (mods & CTRL) and not (mods & (SHIFT | ALT | WIN)):
            csm = self.settings["toggle_ctrl_space"]
            if csm == "on" or (csm == "auto" and is_us_keyboard()):
                return "toggle"
        # Shift+CapsLock または JIS 英数キー (0xF0)
        if self.settings["toggle_shift_caps"]:
            if vk == VK_DBE_ALPHANUMERIC and not (mods & (CTRL | ALT | WIN)):
                return "toggle"
            if vk == VK_CAPITAL and (mods & SHIFT) and not (mods & (CTRL | ALT | WIN)):
                return "toggle"
        # 未入力時の 変換 / 無変換 / カタカナひらがな
        if not self.composing() and not (mods & (SHIFT | CTRL | ALT | WIN)):
            hm = self.settings["henkan_muhenkan_mode"]
            if hm == "mac":
                if vk == VK_NONCONVERT:
                    return "off"
                if vk in (VK_CONVERT, VK_DBE_HIRAGANA, VK_KANA):
                    return "on"
            else:
                if vk in (VK_DBE_HIRAGANA, VK_DBE_KATAKANA, VK_KANA) and not self.enabled:
                    return "on"
        return None

    def watch_shift(self, vk, mods):
        """Shift のタップ(Shift だけを押して離す)で英字の語を終える。1 回のキーで何度呼んでも同じになるように書く
        (Windows は TEST と KEY の両方でここを通る)。"""
        if vk in VK_SHIFTS:
            self.shift_seen = True
            return
        if self.shift_seen and not mods & SHIFT:
            self.english = False
        self.shift_seen = False

    def wants(self, vk, mods, explicit_ch=None, client=None):
        """このキーを受け取るか。受け取らないキーはそのままアプリに届く。"""
        if self.mode_action(vk, mods) is not None:
            return True
        if not self.enabled:
            return False
        self.watch_shift(vk, mods)
        if self.composing():
            return True  # 入力中のキーはすべてこちらで扱う
        # 確定直後の取り消し (Ctrl+BackSpace)
        if vk == VK_BACK and (mods & CTRL) and not (mods & (SHIFT | ALT | WIN)):
            if self.can_undo_commit(client or self.client):
                return True
        # 単語登録ショートカット (Ctrl+F7: IME オン時のみ受け取り、オフ時はアプリにそのまま渡す)
        if vk == VK_F7 and (mods & CTRL) and not (mods & (SHIFT | ALT | WIN)):
            return True
        if mods & (CTRL | ALT | WIN):
            return False
        if vk == VK_SPACE:  # 半角と決まっていればアプリに任せる。自動は直前の文字を見る KEY で決めるので、ひとまず受け取る
            mode = self.settings["space_mode"]
            return mode == "auto" or (mode == "full") != bool(mods & SHIFT)
        if vk in NUMPAD or self.literal(vk, mods, explicit_ch):
            return False
        ch = self.typed(vk, mods, explicit_ch)
        # Shift で打った大文字は英字の語の始まりとして受け取る(Push)。Caps Lock の大文字はアプリにそのまま渡す
        return ch is not None and not (ch.isupper() and mods & CAPS)

    def _translate_ctrl_shortcut(self, vk, mods, converting, explicit_ch=None):
        """Ctrl キー操作をプリセット(google / msime / atok / macos)に応じて内部アクション名または仮想キーへ変換する。
        戻り値: ('vk', new_vk, new_mods) | ('partial',) | ('forget',) | ('split',) | ('resize', delta) | ('focus', delta) | None"""
        if not (mods & CTRL) or (mods & (ALT | WIN)):
            return None
        shift = bool(mods & SHIFT)
        preset = self.settings["keymap_preset"] or "google"
        pos = getattr(self, "key_pos", None)
        is_slash = (vk == 0xBF) or (explicit_ch == "/") or (pos == 0xBF and explicit_ch in (None, "", "/"))

        # Ctrl+/ (変換中): 近くの別の文節区切り案へ切り替え(標準キーと競合しない補助ショートカット)
        if converting and is_slash and not shift:
            return ("split",)

        if not self.settings["ctrl_shortcuts"]:
            return None

        # Shift+Ctrl+Delete / Ctrl+Delete: 覚えた変換の 1 件削除
        if converting and vk == VK_DELETE:
            return ("forget",)
        # ATOK の Ctrl+Shift+← / Ctrl+Shift+→: 文節伸縮
        if converting and shift and preset == "atok":
            if vk == VK_LEFT:
                return ("resize", -1)
            if vk == VK_RIGHT:
                return ("resize", 1)
        if shift:
            return None

        # 全プリセット共通の特殊キー + Ctrl
        if vk == VK_BACK:
            return ("vk", VK_BACK, 0)
        if vk == VK_RETURN:
            return ("vk", VK_RETURN, 0)  # Ctrl+Enter: 全文確定(MS-IME・Google・ATOK 共通)
        if vk == VK_DOWN:
            return ("partial",) if converting else ("vk", VK_END, 0)  # 変換中の Ctrl+↓ は部分確定
        if vk == VK_UP:
            return ("vk", VK_UP if converting else VK_HOME, 0)
        if vk == VK_LEFT:
            return ("vk", VK_HOME, 0)  # Ctrl+←: 先頭へ移動 / 先頭文節へ移動
        if vk == VK_RIGHT:
            return ("vk", VK_END, 0)   # Ctrl+→: 末尾へ移動 / 末尾文節へ移動
        if vk == 0xDB and explicit_ch in (None, "", "["):  # Ctrl+[ -> Esc
            return ("vk", VK_ESCAPE, 0)

        ch = chr(vk) if 0x41 <= vk <= 0x5A else ""

        if preset == "macos":
            # macOS 標準(ことえり): 変換中も Ctrl+J/K/L/; は文字種変換、文節伸縮は Ctrl+I/O(または Ctrl+Q/W)
            if converting and ch in ("I", "Q"):
                return ("resize", -1)
            if converting and ch in ("O", "W"):
                return ("resize", 1)
            if converting and ch in ("B", "S"):
                return ("focus", -1)
            if converting and ch in ("F", "D"):
                return ("focus", 1)
            mac_map = {
                "H": (VK_BACK, 0), "D": (VK_DELETE, 0),
                "B": (VK_LEFT, 0), "F": (VK_RIGHT, 0),
                "A": (VK_HOME, 0), "E": (VK_END, 0),
                "N": (VK_DOWN, 0), "X": (VK_DOWN, 0) if converting else None,
                "P": (VK_UP, 0) if converting else (VK_F9, 0),
                "M": (VK_RETURN, 0), "G": (VK_ESCAPE, 0),
                "J": (VK_F6, 0), "K": (VK_F7, 0), "L": (VK_F9, 0),
                "U": (VK_F6, 0), "I": (VK_F7, 0), "O": (VK_F8, 0), "T": (VK_F10, 0),
            }
            if (vk in (0xBB, 0xBA) and explicit_ch in (None, "", ";", ":")) or explicit_ch in (";", ":"):
                return ("vk", VK_F10, 0)
            if ch in mac_map and mac_map[ch] is not None:
                return ("vk", *mac_map[ch])
            return None

        if preset == "atok":
            if converting and ch == "N":
                return ("partial",)
            if converting and ch == "K":
                return ("resize", -1)
            if converting and ch == "L":
                return ("resize", 1)
            if converting and ch in ("S", "B"):
                return ("focus", -1)
            if converting and ch in ("D", "F"):
                return ("focus", 1)
            atok_map = {
                "U": (VK_F6, 0), "I": (VK_F7, 0), "O": (VK_F8, 0), "P": (VK_F9, 0), "T": (VK_F10, 0),
                "H": (VK_BACK, 0), "G": (VK_ESCAPE if converting else VK_DELETE, 0),
                "M": (VK_RETURN, 0), "J": (VK_RETURN, 0),
                "S": (VK_LEFT, 0), "B": (VK_LEFT, 0),
                "F": (VK_RIGHT, 0), "D": (VK_RIGHT, 0),
                "A": (VK_HOME, 0),
                "E": (VK_UP, 0) if converting else (VK_END, 0),
                "X": (VK_SPACE, 0) if converting else (VK_END, 0),
                "K": (VK_LEFT, 0), "L": (VK_RIGHT, 0),
            }
            if ch in atok_map:
                return ("vk", *atok_map[ch])
            return None

        # google / msime 標準
        if converting and ch == "K":
            return ("resize", -1)
        if converting and ch == "L":
            return ("resize", 1)
        if converting and ch in ("B", "S"):
            return ("focus", -1)
        if converting and ch in ("D", "F"):
            return ("focus", 1) if ch == "D" or preset == "google" else ("vk", VK_END, 0)
        if converting and ch == "N" and preset == "msime":
            return ("partial",)
        std_map = {
            "U": (VK_F6, 0), "I": (VK_F7, 0), "O": (VK_F8, 0), "P": (VK_F9, 0), "T": (VK_F10, 0),
            "H": (VK_BACK, 0), "D": (VK_DELETE, 0), "G": (VK_ESCAPE if converting else VK_DELETE, 0),
            "Z": (VK_ESCAPE, 0),
            "M": (VK_RETURN, 0), "J": (VK_RETURN, 0),
            "B": (VK_LEFT, 0), "S": (VK_LEFT, 0), "F": (VK_RIGHT, 0),
            "K": (VK_LEFT, 0), "L": (VK_RIGHT, 0),
            "A": (VK_HOME, 0), "E": (VK_UP if (converting and preset == "msime") else VK_END, 0),
            "N": (VK_DOWN, 0), "X": (VK_DOWN if converting else VK_END, 0),
        }
        if ch in std_map:
            return ("vk", *std_map[ch])
        return None

    def on_key(self, vk, mods, explicit_ch=None):
        if not self.wants(vk, mods, explicit_ch):
            return False
        act = self.mode_action(vk, mods)
        if act is not None:
            self.set_enabled(not self.enabled if act == "toggle" else (act == "on"))
            return True
        if vk == VK_F7 and (mods & CTRL) and not (mods & (SHIFT | ALT | WIN)):
            self.dict_prefill = (self.segments[self.focus].text if self.segments is not None
                                 else (self.display_text() if self.composing() else ""))
            self.on_change("open_dict")
            return True
        if not self.composing():
            if vk == VK_BACK and (mods & CTRL) and self.can_undo_commit(self.client):
                return self.undo_last_commit()
            if vk == VK_SPACE:
                space = self.space(mods)
                if space == " " and not self.space_tested:
                    self.tail = (space, time.monotonic())
                    return False  # 半角はアプリに入れてもらう。TEST で受け取ると答えたとき(Windows)だけ、こちらで入れる
                self.pending_commit = space
                self.context = (self.context + space)[-CONTEXT_CHARS:]
                return True

        self.undo_commit_info = None
        lit = self.literal(vk, mods, explicit_ch)
        if mods & (CTRL | ALT | WIN) and not lit:
            mapped = self._translate_ctrl_shortcut(vk, mods, self.segments is not None, explicit_ch)
            if mapped is None:
                return True  # 未割り当ての Ctrl などは無視する(誤って確定・削除しない)
            if mapped[0] == "partial":
                self.commit_partial()
                return True
            if mapped[0] == "forget":
                self.forget_selected_candidate()
                return True
            if mapped[0] == "split":
                self.cycle_split()
                return True
            if mapped[0] == "resize":
                self.resize(mapped[1])
                return True
            if mapped[0] == "focus":
                if self.segments is not None:
                    self.focus = max(0, min(len(self.segments) - 1, self.focus + mapped[1]))
                return True
            _, vk, mods = mapped
            explicit_ch = None

        if self.waiting and self.segments is None:  # 変換結果待ち
            if vk == VK_RETURN:
                self.commit_when_ready = True  # 届いたらそのまま確定(かなで確定しない)
            elif vk == VK_ESCAPE:
                self.waiting, self.key = False, None
            return True
        if lit:
            if self.segments is not None and vk in range(0x61, 0x6A) and self.pick_number(vk - 0x60):
                return True
            if self.segments is not None:
                self.commit()  # 変換中・F6〜F10 の表示中なら、確定して続ける
            elif self.kana_view is not None:
                self.commit_text(self.kana_view_text(), FKEYS[self.kana_view[0]])
            elif self.live_enabled and self.settings["live_auto_commit"] and len(self.romaji.kana) >= LIVE_AUTO_COMMIT_MIN_KANA:
                self.commit_live_head()
            self.romaji.add_letter(lit)
            self.update_suggestions()
            self.schedule_prefetch()
            return True
        if self.segments is not None:
            self.on_key_converting(vk, mods, explicit_ch)
            return True
        if self.kana_view is not None:
            self.on_key_kana_view(vk, mods, explicit_ch)
            return True
        # ---- 未確定(ひらがな打鍵中)のキー処理
        if vk == VK_NONCONVERT:
            self.romaji.flush()
            self.kana_view = (NONCONVERT_CYCLE[0], 0)
            self.suggestions, self.suggest_idx = [], -1
            if self.prefetch_timer:
                self.prefetch_timer.cancel()
            return True
        if vk in (VK_DBE_HIRAGANA, VK_KANA):
            self.romaji.flush()
            self.kana_view = (VK_F6, 0)
            self.suggestions, self.suggest_idx = [], -1
            return True
        if vk == VK_DBE_KATAKANA:
            self.romaji.flush()
            self.kana_view = (VK_F7, 0)
            self.suggestions, self.suggest_idx = [], -1
            return True
        if vk == VK_TAB:
            if self.suggest_enabled and self.suggestions:
                step = -1 if (mods & SHIFT) else 1
                if self.suggest_idx < 0:
                    self.suggest_idx = len(self.suggestions) - 1 if step < 0 else 0
                else:
                    self.suggest_idx = (self.suggest_idx + step) % len(self.suggestions)
                return True
            # 予測候補が出ていないときの Tab は未変換確定ではなく通常の変換を開始する(標準 IME の PredictAndConvert)
            self.suggestions, self.suggest_idx = [], -1
            self.start_conversion([self.romaji.flush()])
            return True
        if vk == VK_UP and self.suggest_enabled and self.suggestions and self.suggest_idx >= 0:
            self.suggest_idx = (self.suggest_idx - 1) % len(self.suggestions)
            return True
        if vk == VK_LEFT:
            self.suggest_idx = -1
            self.romaji.left()
            return True
        if vk == VK_RIGHT:
            self.suggest_idx = -1
            self.romaji.right()
            return True
        if vk == VK_HOME:
            self.suggest_idx = -1
            self.romaji.home()
            return True
        if vk == VK_END:
            self.suggest_idx = -1
            self.romaji.end()
            return True
        if vk == VK_DELETE:
            self.suggest_idx = -1
            self.note_live_erased()
            self.romaji.delete()
            self.live_heads = []
            self.update_suggestions()
            self.schedule_prefetch()
            return True
        ch = self.typed(vk, mods, explicit_ch)
        if ch is not None:
            if 0 <= self.suggest_idx < len(self.suggestions):
                self.commit_text(self.suggestions[self.suggest_idx][0], "suggest")
            elif (self.live_enabled and self.romaji.at_end()
                  and self.settings["live_auto_commit"]
                  and len(self.romaji.kana) >= LIVE_AUTO_COMMIT_MIN_KANA):
                self.commit_live_head()
            self.type_char(ch)
            self.update_suggestions()
            self.schedule_prefetch()
        elif vk == VK_BACK:
            if self.suggest_idx >= 0:
                self.suggest_idx = -1
                return True
            self.note_live_erased()
            self.romaji.backspace()
            self.live_heads = []
            self.update_suggestions()
            self.schedule_prefetch()
        elif vk == VK_ESCAPE:
            if self.suggest_idx >= 0:
                self.suggest_idx = -1
                return True
            self.note_live_erased()
            self.reset()
        elif vk in (VK_SPACE, VK_CONVERT, VK_DOWN):
            if vk == VK_DOWN and self.suggest_enabled and self.suggestions:
                self.suggest_idx = (self.suggest_idx + 1) % len(self.suggestions)
                return True
            self.suggestions, self.suggest_idx = [], -1
            self.start_conversion([self.romaji.flush()])
        elif vk == VK_RETURN:
            if 0 <= self.suggest_idx < len(self.suggestions):
                self.commit_text(self.suggestions[self.suggest_idx][0], "suggest")
            elif self.live_enabled and len(self.romaji.text()) >= LIVE_MIN_KANA:
                self.commit_live()
            else:
                self.commit_text(self.romaji.flush())
        elif vk in FKEYS:
            # その場では確定せず、ひらがな・カタカナ・英数にして見せる(普通の IME と同じ)。Enter で確定する
            self.romaji.flush()
            self.suggestions, self.suggest_idx = [], -1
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
        if vk == VK_NONCONVERT:
            cur_vk, _ = self.kana_view
            nxt = NONCONVERT_CYCLE[(NONCONVERT_CYCLE.index(cur_vk) + 1) % len(NONCONVERT_CYCLE)] \
                if cur_vk in NONCONVERT_CYCLE else NONCONVERT_CYCLE[0]
            self.kana_view = (nxt, 0)
        elif vk in FKEYS:
            last, i = self.kana_view
            self.kana_view = (vk, i + 1 if vk == last else 0)
        elif vk == VK_RETURN:
            self.commit_text(self.kana_view_text(), FKEYS[self.kana_view[0]])
        elif vk in (VK_SPACE, VK_CONVERT, VK_DOWN, VK_TAB):
            self.kana_view = None
            self.start_conversion([self.romaji.flush()])
        elif vk in (VK_ESCAPE, VK_BACK):
            self.kana_view = None  # ひらがなの入力に戻る
            self.update_suggestions()
            self.schedule_prefetch()
        else:
            ch = self.typed(vk, mods, explicit_ch)
            if ch is not None:
                self.commit_text(self.kana_view_text(), FKEYS[self.kana_view[0]])  # 次の文字を打ったら確定して続ける
                self.type_char(ch)
                self.update_suggestions()
                self.schedule_prefetch()

    def on_key_converting(self, vk, mods, explicit_ch=None):
        segs, seg = self.segments, self.segments[self.focus]
        shift = bool(mods & SHIFT)
        preset = self.settings["keymap_preset"] or "google"
        is_atok = (preset == "atok")

        if vk == VK_DELETE and shift:
            self.forget_selected_candidate()
        elif vk == VK_DOWN and shift:
            if not self.turn_page(1):
                seg.idx, seg.touched = (seg.idx + 1) % len(seg.cands), True
        elif vk == VK_UP and shift:
            if not self.turn_page(-1):
                seg.idx, seg.touched = (seg.idx - 1) % len(seg.cands), True
        elif vk == VK_DOWN and is_atok:
            # ATOK 標準: 変換中の ↓ は部分確定
            self.commit_partial()
        elif (vk == VK_SPACE and (not shift or is_atok)) or (vk == VK_CONVERT and not shift) \
                or vk == VK_DOWN or (vk == VK_TAB and not shift):
            seg.idx, seg.touched = (seg.idx + 1) % len(seg.cands), True
        elif (vk == VK_SPACE and shift) or (vk == VK_CONVERT and shift) \
                or vk == VK_UP or (vk == VK_TAB and shift):
            # MS-IME・Google 日本語入力・macOS 標準: Shift+Space / Shift+変換 / Shift+Tab / ↑ は前の候補へ戻る
            seg.idx, seg.touched = (seg.idx - 1) % len(seg.cands), True
        elif vk == VK_NEXT:
            self.turn_page(1)
        elif vk == VK_PRIOR:
            self.turn_page(-1)
        elif vk == VK_HOME:
            self.focus = 0
        elif vk == VK_END:
            self.focus = len(segs) - 1
        elif 0x31 <= vk <= 0x39 and not shift and not self.kana_mode and self.pick_number(vk - 0x30):
            pass  # かな入力では数字のキーはかな(ぬ・ふ…)なので、テンキーの数字だけで選べる
        elif vk == VK_LEFT and (shift != is_atok):
            # MS-IME/Google/Mac は Shift+← で文節縮小、ATOK は ← 単打で文節縮小
            self.resize(-1)
        elif vk == VK_RIGHT and (shift != is_atok):
            # MS-IME/Google/Mac は Shift+→ で文節伸長、ATOK は → 単打で文節伸長
            self.resize(+1)
        elif vk == VK_LEFT:
            self.focus = max(0, self.focus - 1)
        elif vk == VK_RIGHT:
            self.focus = min(len(segs) - 1, self.focus + 1)
        elif vk in (VK_ESCAPE, VK_BACK, VK_DELETE):
            kana, romaji = "".join(s.reading for s in segs), self.romaji
            self.reset()
            if romaji.kana == kana:
                self.romaji = romaji  # 打ったキー列も残す(F9・F10 で使う)
            else:
                self.romaji.kana = kana
            self.update_suggestions()
        elif vk == VK_NONCONVERT:
            # 無変換キー: カタカナ → 半角カナ → 半角英数 → 全角英数 → ひらがな を巡回
            start = sum(len(s.reading) for s in segs[:self.focus])
            raw_s = self.romaji.raw(start, start + len(seg.reading))
            cycle_forms = []
            for fvk in NONCONVERT_CYCLE:
                for fm in fkey_forms(fvk, seg.reading, raw_s):
                    if fm not in cycle_forms:
                        cycle_forms.append(fm)
            target = cycle_forms[(cycle_forms.index(seg.text) + 1) % len(cycle_forms)] \
                if seg.text in cycle_forms else cycle_forms[0]
            if target not in seg.cands:
                seg.main.append(target)
                seg.layout()
            if target in seg.cands:
                seg.idx, seg.touched = seg.cands.index(target), True
        elif vk in FKEYS or vk in (VK_DBE_HIRAGANA, VK_KANA, VK_DBE_KATAKANA):
            fvk = VK_F6 if vk in (VK_DBE_HIRAGANA, VK_KANA) else (VK_F7 if vk == VK_DBE_KATAKANA else vk)
            start = sum(len(s.reading) for s in segs[:self.focus])
            forms = fkey_forms(fvk, seg.reading, self.romaji.raw(start, start + len(seg.reading)))
            target = forms[(forms.index(seg.text) + 1) % len(forms)] if seg.text in forms else forms[0]
            if target not in seg.cands:
                seg.main.append(target)
                seg.layout()
            if target in seg.cands:
                seg.idx, seg.touched = seg.cands.index(target), True
        elif vk == VK_RETURN:
            self.commit()
        else:
            ch = self.typed(vk, mods, explicit_ch)
            if ch is not None:
                self.commit()  # 変換中に次の文字を打ったら確定して続ける
                self.type_char(ch)
                self.update_suggestions()
                self.schedule_prefetch()

    def forget_selected_candidate(self):
        """Shift+Delete / Ctrl+Delete: 選択中の候補の学習履歴(または自動登録語)を 1 件だけ消去する。"""
        if self.segments is None:
            return False
        seg = self.segments[self.focus]
        cand = seg.text
        removed = False
        counts = self.learned.get(seg.reading)
        if counts and cand in counts:
            counts.pop(cand, None)
            if not counts:
                self.learned.pop(seg.reading, None)
            fc = self.forced.get(seg.reading)
            if fc:
                fc.pop(cand, None)
                if not fc:
                    self.forced.pop(seg.reading, None)
            self.pool.submit(self.save_learned)
            removed = True
        if seg.user and cand == seg.user[0]:
            orig_r = seg.user[5] if len(seg.user) > 5 else seg.user[2]
            if self.user_words.how(orig_r, seg.user[3]) == "auto":
                self.user_words.remove(orig_r, seg.user[3])
                seg.user = None
                removed = True
        if removed:
            seg.learned = False
            seg.pinned = None
            seg.forced = False
            counts_now = self.learned.get(seg.reading) if len(seg.reading) >= LEARN_MIN_READING else None
            if counts_now:
                best = next(reversed(counts_now))
                if best in seg.cands and counts_now[best] >= LEARN_MIN_PICKS:
                    seg.learned = True
                    seg.pinned = best
                    seg.forced = self.forced.get(seg.reading, {}).get(best, 0) >= PINNED_FORCE_PICKS
            seg.layout()
            seg.idx = min(seg.idx, len(seg.cands) - 1)
            self.on_change("dict")
        return removed

    def commit_partial(self):
        """先頭から注目文節(0..focus)までを確定し、残りの文節は変換中のまま残す。"""
        if self.segments is None:
            return
        if self.focus >= len(self.segments) - 1 or len(self.segments) <= 1:
            self.commit()
            return
        head_segs = self.segments[:self.focus + 1]
        tail_segs = self.segments[self.focus + 1:]
        tail_readings = [s.reading for s in tail_segs]
        tail_chosen = [s.text for s in tail_segs]
        self.segments = head_segs
        self.commit()  # pending_commit に head が入り、context も更新され、いったん reset される
        self.undo_commit_info = None
        self.romaji.kana = "".join(tail_readings)
        self.segments = tail_segs
        for i, s in enumerate(self.segments):
            if tail_chosen[i] in s.cands:
                s.idx = s.cands.index(tail_chosen[i])
        self.focus = 0
        if self.client is not None:
            self.start_trace(self.client, None)
            self.trace["chained"] = True
            self.trace["started"] = True

    def space(self, mods):
        """入力中でないときの Space で入れる空白。自動のときは直前の文字の幅に合わせ、分からなければ全角。Shift は逆の幅。"""
        mode = self.settings["space_mode"]
        full = mode == "full" or mode == "auto" and not is_half(self.char_before())
        return FULL_SPACE if full != bool(mods & SHIFT) else " "

    def char_before(self):
        """カーソルの直前の文字。分からなければ空。確定した直後は、アプリの知らせる文章がまだ古いことがあるので、
        自分が入れた文字を使う。"""
        if self.tail and (not self.before or time.monotonic() - self.tail[1] < TAIL_FRESH):
            return self.tail[0]
        return self.before[-1:]

    def pick_number(self, n):
        """変換中に数字で候補を選ぶ(いま見えているページの n 番目)。その番号の候補が無ければ False。"""
        seg = self.segments[self.focus]
        i = seg.idx // PAGE_SIZE * PAGE_SIZE + n - 1
        if i >= len(seg.cands):
            return False
        seg.idx, seg.touched = i, True
        self.focus = min(self.focus + 1, len(self.segments) - 1)
        return True

    def literal(self, vk, mods, explicit_ch=None):
        """ローマ字やかなにせず、そのまま入力に足す文字。テンキーの数字・記号と、macOS の Option で打つ
        記号(Option+; の … など、ASCII にない文字)。それ以外は None。"""
        if vk in NUMPAD:
            return None if mods & (CTRL | ALT | WIN) else NUMPAD[vk]
        if explicit_ch and not explicit_ch.isascii() and explicit_ch.isprintable() and not mods & (CTRL | WIN) \
                and (mods & ALT or not self.kana_mode):
            return explicit_ch
        return None

    def type_char(self, ch):
        """打った文字を入力に足す。大文字で英字の語に入り、英字の語の間は打ったまま(半角)入れる。"""
        if self.kana_mode:
            self.romaji.add_kana(ch)
            return
        if ch.isupper():
            self.english = True
            self.caps += 1
        else:
            if ch.isalpha() and self.caps > 1:
                self.english = False  # IME のあとの no は の
            elif self.english and ch in ",.[]":
                self.english = False  # 英単語の後ろの句読点・括弧で日本語入力に戻る(Hello, → Hello、)
            self.caps = 0
        if self.english:
            self.romaji.add_letter(ch)
        else:
            self.romaji.feed(ch)

    def typed(self, vk, mods, explicit_ch=None):
        """このキーで入る文字。かな入力ならかな(キーの場所で決める)、ローマ字入力なら打った文字(半角)。"""
        if self.kana_mode:
            pos = getattr(self, "key_pos", None)
            return kana_input.kana_of(vk if pos is None else pos, mods & SHIFT)
        return self.char_of(vk, mods, explicit_ch)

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
        reading = "".join(r for r, _ in entry["cands"])
        if reading != self.romaji.kana:
            return
        self.live = (reading, self.make_segments(entry))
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

    def commit_live_head(self):
        """長く打ち続けている: 先頭の文節の変換が何度も変わらず、後ろに文節が 2 つ以上あれば、先頭だけ確定する
        (前の部分を固めて、変換し直す読みを短く保つ)。確定は Space→Enter と同じ道(覚えた変換・記録・組み立ての判定)。"""
        if self.live is None or self.romaji.pending or len(self.live_heads) < LIVE_HEAD_STABLE:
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
        self.undo_commit_info = None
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
        self.start_conversion([self.romaji.flush()])
        if self.segments is not None:
            self.commit()
        else:
            self.hold_text = shown
            self.commit_when_ready = True

    def ensure(self, readings, context, auto=True):
        """auto: 読みを自動で文節に区切る(Space での変換)。False なら readings の区切りのまま。"""
        # 日付や時刻の候補が古くならないように、分が変わったら作り直す
        key = (tuple(readings), context, auto, int(time.time() // 60), self.user_words.version,
               self.calc_enabled, self.secret_mode)
        has_ctx = bool(context and context.strip())
        with self.lock:
            entry = self.cache.get(key)
            if entry is None:
                entry = {"cands": None, "ai": None, "ai_on": self.ai_enabled, "has_ctx": has_ctx, "t0": time.monotonic()}
                self.cache[key] = entry
                while len(self.cache) > 300:
                    self.cache.popitem(last=False)
                self.pool.submit(self.fetch_job, key, entry, readings, context, auto)
            elif self.ai_enabled and entry["cands"] and entry.get("engine") != "exner-lm" and exner_lm.ready() \
                    and entry.get("error") != "exner-lm":
                # AI を切っている間や Exner LM の読み込み中に作った結果: Exner LM で変換し直す
                entry = {"cands": None, "ai": None, "ai_on": True, "has_ctx": has_ctx, "t0": time.monotonic()}
                self.cache[key] = entry
                self.pool.submit(self.fetch_job, key, entry, readings, context, auto)
            elif self.ai_enabled and not entry["ai_on"] and entry["cands"]:
                entry["ai_on"] = True
                self.pool.submit(self.ai_job, key, entry, context)
        return key, entry

    def fetch_job(self, key, entry, readings, context, auto):
        model = exner_lm.ready() if entry["ai_on"] else None  # 読み直している間は Mozc で返す
        if model:  # Exner LM: 区切りと候補の順をまとめて決める(並べ替えを後から足さない)
            try:
                # 登録した語も網に足して、文脈で採点させる(自動ユーザー辞書登録)
                joined_r = "".join(readings)
                extra = self.user_words.within(joined_r)
                if self.secret_mode:
                    extra = [(r, w) for r, w in extra if self.user_words.how(r, w) == "manual"]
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

    def start_conversion(self, readings, auto=True):
        if not "".join(readings):
            return
        if not self.secret_mode and self.client is not None and self.client in self.assembler.chain:
            # 組み立ての途中: 前の確定(最後の 1 ステップ)をここで見る。組み立てた語の読みを変換したなら(出るか試す)、
            # 組み立てを終えて登録してから候補を出す
            if self.trace is not None:
                self.observe_commit(self.client, self.trace["doc"], self.trace.get("counts"))
            self.assembler.converting(self.client, "".join(readings))
        key, entry = self.ensure(readings, self.context, auto)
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

    def _new_segment(self, r, c):
        return Segment(r, c, calc_enabled=self.calc_enabled, suppressed=self.user_words.suppressed(r))

    def apply(self, entry):
        """結果を今の変換に反映する。選び直した文節はそのまま残す。"""
        if self.segments is None or [s.reading for s in self.segments] != [r for r, _ in entry["cands"]]:
            self.segments = [self._new_segment(r, c) for r, c in entry["cands"]]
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
        self.waiting = False
        self.apply_ai_all(self.segments, entry)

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
        segs = [self._new_segment(r, c) for r, c in entry["cands"]]
        has_ctx = bool(entry.get("has_ctx")) or len(segs) > 1
        for seg in segs:
            seg.has_context = has_ctx
            self.apply_learning(seg)
        self.apply_ai_all(segs, entry)
        return segs

    def apply_learning(self, seg):
        if not self.secret_mode:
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
        """登録した語を候補に入れる。文節の読みが登録の読みと同じ(または用言の活用形)か、後ろに助詞などが付いたもの。"""
        r = seg.reading
        for k in range(len(r), 0, -1):
            rest = r[k:]
            if k == 1 and (rest or not is_symbols(r)):
                break  # 1 文字の読みは、記号だけの文節のとき(※ など)だけ
            if rest and rest not in FUNCTION_WORDS:
                continue
            found = self.user_words.lookup_detail(r[:k])
            if self.secret_mode:
                found = [it for it in found if self.user_words.how(it[2], it[3]) == "manual"]
            if found:
                word, n, orig_r, orig_w = found[0]
                cand = word + rest
                if cand in seg.suppressed:
                    continue
                if cand not in seg.main:
                    seg.main.append(cand)
                how = "手動登録" if self.user_words.how(orig_r, orig_w) == "manual" else "自動登録"
                seg.user = (cand, n, r[:k], orig_w, how, orig_r)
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

    def _remember_surface_reading(self, reading, surface):
        if not reading or not surface or reading == surface:
            return
        self.recent_surface_to_reading.pop(surface, None)
        self.recent_surface_to_reading[surface] = reading
        while len(self.recent_surface_to_reading) > 64:
            self.recent_surface_to_reading.popitem(last=False)

    # ---- 確定
    def commit(self):
        if self.segments is None:
            self.commit_text(self.romaji.flush())
            return
        full_text = "".join(s.text for s in self.segments)
        full_reading = "".join(s.reading for s in self.segments)
        undo = []  # この確定で覚えた変換の元の形(組み立ての部品だったら戻す)
        if not self.secret_mode:
            assembled = userwords.assemble_segments(
                [(s.reading, s.text, s.initial_top, s.touched) for s in self.segments],
                resized=self.resized, function_words=FUNCTION_WORDS,
            )
            piece_idxs = {idx for _, _, idxs in assembled for idx in idxs}
            learned = False
            for i, s in enumerate(self.segments):
                self._remember_surface_reading(s.reading, s.text)
                # 自分で選び直したものを覚える。組み立てた語の部品にした文節(小脳|核 の 核 など)はふだんの変換として覚えない
                if len(s.reading) < LEARN_MIN_READING or i in piece_idxs:
                    if s.user and s.text == s.user[0] and (s.touched or s.idx == 0):
                        orig_r = s.user[5] if len(s.user) > 5 else s.user[2]
                        self.pool.submit(self.user_words.bump, orig_r, s.user[3])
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
                    orig_r = s.user[5] if len(s.user) > 5 else s.user[2]
                    self.pool.submit(self.user_words.bump, orig_r, s.user[3])  # 登録した語を使った
            if learned:
                self.pool.submit(self.save_learned)
            for r, w, _ in assembled:
                self.on_assembled(r, w)
            self._remember_surface_reading(full_reading, full_text)
        self.last_segs = [(s.reading, s.text) for s in self.segments]
        self.last_undo = undo
        self.commit_text(full_text, "convert")

    def commit_text(self, text, kind="kana"):
        """kind: 確定のしかた(convert: 変換して確定、kana: かなのまま、katakana: F7)。"""
        doc = self.trace["doc"] if self.trace else None
        prev_ctx = self.context
        raw_kana = self.romaji.kana
        was_resized = self.resized
        if self.secret_mode:
            self.trace = None
        else:
            self.end_trace(kind if text else "cancel", text)
        segs, self.last_segs = self.last_segs, None
        undo, self.last_undo = self.last_undo, []
        if text and self.client is not None:
            if not self.secret_mode:
                self.commit_info[self.client] = {"text": text, "kind": kind, "segs": segs if kind == "convert" else [],
                                                 "learned": undo if kind == "convert" else [], "t": time.monotonic(),
                                                 "doc": doc}  # この入力を始めたときのカーソルの前の文章
                if len(self.commit_info) > 100:
                    self.commit_info.pop(next(iter(self.commit_info)))
                if kind == "convert" and self.client in self.assembler.chain:
                    self.wait_ready(self.client, READY_COMMIT)
                # シークレットモード中の場合も end_trace を飛ばした分の after カウンタは更新しておく
            else:
                self.after[self.client] = {"bs": 0, "del": 0, "undo": 0}
            if kind == "convert" and segs:
                u_readings = [r for r, _ in segs]
                u_chosen = [w for _, w in segs]
                u_conv = True
            else:
                u_readings = [raw_kana] if raw_kana else ([text] if text else [])
                u_chosen = []
                u_conv = False
            self.undo_commit_info = {
                "client": self.client, "text": text, "readings": u_readings, "chosen": u_chosen,
                "was_converted": u_conv, "was_resized": was_resized,
                "learned_undo": undo if kind == "convert" else [],
                "prev_context": prev_ctx, "t": time.monotonic(),
            }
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
        if self.settings["user_words_auto"] and not self.secret_mode:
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
