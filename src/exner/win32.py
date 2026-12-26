"""Windows API まわり (ctypes)。"""
import ctypes
import logging
import sys
import threading
import winreg
from ctypes import wintypes

log = logging.getLogger(__name__)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
oleacc = ctypes.WinDLL("oleacc")

# モニターごとの拡大率に対応する。v2 (Windows 10 1703 以降) でないと、タイトルバーなど Windows が描く枠が
# メインのモニターの拡大率のままになる(175% の 4K から 100% の 1080p へ出すと枠だけ大きい)。古い Windows は v1。
try:
    if not user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        raise OSError
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

ULONG_PTR = ctypes.c_size_t
LRESULT = ctypes.c_ssize_t
WM_APP = 0x8000

WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD), ("hwndActive", wintypes.HWND),
                ("hwndFocus", wintypes.HWND), ("hwndCapture", wintypes.HWND),
                ("hwndMenuOwner", wintypes.HWND), ("hwndMoveSize", wintypes.HWND),
                ("hwndCaret", wintypes.HWND), ("rcCaret", wintypes.RECT)]


kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, wintypes.UINT]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.LoadImageW.restype = wintypes.HANDLE
user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                              wintypes.UINT]
user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  wintypes.HWND, wintypes.LPVOID]
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ULONG_PTR, wintypes.LPCWSTR]
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.DestroyMenu.argtypes = [wintypes.HMENU]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]

HWND_TOPMOST = wintypes.HWND(-1)
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x10, 0x40


# ---------------------------------------------------------------- 入力方式とつなぐ名前付きパイプ

kernel32.CreateNamedPipeW.restype = wintypes.HANDLE
kernel32.CreateNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                      wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID]
kernel32.ConnectNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
kernel32.DisconnectNamedPipe.argtypes = [wintypes.HANDLE]
kernel32.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                              wintypes.LPVOID]
kernel32.WriteFile.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                               wintypes.LPVOID]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.ULONG)]

PIPE_ACCESS_DUPLEX = 0x3
PIPE_TYPE_MESSAGE, PIPE_READMODE_MESSAGE, PIPE_WAIT = 0x4, 0x2, 0x0
PIPE_UNLIMITED_INSTANCES = 255
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
ERROR_PIPE_CONNECTED, ERROR_MORE_DATA = 535, 234
# 本人と、ストアアプリなどの隔離されたアプリ(AC)、低い整合性レベルのプロセスからもつなげるようにする
PIPE_SDDL = "D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;IU)(A;;GA;;;AC)(A;;GA;;;S-1-15-2-2)S:(ML;;NW;;;LW)"


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", wintypes.LPVOID),
                ("bInheritHandle", wintypes.BOOL)]


def pipe_name():
    session = wintypes.DWORD()
    kernel32.ProcessIdToSessionId(kernel32.GetCurrentProcessId(), ctypes.byref(session))
    return rf"\\.\pipe\ExnerIME.{session.value}"


