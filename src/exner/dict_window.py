"""ユーザー辞書の窓(Linux)。IBus の入力メニューの「ユーザー辞書…」から別のプロセスとして開く。

IBus の窓口と同じくシステムの Python と PyGObject(GTK 3)で動く(同梱の Python の Tk は日本語の字形を出せない)。
辞書のファイル(user_words.json)は変換の常駐プロセス(exner.posix_ipc)だけが読み書きする。この窓は
ソケットで WORDS / WORDS_ADD / WORDS_DEL / WORDS_AUTO / WORDS_IMPORT / WORDS_EXPORT を頼むだけ。
Windows の設定の窓の「ユーザー辞書」と同じことができる: 自動で登録のオン・オフ、一覧、手での追加、
選んだ語の削除、ほかの IME の辞書の読み込み、テキストファイルへの書き出し。
"""
import json
import os
import socket
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, Gtk  # noqa: E402

from . import APP_NAME  # noqa: E402
from .config import LOCAL  # noqa: E402

SOCKET_PATH = os.environ.get("EXNER_SOCKET") or os.path.join(LOCAL, "exner.sock")
APP_ID = "jp.exner.ime.Dictionary"  # 2 つ目を開こうとしたら、開いている窓が前に出る(Gtk.Application)
NOT_RUNNING = f"{APP_NAME} の変換の常駐プロセスにつながりません。入力方式を {APP_NAME} に切り替えてから開き直してください。"


class DaemonClient:
    """常駐プロセスに 1 行ずつ頼む(頼むたびにつなぐ)。返事は JSON。つながらないときは None。"""

    def __init__(self, path=SOCKET_PATH):
        self.path = path

    def ask(self, *parts):
        line = "\t".join(parts)
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(10.0)
                s.connect(self.path)
                s.sendall(f"CLIENT\tdict-window\n{line}\n".encode("utf-8"))
                buf = b""
                while buf.count(b"\n") < 2:
                    chunk = s.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
        except OSError:
            return None
        try:
            return json.loads(buf.decode("utf-8", errors="replace").split("\n")[1])
        except (IndexError, ValueError):
            return None


