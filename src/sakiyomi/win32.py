"""Windows API まわり (ctypes)。"""
import ctypes
import logging
import os
import sys
import threading
import time
import winreg
from ctypes import wintypes

log = logging.getLogger(__name__)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
imm32 = ctypes.WinDLL("imm32")
oleacc = ctypes.WinDLL("oleacc")

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

ULONG_PTR = ctypes.c_size_t
LRESULT = ctypes.c_ssize_t

WH_KEYBOARD_LL = 13
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0100, 0x0101, 0x0104, 0x0105
WM_APP = 0x8000
LLKHF_INJECTED = 0x10
OWN_TAG = 0x53414B49  # 自分が送ったキーの目印
INPUT_KEYBOARD, KEYEVENTF_UNICODE, KEYEVENTF_KEYUP = 1, 0x0004, 0x0002

VK_BACK, VK_TAB, VK_RETURN, VK_SHIFT, VK_CONTROL, VK_MENU = 0x08, 0x09, 0x0D, 0x10, 0x11, 0x12
VK_ESCAPE, VK_SPACE, VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN = 0x1B, 0x20, 0x25, 0x26, 0x27, 0x28
VK_LWIN, VK_RWIN, VK_F6, VK_F7, VK_F9 = 0x5B, 0x5C, 0x75, 0x76, 0x78
VK_HANKAKU = {0x19, 0xF3, 0xF4}  # 半角/全角キー(キーボードや状態で届くコードが違う)
CURSOR_KEYS = {0x21, 0x22, 0x23, 0x24, VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN, 0x2E}
MODIFIERS = {0x10: VK_SHIFT, 0xA0: VK_SHIFT, 0xA1: VK_SHIFT, 0x11: VK_CONTROL, 0xA2: VK_CONTROL,
             0xA3: VK_CONTROL, 0x12: VK_MENU, 0xA4: VK_MENU, 0xA5: VK_MENU, VK_LWIN: VK_LWIN, VK_RWIN: VK_RWIN}


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD), ("hwndActive", wintypes.HWND),
                ("hwndFocus", wintypes.HWND), ("hwndCapture", wintypes.HWND),
                ("hwndMenuOwner", wintypes.HWND), ("hwndMoveSize", wintypes.HWND),
                ("hwndCaret", wintypes.HWND), ("rcCaret", wintypes.RECT)]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = LRESULT
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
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
user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                       wintypes.UINT, wintypes.UINT, ctypes.POINTER(ULONG_PTR)]
imm32.ImmGetDefaultIMEWnd.argtypes = [wintypes.HWND]
imm32.ImmGetDefaultIMEWnd.restype = wintypes.HWND
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]

HWND_TOPMOST = wintypes.HWND(-1)
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x2, 0x10, 0x40


# ---------------------------------------------------------------- キー入力

pressed = set()  # フックで見た修飾キーの押下状態
TEST_INJECTED = os.environ.get("SAKIYOMI_TEST_INJECTED") == "1"  # 自動テストで送ったキーも受け付ける


def key_down(vk):
    # 離した通知を取りこぼしても固まらないよう、実際の状態とも照合する
    if vk in pressed and not TEST_INJECTED and not user32.GetAsyncKeyState(vk) & 0x8000:
        pressed.discard(vk)
    return vk in pressed


def send_text(text, backspaces=0):
    """backspaces 回消してから text を打つ(どちらも自分のキーの目印付き)。"""
    inputs = []
    for _ in range(backspaces):
        for flags in (0, KEYEVENTF_KEYUP):
            inp = INPUT(type=INPUT_KEYBOARD)
            inp.ki = KEYBDINPUT(VK_BACK, 0, flags, 0, OWN_TAG)
            inputs.append(inp)
    raw = text.encode("utf-16-le")
    for i in range(0, len(raw), 2):  # サロゲートペアも UTF-16 の単位ごとに送る
        code = int.from_bytes(raw[i:i + 2], "little")
        for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
            inp = INPUT(type=INPUT_KEYBOARD)
            inp.ki = KEYBDINPUT(0, code, flags, 0, OWN_TAG)
            inputs.append(inp)
    if inputs:
        arr = (INPUT * len(inputs))(*inputs)
        user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