class PipeServer(threading.Thread):
    """入力方式 (各アプリに読み込まれた DLL) からの接続を受ける。
    最初のメッセージが HELLO なら要求と応答のやりとり、EVENTS ならこちらから知らせる専用の接続。"""

    def __init__(self, handle):
        super().__init__(daemon=True, name="pipe-server")
        self.handle = handle  # handle(client, line) -> 応答
        self.events = {}  # client → 知らせ用のパイプ
        self.lock = threading.Lock()
        sd, size = wintypes.LPVOID(), wintypes.ULONG()
        advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(PIPE_SDDL, 1, ctypes.byref(sd), ctypes.byref(size))
        self.sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), sd, False)

    def run(self):
        name = pipe_name()
        while True:
            h = kernel32.CreateNamedPipeW(name, PIPE_ACCESS_DUPLEX, PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_WAIT,
                                          PIPE_UNLIMITED_INSTANCES, 65536, 65536, 0, ctypes.byref(self.sa))
            if h == INVALID_HANDLE_VALUE:
                log.error("CreateNamedPipe failed: %s", ctypes.get_last_error())
                return
            if kernel32.ConnectNamedPipe(h, None) or ctypes.get_last_error() == ERROR_PIPE_CONNECTED:
                threading.Thread(target=self.serve, args=(h,), daemon=True, name="pipe-client").start()
            else:
                kernel32.CloseHandle(h)

    @staticmethod
    def read(h):
        data = b""
        buf = ctypes.create_string_buffer(65536)
        while True:
            n = wintypes.DWORD()
            ok = kernel32.ReadFile(h, buf, len(buf), ctypes.byref(n), None)
            data += buf.raw[:n.value]
            if ok:
                return data.decode("utf-8", "replace")
            if ctypes.get_last_error() != ERROR_MORE_DATA:
                return None

    @staticmethod
    def write(h, text):
        data = text.encode("utf-8")
        n = wintypes.DWORD()
        return bool(kernel32.WriteFile(h, data, len(data), ctypes.byref(n), None))

    def serve(self, h):
        client = None
        try:
            first = self.read(h)
            if first is None:
                return
            kind, _, client = first.partition("\t")
            if kind == "EVENTS":
                with self.lock:
                    old = self.events.get(client)
                    self.events[client] = h
                if old:
                    kernel32.CloseHandle(old)
                return  # 閉じるのは push() か、次に同じ相手がつないだとき
            if kind != "HELLO":
                return
            self.write(h, "OK")
            while True:
                line = self.read(h)
                if line is None:
                    return
                try:
                    resp = self.handle(client, line)
                except Exception:
                    log.exception("request failed: %s", line.split("\t")[0])
                    resp = "0\t\t"
                if not self.write(h, resp):
                    return
        finally:
            with self.lock:
                registered = self.events.get(client) == h
            if not registered:
                kernel32.DisconnectNamedPipe(h)
                kernel32.CloseHandle(h)

    def push_all(self, message):
        """つながっている入力方式すべてに知らせる(日本語入力のオン/オフが変わったときなど)。"""
        with self.lock:
            clients = list(self.events)
        for client in clients:
            self.push(client, message)

    def push(self, client, message="REFRESH"):
        """入力方式に知らせる(状態を取りに来てもらう)。"""
        with self.lock:
            h = self.events.get(client)
        if h and not self.write(h, message):
            with self.lock:
                if self.events.get(client) == h:
                    del self.events[client]
            kernel32.CloseHandle(h)


# ---------------------------------------------------------------- キーボード一覧への登録

CLSID = "{E65CA52F-D7D2-40B8-ABA6-A7FE331EF14B}"
PROFILE = "{C3DA9F26-E12A-4BCD-8631-EFD2C743A979}"
TIP = f"0411:{CLSID}{PROFILE}"


def install_layout(remove=False):
    """いまのユーザーの「キーボード レイアウト」一覧に Exner IME を入れる(外す)。"""
    fn = ctypes.WinDLL("input").InstallLayoutOrTip
    fn.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    return bool(fn(TIP, 1 if remove else 0))


def forget_tip_user_settings():
    """一覧から外したあとに HKCU に残る TIP のキー(Enable=0)を消す。アンインストール時(本人として)。"""
    def delete_tree(sub):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as k:
                children = []
                while True:
                    try:
                        children.append(winreg.EnumKey(k, len(children)))
                    except OSError:
                        break
            for child in children:
                delete_tree(sub + "\\" + child)
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, sub)
        except FileNotFoundError:
            pass
        except OSError:
            log.warning("could not delete HKCU\\%s", sub, exc_info=True)

    delete_tree(rf"Software\Microsoft\CTF\TIP\{CLSID}")


# ---------------------------------------------------------------- キャレット位置 (入力方式から位置が届かないとき用)

class VARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort),
                ("r3", ctypes.c_ushort), ("val", ctypes.c_longlong), ("pad", ctypes.c_longlong)]


class GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_ulong), ("d2", ctypes.c_ushort), ("d3", ctypes.c_ushort),
                ("d4", ctypes.c_ubyte * 8)]


IID_IAccessible = GUID(0x618736E0, 0x3C3D, 0x11CF,
                       (ctypes.c_ubyte * 8)(0x81, 0x0C, 0x00, 0xAA, 0x00, 0x38, 0x9B, 0x71))
