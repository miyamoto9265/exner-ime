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

from . import exner_lm, local_lm
from .config import LOCAL, Settings, setup_logging
from .converter import Converter
from .engine import Engine
from .history import History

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
        finally:
            try:
                self.handler(client_id, "ENDED")
            except Exception:
                pass


class HeadlessDaemon:
    """GUI をフロントエンド側(macOS Swift NSPanel など)に任せ、変換エンジンだけを常駐させるデーモン。"""

    def __init__(self, socket_path=SOCKET_PATH):
        self.settings = Settings()
        self.history = History(enabled=lambda: bool(self.settings["history_enabled"]))
        self.engine = Engine(Converter(), self.settings, on_change=lambda what: None,
                             push=lambda client: None, history=self.history)
        self.server = UnixSocketServer(self.handle, path=socket_path)

    def handle(self, client, line):
        if line == "VIEW":
            return json.dumps(self.engine.view(), ensure_ascii=False)
        if line == "MODE":
            return "1" if self.engine.enabled else "0"
        if line == "PING":
            return "PONG"
        return self.engine.handle(client, line)

    def run(self):
        self.server.start()
        threading.Thread(target=self._load_models, daemon=True, name="models").start()
        log.info("Exner daemon listening on %s", self.server.path)
        threading.Event().wait()

    def _load_models(self):
        if not exner_lm.load(self.settings["lm_device"]):
            local_lm.load()


def main():
    setup_logging()
    path = sys.argv[1] if len(sys.argv) > 1 else SOCKET_PATH
    HeadlessDaemon(path).run()


if __name__ == "__main__":
    main()
