"""OpenAI Decisions API で候補を文脈に合う順に並べ替える。"""
import http.client
import json
import os
import threading

from . import win32

API_HOST = "api.openai.com"
MODEL = "gpt-6-luna"
MIN_PROB, MIN_MARGIN = 0.8, 0.5  # 元の1位を入れ替える条件(実際に効いた修正はどれも 0.95 以上)
CREDENTIAL = "ExnerIME/OpenAI"
OLD_CREDENTIAL = "Sakiyomi/OpenAI"  # 0.2 までの名前


def saved_key():
    """資格情報マネージャーに保存したキー。旧名で保存したものは新しい名前に移す。"""
    key = win32.cred_read(CREDENTIAL)
    if not key:
        key = win32.cred_read(OLD_CREDENTIAL)
        if key:
            win32.cred_write(CREDENTIAL, key)
            win32.cred_delete(OLD_CREDENTIAL)
    return key or ""


def get_key():
    return saved_key() or os.environ.get("OPENAI_API_KEY") or ""


def set_key(key):
    if key:
        win32.cred_write(CREDENTIAL, key)
    else:
        win32.cred_delete(CREDENTIAL)


class Pool:
    """HTTPS 接続を取っておき、使い回す(毎回つなぎ直すと 100ms 以上かかる)。"""

    def __init__(self):
        self.idle = []
        self.lock = threading.Lock()

    def request(self, method, path, body=None, headers=None, timeout=6):
        for attempt in range(2):
            with self.lock:
                conn = self.idle.pop() if self.idle else None
            if conn is None:
                conn = http.client.HTTPSConnection(API_HOST, timeout=timeout)
            try:
                conn.request(method, path, body=body, headers=headers or {})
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
                raise ApiError(res.status, data[:300].decode(errors="replace"))
            return data


class ApiError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}")
        self.status, self.body = status, body


pool = Pool()


def _headers(key):
    return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}


def check_key(key):
    """キーが使えるか確かめる。問題なければ None、だめなら理由を返す。"""
    try:
        pool.request("GET", "/v1/models", headers=_headers(key), timeout=8)
        return None
    except ApiError as e:
        return "API キーが正しくありません" if e.status in (401, 403) else f"接続できません ({e})"
    except OSError:
        return "インターネットに接続できません"


def keep_warm():
    key = get_key()
    if key:
        try:
            pool.request("GET", "/v1/models", headers=_headers(key))
        except Exception:
            pass


def rerank(context, segments):
    """segments: [(読み, [候補...])]。文節ごとに {候補: 確率} のリストを返す(候補1つの文節は None)。"""
    key = get_key()
    if not key:
        return None
    marked = "".join(f"［{r}］" for r, _ in segments)
    questions, index = [], []
    for i, (reading, cands) in enumerate(segments):
        if len(cands) < 2:
            continue
        questions.append({
            "type": "choice",
            "name": f"seg{i}",
            "instructions": f"日本語入力の変換。{i + 1}番目の［{reading}］の表記として、前後の文脈上もっとも"
                            f"自然なものを選べ。ひらがなのままが自然ならひらがなを選べ。",
            "choices": [{"value": c} for c in cands[:255]],
        })
        index.append(i)
    result = [None] * len(segments)
    if not questions:
        return result
    body = {
        "model": MODEL,
        "input": f"これまでに入力した文章: {context or '(なし)'}\n"
                 f"いま入力中の文(［］が変換する文節): {marked}",
        "questions": questions,
    }
    data = json.loads(pool.request("POST", "/v1/decisions", json.dumps(body).encode(), _headers(key)))
    for i, ans in zip(index, data["answers"]):
        if ans.get("type") == "choice":
            result[i] = {p["value"]: p["probability"] for p in ans["probabilities"]}
    return result
