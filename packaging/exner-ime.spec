# PyInstaller の設定。build.ps1 から使う。
import glob
import importlib.util
import os
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
mozc_dic = os.path.join(list(importlib.util.find_spec("mozcpy").submodule_search_locations)[0], "dic")
site = os.path.dirname(os.path.dirname(mozc_dic))
ort = os.path.join(site, "onnxruntime")
# 同梱するもののライセンス(THIRD_PARTY_NOTICES.txt から参照する)
licenses = [(os.path.join(ROOT, "packaging", "licenses", "mozc", "LICENSE"), os.path.join("licenses", "mozc")),
            (glob.glob(os.path.join(site, "mozcpy-*.dist-info", "licenses", "LICENSE"))[0], os.path.join("licenses", "mozcpy")),
            (glob.glob(os.path.join(site, "mecab-*.dist-info", "licenses", "COPYING"))[0], os.path.join("licenses", "mecab")),
            (os.path.join(sys.base_prefix, "LICENSE.txt"), os.path.join("licenses", "python")),
            (os.path.join(ort, "LICENSE"), os.path.join("licenses", "onnxruntime")),
            (os.path.join(ort, "ThirdPartyNotices.txt"), os.path.join("licenses", "onnxruntime")),
            (glob.glob(os.path.join(site, "numpy-*.dist-info", "LICENSE.txt"))[0], os.path.join("licenses", "numpy"))]

# tokenizers(Exner LM のトークナイザー)。版によってライセンスのファイルの場所が違うので、あるものを入れる
licenses += [(f, os.path.join("licenses", "tokenizers"))
             for f in glob.glob(os.path.join(site, "tokenizers-*.dist-info", "**", "LICENSE*"), recursive=True)[:1]]

# Exner LM(変換モデル)も同梱して、インストーラー 1 つで入るようにする(2026-12-20 ユーザー「LM 別でインストールは嫌」)。
# CPU で使う int8 だけを入れる(fp32・fp16 は入れない)。置き場所は build.ps1 が確かめる models\exner-lm
lm_dir = os.path.join(ROOT, "models", "exner-lm")
exner_lm = [(os.path.join(lm_dir, f), os.path.join("models", "exner-lm"))
            for f in ("model.int8.onnx", "tokenizer.json", "exner-lm.json", "blind.json", "LICENSE")
            if os.path.exists(os.path.join(lm_dir, f))]

a = Analysis(
    [os.path.join(ROOT, "src", "exner", "__main__.py")],
    pathex=[os.path.join(ROOT, "src")],
    binaries=[(os.path.join(site, "libmecab.dll"), ".")],
    datas=[(mozc_dic, os.path.join("mozcpy", "dic")),
           (os.path.join(ROOT, "assets", "app.ico"), "assets"),
           (os.path.join(ROOT, "assets", "tray_on.ico"), "assets"),
           (os.path.join(ROOT, "assets", "tray_off.ico"), "assets"),
           (os.path.join(ROOT, "assets", "symbols.json"), "assets"),
           (os.path.join(ROOT, "assets", "zipcode.json.gz"), "assets"),
           (os.path.join(ROOT, "assets", "english.json.gz"), "assets"),
           (os.path.join(ROOT, "assets", "dict_fixes.json"), "assets"),
           (os.path.join(ROOT, "assets", "lockup"), os.path.join("assets", "lockup")),
           (os.path.join(ROOT, "models", "lm"), os.path.join("models", "lm"))] + exner_lm + licenses,
    hiddenimports=["MeCab"],
    excludes=["mozcpy", "medie", "unittest", "pydoc", "xmlrpc", "lib2to3", "distutils", "setuptools"],
)
# exe の版の表記は src/exner/__init__.py の版から作る(版の番号はそこ 1 か所で決める)
sys.path.insert(0, os.path.join(ROOT, "src"))
from exner import __version__  # noqa: E402
_parts = [int(x) for x in __version__.split("+")[0].split(".")][:4]
_parts += [0] * (4 - len(_parts))
with open(os.path.join(ROOT, "packaging", "version_info.txt"), encoding="utf-8") as _f:
    _info = _f.read().replace("__VERSION__", __version__).replace("__VERTUPLE__", ", ".join(map(str, _parts)))
version_file = os.path.join(workpath, "version_info.txt")
os.makedirs(workpath, exist_ok=True)
with open(version_file, "w", encoding="utf-8") as _f:
    _f.write(_info)

pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="ExnerIME",
    console=False,
    icon=os.path.join(ROOT, "assets", "app.ico"),
    version=version_file,
)
coll = COLLECT(exe, a.binaries, a.datas, name="ExnerIME")
