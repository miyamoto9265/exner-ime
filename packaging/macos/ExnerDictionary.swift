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

// MARK: - 色と部品 (Windows の設定の窓 ui.SettingsWindow と同じ色・形)

enum Ex {
    static func rgb(_ hex: UInt32, _ a: CGFloat = 1) -> NSColor {
        NSColor(srgbRed: CGFloat((hex >> 16) & 0xff) / 255, green: CGFloat((hex >> 8) & 0xff) / 255,
                blue: CGFloat(hex & 0xff) / 255, alpha: a)
    }
    static let bg = rgb(0xF4F5F7)
    static let ink = rgb(0x16181D)
    static let cardLine = rgb(0xE4E7EA)
    static let fieldLine = rgb(0xD5D9DE)
    static let rowLine = rgb(0xEEF0F2)
    static let accent = rgb(0x3EB48E)
    static let auto = rgb(0x1F7E62)
    static let select = rgb(0xEAF7F2)
    static let off = rgb(0xC9CED4)
    /// ロゴのグラデーション (ui.BRAND と同じ)
    static let brand: [CGColor] = [0x90BC3D, 0x69C13C, 0x40C05B, 0x3FBA7C, 0x3EB48E, 0x3CAE99, 0x3AA8A0, 0x38A3A7, 0x379DAD]
        .map { rgb($0).cgColor }

    static func label(_ s: String, size: CGFloat, weight: NSFont.Weight = .regular, color: NSColor = ink) -> NSTextField {
        let l = NSTextField(labelWithString: s)
        l.font = .systemFont(ofSize: size, weight: weight)
        l.textColor = color
        return l
    }

    static func card(line: NSColor) -> NSView {
        let v = NSView()
        v.wantsLayer = true
        v.layer?.backgroundColor = NSColor.white.cgColor
        v.layer?.borderColor = line.cgColor
        v.layer?.borderWidth = 1
        v.layer?.cornerRadius = 8
        return v
    }
}

/// 丸いボタン。primary はロゴのグラデーションに白い太字、ほかは白地に灰の縁
final class PillButton: NSButton {
    private let gradient = CAGradientLayer()
    private let primary: Bool

    init(_ title: String, primary: Bool = false, target: AnyObject?, action: Selector) {
        self.primary = primary
        super.init(frame: .zero)
        self.target = target
        self.action = action
        isBordered = false
        wantsLayer = true
        let f = NSFont.systemFont(ofSize: 14, weight: primary ? .bold : .regular)
        attributedTitle = NSAttributedString(string: title, attributes: [
            .font: f, .foregroundColor: primary ? NSColor.white : Ex.ink])
        if primary {
            gradient.colors = Ex.brand
            gradient.startPoint = CGPoint(x: 0, y: 1)
            gradient.endPoint = CGPoint(x: 1, y: 0)
            layer?.insertSublayer(gradient, at: 0)
        } else {
            layer?.backgroundColor = NSColor.white.cgColor
            layer?.borderColor = Ex.fieldLine.cgColor
            layer?.borderWidth = 1
        }
        translatesAutoresizingMaskIntoConstraints = false
        heightAnchor.constraint(equalToConstant: 32).isActive = true
        widthAnchor.constraint(equalToConstant: ceil((title as NSString).size(withAttributes: [.font: f]).width) + 36).isActive = true
    }
    required init?(coder: NSCoder) { fatalError() }

    override func layout() {
        super.layout()
        layer?.cornerRadius = bounds.height / 2
        layer?.masksToBounds = true
        gradient.frame = bounds
    }
    override func resetCursorRects() { addCursorRect(bounds, cursor: .pointingHand) }
}

/// 緑のスイッチ (38×22、Windows の toggle と同じ形)
final class ExSwitch: NSControl {
    var isOn = true { didSet { needsDisplay = true } }
    override var intrinsicContentSize: NSSize { NSSize(width: 38, height: 22) }
    override func draw(_ dirtyRect: NSRect) {
        (isOn ? Ex.accent : Ex.off).setFill()
        NSBezierPath(roundedRect: bounds, xRadius: bounds.height / 2, yRadius: bounds.height / 2).fill()
        NSColor.white.setFill()
        let x = isOn ? bounds.maxX - 19 : bounds.minX + 3
        NSBezierPath(ovalIn: NSRect(x: x, y: bounds.midY - 8, width: 16, height: 16)).fill()
    }
    override func mouseDown(with event: NSEvent) {
        isOn.toggle()
        sendAction(action, to: target)
    }
    override func resetCursorRects() { addCursorRect(bounds, cursor: .pointingHand) }
}

