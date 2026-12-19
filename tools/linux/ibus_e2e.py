"""入れた .deb を本物の ibus-daemon 越しに確かめる(画面なしで動く)。

使い方: dbus-run-session -- python3 tools/linux/ibus_e2e.py
ibus-daemon を起こし、エンジン一覧に「exner」があること、入力欄を作って
キーを送ると入力中の文字・候補・確定の文字が返ってくることを確かめる。
"""
import os
import subprocess
import sys
import time

import gi
gi.require_version("IBus", "1.0")
from gi.repository import GLib, IBus  # noqa: E402


def pump(cond, timeout):
    ctx = GLib.MainContext.default()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        while ctx.pending():
            ctx.iteration(False)
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def main():
    daemon = subprocess.Popen(["ibus-daemon", "--panel", "disable", "--emoji-extension", "disable", "-r", "-v"],
                              stdout=None, stderr=None)
    try:
        IBus.init()
        bus = IBus.Bus()
        if not pump(bus.is_connected, 10):
            sys.exit("ibus-daemon につながらない")
        names = [e.get_name() for e in bus.list_engines()]
        print("engines with exner:", "exner" in names)
        assert "exner" in names, names

        ic = bus.create_input_context("exner-e2e")
        ic.set_capabilities(IBus.Capabilite.PREEDIT_TEXT | IBus.Capabilite.LOOKUP_TABLE | IBus.Capabilite.FOCUS)
        got = {"commit": [], "preedit": "", "lookup": 0}
        ic.connect("commit-text", lambda _ic, t: got["commit"].append(t.get_text()))
        ic.connect("update-preedit-text", lambda _ic, t, pos, vis: got.__setitem__("preedit", t.get_text() if vis else ""))
        ic.connect("hide-preedit-text", lambda _ic: got.__setitem__("preedit", ""))
        ic.connect("update-lookup-table", lambda _ic, tbl, vis: got.__setitem__("lookup", tbl.get_number_of_candidates() if vis else 0))
        ic.focus_in()
        ic.set_engine("exner")
        pump(lambda: False, 4.0)  # エンジンのプロセスと常駐プロセスが起きるまで。短いと最初のキーが素通りする

        def key(kv, state=0):
            ic.process_key_event(kv, 0, state)
            ic.process_key_event(kv, 0, state | IBus.ModifierType.RELEASE_MASK)

        t0 = time.monotonic()
        for ch in "kyouhaiitenki":
            key(ord(ch))
            pump(lambda: False, 0.05)
        ok = pump(lambda: got["preedit"] == "きょうはいいてんき", 15)  # 初回は常駐プロセスの起動を待つ
        print("preedit:", got["preedit"], f"({time.monotonic() - t0:.1f}s)")
        assert ok

        key(IBus.KEY_space)
        ok = pump(lambda: got["lookup"] > 0, 10)
        print("after space preedit:", got["preedit"], "lookup:", got["lookup"])
        assert ok
        key(IBus.KEY_Return)
        ok = pump(lambda: got["commit"], 5)
        print("commit:", got["commit"])
        assert ok and got["commit"][0] != "きょうはいいてんき"
        print("E2E OK")
    finally:
        daemon.terminate()
        subprocess.run(["pkill", "-f", "exner.posix_ipc"], check=False)


if __name__ == "__main__":
    main()
