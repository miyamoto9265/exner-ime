"""macOS / Linux 用の UNIX ドメインソケット通信とデーモン起動。

Windows の win32.PipeServer と同じ 1 行プロトコル(TEST / KEY / STATE / VIEW / RECT / FOCUS / ENDED)を
UNIX ドメインソケット(パーミッション 0600)で受ける。macOS の InputMethodKit フロントエンドから使う。
"""
import json
import logging
import os
import socket
import sys
import threading
import time

from . import dictio, exner_lm, local_lm, posix_update
from .config import CANDIDATE_SIZES, LOCAL, SPACE_WIDTHS, Settings, candidate_zoom, setup_logging
from .converter import Converter
from .engine import Engine

log = logging.getLogger(__name__)
SOCKET_PATH = os.environ.get("EXNER_SOCKET") or os.path.join(LOCAL, "exner.sock")


class UnixSocketServer:
    def __init__(self, handler, path=SOCKET_PATH):
        self.handler = handler
        self.path = path
        self.sock = None

    def start(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        if os.path.exists(self.path):
            try:
                os.unlink(self.path)
            except OSError:
                pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o177)  # 本人(0600)だけが接続できるようにする
        try:
            s.bind(self.path)
        finally:
            os.umask(old_umask)
        s.listen(16)
        self.sock = s
        threading.Thread(target=self._accept_loop, daemon=True, name="exner-unix-sock").start()

    def _accept_loop(self):
        while True:
            try:
                conn, _ = self.sock.accept()
                threading.Thread(target=self._client_loop, args=(conn,), daemon=True).start()
            except OSError:
                break

    def _client_loop(self, conn):
        client_id = f"unix:{id(conn)}"
        buf = b""
        try:
            with conn:
                while True:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        raw_line, buf = buf.split(b"\n", 1)
                        line = raw_line.decode("utf-8", errors="replace").rstrip("\r")
                        if line.startswith("CLIENT\t"):
                            client_id = line.split("\t", 1)[1]
                            conn.sendall(b"OK\n")
                            continue
                        reply = self.handler(client_id, line)
                        conn.sendall((reply + "\n").encode("utf-8"))
        except OSError:
            pass