/// 選んだ行は薄い緑 (Windows と同じ)
final class ExRowView: NSTableRowView {
    override func drawSelection(in dirtyRect: NSRect) {
        Ex.select.setFill()
        bounds.fill()
    }
    override var isEmphasized: Bool { get { false } set {} }
    // 行の下の線は行ごとに描く (表の格子線だと、語のない下の空きにも線が並んだ)
    override func drawBackground(in dirtyRect: NSRect) {
        super.drawBackground(in: dirtyRect)
        Ex.rowLine.setFill()
        NSRect(x: 0, y: bounds.maxY - 1, width: bounds.width, height: 1).fill()
    }
}

/// 一覧 (Delete キーで選んだ語を消す)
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

/// 窓を暗くしてまん中に白いカードを出す確認 (Windows の ask と同じ)。Return で決定、Esc でやめる。後ろはさわれない
final class ConfirmOverlay: NSView {
    private var done: ((Bool) -> Void)?
    private var okButton: PillButton!

    init(question: String, sub: String, ok: String, done: @escaping (Bool) -> Void) {
        self.done = done
        super.init(frame: .zero)
        wantsLayer = true
        layer?.backgroundColor = Ex.rgb(0x16181D, 0.35).cgColor
        translatesAutoresizingMaskIntoConstraints = false
        let card = NSView()
        card.wantsLayer = true
        card.layer?.backgroundColor = NSColor.white.cgColor
        card.layer?.cornerRadius = 12
        let q = Ex.label(question, size: 17, weight: .bold)
        let s = Ex.label(sub, size: 14)
        let cancel = PillButton("やめる", target: self, action: #selector(no(_:)))
        okButton = PillButton(ok, primary: true, target: self, action: #selector(yes(_:)))
        let buttons = NSStackView(views: [NSView(), cancel, okButton!])
        buttons.spacing = 8
        let stack = NSStackView(views: [q, s, buttons])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 6
        stack.setCustomSpacing(18, after: s)
        stack.edgeInsets = NSEdgeInsets(top: 22, left: 24, bottom: 18, right: 24)
        stack.translatesAutoresizingMaskIntoConstraints = false
        card.translatesAutoresizingMaskIntoConstraints = false
        buttons.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -48).isActive = true
        card.addSubview(stack)
        addSubview(card)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: card.leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: card.trailingAnchor),
            stack.topAnchor.constraint(equalTo: card.topAnchor),
            stack.bottomAnchor.constraint(equalTo: card.bottomAnchor),
            card.centerXAnchor.constraint(equalTo: centerXAnchor),
            card.centerYAnchor.constraint(equalTo: centerYAnchor),
            card.widthAnchor.constraint(greaterThanOrEqualToConstant: 300),
        ])
    }
    required init?(coder: NSCoder) { fatalError() }

    override var acceptsFirstResponder: Bool { true }
    override func mouseDown(with event: NSEvent) {}  // 後ろの一覧や入力欄を押させない
    override func keyDown(with event: NSEvent) {
        if event.keyCode == 53 { finish(false) }                        // Esc
        else if event.keyCode == 36 || event.keyCode == 76 { finish(true) }  // Return / Enter
    }
    @objc func yes(_ sender: Any?) { finish(true) }
    @objc func no(_ sender: Any?) { finish(false) }
    private func finish(_ ok: Bool) {
        let d = done
        done = nil
        removeFromSuperview()
        d?(ok)
    }
}

// MARK: - 窓

