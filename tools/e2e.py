"""実物の Exner IME を入力方式として使い、テスト用ウィンドウにキーを送って、入った文字を確かめる。

使い方: python tools/e2e.py [ExnerIME.exe のパス]   (省略時は python -m exner で起動)
  前提: 入力方式の DLL が登録済み(インストール済み、または regsvr32 済み)
  環境変数 E2E_PYTHON … Exner IME を動かす Python(既定は今の Python)
画面とキーボードを十数秒使う。テスト用ウィンドウが前面にないときは、キーを送らずに止まる。
終わったら、入力方式を元に戻す。
"""
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from ctypes import wintypes

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TIPCTL = os.environ.get("E2E_TIPCTL", os.path.join(ROOT, "build", "tip", "tipctl.exe"))
# (打つキー, 期待する文字[, Space を押す回数(既定 1)])。"^" は半角/全角キー。記号のキーは JIS 配列
CASES = [("tesutochuu", "テスト中"),
         ("asitaekimaedetanakasantoau", "明日駅前で田中さんと会う"),
         ("kinoutanakasankaradenwagaatte,", "昨日田中さんから電話があって、"),
         ("^abc^", "abc"),
         ("10~20", "10～20", 0),           # 数字と全角の ～ をそのまま確定
         ("123", "１２３", 2),              # 2 番目が全角の数字
         ("hidari", "←", 2),               # 「左」の次が ←
         ("yajirusi", "→", 4),             # 矢印 ← ↑ →
         ("sushi", "🍣", 6)]               # 絵文字(サロゲートペア)も確定できる
VK_HANKAKU = 0xF3
VK_SHIFT = 0x10
JIS_KEYS = {",": (0xBC,), "~": (VK_SHIFT, 0xDE), ":": (0xBA,), ";": (0xBB,), "-": (0xBD,), ".": (0xBE,)}
user32 = ctypes.WinDLL("user32")
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass


class KI(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class INPUT(ctypes.Structure):
    class U(ctypes.Union):
        _fields_ = [("ki", KI), ("pad", ctypes.c_byte * 32)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", U)]


def press(vk, up=False):
    inp = INPUT(type=1)
    inp.ki = KI(vk, 0, 2 if up else 0, 0, 0)
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def tipctl(*args):
    return subprocess.run([TIPCTL, *args], capture_output=True, text=True).stdout.strip()


def main():
    exe = sys.argv[1] if len(sys.argv) > 1 else None
    out_dir = tempfile.mkdtemp(prefix="exner-e2e-")
    home = os.path.join(out_dir, "home")
    os.makedirs(home)
    with open(os.path.join(home, "settings.json"), "w", encoding="utf-8") as f:
        json.dump({"welcomed": True, "start_on": True}, f)  # 最初の案内画面を出さない
    env = dict(os.environ, EXNER_HOME=home, PYTHONPATH=os.path.join(ROOT, "src"))
    if not exe:  # 開発中: すでに動いている Exner IME があれば止めてから
        subprocess.run(["taskkill", "/IM", "ExnerIME.exe", "/F"], capture_output=True)
    cmd = [exe] if exe else [os.environ.get("E2E_PYTHON", sys.executable), "-m", "exner"]
    proc = subprocess.Popen(cmd, env=env)
    saved = tipctl("save").split()
    tipctl("add")
    k32 = ctypes.WinDLL("kernel32")
    session = wintypes.DWORD()
    k32.ProcessIdToSessionId(k32.GetCurrentProcessId(), ctypes.byref(session))
    for _ in range(60):  # Exner IME が受け付けを始めるまで待つ(初回の起動はウイルス検査で遅いことがある)
        if k32.WaitNamedPipeW(rf"\\.\pipe\ExnerIME.{session.value}", 500):
            break
        time.sleep(0.5)
    time.sleep(1)

    root = tk.Tk()
    root.title("Exner IME e2e")
    root.geometry("760x220+200+200")
    text = tk.Text(root, font=("Yu Gothic UI", 16))
    text.pack(fill="both", expand=True)
    results, failures = [], []

    def tap(*vks):
        fg = user32.GetForegroundWindow()
        if fg != hwnd:
            title = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(fg, title, 256)
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
            raise SystemExit(f"テスト用ウィンドウが前面にないので中止しました(前面: {title.value!r}, pid {pid.value})")
        for v in vks:
            press(v)
        for v in reversed(vks):
            press(v, True)
        time.sleep(0.03)

    def pump(n):
        for _ in range(n):
            root.update()
            time.sleep(0.05)

    def shot(name):
        try:
            from PIL import ImageGrab
            ImageGrab.grab().save(os.path.join(out_dir, name))
        except Exception:
            pass

    def run():
        global hwnd
        hwnd = int(root.wm_frame(), 16)
        fg = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
        me = ctypes.windll.kernel32.GetCurrentThreadId()
        user32.AttachThreadInput(me, fg, True)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.AttachThreadInput(me, fg, False)
        text.focus_force()
        pump(6)
        tipctl("activate")
        pump(10)
        for i, (keys, want, *rest) in enumerate(CASES):
            spaces = rest[0] if rest else 1
            before = text.get("1.0", "end-1c")
            for c in keys:
                tap(*((VK_HANKAKU,) if c == "^" else JIS_KEYS.get(c) or (ord(c.upper()),)))
                time.sleep(0.05)
            if "^" not in keys:
                pump(6)
                for k in range(spaces):
                    tap(0x20)
                    pump(30 if k == 0 else 4)
                shot(f"candidates_{i}.png")
                tap(0x0D)
            pump(8)
            got = text.get("1.0", "end-1c")[len(before):]
            results.append(got)
            if got != want:
                failures.append(f"{keys}: {got!r} (期待 {want!r})")
        root.after(200, root.destroy)

    root.after(300, run)
    try:
        root.mainloop()
    finally:
        if len(saved) == 5:
            tipctl("restore", *saved)
        proc.terminate()
    sys.stdout.reconfigure(encoding="utf-8")
    for r in results:
        print("入力:", r)
    print("スクリーンショット:", out_dir)
    if failures or len(results) != len(CASES):
        print("失敗:", *failures, sep="\n  ")
        sys.exit(1)
    print("OK")


if __name__ == "__main__":
    main()
