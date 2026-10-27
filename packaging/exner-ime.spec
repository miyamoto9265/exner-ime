# PyInstaller の設定。build.ps1 から使う。
import importlib.util
import os

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
mozc_dic = os.path.join(list(importlib.util.find_spec("mozcpy").submodule_search_locations)[0], "dic")
site = os.path.dirname(os.path.dirname(mozc_dic))

a = Analysis(
    [os.path.join(ROOT, "src", "exner", "__main__.py")],
    pathex=[os.path.join(ROOT, "src")],
    binaries=[(os.path.join(site, "libmecab.dll"), ".")],
    datas=[(mozc_dic, os.path.join("mozcpy", "dic")),
           (os.path.join(ROOT, "assets", "app.ico"), "assets"),
           (os.path.join(ROOT, "assets", "tray_on.ico"), "assets"),
           (os.path.join(ROOT, "assets", "tray_off.ico"), "assets"),
           (os.path.join(ROOT, "models", "lm"), os.path.join("models", "lm"))],
    hiddenimports=["MeCab"],
    excludes=["mozcpy", "medie", "unittest", "pydoc", "xmlrpc", "lib2to3", "distutils", "setuptools"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="ExnerIME",
    console=False,
    icon=os.path.join(ROOT, "assets", "app.ico"),
    version=os.path.join(ROOT, "packaging", "version_info.txt"),
)
coll = COLLECT(exe, a.binaries, a.datas, name="ExnerIME")
