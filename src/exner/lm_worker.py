"""Exner LM の ONNX の実行を別のプロセス(子プロセス)で行う。

本体のプロセスで ONNX Runtime のセッションを作ると、作っている間(約 0.7 秒)は Python の GIL を握ったままになり、
キーを受けて返事をするスレッドまで止まる(打ち始めのラグ)。子プロセスで作れば本体は止まらない。
しばらく使わないときは子プロセスごと終わらせ、メモリをすべて返す(exner_lm.ExnerLM.release_if_idle)。

子プロセスは numpy と onnxruntime だけを読み込み、受け取った入力で session.run した結果を返す。
入力の組み立てや網・ビタビは本体(exner_lm.py)のまま。やりとりは multiprocessing の Pipe(pickle)。
"""
import logging
import multiprocessing
import os
import threading
import time

log = logging.getLogger(__name__)
START_TIMEOUT = 120  # 子プロセスが読み込みを終えるのを待つ上限(秒)


def open_session(ort, directory, device):
    """(セッション, 使っている実行先の名前)。device: auto(GPU があれば GPU)・gpu・cpu。"""
    full, half = os.path.join(directory, "model.onnx"), os.path.join(directory, "model.fp16.onnx")
    small = os.path.join(directory, "model.int8.onnx")  # CPU 用。float32 より約 2 倍速く、点数は変わらなかった
    available = ort.get_available_providers()
    tries = []
    if device != "cpu":
        for p in ("DmlExecutionProvider", "CUDAExecutionProvider"):
            if p in available:
                tries.append((p, half if os.path.exists(half) else full))
    tries.append(("CPUExecutionProvider", next((p for p in (small, full, half) if os.path.exists(p)), full)))
    for provider, path in tries:
        opts = ort.SessionOptions()
        if provider == "DmlExecutionProvider":  # DirectML の決まり
            opts.enable_mem_pattern = False
            opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        if provider == "CPUExecutionProvider":
            opts.intra_op_num_threads = min(8, max(1, (os.cpu_count() or 2) // 2))
            # アリーナ(使い終えた作業用メモリを返さずにため込む仕組み)を使わない。常駐のプライベートメモリが
            # 約 900MB → 約 430MB。短い読みの中央値は 16.5 → 17.7ms、1 位の結果は同じ(2026-12-20 PC、262 入力)
            opts.enable_cpu_mem_arena = False
        try:
            s = ort.InferenceSession(path, opts, providers=[provider] if provider == "CPUExecutionProvider"
                                     else [provider, "CPUExecutionProvider"])
            if s.get_providers()[0] == provider:
                return s, provider
        except Exception:
            log.exception("could not start Exner LM on %s", provider)
    raise RuntimeError("Exner LM のモデルを読み込めませんでした")


def serve(conn, directory, device):
    """子プロセスの本体。("ready", 実行先) か ("error", 説明) を送ってから、入力を受けて結果を返し続ける。
    None を受けるか、本体が終わって接続が切れたら終わる。"""
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")  # numpy の作業用メモリを増やさない(exner_lm.py と同じ)
    try:
        import onnxruntime as ort
        if hasattr(ort, "disable_telemetry_events"):
            ort.disable_telemetry_events()
        session, provider = open_session(ort, directory, device)
    except Exception as e:
        conn.send(("error", repr(e)))
        return
    conn.send(("ready", provider))
    while True:
        try:
            feeds = conn.recv()
        except (EOFError, OSError):
            return
        if feeds is None:
            return
        try:
            conn.send(("ok", session.run(["score"], feeds)[0]))
        except Exception as e:
            conn.send(("error", repr(e)))


class Worker:
    """子プロセス 1 つを起こし、止め、入力を送る。run は 1 本ずつ呼ぶ(ExnerLM.lock の中から)。"""

    def __init__(self, directory, device):
        self.directory, self.device = directory, device
        self.proc = self.conn = None
        self.provider = None
        self.state = "stopped"  # stopped・starting・ready・failed
        self.ready = threading.Event()  # 読み込みが終わった(成功でも失敗でも)
        self.lock = threading.Lock()

    def start(self):
        """止まっていれば起こす(待たない)。"""
        with self.lock:
            if self.state in ("starting", "ready"):
                return
            ctx = multiprocessing.get_context("spawn")
            parent, child = ctx.Pipe()
            proc = ctx.Process(target=serve, args=(child, self.directory, self.device), daemon=True,
                               name="exner-lm")
            proc.start()
            child.close()
            self.proc, self.conn, self.state = proc, parent, "starting"
            self.ready.clear()
        threading.Thread(target=self._wait_ready, args=(parent, time.monotonic()), daemon=True,
                         name="exner-lm-start").start()

    def _wait_ready(self, conn, t0):
        try:
            kind, value = conn.recv()  # 待つ間は GIL を手放す
        except (EOFError, OSError) as e:
            kind, value = "error", repr(e)
        with self.lock:
            if conn is not self.conn:
                return  # 待っている間に止めた
            if kind == "ready":
                self.provider, self.state = value, "ready"
                log.info("Exner LM started on %s (%d ms)", value, (time.monotonic() - t0) * 1000)
            else:
                self.state = "failed"
                log.error("could not start Exner LM: %s", value)
            self.ready.set()

    def wait(self, timeout=START_TIMEOUT):
        """読み込みを待つ。使えるようになったら True。"""
        self.ready.wait(timeout)
        return self.state == "ready"

    def run(self, feeds):
        if self.state != "ready" and not self.wait():
            raise RuntimeError("Exner LM が使えません")
        self.conn.send(feeds)
        kind, value = self.conn.recv()
        if kind != "ok":
            raise RuntimeError(value)
        return value

    def stop(self):
        """子プロセスを終わらせる(メモリをすべて返す)。"""
        with self.lock:
            conn, proc, was_ready = self.conn, self.proc, self.state == "ready"
            self.conn = self.proc = None
            self.state = "stopped"
            self.ready.clear()
        if proc is None:
            return
        if was_ready:
            try:
                conn.send(None)
            except OSError:
                pass
        proc.join(2)
        if proc.is_alive():
            proc.terminate()
            proc.join(2)
        conn.close()