OBJID_CARET = -8
ACC_LOCATION = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(ctypes.c_long),
                                  ctypes.POINTER(ctypes.c_long), ctypes.POINTER(ctypes.c_long),
                                  ctypes.POINTER(ctypes.c_long), VARIANT)
COM_RELEASE = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
oleacc.AccessibleObjectFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.POINTER(GUID),
                                              ctypes.POINTER(ctypes.c_void_p)]


def _msaa_caret(hwnd):
    obj = ctypes.c_void_p()
    if oleacc.AccessibleObjectFromWindow(hwnd, OBJID_CARET & 0xFFFFFFFF, ctypes.byref(IID_IAccessible),
                                         ctypes.byref(obj)) != 0 or not obj:
        return None
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    try:
        x, y, w, h = (ctypes.c_long() for _ in range(4))
        ACC_LOCATION(vtbl[22])(obj, ctypes.byref(x), ctypes.byref(y), ctypes.byref(w), ctypes.byref(h),
                               VARIANT(vt=3))  # VT_I4, CHILDID_SELF
        if h.value > 0 and (x.value or y.value):
            return x.value, y.value, h.value
    except OSError:
        pass
    finally:
        COM_RELEASE(vtbl[2])(obj)
    return None


def caret_rect():
    """(x, 上端 y, 高さ)。Win32 のキャレット → MSAA のキャレット → ウィンドウ中央 の順に試す。"""
    fg = user32.GetForegroundWindow()
    info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
    tid = user32.GetWindowThreadProcessId(fg, None)
    if user32.GetGUIThreadInfo(tid, ctypes.byref(info)):
        if info.hwndCaret:
            r = info.rcCaret
            pt = wintypes.POINT(r.left, r.top)
            user32.ClientToScreen(info.hwndCaret, ctypes.byref(pt))
            if pt.x or pt.y:
                return pt.x, pt.y, max(r.bottom - r.top, 16)
        hit = _msaa_caret(info.hwndFocus or fg)
        if hit:
            return hit
    hit = _msaa_caret(fg)
    if hit:
        return hit
    r = wintypes.RECT()
    user32.GetWindowRect(fg, ctypes.byref(r))
    return (r.left + r.right) // 2 - 150, (r.top + r.bottom) // 2, 24


# ---------------------------------------------------------------- 手前に出るがフォーカスを奪わない窓

GWL_EXSTYLE = -20
WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST = 0x08000000, 0x80, 0x8
WS_EX_LAYERED, WS_EX_TRANSPARENT = 0x80000, 0x20


def make_floating(win, click_through=True, rounded=True):
    """Tk の窓を、フォーカスを奪わない最前面の窓にする。click_through ならマウスも素通しする。
    rounded=False: Windows 11 の角丸と細い縁を付けない(透明な余白のある窓では、縁が宙に浮いた枠に見える)。"""
    before = user32.GetForegroundWindow()
    win.overrideredirect(True)
    win.attributes("-topmost", True)
    if click_through:
        win.attributes("-alpha", 0.99)  # レイヤードウィンドウにする(クリック素通しに必要)
    win.update_idletasks()
    hwnd = int(win.wm_frame(), 16)
    style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    extra = WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
    if click_through:
        extra |= WS_EX_LAYERED | WS_EX_TRANSPARENT
    user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style | extra)
    try:  # Windows 11 では角を丸める(DWMWA_WINDOW_CORNER_PREFERENCE = DWMWCP_ROUNDSMALL)、または丸めない(DONOTROUND)
        pref = ctypes.c_int(3 if rounded else 1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
        if not rounded:  # 縁の線も消す(DWMWA_BORDER_COLOR = DWMWA_COLOR_NONE)
            color = ctypes.c_uint(0xFFFFFFFE)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(color), ctypes.sizeof(color))
    except (AttributeError, OSError):  # Windows 10 には無い
        pass
    user32.ShowWindow(hwnd, SW_HIDE)
    # Tk は作った窓を一度前面に出すので、打っている最中のアプリに前面を返す
    if before and user32.GetForegroundWindow() != before:
        user32.SetForegroundWindow(before)
    return hwnd


