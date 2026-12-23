"""絵文字をカラーで描く(Windows)。

tkinter の Canvas の文字は GDI で描かれ、カラーの絵文字(Segoe UI Emoji の色の層)は白黒になる。
そこで絵文字だけ Direct2D + DirectWrite(D2D1_DRAW_TEXT_OPTIONS_ENABLE_COLOR_FONT)で透明な地の画像に描き、
PNG にして Canvas の create_image で置く。COM は ctypes で仮想関数表の番号から直接呼ぶ(comtypes・Pillow を使わない)。

render(text, size_px) は (幅, 高さ, PNG の base64) か、描けないとき(Windows 8.1 より前、COM の失敗など)は None を返す。
None のときは呼ぶ側が今までどおり create_text で描く。
"""
import base64
import ctypes
import functools
import logging
import struct
import sys
import zlib

log = logging.getLogger(__name__)


def png_rgba(w, h, bgra_premul, stride):
    """Direct2D の画素(BGRA、色に α を掛けたもの、1 行 stride バイト)を RGBA の PNG(base64)にする。"""
    rows = []
    for y in range(h):
        row = bgra_premul[y * stride:y * stride + 4 * w]
        out = bytearray(1 + 4 * w)  # 先頭は行の filter 0
        for x in range(w):
            b, g, r, a = row[4 * x:4 * x + 4]
            if a:
                if a < 255:
                    r, g, b = (min(255, (v * 255 + a // 2) // a) for v in (r, g, b))
                out[1 + 4 * x:5 + 4 * x] = bytes((r, g, b, a))
        rows.append(bytes(out))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))
    return base64.b64encode(png)


if sys.platform == "win32":
    from ctypes import wintypes

    HRESULT = ctypes.c_long

    class GUID(ctypes.Structure):
        _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]

        def __init__(self, s):
            h = s.replace("-", "")
            super().__init__(int(h[:8], 16), int(h[8:12], 16), int(h[12:16], 16),
                             (ctypes.c_ubyte * 8)(*bytes.fromhex(h[16:])))

    class D2D1_COLOR_F(ctypes.Structure):
        _fields_ = [("r", ctypes.c_float), ("g", ctypes.c_float), ("b", ctypes.c_float), ("a", ctypes.c_float)]

    class D2D1_POINT_2F(ctypes.Structure):
        _fields_ = [("x", ctypes.c_float), ("y", ctypes.c_float)]

    class D2D1_PIXEL_FORMAT(ctypes.Structure):
        _fields_ = [("format", ctypes.c_uint), ("alphaMode", ctypes.c_uint)]

    class D2D1_RENDER_TARGET_PROPERTIES(ctypes.Structure):
        _fields_ = [("type", ctypes.c_uint), ("pixelFormat", D2D1_PIXEL_FORMAT), ("dpiX", ctypes.c_float),
                    ("dpiY", ctypes.c_float), ("usage", ctypes.c_uint), ("minLevel", ctypes.c_uint)]

    class DWRITE_TEXT_METRICS(ctypes.Structure):
        _fields_ = [("left", ctypes.c_float), ("top", ctypes.c_float), ("width", ctypes.c_float),
                    ("widthIncludingTrailingWhitespace", ctypes.c_float), ("height", ctypes.c_float),
                    ("layoutWidth", ctypes.c_float), ("layoutHeight", ctypes.c_float),
                    ("maxBidiReorderingDepth", ctypes.c_uint32), ("lineCount", ctypes.c_uint32)]

    IID_ID2D1Factory = GUID("06152247-6f50-465a-9245-118bfd3b6007")
    IID_IDWriteFactory = GUID("b859ee5a-d838-4b5b-a2e8-1adc7d93db48")
    CLSID_WICImagingFactory = GUID("cacaf262-9370-4615-a13b-9f5539da4c0a")
    IID_IWICImagingFactory = GUID("ec5ec8a9-c395-4314-9c77-54d7a935ff70")
    GUID_WICPixelFormat32bppPBGRA = GUID("6fddc324-4e03-4bfe-b185-3d77768dc910")

    def _call(obj, index, restype, *args):
        """COM の仮想関数表の index 番目を呼ぶ。args は (ctypes の型, 値) の並び。"""
        vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *[t for t, _ in args])
        return proto(vtbl[index])(obj, *[v for _, v in args])

    def _check(hr, what):
        if hr < 0:
            raise OSError(f"{what} failed: 0x{hr & 0xFFFFFFFF:08x}")

    def _release(obj):
        if obj:
            _call(obj, 2, ctypes.c_ulong)

    class _Painter:
        def __init__(self):
            ole32 = ctypes.WinDLL("ole32")
            ole32.CoInitializeEx(None, 2)  # 既に初期化済み(別のモード)でも構わない
            self.d2d, self.dw, self.wic = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
            d2d1 = ctypes.WinDLL("d2d1")
            d2d1.D2D1CreateFactory.restype = HRESULT
            _check(d2d1.D2D1CreateFactory(0, ctypes.byref(IID_ID2D1Factory), None, ctypes.byref(self.d2d)),
                   "D2D1CreateFactory")
            dwrite = ctypes.WinDLL("dwrite")
            dwrite.DWriteCreateFactory.restype = HRESULT
            _check(dwrite.DWriteCreateFactory(0, ctypes.byref(IID_IDWriteFactory), ctypes.byref(self.dw)),
                   "DWriteCreateFactory")
            ole32.CoCreateInstance.restype = HRESULT
            _check(ole32.CoCreateInstance(ctypes.byref(CLSID_WICImagingFactory), None, 1,  # CLSCTX_INPROC_SERVER
                                          ctypes.byref(IID_IWICImagingFactory), ctypes.byref(self.wic)),
                   "CoCreateInstance(WIC)")
            self.formats = {}

        def text_format(self, family, size):
            key = (family, size)
            if key not in self.formats:
                fmt = ctypes.c_void_p()
                # IDWriteFactory::CreateTextFormat(family, collection, weight, style, stretch, size, locale, out)
                _check(_call(self.dw, 15, HRESULT, (wintypes.LPCWSTR, family), (ctypes.c_void_p, None),
                             (ctypes.c_int, 400), (ctypes.c_int, 0), (ctypes.c_int, 5), (ctypes.c_float, size),
                             (wintypes.LPCWSTR, "ja-jp"), (ctypes.c_void_p, ctypes.byref(fmt))), "CreateTextFormat")
                self.formats[key] = fmt
            return self.formats[key]

        def render(self, text, size, family):
            layout = bitmap = target = brush = None
            try:
                layout = ctypes.c_void_p()  # 長さは UTF-16 の単位(😀 などは 2)
                # IDWriteFactory::CreateTextLayout(text, len, format, maxW, maxH, out)
                _check(_call(self.dw, 18, HRESULT, (wintypes.LPCWSTR, text), (ctypes.c_uint32, len(text.encode("utf-16-le")) // 2),
                             (ctypes.c_void_p, self.text_format(family, size)), (ctypes.c_float, 10000.0),
                             (ctypes.c_float, 10000.0), (ctypes.c_void_p, ctypes.byref(layout))), "CreateTextLayout")
                _call(layout, 5, HRESULT, (ctypes.c_int, 1))  # SetWordWrapping(NO_WRAP)
                m = DWRITE_TEXT_METRICS()
                _check(_call(layout, 60, HRESULT, (ctypes.c_void_p, ctypes.byref(m))), "GetMetrics")
                w = max(1, int(m.widthIncludingTrailingWhitespace + 0.999) + 2)  # 色の層が少しはみ出す分
                h = max(1, int(m.height + 0.999))
                bitmap = ctypes.c_void_p()
                # IWICImagingFactory::CreateBitmap(w, h, format, WICBitmapCacheOnLoad, out)
                _check(_call(self.wic, 17, HRESULT, (ctypes.c_uint, w), (ctypes.c_uint, h),
                             (ctypes.c_void_p, ctypes.byref(GUID_WICPixelFormat32bppPBGRA)), (ctypes.c_int, 2),
                             (ctypes.c_void_p, ctypes.byref(bitmap))), "CreateBitmap")
                props = D2D1_RENDER_TARGET_PROPERTIES(1, D2D1_PIXEL_FORMAT(87, 1), 96.0, 96.0, 0, 0)  # SOFTWARE, BGRA, PREMULTIPLIED
                target = ctypes.c_void_p()
                _check(_call(self.d2d, 13, HRESULT, (ctypes.c_void_p, bitmap), (ctypes.c_void_p, ctypes.byref(props)),
                             (ctypes.c_void_p, ctypes.byref(target))), "CreateWicBitmapRenderTarget")
                brush = ctypes.c_void_p()
                black = D2D1_COLOR_F(0.086, 0.094, 0.114, 1.0)  # INK。色の無い字(記号など)はこの色
                _check(_call(target, 8, HRESULT, (ctypes.c_void_p, ctypes.byref(black)), (ctypes.c_void_p, None),
                             (ctypes.c_void_p, ctypes.byref(brush))), "CreateSolidColorBrush")
                _call(target, 34, None, (ctypes.c_int, 2))  # SetTextAntialiasMode(GRAYSCALE): 透明な地で ClearType は使えない
                _call(target, 48, None)  # BeginDraw
                _call(target, 47, None, (ctypes.c_void_p, ctypes.byref(D2D1_COLOR_F(0, 0, 0, 0))))  # Clear
                # DrawTextLayout(origin, layout, brush, D2D1_DRAW_TEXT_OPTIONS_ENABLE_COLOR_FONT)
                _call(target, 28, None, (D2D1_POINT_2F, D2D1_POINT_2F(1.0, 0.0)), (ctypes.c_void_p, layout),
                      (ctypes.c_void_p, brush), (ctypes.c_int, 4))
                _check(_call(target, 49, HRESULT, (ctypes.c_void_p, None), (ctypes.c_void_p, None)), "EndDraw")
                stride = 4 * w
                buf = (ctypes.c_ubyte * (stride * h))()
                _check(_call(bitmap, 7, HRESULT, (ctypes.c_void_p, None), (ctypes.c_uint, stride),
                             (ctypes.c_uint, len(buf)), (ctypes.c_void_p, buf)), "CopyPixels")
                return w, h, png_rgba(w, h, bytes(buf), stride)
            finally:
                for obj in (brush, target, bitmap, layout):
                    _release(obj)

    _painter = None
    _failed = False

    @functools.lru_cache(maxsize=1024)
    def render(text, size_px, family="Segoe UI Emoji"):
        global _painter, _failed
        if _failed or not text:
            return None
        try:
            if _painter is None:
                _painter = _Painter()
            return _painter.render(text, float(size_px), family)
        except Exception:
            # 一度失敗したら(古い Windows など)以後は試さず、呼ぶ側の白黒の描き方に任せる
            log.warning("カラー絵文字を描けないので白黒で出します", exc_info=True)
            _failed = True
            return None
else:
    def render(text, size_px, family="Segoe UI Emoji"):
        return None
