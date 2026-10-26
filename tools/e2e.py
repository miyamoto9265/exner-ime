"""実物の Sakiyomi を起動し、テスト用ウィンドウにキーを送って、入った文字を確かめる。

使い方: python tools/e2e.py [Sakiyomi.exe のパス]   (省略時は python -m sakiyomi で起動)
  環境変数 E2E_LINES   … 打つローマ字を | 区切りで(既定は下の LINES)
  環境変数 E2E_IME_ON=1 … Windows の IME をオンにした状態から始める
画面とキーボードを数秒間使う。テスト用ウィンドウが前面にないときは、キーを送らずに止まる。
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
LINES = [("tesutochuu", "テスト中"), ("asitaekimaedetanakasantoau", None), ("kinoutanakasankaradenwagaatte,", None)]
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


def main():
    exe = sys.argv[1] if len(sys.argv) > 1 else None
    out_dir = tempfile.mkdtemp(prefix="sakiyomi-e2e-")
    lines = [(s, None) for s in os.environ["E2E_LINES"].split("|")] if os.environ.get("E2E_LINES") else LINES
    home = os.path.join(out_dir, "home")
    os.makedirs(home)
    with open(os.path.join(home, "settings.json"), "w", encoding="utf-8") as f:
        json.dump({"welcomed": True, "start_on": False}, f)  # 最初の案内画面を出さない
    env = dict(os.environ, SAKIYOMI_TEST_INJECTED="1", SAKIYOMI_HOME=home,
               PYTHONPATH=os.path.join(ROOT, "src"))
    cmd = [exe] if exe else [os.environ.get("E2E_PYTHON", sys.executable), "-m", "sakiyomi"]
    proc = subprocess.Popen(cmd, env=env)
    time.sleep(3)

    root = tk.Tk()
    root.title("Sakiyomi e2e")
    root.geometry("760x220+200+200")
    text = tk.Text(root, font=("Yu Gothic UI", 16))
    text.pack(fill="both", expand=True)
    results, failures = [], []

    def tap(*vks):
        if user32.GetForegroundWindow() != hwnd:
            raise SystemExit("テスト用ウィンドウが前面にないので中止しました")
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
        pump(10)
        if os.environ.get("E2E_IME_ON") == "1":
            imm = ctypes.WinDLL("imm32")
            imm.ImmGetDefaultIMEWnd.restype = wintypes.HWND
            user32.SendMessageW(imm.ImmGetDefaultIMEWnd(hwnd), 0x283, 6, 1)
            pump(4)
        tap(0x11, 0x10, 0x20)  # Ctrl+Shift+Space でオン
        pump(6)
        for i, (line, want) in enumerate(lines):
            before = text.get("1.0", "end-1c")
            for c in line:
                tap(0xBC if c == "," else ord(c.upper()))
                time.sleep(0.05)
            pump(6)
            tap(0x20)
            pump(30)
            shot(f"candidates_{i}.png")
            tap(0x0D)
            pump(6)
            got = text.get("1.0", "end-1c")[len(before):]
            results.append(got)
            if want and got != want:
                failures.append(f"{line}: {got!r} (期待 {want!r})")
        tap(0x11, 0x10, 0x20)  # オフ
        root.after(200, root.destroy)

    root.after(300, run)
    try:
        root.mainloop()
    finally:
        proc.terminate()
    sys.stdout.reconfigure(encoding="utf-8")
    for r in results:
        print("入力:", r)
    print("スクリーンショット:", out_dir)
    if failures or len(results) != len(lines):
        print("失敗:", *failures, sep="\n  ")
        sys.exit(1)
    print("OK")


if __name__ == "__main__":
    main()