class HeadlessDaemon:
    """GUI をフロントエンド側(macOS Swift NSPanel など)に任せ、変換エンジンだけを常駐させるデーモン。"""

    def __init__(self, socket_path=SOCKET_PATH):
        self.settings = Settings()
        self.engine = Engine(Converter(), self.settings, on_change=lambda what: None, push=lambda client: None,
                             on_word=self._on_word)
        self.new_word = None  # 自動ユーザー辞書登録で覚えたばかりの語 (時刻, 読み, 語)。画面に 1 回だけ知らせる
        self.server = UnixSocketServer(self.handle, path=socket_path)
        self.updates = posix_update.Updater(self.settings)  # 新しい版の確認(通信は updater.py だけ)

    WORD_FRESH = 3.0  # 覚えてからこの秒数を過ぎた知らせは出さない(別のアプリへ移ったあとに出るのを防ぐ)

    def _on_word(self, reading, word):
        self.new_word = (time.monotonic(), reading, word)

    def _take_new_word(self):
        """覚えたばかりの語を {"reading", "word"} で返して忘れる。無ければ null。"""
        item, self.new_word = self.new_word, None
        if item is None or time.monotonic() - item[0] > self.WORD_FRESH:
            return None
        return {"reading": item[1], "word": item[2]}

    def _is_pending(self):
        e = self.engine
        with e.lock:
            if e.waiting:
                return True
            if e.live_enabled and e.segments is None and len(e.romaji.kana) >= 2:
                if e.prefetch_timer is not None and e.prefetch_timer.is_alive():
                    return True
                if e.live_key is not None:
                    entry = e.cache.get(e.live_key)
                    if entry is not None and entry.get("cands") is None:
                        return True
            return False

    def handle(self, client, line):
        if line == "VIEW":
            view = self.engine.view()
            if view is not None:  # mac の候補ウィンドウはこの倍率で文字と余白を大きくする(設定の「候補ウィンドウの大きさ」)
                view = dict(view, zoom=candidate_zoom(self.settings["candidate_size"]))
            return json.dumps(view, ensure_ascii=False)
        if line == "NEW_WORD":  # macOS の自動登録の知らせ(キーのたびに聞きに来る)
            return json.dumps(self._take_new_word(), ensure_ascii=False)
        if line == "MODE":
            return "1" if self.engine.enabled else "0"
        if line == "PENDING":
            return "1" if self._is_pending() else "0"
        if line == "INFO":
            return json.dumps({
                "model": exner_lm.describe(),
                "ai_enabled": bool(self.engine.ai_enabled),
                "live_conversion": bool(self.engine.live_enabled),
                "kana_input": bool(self.engine.kana_mode),
                "candidate_size": self.settings["candidate_size"],
                "space_width": self.settings["space_width"],
                "support_dir": LOCAL,
            }, ensure_ascii=False)
        if line == "TOGGLE_AI":
            val = not bool(self.settings["ai_enabled"])
            self.settings["ai_enabled"] = val
            return "1" if val else "0"
        if line == "TOGGLE_LIVE":
            val = not bool(self.settings["live_conversion"])
            self.settings["live_conversion"] = val
            return "1" if val else "0"
        if line == "TOGGLE_KANA":
            val = not bool(self.settings["kana_input"])
            self._set_kana(val)
            return "1" if val else "0"
        if line.startswith("SET_KANA\t"):
            self._set_kana(line.endswith("\t1"))
            return "OK"
        if line.startswith("SET_AI\t") or line.startswith("SET_LIVE\t"):  # Linux の IBus の窓口から
            key = "ai_enabled" if line.startswith("SET_AI") else "live_conversion"
            self.settings[key] = line.endswith("\t1")
            return "OK"
        if line.startswith("SET_CAND_SIZE\t"):  # mac・Linux の入力メニューの「候補ウィンドウの大きさ」
            key = line.split("\t", 1)[1]
            if key not in [k for k, _, _ in CANDIDATE_SIZES]:
                return "NG"
            self.settings["candidate_size"] = key
            return "OK"
        if line.startswith("SET_SPACE\t"):  # 同じく「スペースの幅」
            key = line.split("\t", 1)[1]
            if key not in [k for k, _ in SPACE_WIDTHS]:
                return "NG"
            self.settings["space_width"] = key
            return "OK"
        if line.startswith("UPDATE_"):
            return self.updates.handle(line)
        if line == "WORDS" or line.startswith("WORDS_"):
            return json.dumps(self.words(line.split("\t")), ensure_ascii=False)
        if line == "PING":
            return "PONG"
        return self.engine.handle(client, line)

    def _set_kana(self, on):
        """かな入力とローマ字入力を切り替える。入力中の文字は先に確定する。"""
        e = self.engine
        with e.lock:
            if e.composing():
                e.commit()
                if e.client:
                    e.push(e.client)
        self.settings["kana_input"] = on

    def words(self, args):
        """ユーザー辞書の窓(macOS の入力メニュー・Linux の exner.dict_window)から。返事はどれも JSON。

        WORDS                       → {"auto": 自動で登録するか, "items": [[読み, 語, 登録日, "auto"|"manual"], …]}(新しい順)
        WORDS_ADD\t読み\t語          → {"ok", "message"}(手で足した語は初めから先頭に出す)
        WORDS_DEL\t読み\t語[\t読み\t語 …] → {"ok", "removed"}
        WORDS_AUTO\t0|1             → {"ok", "auto"}
        WORDS_IMPORT\tファイル       → {"ok", "message"}(ほかの IME の辞書。処理は dictio.py)
        WORDS_EXPORT\tファイル       → {"ok", "message"}
        """
        cmd, rest = args[0], args[1:]
        words = self.engine.user_words
        if cmd == "WORDS":
            return {"auto": bool(self.settings["user_words_auto"]),
                    "items": [[r, w, v.get("added", ""), v.get("how", "auto")] for r, w, v in words.items()]}
        if cmd == "WORDS_ADD" and len(rest) == 2:
            w = rest[1].strip()
            if not rest[0].strip() or not w:
                return {"ok": False, "message": "読みと語を入れてください。"}
            r = dictio.to_reading(rest[0])
            if not r:
                return {"ok": False, "message": dictio.BAD_READING}
            words.add(r, w, "manual", n=2)
            return {"ok": True, "message": f"「{w}」を登録しました。"}
        if cmd == "WORDS_DEL" and rest and len(rest) % 2 == 0:
            pairs = list(zip(rest[0::2], rest[1::2]))
            for r, w in pairs:
                words.remove(r, w)
            return {"ok": True, "removed": len(pairs)}
        if cmd == "WORDS_AUTO" and len(rest) == 1:
            self.settings["user_words_auto"] = rest[0] == "1"
            return {"ok": True, "auto": rest[0] == "1"}
        if cmd == "WORDS_IMPORT" and len(rest) == 1:
            try:
                return {"ok": True, "message": dictio.import_file(rest[0], words).message()}
            except dictio.DictFormatError as e:
                return {"ok": False, "message": str(e)}
            except OSError:
                return {"ok": False, "message": "ファイルを開けませんでした。"}
        if cmd == "WORDS_EXPORT" and len(rest) == 1:
            try:
                return {"ok": True, "message": f"{dictio.export_file(rest[0], words)} 語を書き出しました。"}
            except OSError:
                return {"ok": False, "message": "書き出せませんでした。"}
        return {"ok": False, "message": "unknown"}

    def run(self):
        self.server.start()
        threading.Thread(target=self._load_models, daemon=True, name="models").start()
        threading.Thread(target=self.updates.run_forever, daemon=True, name="update").start()
        log.info("Exner daemon listening on %s", self.server.path)
        threading.Event().wait()

    def _load_models(self):
        if not exner_lm.load(self.settings["lm_device"], self.settings["lm_release_minutes"]):
            local_lm.load()


def main():
    setup_logging()
    path = sys.argv[1] if len(sys.argv) > 1 else SOCKET_PATH
    HeadlessDaemon(path).run()


if __name__ == "__main__":
    main()
