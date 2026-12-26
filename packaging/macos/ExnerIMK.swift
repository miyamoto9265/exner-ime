// macOS (Apple Silicon) 用 Exner IME InputMethodKit フロントエンド。
// Xcode プロジェクト不要、swiftc 1 コマンドでビルドできる単一ファイル構成。
// Python 側の変換デーモン(exner.posix_ipc、アプリに同梱)と ~/Library/Application Support/ExnerIME/exner.sock で通信する。

import Cocoa
import Carbon
import InputMethodKit

// MARK: - UNIX ドメインソケット通信 & デーモン自動起動

final class EngineSocket {
    static let shared = EngineSocket()
    let supportDir: String = {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        return "\(home)/Library/Application Support/ExnerIME"
    }()
    var socketPath: String { "\(supportDir)/exner.sock" }

    private let lock = NSLock()
    private var persistentFD: Int32 = -1

    private func connectFD() -> Int32 {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        if fd < 0 { return -1 }
        var one: Int32 = 1
        _ = setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, socklen_t(MemoryLayout<Int32>.size))

        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(socketPath.utf8CString)
        guard bytes.count <= MemoryLayout.size(ofValue: addr.sun_path) else {
            close(fd)
            return -1
        }
        withUnsafeMutablePointer(to: &addr.sun_path) { ptr in
            let raw = UnsafeMutableRawPointer(ptr).assumingMemoryBound(to: CChar.self)
            for (i, b) in bytes.enumerated() { raw[i] = b }
        }
        let len = socklen_t(MemoryLayout<sa_family_t>.size + bytes.count)
        let rc = withUnsafePointer(to: &addr) { ptr in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, len) }
        }
        if rc != 0 {
            close(fd)
            return -1
        }
        return fd
    }

    private func ensureDaemonConnected() -> Int32 {
        if persistentFD >= 0 {
            return persistentFD
        }
        var fd = connectFD()
        if fd >= 0 {
            persistentFD = fd
            return fd
        }
        // .pkg で入れた版はアプリの中 (Contents/Resources/exner-daemon)、開発用の導入は supportDir/libexec
        let candidates = [
            Bundle.main.resourceURL?.appendingPathComponent("exner-daemon").path,
            "\(supportDir)/libexec/exner-daemon",
        ].compactMap { $0 }
        guard let launcher = candidates.first(where: { FileManager.default.isExecutableFile(atPath: $0) }) else { return -1 }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: launcher)
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        try? proc.run()
        // 初回起動時(MeCab / Mozc 辞書の読み込み)は 1〜2 秒かかることがあるため最大 3 秒待つ
        for _ in 0..<50 {
            usleep(60_000)
            fd = connectFD()
            if fd >= 0 {
                persistentFD = fd
                return fd
            }
        }
        return -1
    }

    private func dropConnection() {
        if persistentFD >= 0 {
            close(persistentFD)
            persistentFD = -1
        }
    }

    private func sendTwoLines(fd: Int32, clientID: String, line: String) -> String? {
        let payload = "CLIENT\t\(clientID)\n\(line)\n"
        let wrote = payload.withCString { ptr -> Bool in
            let total = strlen(ptr)
            var sent = 0
            while sent < total {
                let n = write(fd, ptr.advanced(by: sent), total - sent)
                if n <= 0 { return false }
                sent += n
            }
            return true
        }
        if !wrote { return nil }

        var data = Data()
        var buf = [UInt8](repeating: 0, count: 4096)
        var newlines = 0
        while newlines < 2 {
            let n = read(fd, &buf, buf.count)
            if n <= 0 { return nil }
            for i in 0..<n where buf[i] == 0x0A {
                newlines += 1
            }
            data.append(buf, count: n)
        }
        guard let text = String(data: data, encoding: .utf8) else { return nil }
        let lines = text.split(separator: "\n", omittingEmptySubsequences: false)
        return lines.count >= 2 ? String(lines[1]) : nil
    }

    func request(clientID: String, line: String) -> String? {
        lock.lock()
        defer { lock.unlock() }

        for attempt in 0..<2 {
            let fd = ensureDaemonConnected()
            if fd < 0 { return nil }
            if let resp = sendTwoLines(fd: fd, clientID: clientID, line: line) {
                return resp
            }
            // デーモン再起動などで切断されていた場合は 1 回だけ再接続してやり直す
            dropConnection()
            if attempt == 1 { return nil }
        }
        return nil
    }
}

// MARK: - ペイロード定義

struct ViewPayload: Decodable {
    let note: String
    let page: String?
    let segs: [[AnyDecodable]]
    let cands: [[AnyDecodable]]
    let zoom: Double?  // 設定の「候補ウィンドウの大きさ」の倍率 (標準 1.0。古い常駐プロセスは送らない)
    let suggest: Bool?
}

struct InfoPayload: Decodable {
    let model: String
    let ai_enabled: Bool
    let live_conversion: Bool
    let kana_input: Bool?
    let secret_mode: Bool?
    let suggest_enabled: Bool?
    let candidate_size: String?
    let space_mode: String?
    let punct_mode: String?
    let keymap_preset: String?
    let support_dir: String
}

/// スペースの幅の選択肢 (config.SPACE_MODES と同じ)
let spaceWidths: [(String, String)] = [("auto", "自動"), ("full", "全角"), ("half", "半角")]
/// 候補ウィンドウの大きさの選択肢 (キー, メニューに出す名前)。倍率は常駐プロセスの config.CANDIDATE_SIZES が持つ
let candidateSizes: [(String, String)] = [("small", "小"), ("medium", "標準"), ("large", "大"), ("xlarge", "特大")]
/// 句読点の選択肢 (config.PUNCT_MODES と同じ)
let punctModes: [(String, String)] = [("ten_maru", "、 。"), ("comma_period", "， ．"), ("comma_maru", "， 。"), ("ten_period", "、 ．")]
/// キー設定プリセット (config.KEYMAP_PRESETS と同じ)
let keymapPresets: [(String, String)] = [("google", "Google 日本語入力"), ("msime", "MS-IME"), ("atok", "ATOK"), ("macos", "macOS ことえり")]

/// 常駐プロセスの UPDATE_* の返事(新しい版の確認。通信するのは Python の updater.py だけ)
struct UpdatePayload: Decodable {
    let auto: Bool
    let state: String
    let busy: Bool
    let version: String?
}

/// NEW_WORD の返事(自動ユーザー辞書登録で覚えたばかりの語。無ければ null)
struct NewWordPayload: Decodable {
    let reading: String
    let word: String
}

struct AnyDecodable: Decodable {
    let stringValue: String?
    let intValue: Int?
    let boolValue: Bool?

    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if let b = try? c.decode(Bool.self) {
            boolValue = b; intValue = nil; stringValue = nil
        } else if let i = try? c.decode(Int.self) {
            intValue = i; boolValue = nil; stringValue = nil
        } else if let s = try? c.decode(String.self) {
            stringValue = s; intValue = nil; boolValue = nil
        } else {
            stringValue = nil; intValue = nil; boolValue = nil
        }
    }
}

// MARK: - 候補の窓の色 (ライト / ダーク。システムの外観に従う)

private enum CandColors {
    private static func rgb(_ hex: UInt32, _ a: CGFloat = 1.0) -> NSColor {
        NSColor(srgbRed: CGFloat((hex >> 16) & 0xff) / 255.0,
                green: CGFloat((hex >> 8) & 0xff) / 255.0,
                blue: CGFloat(hex & 0xff) / 255.0, alpha: a)
    }
    private static func dyn(_ name: String, light: NSColor, dark: NSColor) -> NSColor {
        NSColor(name: NSColor.Name(name)) { ap in
            ap.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua ? dark : light
        }
    }
    static let background = dyn("exnerCandBG", light: rgb(0xFFFFFF, 0.98), dark: rgb(0x1F2226, 0.98))
    static let border     = dyn("exnerCandBorder", light: rgb(0xE4E7EA), dark: rgb(0x353A41))
    static let text       = dyn("exnerCandText", light: rgb(0x16181D), dark: rgb(0xECEEF1))
    static let subtle     = dyn("exnerCandSubtle", light: rgb(0x8A9099), dark: rgb(0x8A9099))
    static let selection  = dyn("exnerCandSel", light: rgb(0xE7F6EF), dark: rgb(0x1F3B33))
    static let accent     = rgb(0x3EB48E)

