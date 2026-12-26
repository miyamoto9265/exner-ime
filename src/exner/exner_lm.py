"""Exner LM(推敲方式)で変換する。学習は研究用リポジトリ(非公開)、ここは変換だけ(torch は使わない)。

Mozc の第1候補(下書き)と読みを encoder(ModernBERT-Ja)に読ませ、Mozc の辞書のラティスの全部の辺に点数を付けて、
点数の合計がいちばん高い道筋を選ぶ。encoder と辺の採点は ONNX(研究用リポジトリで作る)で、
GPU があれば DirectML、無ければ CPU で動かす。文節の候補は、同じ点数から文節の区間の中の上位の道筋として出す
(encoder は 1 回の変換で 1 回しか動かさない)。

モデルの場所(上から順に探す): 環境変数 EXNER_LM、%LOCALAPPDATA%\\Exner IME\\models\\exner-lm、同梱の models\\exner-lm。
  model.int8.onnx(CPU 用。無ければ model.onnx)、GPU なら model.fp16.onnx か model.onnx、tokenizer.json、exner-lm.json、blind.json
モデルはインストーラーに同梱する(models\\exner-lm、CPU 用の int8 だけ)。%LOCALAPPDATA% に置いたものは差し替え用として優先する。
"""
import json
import logging
import math
import os
import threading
import time
from collections import OrderedDict

import MeCab

from . import converter as converter_mod
from . import lm_worker
from .config import LOCAL, resource_path
from .romaji import is_alnum_run
from .lattice import FALLBACK_COST, LatticeBuilder, add_number_edges

# numpy の OpenBLAS は CPU のスレッドの数だけ作業用のメモリを確保する(20 スレッドで約 600MB)。行列計算には
# 使わないので 1 本にする。numpy を読み込む前に決める必要がある(local_lm.py と同じ。入口によらず効くようにここでも)
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

log = logging.getLogger(__name__)

MAX_SEG = 64          # 対応の埋め込みの数(下書きの語の数の上限)。学習と同じ
MAX_WORD_TOKENS = 8   # 表記のベクトルに使うトークンの数の上限。学習と同じ
KBEST = 8             # 文節ごとにモデルの点数で並べる候補の数
PUNCT = "、。！？ー・「」（）"
USER_COST = 5000      # 登録した語を網に足すとき、同じ区間に辞書の語が無ければ使うコスト


def model_dir():
    for d in (os.environ.get("EXNER_LM"), os.path.join(LOCAL, "models", "exner-lm"), resource_path("models", "exner-lm")):
        if d and os.path.exists(os.path.join(d, "exner-lm.json")):
            return d
    return None


def is_kana(s):
    return all("ぁ" <= c <= "ゖ" or c in PUNCT for c in s)


