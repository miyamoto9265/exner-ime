// macOS のユーザー辞書の窓 (ExnerIME.app/Contents/Resources/ExnerDictionary.app)。
// 入力メニューの「ユーザー辞書…」から開く。入力方式のプロセスの窓では日本語を打てない(自分自身が入力方式のため)ので、
// 別のアプリにしている。辞書のファイル(user_words.json)は変換の常駐プロセス(exner.posix_ipc)だけが読み書きし、
// この窓は ~/Library/Application Support/ExnerIME/exner.sock で WORDS / WORDS_ADD / WORDS_DEL / WORDS_AUTO /
// WORDS_IMPORT / WORDS_EXPORT を頼むだけ。Windows の設定の窓の「ユーザー辞書」と同じことができる。
// ビルド: swiftc -O -target arm64-apple-macos13.0 -framework Cocoa ExnerDictionary.swift -o ExnerDictionary

import Cocoa

// MARK: - 常駐プロセスとの通信 (頼むたびにつなぐ)

enum Daemon {
    static let supportDir = FileManager.default.homeDirectoryForCurrentUser.path + "/Library/Application Support/ExnerIME"

    /// 1 行を送って返事の 1 行(JSON)を返す。つながらなければ nil
    static func ask(_ parts: [String]) -> [String: Any]? {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        if fd < 0 { return nil }
        defer { close(fd) }
        var one: Int32 = 1
        _ = setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, socklen_t(MemoryLayout<Int32>.size))
        var tv = timeval(tv_sec: 10, tv_usec: 0)
        _ = setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let path = Array((supportDir + "/exner.sock").utf8CString)
        if path.count > MemoryLayout.size(ofValue: addr.sun_path) { return nil }
        withUnsafeMutableBytes(of: &addr.sun_path) { raw in
            path.withUnsafeBytes { raw.copyMemory(from: $0) }
        }
        let len = socklen_t(MemoryLayout<sockaddr_un>.size)
        let rc = withUnsafePointer(to: &addr) { p in
            p.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, len) }
        }
        if rc != 0 { return nil }
        let payload = Array("CLIENT\tdict-window\n\(parts.joined(separator: "\t"))\n".utf8)
        var sent = 0
        while sent < payload.count {
            let n = payload[sent...].withUnsafeBytes { write(fd, $0.baseAddress, $0.count) }
            if n <= 0 { return nil }
            sent += n
        }
        var data = Data()
        var buf = [UInt8](repeating: 0, count: 65536)
        while data.filter({ $0 == 0x0A }).count < 2 {
            let n = read(fd, &buf, buf.count)
            if n <= 0 { break }
            data.append(buf, count: n)
        }
        let lines = data.split(separator: 0x0A, omittingEmptySubsequences: false)
        guard lines.count >= 2,
              let obj = try? JSONSerialization.jsonObject(with: Data(lines[1])) as? [String: Any] else { return nil }
        return obj
    }
}

// MARK: - 一覧 (Delete キーで選んだ語を消す)

final class WordTable: NSTableView {
    var onDelete: (() -> Void)?
    override func keyDown(with event: NSEvent) {
        if event.keyCode == 51 || event.keyCode == 117 {  // delete / forward delete
            onDelete?()
        } else {
            super.keyDown(with: event)
        }
    }
}

// MARK: - 窓

final class DictionaryController: NSObject, NSWindowDelegate, NSTableViewDataSource, NSTableViewDelegate {
    let window: NSWindow
    private let reading = NSTextField()
    private let word = NSTextField()
    private let autoSwitch = NSSwitch()
    private let table = WordTable()
    private let empty = NSTextField(labelWithString: "まだ登録した語はありません")
    private let count = NSTextField(labelWithString: "")
    private let status = NSTextField(wrappingLabelWithString: "")
    private var rows: [[String]] = []  // [読み, 語, 登録日, auto|manual]