    /// layer の cgColor は外観が変わっても切り替わらないので、appearance で解決し直す
    static func cg(_ c: NSColor, for ap: NSAppearance) -> CGColor {
        var out = c.cgColor
        ap.performAsCurrentDrawingAppearance { out = c.cgColor }
        return out
    }
}

// MARK: - フォーカスを奪わない候補ウィンドウ (Exner 1.0 ブランドデザイン NSPanel)

private final class CandidateRowView: NSView {
    private let pageIndex: Int
    private let selected: Bool
    private let aiPick: Bool
    private let candLabel: NSTextField
    private let z: CGFloat  // 設定の大きさの倍率。文字・余白・縦線・点をまとめて大きくする
    var onClick: ((Int) -> Void)?

    init(pageIndex: Int, num: Int, cand: String, selected: Bool, aiPick: Bool, desc: String, zoom: CGFloat = 1.0) {
        self.pageIndex = pageIndex
        self.selected = selected
        self.aiPick = aiPick
        let z = zoom
        self.z = z
        candLabel = NSTextField(labelWithString: cand)
        super.init(frame: .zero)
        wantsLayer = true

        let numLabel = NSTextField(labelWithString: "\(num)")
        numLabel.font = NSFont.monospacedDigitSystemFont(ofSize: 10.5 * z, weight: .semibold)
        numLabel.textColor = CandColors.subtle
        numLabel.alignment = .right

        candLabel.alignment = .left
        candLabel.lineBreakMode = .byClipping
        candLabel.font = NSFont.systemFont(ofSize: 13.5 * z, weight: selected ? .medium : .regular)
        candLabel.textColor = CandColors.text

        let row = NSStackView(views: [numLabel, candLabel])
        row.orientation = .horizontal
        row.alignment = .centerY
        // 番号は左端の 14pt の列に右寄せ、候補はその右から左寄せ(Windows 版と同じ並び)。
        // 既定の gravityAreas だと行ごとに長さで位置がずれて、番号と候補が右や真ん中に寄る
        row.distribution = .fill
        row.spacing = 6 * z
        numLabel.setContentHuggingPriority(.required, for: .horizontal)
        numLabel.setContentCompressionResistancePriority(.required, for: .horizontal)
        candLabel.setContentHuggingPriority(.defaultLow, for: .horizontal)
        candLabel.setContentCompressionResistancePriority(.required, for: .horizontal)
        row.edgeInsets = NSEdgeInsets(top: 3 * z, left: 8 * z, bottom: 3 * z, right: 16 * z)
        row.translatesAutoresizingMaskIntoConstraints = false

        NSLayoutConstraint.activate([
            numLabel.widthAnchor.constraint(equalToConstant: 14 * z),
        ])

        if !desc.isEmpty {
            let descLabel = NSTextField(labelWithString: desc)
            descLabel.font = NSFont.systemFont(ofSize: 11 * z)
            descLabel.textColor = CandColors.subtle
            descLabel.setContentHuggingPriority(.required, for: .horizontal)
            row.addArrangedSubview(descLabel)
        }

        addSubview(row)
        NSLayoutConstraint.activate([
            row.leadingAnchor.constraint(equalTo: leadingAnchor),
            row.trailingAnchor.constraint(equalTo: trailingAnchor),
            row.topAnchor.constraint(equalTo: topAnchor),
            row.bottomAnchor.constraint(equalTo: bottomAnchor),
            heightAnchor.constraint(greaterThanOrEqualToConstant: 23 * z),
        ])
    }

    required init?(coder: NSCoder) { nil }

    override func mouseDown(with event: NSEvent) {
        onClick?(pageIndex)
    }

    override func resetCursorRects() {
        addCursorRect(bounds, cursor: .pointingHand)
    }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        if selected {
            // #e7f6ef 淡い緑の選択ピル + #3eb48e 左アクセント縦バー
            let pill = NSBezierPath(roundedRect: bounds.insetBy(dx: 1, dy: 0.5), xRadius: 5 * z, yRadius: 5 * z)
            CandColors.selection.setFill()
            pill.fill()

            let barH = bounds.height * 0.72
            let barRect = NSRect(x: 2 * z, y: (bounds.height - barH) / 2.0, width: 3.0 * z, height: barH)
            let bar = NSBezierPath(roundedRect: barRect, xRadius: 1.5 * z, yRadius: 1.5 * z)
            CandColors.accent.setFill()
            bar.fill()
        }
        if aiPick {
            // Exner LM が先頭に引き上げた候補を示す緑の小点(直径 4.5)。Windows 版と同じく候補の文字のすぐ後ろ
            let d: CGFloat = 4.5 * z
            let textW = candLabel.attributedStringValue.size().width
            let dotRect = NSRect(x: candLabel.frame.minX + textW + 4 * z, y: (bounds.height - d) / 2.0, width: d, height: d)
            let dot = NSBezierPath(ovalIn: dotRect)
            CandColors.accent.setFill()
            dot.fill()
        }
    }
}

final class CandidatePanel: NSPanel {
    static let shared = CandidatePanel()
    private let card = NSView()
    private let stack = NSStackView()
    private var scrollAccum: CGFloat = 0
    var onCandidateClick: ((Int) -> Void)?
    var onPageTurn: ((Int) -> Void)?

    private init() {
        super.init(
            contentRect: NSRect(x: 0, y: 0, width: 180, height: 120),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: true
        )
        isFloatingPanel = true
        level = .popUpMenu
        isOpaque = false
        hasShadow = true
        backgroundColor = .clear
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]

        card.wantsLayer = true
        card.layer?.cornerRadius = 8
        card.layer?.borderWidth = 1

        stack.orientation = .vertical
        stack.alignment = .leading   // 行の幅は render() で窓の幅に固定する (.width だけでは行が広がらず右に寄った)
        stack.spacing = 1.5
        stack.edgeInsets = NSEdgeInsets(top: 5, left: 5, bottom: 5, right: 5)
        stack.translatesAutoresizingMaskIntoConstraints = false