class KeyboardHook(threading.Thread):
    """全体のキーボードフック。on_key(vk) が True を返したキーはアプリに渡さない。
    処理が遅れると Windows に黙って外されることがあるので、定期的に付け直す。"""
    WM_REHOOK = WM_APP + 1

    def __init__(self, on_key, can_rehook):
        super().__init__(daemon=True, name="keyboard-hook")
        self.on_key, self.can_rehook = on_key, can_rehook
        self.proc = HOOKPROC(self.callback)
        self.handle = None

    def callback(self, code, wparam, lparam):
        if code == 0:
            kb = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if wparam in (WM_KEYUP, WM_SYSKEYUP):
                pressed.discard(MODIFIERS.get(kb.vkCode))
            elif wparam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                if kb.vkCode in MODIFIERS:
                    pressed.add(MODIFIERS[kb.vkCode])
                elif kb.dwExtraInfo != OWN_TAG and (not kb.flags & LLKHF_INJECTED or TEST_INJECTED):
                    try:
                        if self.on_key(kb.vkCode):
                            return 1
                    except Exception:
                        log.exception("key handling failed")
        return user32.CallNextHookEx(None, code, wparam, lparam)

    def install(self):
        old = self.handle
        self.handle = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self.proc, kernel32.GetModuleHandleW(None), 0)
        if not self.handle:
            log.error("SetWindowsHookEx failed: %s", ctypes.get_last_error())
            self.handle = old
        elif old:
            user32.UnhookWindowsHookEx(old)  # 新しいのを付けてから古いのを外す(取りこぼし防止)

    def run(self):
        self.tid = kernel32.GetCurrentThreadId()
        self.install()
        threading.Thread(target=self._timer, daemon=True).start()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == self.WM_REHOOK:
                if self.can_rehook():
                    self.install()
                continue
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _timer(self):
        while True:
            time.sleep(5)
            user32.PostThreadMessageW(self.tid, self.WM_REHOOK, 0, 0)


def foreground_is_own_process():
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
    return pid.value == os.getpid()


# ---------------------------------------------------------------- Windows の IME

WM_IME_CONTROL, IMC_GETOPENSTATUS, IMC_SETOPENSTATUS = 0x283, 5, 6


def windows_ime(hwnd, open_=None):
    """Windows の IME (Microsoft IME など) のオン/オフを読む・変える。
    オンのままだと、こちらが送った文字を横取りして化けさせるので、使用中はオフにする。"""
    ime_wnd = imm32.ImmGetDefaultIMEWnd(hwnd)
    if not ime_wnd:
        return None
    result = ULONG_PTR()
    if open_ is None:
        ok = user32.SendMessageTimeoutW(ime_wnd, WM_IME_CONTROL, IMC_GETOPENSTATUS, 0, 2, 200, ctypes.byref(result))
        return bool(result.value) if ok else None
    user32.SendMessageTimeoutW(ime_wnd, WM_IME_CONTROL, IMC_SETOPENSTATUS, int(open_), 2, 200, ctypes.byref(result))


# ---------------------------------------------------------------- キャレット位置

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


def make_floating(win):
    """Tk の窓を、フォーカスを奪わずマウスも素通しする最前面の窓にする。"""
    win.overrideredirect(True)
    win.attributes("-topmost", True)
    win.attributes("-alpha", 0.99)  # レイヤードウィンドウにする(クリック素通しに必要)
    win.update_idletasks()
    hwnd = int(win.wm_frame(), 16)
    style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
                             | WS_EX_LAYERED | WS_EX_TRANSPARENT)
    user32.ShowWindow(hwnd, SW_HIDE)
    return hwnd


def place(hwnd, x, y, w, h):
    user32.SetWindowPos(hwnd, HWND_TOPMOST, x, y, w, h, SWP_NOACTIVATE | SWP_SHOWWINDOW)