final class DictionaryController: NSObject, NSWindowDelegate, NSTableViewDataSource, NSTableViewDelegate {
    private static let posChoices = [
        "名詞", "固有名詞", "人名", "地名", "短縮よみ",
        "サ変名詞", "五段動詞", "一段動詞", "形容詞", "顔文字", "抑制単語",
    ]
    let window: NSWindow
    private let reading = NSTextField()
    private let word = NSTextField()
    private let posPopup = NSPopUpButton()
    private let autoSwitch = ExSwitch()
    private let table = WordTable()
    private let empty = Ex.label("まだ登録した語はありません", size: 14)
    private let count = Ex.label("", size: 13)
    private let toast = NSView()
    private let toastLabel = Ex.label("", size: 13, color: .white)
    private var toastGen = 0
    private var rows: [[String]] = []  // [読み, 語, 登録日, auto|manual, 品詞]
    private let columns: [(String, String, CGFloat)] = [
        ("r", "読み", 0.27), ("w", "語", 0.28), ("p", "品詞", 0.17), ("d", "登録日", 0.18), ("h", "", 0.10)
    ]

    override init() {
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 760, height: 580),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
                          backing: .buffered, defer: false)
        super.init()
        window.title = "Exner IME のユーザー辞書"
        window.titleVisibility = .hidden
        window.titlebarAppearsTransparent = true
        window.appearance = NSAppearance(named: .aqua)  // Windows と同じ明るい見た目に固定する
        window.backgroundColor = Ex.bg
        window.minSize = NSSize(width: 560, height: 420)
        window.delegate = self
        window.isReleasedWhenClosed = false
        build()
        window.center()
        window.layoutIfNeeded()
        fitColumns()
        refresh()
    }

    private func field(_ f: NSTextField, _ hint: String) {
        f.isBordered = false
        f.drawsBackground = false
        f.focusRingType = .none
        f.font = .systemFont(ofSize: 15)
        f.textColor = Ex.ink
        f.placeholderString = hint
        f.target = self
        f.cell?.usesSingleLineMode = true
        f.cell?.isScrollable = true
    }

    private func build() {
        let content = NSView()
        window.contentView = content

        // 左上の「○ Exner 日本語入力」(Windows の設定の窓と同じ画像)
        var top: [NSView] = []
        if let path = Bundle.main.path(forResource: "lockup_200", ofType: "png"), let img = NSImage(contentsOfFile: path) {
            img.size = NSSize(width: img.size.width / 2, height: img.size.height / 2)
            top.append(NSImageView(image: img))
        }

        let title = Ex.label("ユーザー辞書", size: 28, weight: .heavy)
        autoSwitch.target = self
        autoSwitch.action = #selector(toggleAuto(_:))
        let head = NSStackView(views: [title, NSView(), autoSwitch, Ex.label("自動で登録", size: 13)])
        head.spacing = 10

        // 追加の欄: 白いカードに 読み｜語｜品詞 と グラデーションの「追加」
        let addCard = Ex.card(line: Ex.fieldLine)
        field(reading, "読み")
        field(word, "語")
        reading.action = #selector(readingEntered(_:))
        word.action = #selector(addWord(_:))
        posPopup.addItems(withTitles: Self.posChoices)
        posPopup.font = .systemFont(ofSize: 13)
        posPopup.setContentHuggingPriority(.required, for: .horizontal)
        let bar = NSBox()
        bar.boxType = .custom
        bar.titlePosition = .noTitle
        bar.fillColor = Ex.rowLine
        bar.borderWidth = 0
        bar.widthAnchor.constraint(equalToConstant: 1).isActive = true
        bar.heightAnchor.constraint(equalToConstant: 22).isActive = true
        let addRow = NSStackView(views: [reading, bar, word, posPopup, PillButton("追加", primary: true, target: self, action: #selector(addWord(_:)))])
        addRow.spacing = 10
        addRow.edgeInsets = NSEdgeInsets(top: 6, left: 14, bottom: 6, right: 6)
        reading.widthAnchor.constraint(equalTo: word.widthAnchor).isActive = true
        pin(addRow, in: addCard)
        // 高さを決めておく。決めないと NSStackView の上下の余白がつぶれて、「追加」(高さ 32) が枠いっぱいに出てしまう
        addCard.heightAnchor.constraint(equalToConstant: 46).isActive = true
        addCard.setContentCompressionResistancePriority(.required, for: .vertical)

        // 一覧: 白いカードに自前の見出しと、見出しを隠した表
        let listCard = Ex.card(line: Ex.cardLine)
        for (id, name, _) in columns {
            let col = NSTableColumn(identifier: NSUserInterfaceItemIdentifier(id))
            col.title = name
            col.resizingMask = .autoresizingMask
            table.addTableColumn(col)
        }
        table.headerView = nil
        table.style = .fullWidth  // 既定の inset だと行の左右に余白が足され、見出しとずれて右端の「手動」が切れた
        table.columnAutoresizingStyle = .noColumnAutoresizing  // 幅は fitColumns で割合に合わせる
        table.allowsMultipleSelection = true
        table.backgroundColor = .white
        table.intercellSpacing = NSSize(width: 0, height: 0)
        table.rowHeight = 40
        table.selectionHighlightStyle = .regular
        table.focusRingType = .none
        table.dataSource = self
        table.delegate = self
        table.onDelete = { [weak self] in self?.removeWords(nil) }
        let scroll = NSScrollView()
        scroll.documentView = table
        scroll.hasVerticalScroller = true
        scroll.drawsBackground = false
        scroll.borderType = .noBorder
        // 見出しは表の列と同じ割合の幅で並べる (表の見出しは隠している)
        let headLabels = columns.map { Ex.label($0.1, size: 13) }
        let heads = NSStackView(views: headLabels)
        heads.spacing = 0
        heads.edgeInsets = NSEdgeInsets(top: 10, left: 14, bottom: 8, right: 0)
        // 行の文字は列の左端 + 14 から始まるので、見出しも各列の幅をそのまま使い、左の 14 だけずらす (最後の空の見出しで吸収する)
        for (l, c) in zip(headLabels.dropLast(), columns.dropLast()) {
            l.widthAnchor.constraint(equalTo: heads.widthAnchor, multiplier: c.2).isActive = true
        }
        headLabels.last?.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        let line = NSBox()
        line.boxType = .custom
        line.titlePosition = .noTitle
        line.fillColor = Ex.rowLine
        line.borderWidth = 0
        line.heightAnchor.constraint(equalToConstant: 1).isActive = true
        let listStack = NSStackView(views: [heads, line, scroll])
        listStack.orientation = .vertical
        listStack.spacing = 0
        for v in [heads, line, scroll] { v.widthAnchor.constraint(equalTo: listStack.widthAnchor).isActive = true }
        pin(listStack, in: listCard, inset: 1)
        empty.translatesAutoresizingMaskIntoConstraints = false
        listCard.addSubview(empty)
        NSLayoutConstraint.activate([
            empty.centerXAnchor.constraint(equalTo: listCard.centerXAnchor),
            empty.topAnchor.constraint(equalTo: listCard.topAnchor, constant: 90),
        ])

        let bottom = NSStackView(views: [count, NSView(),
                                         PillButton("読み込み・書き出し", target: self, action: #selector(ioMenu(_:))),
                                         PillButton("選んだ語を消す", target: self, action: #selector(removeWords(_:)))])
        bottom.spacing = 8

        let main = NSStackView(views: top + [head, addCard, listCard, bottom])
        main.orientation = .vertical
        main.alignment = .leading
        main.spacing = 14
        if let logo = top.first { main.setCustomSpacing(16, after: logo) }
        main.setCustomSpacing(18, after: head)
        main.edgeInsets = NSEdgeInsets(top: 40, left: 28, bottom: 22, right: 28)
        for v in [head, addCard, listCard, bottom] {
            v.widthAnchor.constraint(equalTo: main.widthAnchor, constant: -56).isActive = true
        }
        listCard.setContentHuggingPriority(.defaultLow, for: .vertical)
        listCard.setContentCompressionResistancePriority(.defaultLow, for: .vertical)
        pin(main, in: content, inset: 0)

        // 右下に数秒出す黒い帯 (Windows の notify と同じ)
        toast.wantsLayer = true
        toast.layer?.backgroundColor = Ex.rgb(0x16181D, 0.92).cgColor
        toast.layer?.cornerRadius = 8
        toast.isHidden = true
        toastLabel.maximumNumberOfLines = 0
        toastLabel.preferredMaxLayoutWidth = 360
        pin(toastLabel, in: toast, inset: 0, edges: NSEdgeInsets(top: 10, left: 16, bottom: 10, right: 16))
        toast.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(toast)
        NSLayoutConstraint.activate([
            toast.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -18),
            toast.bottomAnchor.constraint(equalTo: content.bottomAnchor, constant: -18),
        ])
        window.initialFirstResponder = reading
    }

    private func pin(_ v: NSView, in parent: NSView, inset: CGFloat = 0, edges: NSEdgeInsets? = nil) {
        let e = edges ?? NSEdgeInsets(top: inset, left: inset, bottom: inset, right: inset)
        v.translatesAutoresizingMaskIntoConstraints = false
        parent.addSubview(v)
        NSLayoutConstraint.activate([
            v.leadingAnchor.constraint(equalTo: parent.leadingAnchor, constant: e.left),
            v.trailingAnchor.constraint(equalTo: parent.trailingAnchor, constant: -e.right),
            v.topAnchor.constraint(equalTo: parent.topAnchor, constant: e.top),
            v.bottomAnchor.constraint(equalTo: parent.bottomAnchor, constant: -e.bottom),
        ])
    }

    // MARK: 中身

    private func say(_ s: String) {
        guard !s.isEmpty else { return }
        toastLabel.stringValue = s
        toast.isHidden = false
        toast.alphaValue = 1
        toastGen += 1
        let gen = toastGen
        let wait = 3.5 + 1.5 * Double(s.filter { $0 == "\n" }.count)
        DispatchQueue.main.asyncAfter(deadline: .now() + wait) { [weak self] in
            guard let self = self, self.toastGen == gen else { return }
            NSAnimationContext.runAnimationGroup({ $0.duration = 0.25; self.toast.animator().alphaValue = 0 },
                                                 completionHandler: { if self.toastGen == gen { self.toast.isHidden = true } })
        }
    }

    private func confirm(_ q: String, _ sub: String, ok: String, then: @escaping () -> Void) {
        guard let content = window.contentView else { return }
        let o = ConfirmOverlay(question: q, sub: sub, ok: ok) { [weak self] yes in
            self?.window.makeFirstResponder(self?.table)
            if yes { then() }
        }
        content.addSubview(o)
        NSLayoutConstraint.activate([
            o.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            o.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            o.topAnchor.constraint(equalTo: content.topAnchor),
            o.bottomAnchor.constraint(equalTo: content.bottomAnchor),
        ])
        window.makeFirstResponder(o)
    }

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
        autoSwitch.isOn = res["auto"] as? Bool ?? true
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
        _ = ask(["WORDS_AUTO", autoSwitch.isOn ? "1" : "0"])
    }

    @objc func readingEntered(_ sender: Any?) {
        window.makeFirstResponder(word)
    }

    @objc func addWord(_ sender: Any?) {
        let r = reading.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let w = word.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let pos = posPopup.titleOfSelectedItem ?? "名詞"
        if r.isEmpty || w.isEmpty { return }
        if (r + w).contains(where: { $0 == "\t" || $0 == "\n" || $0 == "\r" }) { return }
        guard let res = ask(["WORDS_ADD", r, w, pos]) else { return }
        if res["ok"] as? Bool != true {
            say(res["message"] as? String ?? "")
            return
        }
        reading.stringValue = ""
        word.stringValue = ""
        window.makeFirstResponder(reading)
        refresh()
    }

    @objc func removeWords(_ sender: Any?) {
        let picked = selectedKeys()
        if picked.isEmpty { return }
        confirm("選んだ \(picked.count) 語を消しますか？", "消すと元に戻せません。", ok: "消す") { [weak self] in
            if self?.ask(["WORDS_DEL"] + picked.flatMap { $0 }) != nil { self?.refresh() }
        }
    }

    /// ほかの IME の辞書の読み込み・書き出し・ローマ字表・学習消去メニュー
    @objc func ioMenu(_ sender: Any?) {
        guard let b = sender as? NSView else { return }
        let m = NSMenu()
        m.addItem(withTitle: "ほかの IME の辞書を読み込む…", action: #selector(importWords(_:)), keyEquivalent: "").target = self
        m.addItem(withTitle: "テキストファイルに書き出す…", action: #selector(exportWords(_:)), keyEquivalent: "").target = self
        m.addItem(.separator())
        m.addItem(withTitle: "ローマ字表（TSV）を読み込む…", action: #selector(importRomaji(_:)), keyEquivalent: "").target = self
        m.addItem(withTitle: "標準のローマ字表に戻す", action: #selector(resetRomaji(_:)), keyEquivalent: "").target = self
        m.addItem(.separator())
        m.addItem(withTitle: "覚えた変換をすべて消去…", action: #selector(clearLearned(_:)), keyEquivalent: "").target = self
        _ = m.popUp(positioning: nil, at: NSPoint(x: 0, y: b.bounds.height + 4), in: b)
    }

    @objc func importWords(_ sender: Any?) {
        let panel = NSOpenPanel()
        panel.title = "ユーザー辞書を読み込む"
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        guard panel.runModal() == .OK, let url = panel.url else { return }
        guard let res = ask(["WORDS_IMPORT", url.path]) else { return }
        say(res["message"] as? String ?? "")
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

    @objc func importRomaji(_ sender: Any?) {
        let panel = NSOpenPanel()
        panel.title = "ローマ字表（TSV）を読み込む"
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        guard panel.runModal() == .OK, let url = panel.url else { return }
        guard let res = ask(["ROMAJI_IMPORT", url.path]) else { return }
        say(res["message"] as? String ?? "")
    }

    @objc func resetRomaji(_ sender: Any?) {
        confirm("標準のローマ字表に戻しますか？", "読み込んだカスタムローマ字定義を削除します。", ok: "戻す") { [weak self] in
            if let res = self?.ask(["ROMAJI_RESET"]) {
                self?.say(res["message"] as? String ?? "")
            }
        }
    }

    @objc func clearLearned(_ sender: Any?) {
        confirm("覚えた変換をすべて消去しますか？", "消すと元に戻せません。", ok: "消去する") { [weak self] in
            if let res = self?.ask(["CLEAR_LEARNED"]) {
                self?.say(res["message"] as? String ?? "")
            }
        }
    }

    // MARK: NSTableView (読み・太字の語・品詞・登録日・自動は緑/手動は墨)

    func numberOfRows(in tableView: NSTableView) -> Int { rows.count }

    func tableView(_ tableView: NSTableView, rowViewForRow row: Int) -> NSTableRowView? { ExRowView() }

    func tableView(_ tableView: NSTableView, viewFor tableColumn: NSTableColumn?, row: Int) -> NSView? {
        guard row < rows.count, rows[row].count >= 4, let id = tableColumn?.identifier.rawValue else { return nil }
        let r = rows[row]
        let text: String
        var weight = NSFont.Weight.regular
        var color = Ex.ink
        var align = NSTextAlignment.left
        switch id {
        case "r": text = r[0]
        case "w": text = r[1]; weight = .bold
        case "p": text = r.count >= 5 ? r[4] : "名詞"
        case "d": text = r[2].count >= 10 ? String(r[2].dropFirst(5)).replacingOccurrences(of: "-", with: "/") : r[2]
        default:
            text = r[3] == "manual" ? "手動" : "自動"
            color = r[3] == "manual" ? Ex.ink : Ex.auto
            align = .right
        }
        let cell = NSView()
        let l = Ex.label(text, size: id == "d" || id == "h" || id == "p" ? 13.5 : 15, weight: weight, color: color)
        l.alignment = align
        l.lineBreakMode = .byTruncatingTail
        l.translatesAutoresizingMaskIntoConstraints = false
        cell.addSubview(l)
        NSLayoutConstraint.activate([
            l.leadingAnchor.constraint(equalTo: cell.leadingAnchor, constant: 7),  // 表が足す左の余白と合わせて、見出しの文字の左端にそろえる
            l.trailingAnchor.constraint(equalTo: cell.trailingAnchor, constant: -16),
            l.centerYAnchor.constraint(equalTo: cell.centerYAnchor),
        ])
        return cell
    }

    func tableViewSelectionDidChange(_ notification: Notification) { showCount() }

    // 列の幅を割合で保つ (見出しを表の列にそろえるため)
    func windowDidResize(_ notification: Notification) { fitColumns() }

    func fitColumns() {
        let w = table.enclosingScrollView?.contentSize.width ?? table.bounds.width
        for (i, c) in columns.enumerated() where i < table.tableColumns.count {
            table.tableColumns[i].width = floor(w * c.2)
        }
    }

    // 自動で登録された語を、窓に戻ったときにすぐ見せる
    func windowDidBecomeKey(_ notification: Notification) { fitColumns(); refresh() }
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