        card.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: card.leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: card.trailingAnchor),
            stack.topAnchor.constraint(equalTo: card.topAnchor),
            stack.bottomAnchor.constraint(equalTo: card.bottomAnchor),
        ])
        contentView = card
    }

    override func scrollWheel(with event: NSEvent) {
        if event.phase == .began { scrollAccum = 0 }
        scrollAccum += event.scrollingDeltaY
        let threshold: CGFloat = event.hasPreciseScrollingDeltas ? 28 : 1
        if abs(scrollAccum) >= threshold {
            onPageTurn?(scrollAccum < 0 ? 1 : -1)
            scrollAccum = 0
        }
    }

    func hidePanel() {
        orderOut(nil)
    }

    func render(view: ViewPayload?, caretRect: NSRect) {
        guard let view = view, !view.cands.isEmpty else {
            hidePanel()
            return
        }
        stack.arrangedSubviews.forEach { stack.removeArrangedSubview($0); $0.removeFromSuperview() }
        // 外観は固定せず、システムの設定 (切り替え直後も) に合わせる
        appearance = NSApp.effectiveAppearance
        let ap = card.effectiveAppearance
        card.layer?.backgroundColor = CandColors.cg(CandColors.background, for: ap)
        card.layer?.borderColor = CandColors.cg(CandColors.border, for: ap)
        let z = CGFloat(min(max(view.zoom ?? 1.0, 0.5), 3.0))
        card.layer?.cornerRadius = 8 * z
        stack.spacing = 1.5 * z
        stack.edgeInsets = NSEdgeInsets(top: 5 * z, left: 5 * z, bottom: 5 * z, right: 5 * z)

        for (idx, item) in view.cands.enumerated() {
            guard item.count >= 5 else { continue }
            let num = item[0].intValue ?? 0
            let cand = item[1].stringValue ?? ""
            let selected = item[2].boolValue ?? false
            let aiPick = item[3].boolValue ?? false
            let desc = item[4].stringValue ?? ""
            let row = CandidateRowView(pageIndex: idx, num: num, cand: cand, selected: selected, aiPick: aiPick, desc: desc, zoom: z)
            row.onClick = { [weak self] i in self?.onCandidateClick?(i) }
            row.translatesAutoresizingMaskIntoConstraints = false
            stack.addArrangedSubview(row)
            // どの行も窓の内側いっぱいの幅にする (番号の列と候補の左端がそろう)
            row.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -10 * z).isActive = true
        }

        if let page = view.page, !page.isEmpty {
            let footer = NSTextField(labelWithString: page)
            footer.font = NSFont.monospacedDigitSystemFont(ofSize: 9.5 * z, weight: .regular)
            footer.textColor = CandColors.subtle
            footer.alignment = .right
            footer.translatesAutoresizingMaskIntoConstraints = false
            stack.addArrangedSubview(footer)
            footer.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -14 * z).isActive = true
        }

        card.layoutSubtreeIfNeeded()
        let size = stack.fittingSize
        let w = max(size.width, 124 * z)
        let h = max(size.height, 34 * z)
        // 候補本文の先頭が入力中の文字の真下にそろうように番号列の分(28pt × 倍率)だけ左へずらす
        var x = caretRect.origin.x - 28 * z
        var y = caretRect.origin.y - h - 4
        let targetScreen = NSScreen.screens.first(where: { $0.frame.contains(caretRect.origin) }) ?? NSScreen.main
        if let screen = targetScreen?.visibleFrame {
            x = min(max(screen.minX + 4, x), screen.maxX - w - 4)
            if y < screen.minY + 4 {
                y = caretRect.maxY + 4
            }
        }
        setFrame(NSRect(x: x, y: y, width: w, height: h), display: true)
        orderFrontRegardless()
    }
}

// MARK: - 自動ユーザー辞書登録の知らせ (Windows の ui.WordFlash と同じ形・動き)

/// 「胎脂(たいし) 自動登録」の板。輪から波紋とロゴの色の粒が散る。経過時間 ms に合わせて描くだけ
final class WordFlashView: NSView {
    static let height: CGFloat = 32, radius: CGFloat = 10, padL: CGFloat = 8, ring: CGFloat = 18
    static let gap: CGFloat = 8, padR: CGFloat = 13, margin: CGFloat = 18
    static let maxWord = 16  // これより長い語は切って「…」
    private static let burst: (Double, Double) = (40, 620)  // 粒が散る始めと終わり(ミリ秒)
    /// ロゴのグラデーション (ui.BRAND と同じ)
    private static let brand: [NSColor] = [0x90BC3D, 0x69C13C, 0x40C05B, 0x3FBA7C, 0x3EB48E, 0x3CAE99, 0x3AA8A0, 0x38A3A7, 0x379DAD]
        .map { (hex: UInt32) -> NSColor in
            NSColor(srgbRed: CGFloat((hex >> 16) & 0xff) / 255, green: CGFloat((hex >> 8) & 0xff) / 255,
                    blue: CGFloat(hex & 0xff) / 255, alpha: 1)
        }

    var ms: Double = 0 { didSet { needsDisplay = true } }
    var sparkles = true
    private let text: NSAttributedString

    init(word: String, reading: String) {
        let w = word.count > Self.maxWord ? String(word.prefix(Self.maxWord - 1)) + "…" : word
        let r = reading.count > Self.maxWord ? String(reading.prefix(Self.maxWord - 1)) + "…" : reading
        let s = NSMutableAttributedString()
        s.append(NSAttributedString(string: w, attributes: [
            .font: NSFont.systemFont(ofSize: 13, weight: .bold), .foregroundColor: CandColors.text]))
        s.append(NSAttributedString(string: "(\(r))", attributes: [
            .font: NSFont.systemFont(ofSize: 11), .foregroundColor: CandColors.subtle]))
        s.append(NSAttributedString(string: "   ", attributes: [.font: NSFont.systemFont(ofSize: 11)]))
        s.append(NSAttributedString(string: "自動登録", attributes: [
            .font: NSFont.systemFont(ofSize: 11), .foregroundColor: CandColors.subtle]))
        text = s
        let width = Self.padL + Self.ring + Self.gap + ceil(s.size().width) + Self.padR
        super.init(frame: NSRect(x: 0, y: 0, width: width + 2 * Self.margin, height: Self.height + 2 * Self.margin))
    }
    required init?(coder: NSCoder) { nil }

    override func draw(_ dirtyRect: NSRect) {
        let board = bounds.insetBy(dx: Self.margin, dy: Self.margin)
        let grad = NSGradient(colors: Self.brand)
        // 縁はロゴのグラデーション、中は候補の窓と同じ地の色(ダークモードでは暗い)
        grad?.draw(in: NSBezierPath(roundedRect: board, xRadius: Self.radius, yRadius: Self.radius), angle: 0)
        CandColors.background.withAlphaComponent(1).setFill()
        NSBezierPath(roundedRect: board.insetBy(dx: 1.5, dy: 1.5), xRadius: Self.radius - 1.5, yRadius: Self.radius - 1.5).fill()

        let ro = Self.ring / 2, ri = ro * 20 / 30  // ロゴの輪と同じ太さの比
        let c = NSPoint(x: board.minX + Self.padL + ro, y: board.midY)
        let t = (ms - Self.burst.0) / (Self.burst.1 - Self.burst.0)
        if sparkles, t > 0, t < 0.75 {  // 波紋: 輪の大きさから広がりながら細くなる
            let u = CGFloat(t / 0.75)
            let r = ro * (1 + 1.1 * (1 - (1 - u) * (1 - u)))
            let p = NSBezierPath(ovalIn: NSRect(x: c.x - r, y: c.y - r, width: 2 * r, height: 2 * r))
            p.lineWidth = max(0.5, 2.6 * (1 - u))
            Self.brand[4].setStroke()
            p.stroke()
        }
        let logo = NSBezierPath(ovalIn: NSRect(x: c.x - ro, y: c.y - ro, width: 2 * ro, height: 2 * ro))
        logo.append(NSBezierPath(ovalIn: NSRect(x: c.x - ri, y: c.y - ri, width: 2 * ri, height: 2 * ri)))
        logo.windingRule = .evenOdd
        grad?.draw(in: logo, angle: -45)
        if sparkles, t > 0, t < 1 { drawSparks(c, ro, CGFloat(t)) }
        let size = text.size()
        text.draw(at: NSPoint(x: board.minX + Self.padL + Self.ring + Self.gap, y: board.midY - size.height / 2))
    }