def round_corners(win):
    """Windows 11 で枠のない窓の角を丸める(DWMWA_WINDOW_CORNER_PREFERENCE = DWMWCP_ROUND)。10 では四角のまま。"""
    win.update_idletasks()
    try:
        pref = ctypes.c_int(2)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(int(win.wm_frame(), 16), 33, ctypes.byref(pref), ctypes.sizeof(pref))
    except (AttributeError, OSError, ValueError):
        pass


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


user32.MonitorFromPoint.restype = wintypes.HANDLE
user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]


def monitor_at(x, y):
    """(x, y) のあるモニターの作業領域 (左, 上, 右, 下) と拡大率 (1.0 = 96 dpi)。
    タスクバーを除いた範囲。マルチディスプレイでは、メインのモニターではなくそのモニターの値を返す。"""
    mon = user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2)  # MONITOR_DEFAULTTONEAREST
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    if not mon or not user32.GetMonitorInfoW(mon, ctypes.byref(info)):
        return None, None
    r = info.rcWork
    scale = None
    try:
        dx, dy = wintypes.UINT(), wintypes.UINT()
        if ctypes.windll.shcore.GetDpiForMonitor(mon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0:  # MDT_EFFECTIVE_DPI
            scale = dx.value / 96
    except (AttributeError, OSError):
        pass
    return (r.left, r.top, r.right, r.bottom), scale


class MINMAXINFO(ctypes.Structure):
    _fields_ = [("ptReserved", wintypes.POINT), ("ptMaxSize", wintypes.POINT), ("ptMaxPosition", wintypes.POINT),
                ("ptMinTrackSize", wintypes.POINT), ("ptMaxTrackSize", wintypes.POINT)]


WM_GETMINMAXINFO, WM_NCDESTROY, GWLP_WNDPROC, GWL_STYLE = 0x0024, 0x0082, -4, -16
user32.GetDpiForWindow.argtypes = [wintypes.HWND]
user32.GetDpiForWindow.restype = wintypes.UINT
user32.AdjustWindowRectExForDpi.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD, wintypes.BOOL,
                                            wintypes.DWORD, wintypes.UINT]
user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.CallWindowProcW.restype = LRESULT
_fixed_size = {}  # hwnd -> (窓プロシージャ, 元の窓プロシージャ)。コールバックを捨てられないように持っておく
_retired = []  # 閉じた窓のコールバック


def fix_frame_size(win, client_size):
    """大きさを変えられない Tk の窓で、Windows に渡す最小・最大の大きさを「中身＋その窓の拡大率での外枠」に直す。
    Tk は外枠をメインのモニターの拡大率で計算するので、拡大率の違うモニター(175% がメインのとき 100% の 1080p)では
    外枠が 8 px ほど大きく、ドラッグのたびに Windows がその大きさにそろえ、Tk がそれを覚えて、窓が広がり続けた。
    client_size() -> (幅, 高さ) か None(直さない)。窓プロシージャの中で呼ぶので、Tk を呼ばずに返すこと。"""
    hwnd = int(win.wm_frame(), 16)
    if hwnd in _fixed_size:
        return
    old = user32.GetWindowLongPtrW(hwnd, GWLP_WNDPROC)
    sizer = [client_size]  # 窓を閉じたら空にする(取っておくコールバックから、設定の窓とその画像を放す)

    def proc(h, msg, wp, lp):
        res = user32.CallWindowProcW(old, h, msg, wp, lp)
        if msg == WM_GETMINMAXINFO:
            try:
                size = sizer[0]() if sizer else None
                if size:
                    rc = wintypes.RECT(0, 0, int(size[0]), int(size[1]))
                    style = user32.GetWindowLongPtrW(h, GWL_STYLE) & 0xFFFFFFFF
                    ex = user32.GetWindowLongPtrW(h, GWL_EXSTYLE) & 0xFFFFFFFF
                    if user32.AdjustWindowRectExForDpi(ctypes.byref(rc), style, False, ex, user32.GetDpiForWindow(h)):
                        mmi = MINMAXINFO.from_address(lp)
                        w, hh = rc.right - rc.left, rc.bottom - rc.top
                        mmi.ptMinTrackSize.x = mmi.ptMaxTrackSize.x = w
                        mmi.ptMinTrackSize.y = mmi.ptMaxTrackSize.y = hh
            except Exception:  # 窓プロシージャの外へ例外を出さない
                pass
        elif msg == WM_NCDESTROY:
            user32.SetWindowLongPtrW(h, GWLP_WNDPROC, old)
            # いま動いているこのコールバックを捨てると落ちるので、捨てずに取っておく(設定の窓を開くたびに 1 つ)
            _retired.append(_fixed_size.pop(h, None))
            sizer.clear()
        return res

    cb = WNDPROC(proc)
    _fixed_size[hwnd] = (cb, old)
    user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(cb, ctypes.c_void_p).value)


