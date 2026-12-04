"""本物の Mozc(mozc_server + mozc_emacs_helper)で読みを変換し、1位の結果を付ける。

読み(ひらがな)をローマ字のキーに直して打ち、スペースで変換、Enter で確定した文字列を取る。
学習の影響を消すため、1文ごとにサーバーを止めて設定フォルダ(学習履歴)を消す。
mozc_server は root では動かないので、一般ユーザーで実行すること。
  sudo apt-get install mozc-server emacs-mozc-bin
  runuser -u <user> -- python3 mozc_real.py items.jsonl --out items_mozc.jsonl
英字が読みに入る文は打ち方が決まらないので飛ばす(mozc_real=null)。
"""
import argparse
import json
import os
import re
import select
import shutil
import subprocess
import time
import unicodedata

BASE = {"a": "a", "i": "i", "u": "u", "e": "e", "o": "o"}
ROW = {"": "", "k": "かきくけこ", "s": "さしすせそ", "t": "たちつてと", "n": "なにぬねの", "h": "はひふへほ",
       "m": "まみむめも", "y": "や_ゆ_よ", "r": "らりるれろ", "w": "わ___を", "g": "がぎぐげご", "z": "ざじずぜぞ",
       "d": "だぢづでど", "b": "ばびぶべぼ", "p": "ぱぴぷぺぽ"}
KANA = {"あ": "a", "い": "i", "う": "u", "え": "e", "お": "o"}
for c, chars in ROW.items():
    for k, v in zip(chars, "aiueo"):
        if k != "_" and c:
            KANA[k] = c + v
KANA.update({"し": "si", "ち": "ti", "つ": "tu", "ふ": "hu", "じ": "zi", "ぢ": "di", "づ": "du", "を": "wo",
             "ゔ": "vu", "ん": "nn", "ー": "-", "、": ",", "。": ".", "！": "!", "？": "?", "「": "[", "」": "]",
             "・": "/", "〜": "~", "ぁ": "xa", "ぃ": "xi", "ぅ": "xu", "ぇ": "xe", "ぉ": "xo", "っ": "xtu",
             "ゃ": "xya", "ゅ": "xyu", "ょ": "xyo", "ゎ": "xwa", "　": " "})
DIGIT_OK = set("0123456789０１２３４５６７８９")


def to_keys(reading):
    keys = []
    for ch in reading:
        if ch in KANA:
            keys.append(KANA[ch])
        elif ch in DIGIT_OK:
            keys.append(unicodedata.normalize("NFKC", ch))
        elif ch in "%％":
            keys.append("%")
        else:
            return None
    return "".join(keys)


class Mozc:
    def __init__(self):
        self.cfg = os.path.expanduser("~/.config/mozc")
        self.p = None
        self.ev = 0

    def start(self):
        subprocess.run(["pkill", "-u", str(os.getuid()), "-x", "mozc_server"], check=False)
        time.sleep(0.2)
        shutil.rmtree(self.cfg, ignore_errors=True)
        os.makedirs(self.cfg, exist_ok=True)
        self.p = subprocess.Popen(["mozc_emacs_helper"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self._read()
        self.sid = re.search(r"emacs-session-id \. (\d+)", self.send("CreateSession")).group(1)

    def _read(self, t=20):
        r, _, _ = select.select([self.p.stdout], [], [], t)
        if not r:
            raise TimeoutError
        return self.p.stdout.readline()

    def send(self, cmd):
        self.ev += 1
        self.p.stdin.write(f"({self.ev} {cmd})\n")
        self.p.stdin.flush()
        return self._read()

    def key(self, k):
        return self.send(f"SendKey {self.sid} {k}")

    def convert(self, keys):
        for ch in keys:
            self.key("space" if ch == " " else ord(ch))
        self.key("space")
        out = self.key("enter")
        m = re.search(r'\(result \. \(\(type \. string\)\(value \. "((?:[^"\\]|\\.)*)"\)', out)
        return m.group(1) if m else None

    def stop(self):
        if self.p:
            self.p.kill()
            self.p = None


def norm(s):
    return unicodedata.normalize("NFKC", s or "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("items")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    items = [json.loads(l) for l in open(args.items, encoding="utf-8")]
    m = Mozc()
    ver = None
    for it in items:
        keys = to_keys(it["reading"])
        it["mozc_real"] = None
        if keys is None:
            it["mozc_real_skip"] = "読みに打てない文字"
            continue
        m.start()
        if ver is None:
            ver = subprocess.run(["dpkg-query", "-W", "-f=${Version}", "mozc-server"],
                                 capture_output=True, text=True).stdout
        try:
            it["mozc_real"] = m.convert(keys)
        except TimeoutError:
            it["mozc_real_skip"] = "応答なし"
        m.stop()
        it["mozc_real_version"] = ver
        it["mozc_real_top1_correct"] = (it["mozc_real"] is not None and
                                        norm(it["mozc_real"]) in {norm(a) for a in it["answers"]})
    with open(args.out, "w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")
    done = [it for it in items if it.get("mozc_real") is not None]
    print(f"{len(done)}/{len(items)} 文を変換、1位正解 {sum(it['mozc_real_top1_correct'] for it in done)}")


if __name__ == "__main__":
    main()
