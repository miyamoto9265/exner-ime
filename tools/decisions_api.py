"""評価用に OpenAI Decisions API を呼ぶ(手元のモデルと比べるため)。IME 本体からは API を外したので、
0.3 までの IME(src/exner/ai.py)と同じリクエストをここに残す。

キーは環境変数 OPENAI_API_KEY か、0.3 までの IME が資格情報マネージャーに保存したもの(ExnerIME/OpenAI)を使う。
"""
import http.client
import json
import os
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

HOST = "api.openai.com"
MODEL = "gpt-6-luna"
CREDENTIAL = "ExnerIME/OpenAI"


def get_key():
    key = os.environ.get("OPENAI_API_KEY")
    if key:
        return key
    try:
        from exner import win32
        return win32.cred_read(CREDENTIAL) or ""
    except Exception:
        return ""


class Pool:
    """HTTPS 接続を取っておき、使い回す。"""

    def __init__(self):
        self.idle, self.lock = [], threading.Lock()

    def post(self, path, body, key, timeout=30):
        for attempt in range(2):
            with self.lock:
                conn = self.idle.pop() if self.idle else http.client.HTTPSConnection(HOST, timeout=timeout)
            try:
                conn.request("POST", path, body=body, headers={"Authorization": f"Bearer {key}",
                                                                "Content-Type": "application/json"})
                res = conn.getresponse()
                data = res.read()
            except (http.client.HTTPException, OSError):
                conn.close()
                if attempt:
                    raise
                continue
            with self.lock:
                self.idle.append(conn)
            if res.status >= 400:
                raise RuntimeError(f"HTTP {res.status}: {data[:300].decode(errors='replace')}")
            return json.loads(data)


pool = Pool()


def ask(key, context, segments, indices):
    """segments: [(読み, [候補...])]。indices の文節について、その順に {候補: 確率} か None を返す。"""
    marked = "".join(f"［{r}］" for r, _ in segments)
    questions = [{
        "type": "choice",
        "name": f"seg{i}",
        "instructions": f"日本語入力の変換。{i + 1}番目の［{segments[i][0]}］の表記として、前後の文脈上もっとも"
                        f"自然なものを選べ。ひらがなのままが自然ならひらがなを選べ。",
        "choices": [{"value": c} for c in segments[i][1][:255]],
    } for i in indices]
    body = {
        "model": MODEL,
        "input": f"これまでに入力した文章: {context or '(なし)'}\n"
                 f"いま入力中の文(［］が変換する文節): {marked}",
        "questions": questions,
    }
    data = pool.post("/v1/decisions", json.dumps(body).encode(), key)
    return [{p["value"]: p["probability"] for p in a["probabilities"]} if a.get("type") == "choice" else None
            for a in data["answers"]]