    /// まわりに散る粒 10 個 (4 つ角の星とまるを交互に、ロゴの色を順に)
    private func drawSparks(_ c: NSPoint, _ ro: CGFloat, _ t: CGFloat) {
        for i in 0..<10 {
            let star = i % 2 == 0
            let a = 2 * CGFloat.pi * CGFloat(i) / 10 + (star ? 0 : 0.3)
            let dist: CGFloat = (star ? 24 : 16) * (cos(a) > 0.3 ? 0.55 : 1)  // 右は字に重なるので短く
            let d = ro + dist * (1 - pow(1 - t, 3))
            let p = NSPoint(x: c.x + cos(a) * d, y: c.y + sin(a) * d)
            Self.brand[min(8, i * 8 / 9)].setFill()
            if star {  // 少し回りながら縮む
                let r = 4.6 * pow(1 - t, 0.8)
                let path = NSBezierPath()
                for j in 0..<8 {
                    let b = -1.2 * t + CGFloat(j) * .pi / 4
                    let rr = j % 2 == 0 ? r : r * 0.32
                    let q = NSPoint(x: p.x + rr * cos(b), y: p.y + rr * sin(b))
                    if j == 0 { path.move(to: q) } else { path.line(to: q) }
                }
                path.close()
                path.fill()
            } else {
                let r = 2.2 * pow(1 - t, 0.7)
                NSBezierPath(ovalIn: NSRect(x: p.x - r, y: p.y - r, width: 2 * r, height: 2 * r)).fill()
            }
        }
    }
}

/// 入力位置のそばに約 2 秒出す窓。フォーカスを奪わず、マウスは素通し
final class WordFlashPanel: NSPanel {
    static let shared = WordFlashPanel()
    private static let showMS = 180.0, holdMS = 2000.0, fadeMS = 320.0
    private static let lift: CGFloat = 6
    private var timer: Timer?
    private var started: TimeInterval = 0
    private var origin = NSPoint.zero