def hide(hwnd):
    user32.ShowWindow(hwnd, SW_HIDE)


# ---------------------------------------------------------------- 資格情報マネージャー

class CREDENTIALW(ctypes.Structure):
    _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
                ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", wintypes.LPVOID),
                ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]


CRED_TYPE_GENERIC, CRED_PERSIST_LOCAL_MACHINE = 1, 2
advapi32.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
advapi32.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                               ctypes.POINTER(ctypes.POINTER(CREDENTIALW))]
advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
advapi32.CredFree.argtypes = [wintypes.LPVOID]


def cred_write(target, secret):
    blob = secret.encode("utf-16-le")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    cred = CREDENTIALW(Type=CRED_TYPE_GENERIC, TargetName=target, CredentialBlobSize=len(blob),
                       CredentialBlob=ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)),
                       Persist=CRED_PERSIST_LOCAL_MACHINE, UserName="Sakiyomi")
    if not advapi32.CredWriteW(ctypes.byref(cred), 0):
        raise OSError(ctypes.get_last_error(), "CredWrite failed")


def cred_read(target):
    p = ctypes.POINTER(CREDENTIALW)()
    if not advapi32.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(p)):
        return None
    try:
        c = p.contents
        return ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize).decode("utf-16-le")
    finally:
        advapi32.CredFree(p)


def cred_delete(target):
    advapi32.CredDeleteW(target, CRED_TYPE_GENERIC, 0)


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
NIF_MESSAGE, NIF_ICON, NIF_TIP = 1, 2, 4
WM_TRAY = WM_APP + 10
WM_LBUTTONUP, WM_RBUTTONUP, WM_COMMAND, WM_CLOSE, WM_DESTROY = 0x0202, 0x0205, 0x0111, 0x0010, 0x0002
MF_STRING, MF_SEPARATOR, MF_CHECKED, MF_GRAYED = 0x0, 0x800, 0x8, 0x1
TPM_RIGHTBUTTON, TPM_RETURNCMD, TPM_NONOTIFY = 0x2, 0x100, 0x80


class TrayIcon(threading.Thread):
    """通知領域のアイコンと右クリックメニュー。
    menu() は [(id, 表示名, チェック有無) または None(区切り)] を返す。選ばれた id は on_command に渡す。"""

    def __init__(self, icon_paths, menu, on_command, on_click):
        super().__init__(daemon=True, name="tray")
        self.icons = {k: user32.LoadImageW(None, p, 1, 0, 0, 0x10 | 0x40) for k, p in icon_paths.items()}
        self.menu, self.on_command, self.on_click = menu, on_command, on_click
        self.proc = WNDPROC(self.wndproc)
        self.state, self.tip = "off", ""
        self.ready = threading.Event()
        self.taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")

    def run(self):
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW(lpfnWndProc=self.proc, hInstance=hinst, lpszClassName="SakiyomiTray")
        user32.RegisterClassW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(0, "SakiyomiTray", "Sakiyomi", 0, 0, 0, 0, 0, None, None, hinst, None)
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

    def remove(self):
        if self.ready.is_set():
            self._notify(NIM_DELETE)

    def wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_TRAY:
            if lparam == WM_LBUTTONUP:
                self.on_click()
            elif lparam == WM_RBUTTONUP:
                self._show_menu()
            return 0
        if msg == self.taskbar_created:  # エクスプローラーが再起動したら付け直す
            self._notify(NIM_ADD)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _show_menu(self):
        menu = user32.CreatePopupMenu()
        for item in self.menu():
            if item is None:
                user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            else:
                cid, label, checked = item
                user32.AppendMenuW(menu, MF_STRING | (MF_CHECKED if checked else 0), cid, label)
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)
        cid = user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY, pt.x, pt.y, 0,
                                    self.hwnd, None)
        user32.PostMessageW(self.hwnd, 0, 0, 0)
        user32.DestroyMenu(menu)
        if cid:
            self.on_command(cid)
