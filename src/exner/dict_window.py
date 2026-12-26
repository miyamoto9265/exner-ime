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
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk  # noqa: E402

from . import APP_NAME  # noqa: E402
from .config import LOCAL  # noqa: E402
from .dictio import POS_CHOICES  # noqa: E402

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


# Windows の設定の窓(ui.SettingsWindow)と同じ色・形。灰色の地に白いカード、緑のスイッチ、ブランドのグラデーションの「追加」
CSS = b"""
window.exner { background: #f4f5f7; }
window.exner, window.exner * { font-family: "Noto Sans JP", "Noto Sans CJK JP", sans-serif; color: #16181d; }
.exner .title { font-size: 21pt; font-weight: 800; }
.exner .card { background: #ffffff; border: 1px solid #e4e7ea; border-radius: 8px; }
.exner .addcard { background: #ffffff; border: 1px solid #d5d9de; border-radius: 8px; padding: 6px; }
.exner .addcard entry { background: transparent; border: none; box-shadow: none; font-size: 13.5pt; min-height: 28px; padding: 0 8px; }
.exner .addcard entry:focus { box-shadow: none; }
.exner .vline { background: #eef0f2; min-width: 1px; margin: 6px 0; }
.exner .pill { border-radius: 999px; padding: 4px 18px; min-height: 22px; font-size: 12.5pt;
               background: #ffffff; background-image: none; border: 1px solid #d5d9de; box-shadow: none; text-shadow: none; }
.exner .pill:hover { background: #f4f5f7; }
.exner .pill.primary { color: #ffffff; font-weight: bold; border: none;
               background-image: linear-gradient(135deg, #90bc3d, #40c05b, #3eb48e, #38a3a7, #379dad); }
.exner .pill.primary label { color: #ffffff; }
.exner .pill.primary:hover { background-image: linear-gradient(135deg, #84b035, #36b451, #35a883, #31979b, #2f91a1); }
.exner switch { background: #c9ced4; border: none; border-radius: 999px; min-height: 22px; }
.exner switch:checked { background: #3eb48e; }
.exner switch image { color: transparent; opacity: 0; -gtk-icon-transform: scale(0); }
.exner switch slider { background: #ffffff; border: none; box-shadow: none; min-width: 18px; min-height: 18px; margin: 2px; }
.exner .head { font-size: 12pt; padding: 9px 12px 7px 12px; }
.exner treeview.view { background: #ffffff; font-size: 13.5pt; border-color: #eef0f2; }
.exner treeview.view:selected { background: #eaf7f2; color: #16181d; }
.exner treeview.view header button { border: none; background: none; box-shadow: none; padding: 0; min-height: 0; }
.exner .empty { font-size: 12.5pt; }
.exner .count { font-size: 12pt; }
.exner .toast { background: rgba(22, 24, 29, 0.92); border-radius: 8px; padding: 10px 16px; margin: 18px; }
.exner .toast label { color: #ffffff; font-size: 12pt; }
.exner .dim { background: rgba(22, 24, 29, 0.35); }
.exner .dialog { background: #ffffff; border-radius: 12px; padding: 22px 24px 18px 24px; }
.exner .dialog .q { font-size: 15pt; font-weight: bold; }
.exner .dialog .sub { font-size: 12.5pt; }
"""
LOCKUP = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                      "assets", "lockup")


def pill(label, fn, primary=False):
    b = Gtk.Button(label=label, relief=Gtk.ReliefStyle.NONE)
    b.get_style_context().add_class("pill")
    if primary:
        b.get_style_context().add_class("primary")
    b.connect("clicked", lambda _b: fn())
    return b