def cursor_monitor():
    """マウスのあるモニターの作業領域と拡大率(monitor_at と同じ形)。タスクバーのアイコンから開く窓に使う。"""
    pt = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(pt)):
        return None, None
    return monitor_at(pt.x, pt.y)


def place(hwnd, x, y, w, h):
    user32.SetWindowPos(hwnd, HWND_TOPMOST, x, y, w, h, SWP_NOACTIVATE | SWP_SHOWWINDOW)


def hide(hwnd):
    user32.ShowWindow(hwnd, SW_HIDE)


# ---------------------------------------------------------------- 起動・多重起動

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart_enabled(name):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, name)
        return True
    except OSError:
        return False


def set_autostart(name, enabled):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, f'"{sys.executable}"')
        else:
            try:
                winreg.DeleteValue(k, name)
            except OSError:
                pass


def single_instance(name):
    """すでに起動していれば False。ハンドルは終了まで持ち続ける(インストーラもこの名前で起動中を見分ける)。"""
    global _mutex
    _mutex = kernel32.CreateMutexW(None, False, name)
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def message_box(text, title, flags=0x40):
    user32.MessageBoxW(None, text, title, flags)


# ---------------------------------------------------------------- 通知領域のアイコン

class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
                ("szInfo", wintypes.WCHAR * 256), ("uVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64),
                ("dwInfoFlags", wintypes.DWORD), ("guidItem", GUID), ("hBalloonIcon", wintypes.HICON)]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR)]


shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 1, 2, 4, 0x10
NIN_BALLOONUSERCLICK = 0x405
WM_TRAY = WM_APP + 10
WM_SHOW_MENU = WM_APP + 11
WM_LBUTTONUP, WM_RBUTTONUP = 0x0202, 0x0205
MF_STRING, MF_SEPARATOR, MF_CHECKED = 0x0, 0x800, 0x8
TPM_RIGHTBUTTON, TPM_RETURNCMD, TPM_NONOTIFY = 0x2, 0x100, 0x80