    private init() {
        super.init(contentRect: NSRect(x: 0, y: 0, width: 200, height: 68),
                   styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
        isFloatingPanel = true
        level = .popUpMenu
        isOpaque = false
        hasShadow = false
        backgroundColor = .clear
        ignoresMouseEvents = true
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
    }

    func show(word: String, reading: String, caretRect: NSRect) {
        timer?.invalidate()
        appearance = NSApp.effectiveAppearance
        let view = WordFlashView(word: word, reading: reading)
        let calm = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion  // 「視差効果を減らす」なら粒と動きを出さない
        view.sparkles = !calm
        let m = WordFlashView.margin, size = view.frame.size  // contentView に入れると窓の大きさ(200×68)に縮むので先に取る
        contentView = view
        // 入力中の行のすぐ下、板の左端を入力位置にそろえる。入らないとき・候補の窓が出ているときは行の上
        var x = caretRect.minX - m
        var y = caretRect.minY - 6 - size.height + m
        let above = caretRect.maxY + 6 - m
        if CandidatePanel.shared.isVisible { y = above }
        let screen = NSScreen.screens.first(where: { $0.frame.contains(caretRect.origin) }) ?? NSScreen.main
        if let area = screen?.visibleFrame {
            x = max(area.minX - m, min(x, area.maxX - size.width + m))
            if y + m < area.minY { y = above }
            y = min(y, area.maxY - size.height + m)
        }
        origin = NSPoint(x: x, y: y)
        started = ProcessInfo.processInfo.systemUptime
        alphaValue = 0
        setFrame(NSRect(origin: NSPoint(x: x, y: calm ? y : y - Self.lift), size: size), display: true)
        orderFrontRegardless()
        let t = Timer(timeInterval: 1.0 / 60, repeats: true) { [weak self] _ in self?.step(view, calm) }
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    private func step(_ view: WordFlashView, _ calm: Bool) {
        let ms = (ProcessInfo.processInfo.systemUptime - started) * 1000
        if ms >= Self.showMS + Self.holdMS + Self.fadeMS {
            timer?.invalidate()
            timer = nil
            orderOut(nil)
            return
        }
        if ms < Self.showMS {  // 下から浮き上がりながら現れる
            let f = 1 - pow(1 - ms / Self.showMS, 3)
            alphaValue = CGFloat(f)
            if !calm { setFrameOrigin(NSPoint(x: origin.x, y: origin.y - Self.lift * CGFloat(1 - f))) }
        } else if ms > Self.showMS + Self.holdMS {
            alphaValue = CGFloat(1 - (ms - Self.showMS - Self.holdMS) / Self.fadeMS)
        } else if alphaValue < 1 {
            alphaValue = 1
            setFrameOrigin(origin)
        }
        if ms < 700 { view.ms = ms }  // 粒が消えたあとは描き直さない
    }
}

// MARK: - InputMethodKit コントローラー

private func escapeTSV(_ s: String) -> String {
    s.replacingOccurrences(of: "\\", with: "\\\\")
     .replacingOccurrences(of: "\t", with: "\\t")
     .replacingOccurrences(of: "\n", with: "\\n")
     .replacingOccurrences(of: "\r", with: "\\r")
}

private func unescapeTSV(_ s: String) -> String {
    var out = ""
    var it = s.makeIterator()
    while let c = it.next() {
        if c == "\\", let nxt = it.next() {
            switch nxt {
            case "t": out.append("\t")
            case "n": out.append("\n")
            case "r": out.append("\r")
            default: out.append(nxt)
            }
        } else {
            out.append(c)
        }
    }
    return out
}

@objc(ExnerInputController)
final class ExnerInputController: IMKInputController {
    private static weak var activeController: ExnerInputController?
    private lazy var clientID: String = "mac:\(ObjectIdentifier(self).hashValue)"
    private weak var lastClient: IMKTextInput?
    private var composing = false
    private var pollGen: UInt64 = 0
    private var lastCaretRect: NSRect?  // 最後に入力中だった場所 (自動登録の知らせを出す位置)

    override func activateServer(_ sender: Any!) {
        super.activateServer(sender)
        Self.activeController = self
        if let c = sender as? IMKTextInput { lastClient = c }
        CandidatePanel.shared.onCandidateClick = { idx in
            Self.activeController?.handleCandidateClick(idx)
        }
        CandidatePanel.shared.onPageTurn = { delta in
            Self.activeController?.handlePageTurn(delta)
        }
    }

    override func deactivateServer(_ sender: Any!) {
        pollGen &+= 1
        _ = EngineSocket.shared.request(clientID: clientID, line: "FOCUS")
        composing = false
        CandidatePanel.shared.hidePanel()
        showNewWord()  // 別の入力欄・アプリへ移ったところで組み立てが終わり、語を覚えることがある
        super.deactivateServer(sender)
    }

    override func commitComposition(_ sender: Any!) {
        pollGen &+= 1
        _ = EngineSocket.shared.request(clientID: clientID, line: "ENDED")
        composing = false
        CandidatePanel.shared.hidePanel()
        showNewWord()  // クリックなどで入力が打ち切られたところで組み立てが終わり、語を覚えることがある
        super.commitComposition(sender)
    }

    private func handleCandidateClick(_ pageIdx: Int) {
        guard let client = lastClient else { return }
        if EngineSocket.shared.request(clientID: clientID, line: "CLICK_CAND\t\(pageIdx)") == "1",
           let st = EngineSocket.shared.request(clientID: clientID, line: "STATE_EX") {
            pollGen &+= 1
            applyResponse(st, client: client, gen: pollGen, allowPoll: false)
            showNewWord()
        }
    }

    private func handlePageTurn(_ delta: Int) {
        guard let client = lastClient else { return }
        if EngineSocket.shared.request(clientID: clientID, line: "PAGE\t\(delta)") == "1",
           let st = EngineSocket.shared.request(clientID: clientID, line: "STATE_EX") {
            applyResponse(st, client: client, gen: pollGen, allowPoll: false)
        }
    }

    // メニューバーの入力メニュー項目(AI 切り替え・ライブ変換・シークレット・予測候補・句読点・キー設定・再変換・辞書)
    override func menu() -> NSMenu! {
        let m = NSMenu(title: "Exner IME")
        var aiOn = true
        var liveOn = false
        var kanaOn = false
        var secretOn = false
        var suggestOn = false
        var candSize = "medium"
        var spaceWidth = "auto"
        var punctMode = "ten_maru"
        var keymapPreset = "google"
        if let raw = EngineSocket.shared.request(clientID: clientID, line: "INFO"),
           let data = raw.data(using: .utf8),
           let info = try? JSONDecoder().decode(InfoPayload.self, from: data) {
            aiOn = info.ai_enabled
            liveOn = info.live_conversion
            kanaOn = info.kana_input ?? false
            secretOn = info.secret_mode ?? false
            suggestOn = info.suggest_enabled ?? false
            candSize = info.candidate_size ?? "medium"
            spaceWidth = info.space_mode ?? "auto"
            punctMode = info.punct_mode ?? "ten_maru"
            keymapPreset = info.keymap_preset ?? "google"
        }

        let aiItem = NSMenuItem(title: "AI 変換 (F9)", action: #selector(toggleAI(_:)), keyEquivalent: "")
        aiItem.target = self
        aiItem.state = aiOn ? .on : .off
        m.addItem(aiItem)

        let liveItem = NSMenuItem(title: "ライブ変換", action: #selector(toggleLive(_:)), keyEquivalent: "")
        liveItem.target = self
        liveItem.state = liveOn ? .on : .off
        m.addItem(liveItem)

        let suggestItem = NSMenuItem(title: "予測候補（Tab で補完）", action: #selector(toggleSuggest(_:)), keyEquivalent: "")
        suggestItem.target = self
        suggestItem.state = suggestOn ? .on : .off
        m.addItem(suggestItem)

        let kanaItem = NSMenuItem(title: "かな入力", action: #selector(toggleKana(_:)), keyEquivalent: "")
        kanaItem.target = self
        kanaItem.state = kanaOn ? .on : .off
        m.addItem(kanaItem)

        let secretItem = NSMenuItem(title: "シークレットモード（学習停止）", action: #selector(toggleSecret(_:)), keyEquivalent: "")
        secretItem.target = self
        secretItem.state = secretOn ? .on : .off
        m.addItem(secretItem)

        // スペースの幅: 文字を入力していないときの Space。Shift を押すと逆の幅
        let spaceItem = NSMenuItem(title: "スペースの幅", action: nil, keyEquivalent: "")
        let spaceMenu = NSMenu(title: "スペースの幅")
        for (key, name) in spaceWidths {
            let item = NSMenuItem(title: name, action: #selector(setSpaceWidth(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = key
            item.state = key == spaceWidth ? .on : .off
            spaceMenu.addItem(item)
        }
        spaceItem.submenu = spaceMenu
        m.addItem(spaceItem)

        // 句読点の組み合わせ
        let punctItem = NSMenuItem(title: "句読点", action: nil, keyEquivalent: "")
        let punctMenu = NSMenu(title: "句読点")
        for (key, name) in punctModes {
            let item = NSMenuItem(title: name, action: #selector(setPunctMode(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = key
            item.state = key == punctMode ? .on : .off
            punctMenu.addItem(item)
        }
        punctItem.submenu = punctMenu
        m.addItem(punctItem)

        // キー設定プリセット
        let kmItem = NSMenuItem(title: "キー設定", action: nil, keyEquivalent: "")
        let kmMenu = NSMenu(title: "キー設定")
        for (key, name) in keymapPresets {
            let item = NSMenuItem(title: name, action: #selector(setKeymapPreset(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = key
            item.state = key == keymapPreset ? .on : .off
            kmMenu.addItem(item)
        }
        kmItem.submenu = kmMenu
        m.addItem(kmItem)

        // 候補ウィンドウの大きさ: 小・標準・大・特大から選ぶ(次に候補を出したときから変わる)
        let sizeItem = NSMenuItem(title: "候補ウィンドウの大きさ", action: nil, keyEquivalent: "")
        let sizeMenu = NSMenu(title: "候補ウィンドウの大きさ")
        for (key, name) in candidateSizes {
            let item = NSMenuItem(title: name, action: #selector(setCandidateSize(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = key
            item.state = key == candSize ? .on : .off
            sizeMenu.addItem(item)
        }
        sizeItem.submenu = sizeMenu
        m.addItem(sizeItem)

        m.addItem(.separator())
        let reconvItem = NSMenuItem(title: "選択範囲を再変換", action: #selector(reconvertSelection(_:)), keyEquivalent: "")
        reconvItem.target = self
        m.addItem(reconvItem)
        let dictItem = NSMenuItem(title: "ユーザー辞書（単語登録）…", action: #selector(openDictionary(_:)), keyEquivalent: "")
        dictItem.target = self
        m.addItem(dictItem)
        let openItem = NSMenuItem(title: "モデル・設定フォルダーを開く…", action: #selector(openSupportDir(_:)), keyEquivalent: "")
        openItem.target = self
        m.addItem(openItem)
        let feedbackItem = NSMenuItem(title: "ご意見・不具合の報告…", action: #selector(openFeedback(_:)), keyEquivalent: "")
        feedbackItem.target = self
        m.addItem(feedbackItem)
        addUpdateItems(m)
        return m
    }

    // 新しい版: あれば「<版> に更新する…」、無ければ「新しい版を確かめる」。確かめ中・ダウンロード中はその一言を出す
    private func addUpdateItems(_ m: NSMenu) {
        guard let raw = EngineSocket.shared.request(clientID: clientID, line: "UPDATE_STATUS"),
              let data = raw.data(using: .utf8),
              let st = try? JSONDecoder().decode(UpdatePayload.self, from: data) else { return }
        m.addItem(.separator())
        if let v = st.version, !st.busy {
            let item = NSMenuItem(title: "Exner IME \(v) に更新する…", action: #selector(installUpdate(_:)), keyEquivalent: "")
            item.target = self
            m.addItem(item)
        } else {
            let item = NSMenuItem(title: "新しいバージョンを確かめる", action: st.busy ? nil : #selector(checkUpdate(_:)), keyEquivalent: "")
            item.target = self
            item.isEnabled = !st.busy
            m.addItem(item)
        }
        if !st.state.isEmpty {
            let note = NSMenuItem(title: st.state, action: nil, keyEquivalent: "")
            note.isEnabled = false
            m.addItem(note)
        }
        let auto = NSMenuItem(title: "更新を自動で確かめる", action: #selector(toggleUpdateAuto(_:)), keyEquivalent: "")
        auto.target = self
        auto.state = st.auto ? .on : .off
        m.addItem(auto)
    }

    @objc func checkUpdate(_ sender: Any?) {
        _ = EngineSocket.shared.request(clientID: clientID, line: "UPDATE_CHECK")
    }

    /// 常駐プロセスが exner.jp から .dmg を取ってきて SHA-256 を確かめ、開く(インストーラーが出る)
    @objc func installUpdate(_ sender: Any?) {
        _ = EngineSocket.shared.request(clientID: clientID, line: "UPDATE_INSTALL")
    }

    @objc func toggleUpdateAuto(_ sender: Any?) {
        let on = (sender as? NSMenuItem)?.state != .on
        _ = EngineSocket.shared.request(clientID: clientID, line: "UPDATE_AUTO\t\(on ? 1 : 0)")
    }

    @objc func toggleAI(_ sender: Any?) {
        _ = EngineSocket.shared.request(clientID: clientID, line: "TOGGLE_AI")
    }

    @objc func toggleLive(_ sender: Any?) {
        _ = EngineSocket.shared.request(clientID: clientID, line: "TOGGLE_LIVE")
    }

    @objc func toggleSuggest(_ sender: Any?) {
        _ = EngineSocket.shared.request(clientID: clientID, line: "TOGGLE_SUGGEST")
    }

    @objc func toggleSecret(_ sender: Any?) {
        _ = EngineSocket.shared.request(clientID: clientID, line: "TOGGLE_SECRET")
    }

    /// かな入力とローマ字入力の切り替え。入力中の文字は常駐プロセスが確定して、次のキーで届く
    @objc func toggleKana(_ sender: Any?) {
        _ = EngineSocket.shared.request(clientID: clientID, line: "TOGGLE_KANA")
    }

    @objc func setCandidateSize(_ sender: Any?) {
        guard let key = (sender as? NSMenuItem)?.representedObject as? String else { return }
        _ = EngineSocket.shared.request(clientID: clientID, line: "SET_CAND_SIZE\t\(key)")
    }

    @objc func setSpaceWidth(_ sender: Any?) {
        guard let key = (sender as? NSMenuItem)?.representedObject as? String else { return }
        _ = EngineSocket.shared.request(clientID: clientID, line: "SET_SPACE\t\(key)")
    }

    @objc func setPunctMode(_ sender: Any?) {
        guard let key = (sender as? NSMenuItem)?.representedObject as? String else { return }
        _ = EngineSocket.shared.request(clientID: clientID, line: "SET_OPT\tpunct_mode\t\(key)")
    }

    @objc func setKeymapPreset(_ sender: Any?) {
        guard let key = (sender as? NSMenuItem)?.representedObject as? String else { return }
        _ = EngineSocket.shared.request(clientID: clientID, line: "SET_OPT\tkeymap_preset\t\(key)")
    }

    @objc func reconvertSelection(_ sender: Any?) {
        guard !composing, let client = lastClient else { return }
        let sel = client.selectedRange()
        guard sel.location != NSNotFound && sel.length > 0 && sel.length <= 64,
              let text = client.attributedSubstring(from: sel)?.string, !text.isEmpty else { return }
        let beforeLen = min(sel.location, 120)
        let before = beforeLen > 0
            ? (client.attributedSubstring(from: NSRange(location: sel.location - beforeLen, length: beforeLen))?.string ?? "")
            : ""
        guard let resp = EngineSocket.shared.request(clientID: clientID, line: "RECONVERT\t\(escapeTSV(text))\t\(escapeTSV(before))"),
              resp.hasPrefix("1\t") else { return }
        pollGen &+= 1
        applyResponse(resp, client: client, gen: pollGen, explicitReplacement: sel)
    }

    /// ご意見のページを既定のブラウザーで開くだけ (IME 自身は通信しない)。付けるのは版と OS だけで、入力した内容は付けない
    @objc func openFeedback(_ sender: Any?) {
        let ver = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ""
        var c = URLComponents(string: "https://exner.jp/feedback")!
        c.queryItems = [URLQueryItem(name: "v", value: ver), URLQueryItem(name: "os", value: "mac")]
        if let url = c.url { NSWorkspace.shared.open(url) }
    }

    /// ユーザー辞書の窓 (同梱の ExnerDictionary.app)。入力方式のプロセスの窓では日本語を打てないので別のアプリで開く。
    /// もう開いていれば前に出るだけ
    @objc func openDictionary(_ sender: Any?) {
        guard let url = Bundle.main.resourceURL?.appendingPathComponent("ExnerDictionary.app"),
              FileManager.default.fileExists(atPath: url.path) else { return }
        let conf = NSWorkspace.OpenConfiguration()
        conf.activates = true
        NSWorkspace.shared.openApplication(at: url, configuration: conf, completionHandler: nil)
    }

    @objc func openSupportDir(_ sender: Any?) {
        let url = URL(fileURLWithPath: EngineSocket.shared.supportDir, isDirectory: true)
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        NSWorkspace.shared.open(url)
    }

    /// キーの場所(keyCode) → JIS 配列の仮想キー。かな入力はこれで決める(英字配列を選んでいても刻印どおりになる)。
    /// src/exner/kana_input.py の MAC_KEYCODE_TO_VK と同じ表
    private static let jisPos: [UInt16: Int] = [
        0: 0x41, 1: 0x53, 2: 0x44, 3: 0x46, 4: 0x48, 5: 0x47, 6: 0x5A, 7: 0x58, 8: 0x43, 9: 0x56, 11: 0x42, 12: 0x51, 13: 0x57, 14: 0x45, 15: 0x52, 16: 0x59, 17: 0x54, 18: 0x31, 19: 0x32, 20: 0x33, 21: 0x34, 22: 0x36, 23: 0x35, 24: 0xDE, 25: 0x39, 26: 0x37, 27: 0xBD, 28: 0x38, 29: 0x30, 30: 0xDB, 31: 0x4F, 32: 0x55, 33: 0xC0, 34: 0x49, 35: 0x50, 37: 0x4C, 38: 0x4A, 39: 0xBA, 40: 0x4B, 41: 0xBB, 42: 0xDD, 43: 0xBC, 44: 0xBF, 45: 0x4E, 46: 0x4D, 47: 0xBE, 93: 0xDC, 94: 0xE2
    ]

    /// テンキーの keyCode → 仮想キー。入力中でなければアプリに渡し、入力中は半角のまま足す(engine.py の NUMPAD)
    private static let keypad: [UInt16: Int] = [
        82: 0x60, 83: 0x61, 84: 0x62, 85: 0x63, 86: 0x64, 87: 0x65, 88: 0x66, 89: 0x67, 91: 0x68, 92: 0x69,
        67: 0x6A, 69: 0x6B, 95: 0x6C, 78: 0x6D, 65: 0x6E, 75: 0x6F, 81: 0x92
    ]

    private func mapKey(_ event: NSEvent) -> (vk: Int, mods: Int, ch: String)? {
        let flags = event.modifierFlags
        var mods = 0
        if flags.contains(.shift) { mods |= 1 }
        if flags.contains(.control) { mods |= 2 }
        if flags.contains(.option) { mods |= 4 }
        if flags.contains(.command) { mods |= 8 }
        if flags.contains(.capsLock) { mods |= 16 }

        // Command キー併用ショートカット(Cmd+C/V/Z など)は OS・アプリにそのまま渡す
        if flags.contains(.command) && !composing {
            return nil
        }

        switch event.keyCode {
        case 36, 76: return (0x0D, mods, "")   // Return / Keypad Enter
        case 48:     return (0x09, mods, "")   // Tab
        case 49:     return (0x20, mods, "")   // Space (Ctrl+Space は Engine 側で toggle_ctrl_space に従う)
        case 50:
            // US 配列の Option + ` で日本語 / 英字をトグル
            if flags.contains(.option) && !flags.contains(.control) && !flags.contains(.command) {
                return (0xC0, mods, "")
            }
        case 51:     return (0x08, mods, "")   // Delete (BackSpace)
        case 117:    return (0x2E, mods, "")   // Forward Delete
        case 53:     return (0x1B, mods, "")   // Escape
        case 115:    return (0x24, mods, "")   // Home
        case 119:    return (0x23, mods, "")   // End
        case 116:    return (0x21, mods, "")   // PageUp
        case 121:    return (0x22, mods, "")   // PageDown
        case 123:    return (0x25, mods, "")   // Left
        case 124:    return (0x27, mods, "")   // Right
        case 125:    return (0x28, mods, "")   // Down
        case 126:    return (0x26, mods, "")   // Up
        case 97:     return (0x75, mods, "")   // F6
        case 98:     return (0x76, mods, "")   // F7
        case 100:    return (0x77, mods, "")   // F8
        case 101:    return (0x78, mods, "")   // F9
        case 109:    return (0x79, mods, "")   // F10
        case 102:    return (-102, 0, "")      // JIS 英数キー
        case 104:    return (-104, 0, "")      // JIS かなキー
        default: break
        }

        if let k = Self.keypad[event.keyCode] { return (k, mods, "") }

        // 文字にならないキー(JIS の Shift+0 など)も、かなのキーならかな入力のために送る
        let pos = Self.jisPos[event.keyCode]
        guard let chars = event.characters, let scalar = chars.unicodeScalars.first else {
            if let p = pos { return (p, mods, "") }
            return nil
        }
        // Mac JIS キーボードの ¥ キー(U+00A5)は Engine の "\\" (→ 全角「￥」、変換で半角可)に渡す
        if scalar.value == 0xA5 {
            return (0xBA, mods, "\\")
        }
        // Option で打つ記号(Option+; の … など)は文字のまま送る。Engine は入力中なら入力に足し、
        // 入力中でなければアプリに渡す(F700〜F8FF は矢印などのキーに macOS が割り当てている番号)
        if scalar.value > 0xA0 && !(0xF700...0xF8FF).contains(scalar.value) && !flags.contains(.control) {
            return (pos ?? 0xBA, mods, chars)
        }
        guard scalar.value > 0x20 && scalar.value <= 0x7E else {
            if let p = pos { return (p, mods, "") }
            return nil
        }
        let ch = String(scalar)
        let v = Int(scalar.value)
        if (0x61...0x7A).contains(v) { return (v - 0x20, mods, ch) }
        if (0x41...0x5A).contains(v) { return (v, mods, ch) }
        if (0x30...0x39).contains(v) { return (v, mods, ch) }
        return (0xBA, mods, ch)
    }

    private func surroundingContext(_ client: IMKTextInput) -> String {
        if composing { return "" }
        let sel = client.selectedRange()
        guard sel.location != NSNotFound && sel.location > 0 else { return "" }
        let len = min(sel.location, 120)
        let range = NSRange(location: sel.location - len, length: len)
        return client.attributedSubstring(from: range)?.string ?? ""
    }

    override func recognizedEvents(_ sender: Any!) -> Int {
        // Shift だけを押したこと(flagsChanged)や左右 Option 単押し切り替えも受け取る
        return Int(NSEvent.EventTypeMask.keyDown.rawValue | NSEvent.EventTypeMask.flagsChanged.rawValue)
    }

    /// OS のパスワードの窓。下線つきの入力中の文字を扱えず、置くと同じ文字が 2 回入った(1234 → 11223344)ので、
    /// 日本語入力がオンでもキーに手を出さず、そのまま渡す。
    private static let passwordClients: Set<String> = [
        "com.apple.SecurityAgent", "com.apple.loginwindow", "com.apple.LocalAuthentication.UIAgent",
    ]
    /// パスワード欄でなくても secure input をオンにするアプリ(「セキュアキーボード入力」)。ふつうに日本語を打てるようにしておく
    private static let terminals: Set<String> = [
        "com.apple.Terminal", "com.googlecode.iterm2", "com.mitchellh.ghostty", "net.kovidgoyal.kitty",
        "com.github.wez.wezterm", "org.alacritty", "dev.warp.Warp-Stable",
    ]

    /// 打っている先がパスワード欄か。アプリの中や Web のパスワード欄では、そのアプリ自身が secure input をオンにする。
    /// ほかのアプリがオンにしたままのこともあるので、オンにしているのが打っている相手のときだけパスワード欄とみなす
    private static func isPasswordField(_ sender: Any!) -> Bool {
        guard let id = (sender as? IMKTextInput)?.bundleIdentifier() else { return false }
        if passwordClients.contains(id) { return true }
        guard IsSecureEventInputEnabled(), !terminals.contains(id),
              let session = CGSessionCopyCurrentDictionary() as? [String: Any],
              let pid = (session["kCGSSessionSecureInputPID"] as? NSNumber)?.int32Value,
              let owner = NSRunningApplication(processIdentifier: pid)?.bundleIdentifier else { return false }
        return owner == id
    }

    override func handle(_ event: NSEvent!, client sender: Any!) -> Bool {
        if Self.isPasswordField(sender) { return false }
        Self.activeController = self
        if let c = sender as? IMKTextInput { lastClient = c }
        if let event = event, event.type == .flagsChanged {
            if (event.keyCode == 56 || event.keyCode == 60) && event.modifierFlags.contains(.shift) {
                _ = EngineSocket.shared.request(clientID: clientID, line: "KEY_EX\t16\t1\t\t")
            } else if event.keyCode == 58 || event.keyCode == 61 {
                let vk = event.keyCode == 58 ? 0xA4 : 0xA5
                if event.modifierFlags.contains(.option) {
                    var mods = 4
                    if event.modifierFlags.contains(.shift) { mods |= 1 }
                    if event.modifierFlags.contains(.control) { mods |= 2 }
                    if event.modifierFlags.contains(.command) { mods |= 8 }
                    _ = EngineSocket.shared.request(clientID: clientID, line: "TEST\t\(vk)\t\(mods)")
                } else {
                    _ = EngineSocket.shared.request(clientID: clientID, line: "MOD_UP\t\(vk)")
                }
            }
            return false
        }
        guard let event = event, event.type == .keyDown,
              let client = sender as? IMKTextInput,
              let mapped = mapKey(event) else {
            return false
        }

        pollGen &+= 1
        let gen = pollGen

        // JIS 英数(-102) / かな(-104) は現在のモードを確認して必要時のみトグルを送る
        if mapped.vk == -102 || mapped.vk == -104 {
            let wantOn = (mapped.vk == -104)
            let curOn = (EngineSocket.shared.request(clientID: clientID, line: "MODE") == "1")
            if curOn != wantOn {
                if let resp = EngineSocket.shared.request(clientID: clientID, line: "KEY_EX\t243\t0\t\t") {
                    applyResponse(resp, client: client, gen: gen)
                }
            }
            return true
        }

        // Ctrl+F7: 日本語入力がオンのときだけ単語登録(ユーザー辞書)を開く
        if mapped.vk == 0x76 && mapped.mods == 2 {
            if EngineSocket.shared.request(clientID: clientID, line: "MODE") == "1" {
                openDictionary(nil)
                return true
            }
            return false
        }

        let doc = escapeTSV(surroundingContext(client))
        let pos = Self.jisPos[event.keyCode].map { String($0) } ?? ""
        let cmd = "KEY_EX\t\(mapped.vk)\t\(mapped.mods)\t\(doc)\t\(escapeTSV(mapped.ch))\t\(pos)"
        guard let resp = EngineSocket.shared.request(clientID: clientID, line: cmd) else {
            return false
        }
        let eat = applyResponse(resp, client: client, gen: gen)
        showNewWord()
        // 組み立てた語は、確定や BackSpace のあと手が止まったところ(0.25〜0.5 秒)で登録されるので、そのころにもう一度聞く
        if !composing && (eat || mapped.vk == 0x08) {
            for wait in [0.3, 0.4, 0.55, 0.8] {
                DispatchQueue.main.asyncAfter(deadline: .now() + wait) { [weak self] in
                    guard let self = self, self.pollGen == gen else { return }
                    self.showNewWord()
                }
            }
        }
        return eat
    }

    /// 自動ユーザー辞書登録で語を覚えたばかりなら、入力位置のそばに知らせを出す
    private func showNewWord() {
        guard let raw = EngineSocket.shared.request(clientID: clientID, line: "NEW_WORD"), raw != "null",
              let data = raw.data(using: .utf8),
              let w = try? JSONDecoder().decode(NewWordPayload.self, from: data) else { return }
        // 出たかどうかをあとで調べられるように、場所だけをシステムのログに残す(語は書かない)
        NSLog("ExnerIME: word notice at %@", lastCaretRect.map { NSStringFromRect($0) } ?? "none")
        guard let rect = lastCaretRect else { return }
        WordFlashPanel.shared.show(word: w.word, reading: w.reading, caretRect: rect)
    }

    private func decodeView(_ raw: String?) -> ViewPayload? {
        guard let raw = raw, raw != "null", let data = raw.data(using: .utf8) else {
            return nil
        }
        return try? JSONDecoder().decode(ViewPayload.self, from: data)
    }

    private static func utf16Offset(in s: String, codePoints cp: Int) -> Int {
        if cp <= 0 { return 0 }
        let scalars = s.unicodeScalars
        if cp >= scalars.count { return s.utf16.count }
        return String(scalars.prefix(cp)).utf16.count
    }

    private func buildMarkedString(disp: String, view: ViewPayload?, caretCp: Int) -> (NSAttributedString, NSRange, Int) {
        let isSuggest = view?.suggest == true
        guard let view = view, !view.cands.isEmpty, !isSuggest else {
            let attr = NSAttributedString(
                string: disp,
                attributes: [.underlineStyle: NSUnderlineStyle.single.rawValue]
            )
            let u16 = caretCp >= 0 ? Self.utf16Offset(in: disp, codePoints: caretCp) : disp.utf16.count
            return (attr, NSRange(location: u16, length: 0), u16)
        }
        if view.segs.isEmpty {
            let attr = NSAttributedString(
                string: disp,
                attributes: [.underlineStyle: NSUnderlineStyle.thick.rawValue]
            )
            return (attr, NSRange(location: 0, length: disp.utf16.count), 0)
        }
        let mas = NSMutableAttributedString()
        var focusStart = 0
        var focusLen = 0
        var offset = 0
        for seg in view.segs where seg.count >= 2 {
            let text = seg[0].stringValue ?? ""
            let focused = seg[1].boolValue ?? false
            let u16 = text.utf16.count
            let style = focused ? NSUnderlineStyle.thick.rawValue : NSUnderlineStyle.single.rawValue
            mas.append(NSAttributedString(string: text, attributes: [.underlineStyle: style]))
            if focused {
                focusStart = offset
                focusLen = u16
            }
            offset += u16
        }
        if mas.length == 0 {
            let attr = NSAttributedString(
                string: disp,
                attributes: [.underlineStyle: NSUnderlineStyle.thick.rawValue]
            )
            return (attr, NSRange(location: 0, length: disp.utf16.count), 0)
        }
        return (mas, NSRange(location: focusStart, length: focusLen), focusStart)
    }

    @discardableResult
    private func applyResponse(_ resp: String, client: IMKTextInput, gen: UInt64, allowPoll: Bool = true, explicitReplacement: NSRange? = nil) -> Bool {
        let parts = resp.split(separator: "\t", omittingEmptySubsequences: false).map(String.init)
        let eat = (parts.first == "1")
        let commit = parts.count > 1 ? unescapeTSV(parts[1]) : ""
        let disp = parts.count > 2 ? unescapeTSV(parts[2]) : ""
        let caretCp = parts.count > 3 ? (Int(parts[3]) ?? -1) : -1
        let delBack = parts.count > 4 ? (Int(parts[4]) ?? 0) : 0

        var repRange = explicitReplacement ?? NSRange(location: NSNotFound, length: NSNotFound)
        if repRange.location == NSNotFound && delBack > 0 && !composing {
            let sel = client.selectedRange()
            if sel.location != NSNotFound && sel.location > 0 {
                let fetchLen = min(sel.location, delBack * 2)
                let probe = NSRange(location: sel.location - fetchLen, length: fetchLen)
                if let prev = client.attributedSubstring(from: probe)?.string {
                    let scalars = Array(prev.unicodeScalars)
                    let tailScalars = scalars.suffix(min(delBack, scalars.count))
                    let u16Del = String(String.UnicodeScalarView(tailScalars)).utf16.count
                    if u16Del > 0 && sel.location >= u16Del {
                        repRange = NSRange(location: sel.location - u16Del, length: u16Del)
                    }
                }
            }
        }

        if !commit.isEmpty {
            client.insertText(commit, replacementRange: repRange)
            repRange = NSRange(location: NSNotFound, length: NSNotFound)
        }
        if !disp.isEmpty {
            composing = true
            let view = decodeView(EngineSocket.shared.request(clientID: clientID, line: "VIEW"))
            let (marked, selRange, focusCharIdx) = buildMarkedString(disp: disp, view: view, caretCp: caretCp)
            client.setMarkedText(
                marked,
                selectionRange: selRange,
                replacementRange: repRange
            )
            var rect = NSRect.zero
            _ = client.attributes(forCharacterIndex: focusCharIdx, lineHeightRectangle: &rect)
            if rect.origin == .zero && focusCharIdx > 0 {
                _ = client.attributes(forCharacterIndex: 0, lineHeightRectangle: &rect)
            }
            if rect.origin == .zero {
                rect = NSRect(x: 200, y: 200, width: 1, height: 18)
            }
            lastCaretRect = rect
            CandidatePanel.shared.render(view: view, caretRect: rect)

            // キーの返事と変換結果の到着が行き違うことがあるので、待ちが無くても 1 回は取りに行く
            if allowPoll {
                schedulePendingPoll(client: client, lastDisp: disp, gen: gen, remaining: 40)
            }
        } else {
            if repRange.location != NSNotFound {
                client.insertText("", replacementRange: repRange)
            }
            if composing {
                client.setMarkedText(
                    "",
                    selectionRange: NSRange(location: 0, length: 0),
                    replacementRange: NSRange(location: NSNotFound, length: NSNotFound)
                )
            }
            composing = false
            CandidatePanel.shared.hidePanel()
        }
        return eat
    }

    private func schedulePendingPoll(client: IMKTextInput, lastDisp: String, gen: UInt64, remaining: Int) {
        guard remaining > 0 else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.035) { [weak self] in
            guard let self = self, self.composing, self.pollGen == gen else { return }
            guard let st = EngineSocket.shared.request(clientID: self.clientID, line: "STATE_EX") else { return }
            let sp = st.split(separator: "\t", omittingEmptySubsequences: false).map(String.init)
            let c2 = sp.count > 1 ? unescapeTSV(sp[1]) : ""
            let d2 = sp.count > 2 ? unescapeTSV(sp[2]) : ""
            let stillPending = (EngineSocket.shared.request(clientID: self.clientID, line: "PENDING") == "1")
            if !c2.isEmpty || d2 != lastDisp || !stillPending {
                self.applyResponse(st, client: client, gen: gen, allowPoll: false)
            }
            if stillPending && self.composing && self.pollGen == gen {
                self.schedulePendingPoll(client: client, lastDisp: d2, gen: gen, remaining: remaining - 1)
            }
        }
    }
}

// MARK: - エントリポイント

// インストーラー (.pkg の postinstall) から「--register」で呼ばれたら、入力ソースとして登録して有効にし、すぐ終わる。
// これで「システム設定 → キーボード → 入力ソース → ＋」の一覧に、ログアウトせずに出る。
if CommandLine.arguments.contains("--register") {
    let url = Bundle.main.bundleURL as CFURL
    let st = TISRegisterInputSource(url)
    if let list = TISCreateInputSourceList(nil, true)?.takeRetainedValue() as? [TISInputSource] {
        let myID = Bundle.main.bundleIdentifier ?? "jp.exner.inputmethod.ExnerIME"
        for src in list {
            guard let raw = TISGetInputSourceProperty(src, kTISPropertyInputSourceID) else { continue }
            let sid = Unmanaged<CFString>.fromOpaque(raw).takeUnretainedValue() as String
            if sid.hasPrefix(myID) { TISEnableInputSource(src) }
        }
    }
    print("register: \(st)")
    exit(st == noErr ? 0 : 1)
}

signal(SIGPIPE, SIG_IGN)
let app = NSApplication.shared
let bundleID = Bundle.main.bundleIdentifier ?? "jp.exner.inputmethod.ExnerIME"
let server = IMKServer(name: "ExnerIME_1_Connection", bundleIdentifier: bundleID)
withExtendedLifetime(server) {
    app.run()
}