class Analysis:
    """1 つの読みの解析の結果。edges は (開始, 終了, 表記, コスト)、scores は辺ごとの点数、path は 1 位の道筋。"""

    def __init__(self, reading, edges, scores):
        self.reading, self.edges, self.scores = reading, edges, scores
        self.by_end = [[] for _ in range(len(reading) + 1)]
        for k, e in enumerate(edges):
            self.by_end[e[1]].append(k)
        self.path = self.best_path()

    def best_path(self):
        """点数の合計が最大の道筋を [(開始, 終了, 表記)] で。"""
        n = len(self.reading)
        best, back = [-1e18] * (n + 1), [None] * (n + 1)
        best[0] = 0.0
        for e in range(1, n + 1):
            for k in self.by_end[e]:
                v = best[self.edges[k][0]] + self.scores[k]
                if v > best[e]:
                    best[e], back[e] = v, k
        out, p = [], n
        while p > 0 and back[p] is not None:
            k = back[p]
            out.append(self.edges[k][:3])
            p = self.edges[k][0]
        return out[::-1]

    def text(self):
        return "".join(w for _, _, w in self.path)

    def kbest(self, a, b, k=KBEST):
        """読みの区間 [a, b) の中だけを通る道筋を、点数の高い順に表記の違うもの k 本まで [(点数, 表記)]。"""
        keep = 2 * k
        best = {a: [(0.0, -1, -1)]}  # 位置 → [(点数, 辺, 前の位置での順位)]
        for e in range(a + 1, b + 1):
            cand = [(p[0] + self.scores[j], j, r) for j in self.by_end[e] if self.edges[j][0] >= a
                    for r, p in enumerate(best.get(self.edges[j][0], ()))]
            cand.sort(key=lambda x: -x[0])
            best[e] = cand[:keep]
        out, seen = [], set()
        for sc, j, r in best.get(b, ()):
            words = []
            while j >= 0:
                words.append(self.edges[j][2])
                _, j, r = best[self.edges[j][0]][r]
            text = "".join(reversed(words))
            if text not in seen:
                seen.add(text)
                out.append((float(sc), text))
                if len(out) == k:
                    break
        return out

    def glue(self, k):
        """辺 k が前の語にくっつく語(かな書きの助詞・語尾)か。"""
        s, e, w = self.edges[k][:3]
        return self.reading[s:e] in converter_mod.FUNCTION_WORDS and is_kana(w)

    def bunsetsu_best(self, a, b):
        """読みの区間 [a, b) を 1 文節として通る道筋のうち点数の最大のもの (点数, 表記)。無ければ None。
        1 文節 = 最初の語の後ろに、くっつく語(助詞・語尾)だけが続くもの。「と影」のように 2 文節になる道筋は除く
        (区切り替えで「と｜かげ」をつないだ案を、文節 1 つの「蜥蜴」「とかげ」として比べるため)。"""
        best = {}  # 位置 → (点数, 表記)
        for e in range(a + 1, b + 1):
            for k in self.by_end[e]:
                s = self.edges[k][0]
                if s == a:
                    prev = (0.0, "")
                elif s > a and s in best and self.glue(k):
                    prev = best[s]
                else:
                    continue
                v = (prev[0] + self.scores[k], prev[1] + self.edges[k][2])
                if e not in best or v[0] > best[e][0]:
                    best[e] = v
        return best.get(b)

    def path_score(self, a, b, text):
        """読みの区間 [a, b) を通り、つないだ表記が text になる道筋の最大点数。無ければ None。"""
        best = {(a, 0): 0.0}
        m = len(text)
        for e in range(a + 1, b + 1):
            for k in self.by_end[e]:
                s, _, w, _ = self.edges[k]
                if s < a or not w or len(w) > m:
                    continue
                sc = float(self.scores[k])
                for j in range(m - len(w) + 1):
                    prev = best.get((s, j))
                    if prev is not None and text.startswith(w, j):
                        key = (e, j + len(w))
                        if key not in best or prev + sc > best[key]:
                            best[key] = prev + sc
        return best.get((b, m))

    def bunsetsu(self, extra=()):
        """1 位の道筋を文節に分けた境界 [(開始, 終了)]。かな書きの助詞・語尾などは前の文節にくっつける。
        表記が漢字のもの(「手」「市」など)は、読みが助詞と同じでも独立した語として扱う。
        登録した語(extra)の読み区間 [a, b) が 1 位の道筋の切れ目と両端とも一致しているときは、
        中で細かく割らずに 1 文節にまとめる(「第|一|項」「村田|健」で候補から消えるのを防ぐ)。"""
        bounds, prev = [], ""
        for s, e, w in self.path:
            glue = self.reading[s:e] in converter_mod.FUNCTION_WORDS and is_kana(w)
            glue = glue or (is_alnum_run(w) and is_alnum_run(prev))  # 2024 や ABC・ＡＢＣ は 1 つに
            if bounds and glue:
                bounds[-1] = (bounds[-1][0], e)
            else:
                bounds.append((s, e))
            prev = w
        bounds = bounds or [(0, len(self.reading))]
        if extra and len(bounds) > 1:
            cuts = {0} | {e for _, e, _ in self.path}
            starts = {s for s, _ in bounds}
            cand_spans = set()
            for r, _ in extra:
                if len(r) < 2:
                    continue
                at = self.reading.find(r)
                while at >= 0:
                    end = at + len(r)
                    tail = self.reading[end:]
                    if at in starts and at in cuts and (end in cuts or tail in converter_mod.FUNCTION_WORDS):
                        cand_spans.add((at, len(self.reading) if end not in cuts else end))
                    at = self.reading.find(r, at + 1)
            chosen = []
            for a, b in sorted(cand_spans, key=lambda x: (-(x[1] - x[0]), x[0])):
                if all(b <= ca or a >= cb for ca, cb in chosen):
                    chosen.append((a, b))
            for a, b in sorted(chosen):
                merged = []
                i = 0
                while i < len(bounds):
                    s, e = bounds[i]
                    if s == a:
                        last_e = e
                        j = i + 1
                        while j < len(bounds) and bounds[j][0] < b:
                            last_e = bounds[j][1]
                            j += 1
                        merged.append((a, last_e))
                        i = j
                    else:
                        merged.append((s, e))
                        i += 1
                bounds = merged
        return bounds


