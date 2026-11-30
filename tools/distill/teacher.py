"""genmai-310M(教師)で変換候補に点数を付ける。

点数は log p(表記 + </s> | <s>[EE02]文脈[EE00]読み(カタカナ)[EE01])。書式は genmai-310M の README の zenzlc。
文脈は Werni の学習例と同じ文字列をそのまま渡す(生徒が見ていない文脈で選ばせないため)。
"""
import sys

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

TEACHER = "subdiox/genmai-310M"
REV = "v1.0.1"
CTX, INP, OUT = "", "", ""


def katakana(s):
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in s)


def clean(s):
    return s.replace(" ", "　").replace("\n", "").replace("\r", "")


class Teacher:
    def __init__(self, path=TEACHER, device=None, dtype=None):
        self.dev = device or ("cuda" if torch.cuda.is_available() else "cpu")
        dtype = dtype or (torch.bfloat16 if self.dev == "cuda" else torch.float32)
        kw = {} if path != TEACHER else {"revision": REV}
        self.tok = AutoTokenizer.from_pretrained(path, **kw)
        self.model = AutoModelForCausalLM.from_pretrained(path, dtype=dtype, **kw).to(self.dev).eval()
        self.eos = self.model.config.eos_token_id
        self.pad = self.model.config.pad_token_id

    def ids(self, s):
        return self.tok(s, add_special_tokens=False).input_ids

    @torch.inference_mode()
    def score(self, items, max_tokens=20000):
        """items = [(文脈, 読み(ひらがな可), [候補の表記])] → [[log p]](候補ごと)。
        プロンプトと候補をつないだ列をまとめて 1 回で流す(トークン数でバッチを区切る)。"""
        seqs, where = [], []
        for i, (ctx, reading, cands) in enumerate(items):
            p = "<s>" + (CTX + clean(ctx) if ctx else "") + INP + katakana(reading) + OUT
            pid = self.ids(p)
            for j, c in enumerate(cands):
                cid = self.ids(clean(c)) + [self.eos]
                seqs.append((pid + cid, len(pid)))
                where.append((i, j))
        out = [[0.0] * len(c) for _, _, c in items]
        order = sorted(range(len(seqs)), key=lambda k: len(seqs[k][0]))
        b = []
        for k in order + [None]:
            if k is not None and (len(b) + 1) * len(seqs[k][0]) <= max_tokens:
                b.append(k)
                continue
            if b:
                w = max(len(seqs[x][0]) for x in b)
                ids = torch.full((len(b), w), self.pad, dtype=torch.long)
                att = torch.zeros_like(ids)
                for r, x in enumerate(b):
                    s = seqs[x][0]
                    ids[r, :len(s)] = torch.tensor(s)
                    att[r, :len(s)] = 1
                ids, att = ids.to(self.dev), att.to(self.dev)
                lp = torch.log_softmax(self.model(input_ids=ids, attention_mask=att).logits.float(), -1)
                tgt = lp[:, :-1].gather(-1, ids[:, 1:, None])[..., 0]
                for r, x in enumerate(b):
                    s, n = seqs[x]
                    i, j = where[x]
                    out[i][j] = float(tgt[r, n - 1:len(s) - 1].sum())
            b = [k] if k is not None else []
        return out


if __name__ == "__main__":
    t = Teacher(sys.argv[1] if len(sys.argv) > 1 else TEACHER)
    print(t.score([("", "ははははがいたいらしい", ["母は歯が痛いらしい", "母はハハが痛いらしい", "ハハハハガイタイらしい"]),
                   ("絵の具を買ってきたので、", "えをかきました", ["絵を描きました", "絵を書きました", "絵をかきました"])]))