class DictWindow(Gtk.ApplicationWindow):
    def __init__(self, app, client):
        super().__init__(application=app, title=f"{APP_NAME} のユーザー辞書")
        self.client = client
        self.set_default_size(620, 520)
        self.set_icon_name("exner-ime")
        self.rows = []  # 一覧の行ごとの (読み, 語)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=18)
        self.add(box)

        head = Gtk.Box(spacing=8)
        title = Gtk.Label(xalign=0)
        title.set_markup("<span size='x-large' weight='bold'>ユーザー辞書</span>")
        head.pack_start(title, True, True, 0)
        self.auto = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.auto.connect("notify::active", self.set_auto)
        head.pack_end(self.auto, False, False, 0)
        head.pack_end(Gtk.Label(label="自動で登録"), False, False, 0)
        box.pack_start(head, False, False, 0)

        add = Gtk.Box(spacing=8)
        self.reading = Gtk.Entry(placeholder_text="読み（ひらがな）")
        self.word = Gtk.Entry(placeholder_text="語")
        self.reading.connect("activate", lambda e: self.word.grab_focus())
        self.word.connect("activate", lambda e: self.add_word())
        button = Gtk.Button(label="追加")
        button.get_style_context().add_class("suggested-action")
        button.connect("clicked", lambda b: self.add_word())
        add.pack_start(self.reading, True, True, 0)
        add.pack_start(self.word, True, True, 0)
        add.pack_start(button, False, False, 0)
        box.pack_start(add, False, False, 0)

        self.store = Gtk.ListStore(str, str, str, str)
        self.tree = Gtk.TreeView(model=self.store)
        for i, (name, expand) in enumerate((("読み", True), ("語", True), ("登録日", False), ("登録", False))):
            col = Gtk.TreeViewColumn(name, Gtk.CellRendererText(xpad=6, ypad=4), text=i)
            col.set_expand(expand)
            col.set_resizable(expand)
            self.tree.append_column(col)
        self.tree.get_selection().set_mode(Gtk.SelectionMode.MULTIPLE)
        self.tree.get_selection().connect("changed", lambda s: self.show_count())
        self.tree.connect("key-press-event", self.tree_key)
        scroll = Gtk.ScrolledWindow(shadow_type=Gtk.ShadowType.IN)
        scroll.add(self.tree)
        self.stack = Gtk.Stack()
        self.stack.add_named(scroll, "list")
        empty = Gtk.Label(label="まだ登録した語はありません")
        empty.get_style_context().add_class("dim-label")
        frame = Gtk.Frame()
        frame.add(empty)
        self.stack.add_named(frame, "empty")
        box.pack_start(self.stack, True, True, 0)

        bottom = Gtk.Box(spacing=6)
        self.count = Gtk.Label(xalign=0)
        bottom.pack_start(self.count, True, True, 0)
        for label, fn, cls in (("ほかの IME の辞書を読み込む…", self.import_words, None),
                               ("書き出す…", self.export_words, None),
                               ("選んだ語を消す", self.remove_words, "destructive-action")):
            b = Gtk.Button(label=label)
            if cls:
                b.get_style_context().add_class(cls)
            b.connect("clicked", lambda _b, f=fn: f())
            bottom.pack_start(b, False, False, 0)
        box.pack_start(bottom, False, False, 0)

        self.status = Gtk.Label(xalign=0, wrap=True)
        box.pack_start(self.status, False, False, 0)

        self.connect("focus-in-event", lambda *a: self.refresh())  # 自動で登録された語をすぐ見せる
        self.show_all()
        self.refresh()
        self.reading.grab_focus()

    # ---- 中身
    def say(self, msg):
        self.status.set_text(msg)

    def ask(self, *parts):
        res = self.client.ask(*parts)
        if res is None:
            self.say(NOT_RUNNING)
        return res

    def refresh(self):
        res = self.ask("WORDS")
        if res is None:
            return False
        self.auto.handler_block_by_func(self.set_auto)
        self.auto.set_active(bool(res.get("auto", True)))
        self.auto.handler_unblock_by_func(self.set_auto)
        keep = set(self.selected())
        sel = self.tree.get_selection()
        self.store.clear()
        self.rows = []
        for r, w, added, how in res.get("items", []):
            it = self.store.append([r, w, added[5:].replace("-", "/") if added else "",
                                    "手動" if how == "manual" else "自動"])
            self.rows.append((r, w))
            if (r, w) in keep:
                sel.select_iter(it)
        self.stack.set_visible_child_name("list" if self.rows else "empty")
        self.show_count()
        return False

    def selected(self):
        _, paths = self.tree.get_selection().get_selected_rows()
        return [self.rows[p.get_indices()[0]] for p in paths if p.get_indices()[0] < len(self.rows)]

    def show_count(self):
        n = len(self.selected())
        self.count.set_text(f"{len(self.rows)} 語" + (f"（{n} 語を選択中）" if n else ""))

    def set_auto(self, switch, _param):
        self.ask("WORDS_AUTO", "1" if switch.get_active() else "0")

    def tree_key(self, _w, ev):
        if ev.keyval == Gdk.KEY_Delete:
            self.remove_words()
            return True
        return False

    def add_word(self):
        r, w = self.reading.get_text().strip(), self.word.get_text().strip()
        if not r or not w:
            self.say("読みと語を入れてください。")
            return
        if any(c in s for s in (r, w) for c in "\t\r\n"):
            return
        res = self.ask("WORDS_ADD", r, w)
        if res is None:
            return
        self.say(res.get("message", ""))
        if res.get("ok"):
            self.reading.set_text("")
            self.word.set_text("")
            self.reading.grab_focus()
            self.refresh()

    def confirm(self, text, sub, ok):
        d = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                              buttons=Gtk.ButtonsType.NONE, text=text, secondary_text=sub)
        d.add_button("やめる", Gtk.ResponseType.CANCEL)
        d.add_button(ok, Gtk.ResponseType.OK).get_style_context().add_class("destructive-action")
        res = d.run()
        d.destroy()
        return res == Gtk.ResponseType.OK

    def remove_words(self):
        picked = self.selected()
        if not picked:
            self.say("消す語を一覧で選んでください（Ctrl や Shift で複数選べます）。")
            return
        if not self.confirm(f"選んだ {len(picked)} 語を消しますか？", "消すと元に戻せません。", "消す"):
            return
        if self.ask("WORDS_DEL", *[x for p in picked for x in p]) is not None:
            self.say(f"{len(picked)} 語を消しました。")
            self.refresh()

    def choose(self, title, action, name=None):
        d = Gtk.FileChooserNative.new(title, self, action, None, None)
        f = Gtk.FileFilter()
        f.set_name("テキストファイル")
        f.add_pattern("*.txt")
        d.add_filter(f)
        if action == Gtk.FileChooserAction.SAVE:
            d.set_current_name(name)
            d.set_do_overwrite_confirmation(True)
        else:
            a = Gtk.FileFilter()
            a.set_name("すべてのファイル")
            a.add_pattern("*")
            d.add_filter(a)
        path = d.get_filename() if d.run() == Gtk.ResponseType.ACCEPT else None
        d.destroy()
        return path

    def import_words(self):
        path = self.choose("ユーザー辞書を読み込む", Gtk.FileChooserAction.OPEN)
        if path:
            res = self.ask("WORDS_IMPORT", path)
            if res is not None:
                self.say(res.get("message", "").replace("\n", " "))
                self.refresh()

    def export_words(self):
        path = self.choose("ユーザー辞書を書き出す", Gtk.FileChooserAction.SAVE, "Exner ユーザー辞書.txt")
        if path:
            res = self.ask("WORDS_EXPORT", path)
            if res is not None:
                self.say(res.get("message", ""))


class DictApp(Gtk.Application):
    def __init__(self, client):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        self.client = client
        self.window = None

    def do_activate(self):
        if self.window is None:
            self.window = DictWindow(self, self.client)
        else:
            self.window.refresh()
        self.window.present()


def main():
    client = DaemonClient(sys.argv[1] if len(sys.argv) > 1 else SOCKET_PATH)
    return DictApp(client).run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