class ExnerLM:
    def __init__(self, directory, device="auto"):
        import numpy as np
        from tokenizers import Tokenizer
        self.np = np
        with open(os.path.join(directory, "exner-lm.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        self.cfg, self.name = cfg, cfg.get("name", os.path.basename(directory))
        self.ctx_tokens, self.ctx_chars = cfg["ctx_tokens"], cfg["ctx_chars"]
        self.max_reading = cfg.get("max_reading", 0)
        self.cls, self.sep, self.pad, self.unk = cfg["cls"], cfg["sep"], cfg["pad"], cfg["unk"]
        self.cost_scale = math.exp(cfg["cost_scale"])
        self.fallback_bias, self.draft_bias = cfg["fallback_bias"], cfg["draft_bias"]
        # 学習で一度も見ていない「読み→表記」の組(研究用リポジトリで作る)。その辺の点数はモデルに任せない
        self.blind = set()
        if os.path.exists(os.path.join(directory, "blind.json")):
            with open(os.path.join(directory, "blind.json"), encoding="utf-8") as f:
                self.blind = {(r, w) for r, ws in json.load(f).items() for w in ws}
        self.tok = Tokenizer.from_file(os.path.join(directory, "tokenizer.json"))
        self.tok.no_padding()
        self.tok.no_truncation()
        self.ids_cache = OrderedDict()
        self.lattice = LatticeBuilder()
        self.tagger = converter_mod.tagger()
        self.lock = threading.Lock()   # MeCab と ONNX の実行を 1 本ずつにする
        self.cache = OrderedDict()     # (文脈, 読み) → Analysis
        # ONNX の実行は子プロセスで(lm_worker.py)。self.session に自分で作ったセッションを入れればそれを使う(測定用)
        self.session = None
        self.worker = lm_worker.Worker(directory, device)
        self.worker.start()
        if not self.worker.wait():
            self.worker.stop()
            raise RuntimeError("Exner LM のモデルを読み込めませんでした")
        self.last_used = time.monotonic()
        t = time.monotonic()
        self.analyze("", "きょうはいいてんきです")  # 最初の 1 回は遅いので、読み込みのうちに済ませる
        self.warmup_ms = round((time.monotonic() - t) * 1000)

    # 研究用リポジトリの道具が使う(セッションを自分で作って self.session に入れて測る)
    open = staticmethod(lm_worker.open_session)

    @property
    def provider(self):
        return self.worker.provider

    # ---- しばらく使わないときに手放す(子プロセスを終わらせてメモリを返す)
    def ready(self):
        """すぐに変換できる(子プロセスが読み込みを終えている)。"""
        return self.session is not None or self.worker.state == "ready"

    def ensure(self):
        """子プロセスが止まっていれば起こす(run が読み込みを待つ)。self.lock を持って呼ぶ。"""
        self.last_used = time.monotonic()
        if self.session is None:
            self.worker.start()

    def release_if_idle(self, idle_seconds):
        """idle_seconds の間使っていなければ子プロセスを終わらせる。終わらせたら True。"""
        if self.worker.state != "ready" or time.monotonic() - self.last_used < idle_seconds:
            return False
        with self.lock:
            if self.worker.state != "ready" or time.monotonic() - self.last_used < idle_seconds:
                return False
            self.worker.stop()
        log.info("Exner LM released after %d s idle", idle_seconds)
        return True

    def touch(self):
        """キーが来た: 止めていれば子プロセスを起こし始める(待たない。読み込みは別のプロセスなので本体は止まらない)。
        起こしている間の変換は Mozc の結果で返す(engine が ready() を見る)。"""
        self.last_used = time.monotonic()
        if self.worker.state == "stopped":
            self.worker.start()

    # ---- 入力の組み立て(学習と同じ並べ方)
    def ids(self, s):
        v = self.ids_cache.get(s)
        if v is None:
            v = self.tok.encode(s, add_special_tokens=False).ids or [self.unk]
            self.ids_cache[s] = v
            if len(self.ids_cache) > 200_000:
                self.ids_cache.popitem(last=False)
        return v

    def draft(self, reading):
        """Mozc の 1 位を [(読みの開始, 終了, 表記)] で。"""
        segs, pos = [], 0
        node = self.tagger.parseToNode(reading)
        while node:
            if node.surface:
                r = node.surface
                segs.append((pos, pos + len(r), node.feature if node.stat == MeCab.MECAB_NOR_NODE else r))
                pos += len(r)
            node = node.next
        return segs

    def score(self, context, reading, extra=(), bonus=0.0):
        """読み 1 つ(分けた断片)の (辺, 点数)。extra: 網に足す登録した語 [(読み, 表記)]。
        bonus: 足した語の辺に上乗せする点数(モデルが学習で見ていない語は低く出やすいので)。"""
        np = self.np
        edges = add_number_edges(self.lattice.build(reading))
        user = set()
        if extra:
            have = {(s, e, w) for s, e, w, _ in edges}
            span_cost = {}
            for s, e, _, c in edges:
                if c < FALLBACK_COST:
                    span_cost[(s, e)] = min(c, span_cost.get((s, e), c))
            for r, w in extra:
                at = reading.find(r)
                while at >= 0:
                    key = (at, at + len(r), w)
                    if key not in have:
                        # 同じ区間のいちばん安い語と同じコストにする(コストで不利にも有利にもしない)
                        edges.append(key + (span_cost.get(key[:2], USER_COST),))
                        have.add(key)
                    user.add(key)
                    at = reading.find(r, at + 1)
            edges.sort()
        draft = self.draft(reading)
        ctx = self.ids(context)[-self.ctx_tokens:] if context else []
        seq = [self.cls] + ctx + [self.sep]
        align = [0] * len(seq)
        covered = [0] * len(reading)
        for k, (s, e, w) in enumerate(draft[:MAX_SEG], 1):
            t = self.ids(w)
            seq += t
            align += [k] * len(t)
            for p in range(s, e):
                covered[p] = k
        seq.append(self.sep)
        align.append(0)
        offset = len(seq)
        seq += [self.ids(c)[0] for c in reading] + [self.sep]
        align += covered + [0]
        in_draft = set(draft)
        cover = [0] * len(reading)
        for s, e, _, _ in edges:
            for p in range(s, e):
                cover[p] += 1
        words, wid = [], {}
        n = len(edges)
        es, ee, ew = np.zeros(n, np.int64), np.zeros(n, np.int64), np.zeros(n, np.int64)
        cost, fb, dr, free = (np.zeros(n, np.float32) for _ in range(4))
        for k, (s, e, w, c) in enumerate(edges):
            if w not in wid:
                wid[w] = len(words)
                words.append(w)
            es[k], ee[k], ew[k] = offset + s, offset + e - 1, wid[w]
            cost[k] = min(c, 15000.0)
            fb[k] = c >= FALLBACK_COST
            dr[k] = (s, e, w) in in_draft
            # どの道筋も必ず通る辺(句読点など)の点数は 0 に固定する(学習と同じ)
            free[k] = not all(cover[p] == 1 for p in range(s, e))
        wt = [self.ids(w)[:MAX_WORD_TOKENS] for w in words]
        width = max(map(len, wt))
        word_ids = np.full((len(wt), width), self.pad, np.int64)
        word_mask = np.zeros((len(wt), width), np.float32)
        for i, t in enumerate(wt):
            word_ids[i, :len(t)] = t
            word_mask[i, :len(t)] = 1
        feeds = {"input_ids": np.array([seq], np.int64), "align": np.array([align], np.int64),
                 "edge_s": es, "edge_e": ee, "word_ids": word_ids, "word_mask": word_mask, "edge_w": ew}
        raw = self.session.run(["score"], feeds)[0] if self.session is not None else self.worker.run(feeds)
        nocost = raw.astype(np.float32) * free + self.fallback_bias * fb + self.draft_bias * dr
        if user and bonus:
            nocost = nocost + np.array([bonus if (s, e, w) in user else 0.0 for s, e, w, _ in edges], np.float32)
        self.lift_blind(reading, edges, nocost, in_draft)
        return edges, (nocost - self.cost_scale * cost / 1000) * free

    def lift_blind(self, reading, edges, nocost, in_draft):
        """学習で見ていない「読み→表記」の辺は、モデルの点数が当てにならない(その読みではかなのままを選ぶように
        育っている)。Mozc の下書きが選んだ語に限り、同じ区間を通るほかの道筋のうちいちばん高い点数まで引き上げ、
        あとは Mozc のコストで決まるようにする(下書き以外まで引き上げると、でたらめな語が勝つ)。"""
        blind = [k for k, (s, e, w, _) in enumerate(edges)
                 if (s, e, w) in in_draft and (reading[s:e], w) in self.blind]
        if not blind:
            return
        skip = set(blind)
        by_end = {}
        for k, (s, e, _, _) in enumerate(edges):
            if k not in skip:
                by_end.setdefault(e, []).append(k)
        for k in blind:
            a, b = edges[k][0], edges[k][1]
            best = {a: 0.0}
            for e in range(a + 1, b + 1):
                v = [best[edges[j][0]] + float(nocost[j]) for j in by_end.get(e, ()) if edges[j][0] in best]
                if v:
                    best[e] = max(v)
            if b in best and best[b] > nocost[k]:
                nocost[k] = best[b]

    def chunks(self, reading):
        """読みを Mozc の下書きの切れ目で max_reading 字以内の断片に分ける(1 語で超えるものはそのまま)。"""
        if not self.max_reading or len(reading) <= self.max_reading:
            return [reading]
        out, start, last = [], 0, 0
        for s, e, _ in self.draft(reading):
            if e - start > self.max_reading and last > start:
                out.append(reading[start:last])
                start = last
            last = e
        out.append(reading[start:])
        return out

    def analyze(self, context, reading, extra=(), bonus=0.0):
        """長い読みは断片に分け、前から順に 1 位で確定して文脈に足しながら採点する。
        extra・bonus: 網に足す登録した語と上乗せ(score)。"""
        context = context[-self.ctx_chars:] if self.ctx_chars else ""
        extra = tuple(sorted((r, w) for r, w in extra if r in reading))
        key = (context, reading, extra, bonus)
        with self.lock:
            an = self.cache.get(key)
            if an is not None:
                self.cache.move_to_end(key)
                return an
            self.ensure()
            edges, scores, head, base = [], [], "", 0
            for part in self.chunks(reading):
                if not part:
                    continue
                e, sc = self.score(context + head, part, extra, bonus)
                part_an = Analysis(part, e, sc)
                head += part_an.text()
                edges += [(s + base, t + base, w, c) for s, t, w, c in e]
                scores.extend(float(x) for x in sc)
                base += len(part)
            an = Analysis(reading, edges, scores)
            self.cache[key] = an
            while len(self.cache) > 200:
                self.cache.popitem(last=False)
            return an

    def convert(self, mozc, context, readings, auto=True, extra=(), bonus=0.0):
        """engine 用。([(読み, [候補...])], [{候補: 確率}]) を返す。
        候補の先頭は Mozc の 1 位のままにして、確率を別に返す(engine が確率の順に並べ替え、Mozc の 1 位から
        動いたかどうかを記録する)。モデルの点数で並べた候補の後ろに、Mozc の候補・かな・記号などが続く。"""
        reading = "".join(readings)
        an = self.analyze(context, reading, extra, bonus)
        if auto and len(readings) == 1:
            bounds = an.bunsetsu(extra)
        else:
            bounds, p = [], 0
            for r in readings:
                bounds.append((p, p + len(r)))
                p += len(r)
        segs, probs = [], []
        for a, b in bounds:
            r = reading[a:b]
            base = mozc.candidates(r)
            ranked = [(sc, t) for sc, t in an.kbest(a, b) if not converter_mod.is_extra(r, t)]
            if extra:
                seen_ranked = {t for _, t in ranked}
                for er, ew in extra:
                    if r.startswith(er):
                        rest = r[len(er):]
                        if not rest or rest in converter_mod.FUNCTION_WORDS:
                            uc = ew + rest
                            if uc not in seen_ranked:
                                usc = an.path_score(a, b, uc)
                                if usc is not None:
                                    ranked.append((usc, uc))
                                    seen_ranked.add(uc)
                ranked.sort(key=lambda x: -x[0])
            cands = [base[0]]
            for c in [t for _, t in ranked] + base[1:]:
                if c not in cands:
                    cands.append(c)
            p = None
            if ranked:
                top = ranked[0][0]
                z = sum(math.exp(sc - top) for sc, _ in ranked)
                p = {t: math.exp(sc - top) / z for sc, t in ranked}
            segs.append((r, cands))
            probs.append(p)
        return segs, probs


_model = None
_loading = threading.Lock()


def load(device="auto", release_minutes=0):
    """モデルを読み込む(数秒かかるので、起動時に別スレッドから呼ぶ)。無い・読めないときは False。
    release_minutes: これだけの分使わなければセッションを手放す(0 なら手放さない)。"""
    global _model
    with _loading:
        if _model is not None:
            return _model
        d = model_dir()
        if not d:
            log.info("Exner LM model not found")
            _model = False
            return _model
        try:
            t = time.monotonic()
            _model = ExnerLM(d, device)
            log.info("Exner LM %s on %s (load %d ms, first run %d ms)", _model.name, _model.provider,
                     (time.monotonic() - t) * 1000, _model.warmup_ms)
            if release_minutes and release_minutes > 0:
                threading.Thread(target=_release_loop, args=(_model, release_minutes * 60), daemon=True,
                                 name="exner-lm-release").start()
        except Exception:
            log.exception("could not load Exner LM")
            _model = False
        return _model


def _release_loop(model, idle_seconds):
    while True:
        time.sleep(min(30, idle_seconds))
        try:
            model.release_if_idle(idle_seconds)
        except Exception:
            log.exception("could not release Exner LM")


def touch():
    """キーが来たことを知らせる(手放していれば裏で読み直す)。"""
    if _model:
        _model.touch()


def get():
    """読み込み済みのモデル。無い・読み込み中なら None。"""
    return _model or None


def ready():
    """すぐに変換できるモデル。しばらく使わずに手放していて読み直している途中なら None(その間は Mozc で返す)。"""
    return _model if _model and _model.ready() else None


def loading():
    return _model is None


def describe():
    """記録用: 使っているモデルの名前と実行先(例: exner-lm:Exner LM v1.0@CPUExecutionProvider)。モデルが無ければ None。"""
    return f"exner-lm:{_model.name}@{_model.provider}" if _model else None