class TrayIcon(threading.Thread):
    """通知領域のアイコンと右クリックメニュー。
    menu() は [(id, 表示名, チェック有無) または None(区切り)] を返す。選ばれた id は on_command に渡す。"""

    def __init__(self, icon_paths, menu, on_command, on_click):
        super().__init__(daemon=True, name="tray")
        self.icons = {k: user32.LoadImageW(None, p, 1, 0, 0, 0x10 | 0x40) for k, p in icon_paths.items()}
        self.menu, self.on_command, self.on_click = menu, on_command, on_click
        self.on_balloon = lambda: None
        self.proc = WNDPROC(self.wndproc)
        self.state, self.tip = "off", ""
        self._menu_pos = None
        self.ready = threading.Event()
        self.taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")

    def run(self):
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW(lpfnWndProc=self.proc, hInstance=hinst, lpszClassName="ExnerIMETray")
        user32.RegisterClassW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(0, "ExnerIMETray", "Exner IME", 0, 0, 0, 0, 0, None, None, hinst, None)
        self._notify(NIM_ADD)
        self.ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _notify(self, action):
        nid = NOTIFYICONDATAW(cbSize=ctypes.sizeof(NOTIFYICONDATAW), hWnd=self.hwnd, uID=1,
                              uFlags=NIF_MESSAGE | NIF_ICON | NIF_TIP, uCallbackMessage=WM_TRAY,
                              hIcon=self.icons.get(self.state), szTip=self.tip[:127])
        shell32.Shell_NotifyIconW(action, ctypes.byref(nid))

    def update(self, state, tip):
        self.state, self.tip = state, tip
        if self.ready.is_set():
            self._notify(NIM_MODIFY)

    def show_menu(self, x=None, y=None):
        """指定座標(または現在のカーソル位置)にトレイメニューを出す(タスクバーの「あ/A」右クリック用)。"""
        if not self.ready.is_set():
            return
        self._menu_pos = (int(x), int(y)) if (x is not None and y is not None and (x or y)) else None
        user32.PostMessageW(self.hwnd, WM_SHOW_MENU, 0, 0)

    def balloon(self, title, text, on_click=lambda: None):
        """Windows の通知を出す。押されたら on_click。"""
        self.on_balloon = on_click
        if not self.ready.is_set():
            return
        nid = NOTIFYICONDATAW(cbSize=ctypes.sizeof(NOTIFYICONDATAW), hWnd=self.hwnd, uID=1, uFlags=NIF_INFO,
                              szInfo=text[:255], szInfoTitle=title[:63], dwInfoFlags=0x4)  # NIIF_USER: 自分のアイコン
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def remove(self):
        if self.ready.is_set():
            self._notify(NIM_DELETE)

    def wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_TRAY:
            if lparam == WM_LBUTTONUP:
                self.on_click()
            elif lparam == WM_RBUTTONUP:
                self._show_menu()
            elif lparam == NIN_BALLOONUSERCLICK:
                self.on_balloon()
            return 0
        if msg == WM_SHOW_MENU:
            pos, self._menu_pos = self._menu_pos, None
            self._show_menu(pos)
            return 0
        if msg == self.taskbar_created:  # エクスプローラーが再起動したら付け直す
            self._notify(NIM_ADD)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _show_menu(self, pos=None):
        menu = user32.CreatePopupMenu()
        for item in self.menu():
            if item is None:
                user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            else:
                cid, label, checked = item
                user32.AppendMenuW(menu, MF_STRING | (MF_CHECKED if checked else 0), cid, label)
        if pos is not None:
            px, py = pos
        else:
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            px, py = pt.x, pt.y
        user32.SetForegroundWindow(self.hwnd)
        cid = user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY, px, py, 0,
                                    self.hwnd, None)
        user32.PostMessageW(self.hwnd, 0, 0, 0)
        user32.DestroyMenu(menu)
        if cid:
            self.on_command(cid)


# ---- キーと文字(キーボードの配列で違う記号のキーを、前面のアプリの配列で文字にする)
_layout_cache = {}
user32.GetKeyboardLayout.restype = ctypes.c_void_p
user32.GetKeyboardLayout.argtypes = [wintypes.DWORD]
user32.MapVirtualKeyExW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
user32.ToUnicodeEx.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_ubyte), wintypes.LPWSTR,
                               ctypes.c_int, wintypes.UINT, ctypes.c_void_p]


def key_char(vk, shift):
    """仮想キーを、前面のウィンドウのキーボード配列で文字にする(JIS なら Shift+^ は ~、US なら Shift+` は ~)。
    文字にならない・デッドキーなら None。"""
    try:
        thread = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
        hkl = user32.GetKeyboardLayout(thread)
    except OSError:
        return None
    key = (hkl, vk, bool(shift))
    if key in _layout_cache:
        return _layout_cache[key]
    state = (ctypes.c_ubyte * 256)()
    if shift:
        state[0x10] = state[0xA0] = 0x80
    buf = ctypes.create_unicode_buffer(8)
    scan = user32.MapVirtualKeyExW(vk, 0, hkl)  # MAPVK_VK_TO_VSC
    # flags 4: キーボードの状態(デッドキー)を変えない(Windows 10 1607 から)
    n = user32.ToUnicodeEx(vk, scan, state, buf, 8, 4, hkl)
    ch = buf.value[:n] if n == 1 and buf.value[:1].isprintable() else None
    _layout_cache[key] = ch
    return ch


def is_us_layout():
    """前面のウィンドウのキーボード配列が英語(US 101/102 等)配列か。JIS 配列では Shift+2 が '\"'、US 配列では '@'。"""
    ch = key_char(0x32, True)
    return ch == "@" if ch is not None else False