class DictWindow(Gtk.ApplicationWindow):
    COLS = (("読み", 0.28), ("語", 0.29), ("品詞", 0.18), ("登録日", 0.17))

    def __init__(self, app, client):
        super().__init__(application=app, title=f"{APP_NAME} のユーザー辞書")
        self.client = client
        self.set_default_size(740, 560)
        self.set_icon_name("exner-ime")
        self.get_style_context().add_class("exner")
        prov = Gtk.CssProvider()
        prov.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), prov,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.rows = []  # 一覧の行ごとの (読み, 語)
        self.dict_pos = "名詞"
        self.toast_id = None

        self.overlay = Gtk.Overlay()
        self.add(self.overlay)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0, margin=28)
        box.set_margin_top(22)
        self.overlay.add(box)

        logo = self.lockup()
        if logo:
            logo.set_halign(Gtk.Align.START)
            logo.set_margin_bottom(14)
            box.pack_start(logo, False, False, 0)

        head = Gtk.Box(spacing=10)
        title = Gtk.Label(label="ユーザー辞書", xalign=0)
        title.get_style_context().add_class("title")
        head.pack_start(title, True, True, 0)
        self.auto = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.auto.connect("notify::active", self.set_auto)
        head.pack_end(Gtk.Label(label="自動で登録"), False, False, 0)
        head.pack_end(self.auto, False, False, 0)
        box.pack_start(head, False, False, 0)

        add = Gtk.Box(spacing=6, margin_top=16)
        add.get_style_context().add_class("addcard")
        self.reading = Gtk.Entry(placeholder_text="読み", hexpand=True)
        self.word = Gtk.Entry(placeholder_text="語", hexpand=True)
        self.reading.connect("activate", lambda e: self.word.grab_focus())
        self.word.connect("activate", lambda e: self.add_word())
        line = Gtk.Box()
        line.get_style_context().add_class("vline")
        self.pos_btn = pill(f"{self.dict_pos} ▾", lambda: None)
        self.pos_btn.connect("clicked", self.pos_menu)
        add.pack_start(self.reading, True, True, 0)
        add.pack_start(line, False, False, 0)
        add.pack_start(self.word, True, True, 0)
        add.pack_start(self.pos_btn, False, False, 0)
        add.pack_start(pill("追加", self.add_word, primary=True), False, False, 0)
        box.pack_start(add, False, False, 0)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=12)
        card.get_style_context().add_class("card")
        self.store = Gtk.ListStore(str, str, str, str, str, str)  # 読み・語・品詞・登録日・自動/手動・その色
        self.tree = Gtk.TreeView(model=self.store, headers_visible=False, enable_grid_lines=Gtk.TreeViewGridLines.HORIZONTAL)
        self.heads = Gtk.Box()
        for i, (name, _) in enumerate(self.COLS + (("", 0),)):
            r = Gtk.CellRendererText(xpad=12, ypad=8)
            if i == 1:
                r.set_property("weight", 700)
            col = Gtk.TreeViewColumn(name, r, text=i)
            if i == 4:
                r.set_property("xalign", 1.0)
                r.set_property("xpad", 18)
                col.add_attribute(r, "foreground", 5)
            col.set_expand(i < 4)
            self.tree.append_column(col)
            h = Gtk.Label(label=name, xalign=0)
            h.get_style_context().add_class("head")
            self.heads.pack_start(h, i < 4, True, 0)
        self.tree.connect("size-allocate", self.align_heads)
        self.tree.get_selection().set_mode(Gtk.SelectionMode.MULTIPLE)
        self.tree.get_selection().connect("changed", lambda s: self.show_count())
        self.tree.connect("key-press-event", self.tree_key)
        sep = Gtk.Box()
        sep.get_style_context().add_class("vline")
        sep.set_size_request(-1, 1)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroll.add(self.tree)
        self.stack = Gtk.Stack()
        self.stack.add_named(scroll, "list")
        empty = Gtk.Label(label="まだ登録した語はありません", valign=Gtk.Align.START, margin_top=40)
        empty.get_style_context().add_class("empty")
        self.stack.add_named(empty, "empty")
        card.pack_start(self.heads, False, False, 0)
        card.pack_start(self.stack, True, True, 0)
        box.pack_start(card, True, True, 0)

        bottom = Gtk.Box(spacing=8, margin_top=12)
        self.count = Gtk.Label(xalign=0)
        self.count.get_style_context().add_class("count")
        bottom.pack_start(self.count, True, True, 0)
        io = pill("辞書と学習の管理", lambda: None)
        io.connect("clicked", self.io_menu)
        bottom.pack_start(io, False, False, 0)
        bottom.pack_start(pill("選んだ語を消す", self.remove_words), False, False, 0)
        box.pack_start(bottom, False, False, 0)

        # 右下に数秒出す黒い帯(Windows の notify と同じ)
        self.toast = Gtk.Revealer(halign=Gtk.Align.END, valign=Gtk.Align.END,
                                  transition_type=Gtk.RevealerTransitionType.CROSSFADE)
        tb = Gtk.Box()
        tb.get_style_context().add_class("toast")
        self.toast_label = Gtk.Label(wrap=True, max_width_chars=40, xalign=0)
        tb.add(self.toast_label)
        self.toast.add(tb)
        self.overlay.add_overlay(self.toast)
        self.overlay.set_overlay_pass_through(self.toast, True)

        self.connect("focus-in-event", lambda *a: self.refresh())  # 自動で登録された語をすぐ見せる
        self.show_all()
        self.refresh()
        self.reading.grab_focus()

    # ---- 見た目
    def lockup(self):
        """左上の「○ Exner 日本語入力」(Windows の設定の窓と同じ画像)。2 倍の画像を縮めて使う
        (拡大率に合わせた描き分けは cairo の部品 python3-gi-cairo が要るので使わない)。"""
        try:
            pb = GdkPixbuf.Pixbuf.new_from_file(os.path.join(LOCKUP, "lockup_200.png"))
        except GLib.Error:
            return None
        return Gtk.Image.new_from_pixbuf(pb.scale_simple(pb.get_width() // 2, pb.get_height() // 2,
                                                         GdkPixbuf.InterpType.HYPER))

    def align_heads(self, *_):
        """見出しを一覧の列の位置にそろえる(一覧の見出しは隠して、カードの上に自前で出す)。"""
        for col, h in zip(self.tree.get_columns(), self.heads.get_children()):
            h.set_size_request(col.get_width(), -1)

    def say(self, msg):
        """右下に黒い帯を数秒出す。"""
        if not msg:
            return
        self.toast_label.set_text(msg)
        self.toast.set_reveal_child(True)
        if self.toast_id:
            GLib.source_remove(self.toast_id)

        def hide():
            self.toast.set_reveal_child(False)
            self.toast_id = None
            return False
        self.toast_id = GLib.timeout_add(3500 + 1500 * msg.count("\n"), hide)

    def confirm(self, text, sub, ok, then):
        """窓を暗くしてまん中に白いカードを出す(Windows の ask と同じ)。Enter で決定、Esc でやめる。"""
        dim = Gtk.EventBox()
        dim.get_style_context().add_class("dim")
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, halign=Gtk.Align.CENTER,
                       valign=Gtk.Align.CENTER)
        card.get_style_context().add_class("dialog")
        q = Gtk.Label(label=text, xalign=0)
        q.get_style_context().add_class("q")
        card.pack_start(q, False, False, 0)
        if sub:
            s_ = Gtk.Label(label=sub, xalign=0)
            s_.get_style_context().add_class("sub")
            card.pack_start(s_, False, False, 0)
        row = Gtk.Box(spacing=8, halign=Gtk.Align.END, margin_top=14)
        handler = None

        def close(yes):
            self.disconnect(handler)
            self.overlay.remove(dim)
            if yes:
                then()
        row.pack_start(pill("やめる", lambda: close(False)), False, False, 0)
        okb = pill(ok, lambda: close(True), primary=True)
        row.pack_start(okb, False, False, 0)
        card.pack_start(row, False, False, 0)
        dim.add(card)

        def key(_w, ev):
            if ev.keyval == Gdk.KEY_Escape:
                close(False)
                return True
            if ev.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                close(True)
                return True
            return True  # 開いている間は後ろの一覧や入力欄にキーを渡さない
        handler = self.connect("key-press-event", key)
        self.overlay.add_overlay(dim)
        dim.show_all()
        okb.grab_focus()

    def pos_menu(self, button):
        m = Gtk.Menu()
        for p in POS_CHOICES:
            it = Gtk.MenuItem(label=p)
            it.connect("activate", lambda _i, val=p: self._set_pos(val))
            m.append(it)
        m.show_all()
        m.attach_to_widget(button, None)
        m.popup_at_widget(button, Gdk.Gravity.SOUTH_WEST, Gdk.Gravity.NORTH_WEST, None)

    def _set_pos(self, pos):
        self.dict_pos = pos
        self.pos_btn.set_label(f"{pos} ▾")

    def io_menu(self, button):
        """辞書の読み込み・書き出し、カスタムローマ字表、学習履歴の消去メニュー。"""
        m = Gtk.Menu()
        for label, fn in (
            ("ほかの IME の辞書を読み込む…", self.import_words),
            ("テキストファイルに書き出す…", self.export_words),
            ("ローマ字表（TSV）を読み込む…", self.import_romaji),
            ("標準のローマ字表に戻す", self.reset_romaji),
            ("覚えた変換をすべて消去…", self.clear_learned),
        ):
            it = Gtk.MenuItem(label=label)
            it.connect("activate", lambda _i, f=fn: f())
            m.append(it)
        m.show_all()
        m.attach_to_widget(button, None)
        m.popup_at_widget(button, Gdk.Gravity.NORTH_WEST, Gdk.Gravity.SOUTH_WEST, None)

    # ---- 中身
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
        for item in res.get("items", []):
            r, w, added, how = item[:4]
            pos = item[4] if len(item) >= 5 else "名詞"
            manual = how == "manual"
            it = self.store.append([r, w, pos, added[5:].replace("-", "/") if added else "",
                                    "手動" if manual else "自動", "#16181d" if manual else "#1f7e62"])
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
            return
        if any(c in s for s in (r, w) for c in "\t\r\n"):
            return
        res = self.ask("WORDS_ADD", r, w, self.dict_pos)
        if res is None:
            return
        if not res.get("ok"):
            self.say(res.get("message", ""))
            return
        self.reading.set_text("")
        self.word.set_text("")
        self.reading.grab_focus()
        self.refresh()

    def remove_words(self):
        picked = self.selected()
        if not picked:
            return

        def go():
            if self.ask("WORDS_DEL", *[x for p in picked for x in p]) is not None:
                self.refresh()
        self.confirm(f"選んだ {len(picked)} 語を消しますか？", "消すと元に戻せません。", "消す", go)

    def choose(self, title, action, name=None, patterns=("*.txt",)):
        d = Gtk.FileChooserNative.new(title, self, action, None, None)
        f = Gtk.FileFilter()
        f.set_name("テキスト / TSV ファイル")
        for pat in patterns:
            f.add_pattern(pat)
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
                self.say(res.get("message", ""))
                self.refresh()

    def export_words(self):
        path = self.choose("ユーザー辞書を書き出す", Gtk.FileChooserAction.SAVE, "Exner ユーザー辞書.txt")
        if path:
            res = self.ask("WORDS_EXPORT", path)
            if res is not None:
                self.say(res.get("message", ""))

    def import_romaji(self):
        path = self.choose("ローマ字表（TSV）を読み込む", Gtk.FileChooserAction.OPEN, patterns=("*.tsv", "*.txt"))
        if path:
            res = self.ask("ROMAJI_IMPORT", path)
            if res is not None:
                self.say(res.get("message", ""))

    def reset_romaji(self):
        def go():
            res = self.ask("ROMAJI_RESET")
            if res is not None:
                self.say(res.get("message", ""))
        self.confirm("標準のローマ字表に戻しますか？", "", "戻す", go)

    def clear_learned(self):
        def go():
            res = self.ask("CLEAR_LEARNED")
            if res is not None:
                self.say(res.get("message", ""))
        self.confirm("覚えた変換をすべて消去しますか？", "消すと元に戻せません。", "消去する", go)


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