    override init() {
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 620, height: 520),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        super.init()
        window.title = "Exner IME のユーザー辞書"
        window.minSize = NSSize(width: 480, height: 360)
        window.delegate = self
        window.isReleasedWhenClosed = false
        build()
        window.center()
        refresh()
    }

    private func button(_ title: String, _ action: Selector) -> NSButton {
        let b = NSButton(title: title, target: self, action: action)
        b.bezelStyle = .rounded
        return b
    }

    private func build() {
        let title = NSTextField(labelWithString: "ユーザー辞書")
        title.font = .boldSystemFont(ofSize: 20)
        autoSwitch.target = self
        autoSwitch.action = #selector(toggleAuto(_:))
        let head = NSStackView(views: [title, NSView(), NSTextField(labelWithString: "自動で登録"), autoSwitch])
        head.orientation = .horizontal
        head.spacing = 8

        reading.placeholderString = "読み（ひらがな）"
        word.placeholderString = "語"
        reading.target = self
        reading.action = #selector(readingEntered(_:))
        word.target = self
        word.action = #selector(addWord(_:))
        let add = button("追加", #selector(addWord(_:)))  // Return は入力欄の動き(読み→語→追加)に任せる
        let addRow = NSStackView(views: [reading, word, add])
        addRow.orientation = .horizontal
        addRow.spacing = 8
        addRow.distribution = .fill
        reading.widthAnchor.constraint(equalTo: word.widthAnchor).isActive = true

        for (id, name, width) in [("r", "読み", 180.0), ("w", "語", 200.0), ("d", "登録日", 70.0), ("h", "登録", 50.0)] {
            let col = NSTableColumn(identifier: NSUserInterfaceItemIdentifier(id))
            col.title = name
            col.width = CGFloat(width)
            col.resizingMask = (id == "r" || id == "w") ? .autoresizingMask : []
            table.addTableColumn(col)
        }
        table.columnAutoresizingStyle = .uniformColumnAutoresizingStyle
        table.allowsMultipleSelection = true
        table.usesAlternatingRowBackgroundColors = true
        table.rowHeight = 24
        table.dataSource = self
        table.delegate = self
        table.onDelete = { [weak self] in self?.removeWords(nil) }
        let scroll = NSScrollView()
        scroll.documentView = table
        scroll.hasVerticalScroller = true
        scroll.borderType = .bezelBorder
        empty.textColor = .secondaryLabelColor
        empty.translatesAutoresizingMaskIntoConstraints = false
        scroll.addSubview(empty)
        NSLayoutConstraint.activate([
            empty.centerXAnchor.constraint(equalTo: scroll.centerXAnchor),
            empty.topAnchor.constraint(equalTo: scroll.topAnchor, constant: 60),
        ])

        let bottom = NSStackView(views: [count, NSView(),
                                         button("ほかの IME の辞書を読み込む…", #selector(importWords(_:))),
                                         button("書き出す…", #selector(exportWords(_:))),
                                         button("選んだ語を消す", #selector(removeWords(_:)))])
        bottom.orientation = .horizontal
        bottom.spacing = 6
        status.textColor = .secondaryLabelColor

        let main = NSStackView(views: [head, addRow, scroll, bottom, status])
        main.orientation = .vertical
        main.alignment = .leading
        main.spacing = 12
        main.edgeInsets = NSEdgeInsets(top: 18, left: 20, bottom: 16, right: 20)
        main.translatesAutoresizingMaskIntoConstraints = false
        for v in [head, addRow, scroll, bottom, status] {
            v.widthAnchor.constraint(equalTo: main.widthAnchor, constant: -40).isActive = true
        }
        scroll.setContentHuggingPriority(.defaultLow, for: .vertical)
        scroll.setContentCompressionResistancePriority(.defaultLow, for: .vertical)
        let content = NSView()
        content.addSubview(main)
        NSLayoutConstraint.activate([
            main.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            main.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            main.topAnchor.constraint(equalTo: content.topAnchor),
            main.bottomAnchor.constraint(equalTo: content.bottomAnchor),
        ])
        window.contentView = content
        window.initialFirstResponder = reading
    }

    // MARK: 中身

    private func say(_ s: String) { status.stringValue = s }

    private func ask(_ parts: [String]) -> [String: Any]? {
        let res = Daemon.ask(parts)
        if res == nil {
            say("Exner IME の変換の常駐プロセスにつながりません。入力ソースを Exner IME に切り替えてから開き直してください。")
        }
        return res
    }

    func refresh() {
        guard let res = ask(["WORDS"]) else { return }
        let keep = Set(selectedKeys().map { $0.joined(separator: "\t") })
        autoSwitch.state = (res["auto"] as? Bool ?? true) ? .on : .off
        rows = (res["items"] as? [[String]]) ?? []
        table.reloadData()
        let again = IndexSet(rows.indices.filter { keep.contains(rows[$0][0] + "\t" + rows[$0][1]) })
        table.selectRowIndexes(again, byExtendingSelection: false)
        empty.isHidden = !rows.isEmpty
        showCount()
    }

    private func selectedKeys() -> [[String]] {
        table.selectedRowIndexes.filter { $0 < rows.count }.map { [rows[$0][0], rows[$0][1]] }
    }

    private func showCount() {
        let n = table.selectedRowIndexes.count
        count.stringValue = "\(rows.count) 語" + (n > 0 ? "（\(n) 語を選択中）" : "")
    }

    @objc func toggleAuto(_ sender: Any?) {
        _ = ask(["WORDS_AUTO", autoSwitch.state == .on ? "1" : "0"])
    }

    @objc func readingEntered(_ sender: Any?) {
        window.makeFirstResponder(word)
    }

    @objc func addWord(_ sender: Any?) {
        let r = reading.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let w = word.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        if r.isEmpty || w.isEmpty {
            say("読みと語を入れてください。")
            return
        }
        if (r + w).contains(where: { $0 == "\t" || $0 == "\n" || $0 == "\r" }) { return }
        guard let res = ask(["WORDS_ADD", r, w]) else { return }
        say(res["message"] as? String ?? "")
        if res["ok"] as? Bool == true {
            reading.stringValue = ""
            word.stringValue = ""
            window.makeFirstResponder(reading)
            refresh()
        }
    }

    @objc func removeWords(_ sender: Any?) {
        let picked = selectedKeys()
        if picked.isEmpty {
            say("消す語を一覧で選んでください（⌘ や Shift を押しながらで複数選べます）。")
            return
        }
        let alert = NSAlert()
        alert.messageText = "選んだ \(picked.count) 語を消しますか？"
        alert.informativeText = "消すと元に戻せません。"
        alert.addButton(withTitle: "消す").hasDestructiveAction = true
        alert.addButton(withTitle: "やめる")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        if ask(["WORDS_DEL"] + picked.flatMap { $0 }) != nil {
            say("\(picked.count) 語を消しました。")
            refresh()
        }
    }

    @objc func importWords(_ sender: Any?) {
        let panel = NSOpenPanel()
        panel.title = "ユーザー辞書を読み込む"
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        guard panel.runModal() == .OK, let url = panel.url else { return }
        guard let res = ask(["WORDS_IMPORT", url.path]) else { return }
        say((res["message"] as? String ?? "").replacingOccurrences(of: "\n", with: " "))
        refresh()
    }

    @objc func exportWords(_ sender: Any?) {
        let panel = NSSavePanel()
        panel.title = "ユーザー辞書を書き出す"
        panel.nameFieldStringValue = "Exner ユーザー辞書.txt"
        guard panel.runModal() == .OK, let url = panel.url else { return }
        guard let res = ask(["WORDS_EXPORT", url.path]) else { return }
        say(res["message"] as? String ?? "")
    }

    // MARK: NSTableView

    func numberOfRows(in tableView: NSTableView) -> Int { rows.count }

    func tableView(_ tableView: NSTableView, objectValueFor tableColumn: NSTableColumn?, row: Int) -> Any? {
        guard row < rows.count, rows[row].count >= 4 else { return nil }
        let r = rows[row]
        switch tableColumn?.identifier.rawValue {
        case "r": return r[0]
        case "w": return r[1]
        case "d": return r[2].count >= 10 ? String(r[2].dropFirst(5)).replacingOccurrences(of: "-", with: "/") : r[2]
        default:  return r[3] == "manual" ? "手動" : "自動"
        }
    }

    func tableViewSelectionDidChange(_ notification: Notification) { showCount() }

    // 自動で登録された語を、窓に戻ったときにすぐ見せる
    func windowDidBecomeKey(_ notification: Notification) { refresh() }
}

// MARK: - アプリ

final class AppDelegate: NSObject, NSApplicationDelegate {
    var controller: DictionaryController?

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        controller = DictionaryController()
        controller?.window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    // 入力欄で ⌘C・⌘V・⌘A・⌘Z を使えるように、編集のメニューを置く
    private func buildMenu() {
        let main = NSMenu()
        let appItem = NSMenuItem()
        main.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "Exner ユーザー辞書を終了", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu

        let editItem = NSMenuItem()
        main.addItem(editItem)
        let edit = NSMenu(title: "編集")
        edit.addItem(withTitle: "取り消す", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "やり直す", action: Selector(("redo:")), keyEquivalent: "Z")
        edit.addItem(.separator())
        edit.addItem(withTitle: "カット", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "コピー", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "ペースト", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "すべてを選択", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit

        let winItem = NSMenuItem()
        main.addItem(winItem)
        let win = NSMenu(title: "ウインドウ")
        win.addItem(withTitle: "閉じる", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        winItem.submenu = win
        NSApp.mainMenu = main
    }
}

signal(SIGPIPE, SIG_IGN)
let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
