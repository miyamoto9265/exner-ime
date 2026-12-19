// Exner IME の Mac 用インストーラーの画面 (Windows 版 packaging/installer-ui/ExnerSetup.cs と同じ見た目)。
// 中に .pkg (build_pkg.sh で作る) を入れておき、管理者の許可をもらって installer で無音で入れる。
// Xcode プロジェクトは使わず、swiftc 1 回でビルドする (build_setup.sh)。
import Carbon
import Cocoa

// MARK: - 色と部品

enum Theme {
    // ロゴの色 2 (OKLCH の規則から導いた 9 色、135°)。Windows 版と同じ
    static let stops: [NSColor] = ["#90BC3D", "#69C13C", "#40C05B", "#3FBA7C", "#3EB48E", "#3CAE99", "#3AA8A0", "#38A3A7", "#379DAD"].map(hex)
    static let ink = hex("#16181D")
    static let faint = hex("#8A9099")
    static let ground = hex("#F4F5F7")
    static let track = hex("#E1E4E8")
    static let error = hex("#B3261E")

    static func hex(_ s: String) -> NSColor {
        var v: UInt64 = 0
        Scanner(string: String(s.dropFirst())).scanHexInt64(&v)
        return NSColor(srgbRed: CGFloat((v >> 16) & 0xFF) / 255, green: CGFloat((v >> 8) & 0xFF) / 255,
                       blue: CGFloat(v & 0xFF) / 255, alpha: 1)
    }

    /// 135° (左上→右下) のグラデーションの層
    static func gradientLayer() -> CAGradientLayer {
        let g = CAGradientLayer()
        g.colors = stops.map { $0.cgColor }
        g.locations = (0..<stops.count).map { NSNumber(value: Double($0) / 8.0) }
        g.startPoint = CGPoint(x: 0, y: 1)   // AppKit の層は左下が原点
        g.endPoint = CGPoint(x: 1, y: 0)
        return g
    }

    static func font(_ size: CGFloat, bold: Bool = false) -> NSFont {
        let name = bold ? "HiraginoSans-W6" : "HiraginoSans-W3"
        return NSFont(name: name, size: size) ?? NSFont.systemFont(ofSize: size, weight: bold ? .bold : .regular)
    }

    static func label(_ text: String, size: CGFloat, bold: Bool = false, color: NSColor = ink) -> NSTextField {
        let t = NSTextField(wrappingLabelWithString: text)
        t.font = font(size, bold: bold)
        t.textColor = color
        t.alignment = .center
        t.isSelectable = false
        return t
    }
}

/// 左上を原点にした座標で部品を置く (Windows 版の Canvas と同じ数字を使うため)
final class FlippedView: NSView {
    override var isFlipped: Bool { true }
}

/// 丸いボタン (グラデの地に白い文字)。マウスが乗ると明るく、押している間は暗く
final class PillButton: NSView {
    var onClick: (() -> Void)?
    private let grad = Theme.gradientLayer()
    private let film = CALayer()
    private let text: NSTextField
    var title: String { get { text.stringValue } set { text.stringValue = newValue } }

    init(_ title: String, width: CGFloat = 200, height: CGFloat = 40, fontSize: CGFloat = 14) {
        text = Theme.label(title, size: fontSize, bold: true, color: .white)
        super.init(frame: NSRect(x: 0, y: 0, width: width, height: height))
        wantsLayer = true
        layer?.cornerRadius = height / 2
        layer?.masksToBounds = true
        grad.frame = bounds
        layer?.addSublayer(grad)
        film.frame = bounds
        film.backgroundColor = NSColor.clear.cgColor
        layer?.addSublayer(film)
        text.frame = NSRect(x: 0, y: (height - fontSize * 1.45) / 2, width: width, height: fontSize * 1.45)
        addSubview(text)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect], owner: self))
    }

    required init?(coder: NSCoder) { fatalError() }

    override func mouseEntered(with event: NSEvent) { film.backgroundColor = NSColor(white: 1, alpha: 0.12).cgColor }
    override func mouseExited(with event: NSEvent) { film.backgroundColor = NSColor.clear.cgColor }
    override func mouseDown(with event: NSEvent) { film.backgroundColor = NSColor(white: 0, alpha: 0.12).cgColor }
    override func mouseUp(with event: NSEvent) {
        film.backgroundColor = NSColor(white: 1, alpha: 0.12).cgColor
        if bounds.contains(convert(event.locationInWindow, from: nil)) { onClick?() }
    }
    override func resetCursorRects() { addCursorRect(bounds, cursor: .pointingHand) }
}

/// 文字だけのボタン (ライセンス・あとで・閉じる)
final class LinkButton: NSButton {
    var onClick: (() -> Void)?
    init(_ title: String, size: CGFloat = 11, color: NSColor = Theme.ink) {
        super.init(frame: .zero)
        isBordered = false
        attributedTitle = NSAttributedString(string: title, attributes: [.font: Theme.font(size), .foregroundColor: color])
        target = self
        action = #selector(fire)
        sizeToFit()
    }
    required init?(coder: NSCoder) { fatalError() }
    @objc private func fire() { onClick?() }
    override func resetCursorRects() { addCursorRect(bounds, cursor: .pointingHand) }
}

/// ロゴの輪 (グラデの太い輪)
final class RingView: NSView {
    init(frame: NSRect, thickness: CGFloat) {
        super.init(frame: frame)
        wantsLayer = true
        let g = Theme.gradientLayer()
        g.frame = bounds
        let mask = CAShapeLayer()
        let inset = thickness / 2
        mask.path = CGPath(ellipseIn: bounds.insetBy(dx: inset, dy: inset), transform: nil)
        mask.lineWidth = thickness
        mask.fillColor = nil
        mask.strokeColor = NSColor.black.cgColor
        g.mask = mask
        layer?.addSublayer(g)
    }
    required init?(coder: NSCoder) { fatalError() }
}

/// 回る輪 (インストール中)
final class SpinnerView: NSView {
    init(size: CGFloat) {
        super.init(frame: NSRect(x: 0, y: 0, width: size, height: size))
        wantsLayer = true
        let g = Theme.gradientLayer()
        g.frame = bounds
        let mask = CAShapeLayer()
        let t = size * 21 / 123
        mask.path = CGPath(ellipseIn: bounds.insetBy(dx: t / 2, dy: t / 2), transform: nil)
        mask.lineWidth = t
        mask.fillColor = nil
        mask.strokeColor = NSColor.black.cgColor
        mask.lineCap = .round
        mask.strokeEnd = 0.72
        g.mask = mask
        layer?.addSublayer(g)
        let spin = CABasicAnimation(keyPath: "transform.rotation.z")
        spin.fromValue = 0
        spin.toValue = -2 * Double.pi
        spin.duration = 1.1
        spin.repeatCount = .infinity
        g.anchorPoint = CGPoint(x: 0.5, y: 0.5)
        g.position = CGPoint(x: size / 2, y: size / 2)
        g.add(spin, forKey: "spin")
    }
    required init?(coder: NSCoder) { fatalError() }
}

// MARK: - 窓

final class SetupWindow: NSWindow {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
}

final class SetupController: NSObject, NSWindowDelegate {
    static let W: CGFloat = 440, H: CGFloat = 340
    let window: SetupWindow
    let card = FlippedView(frame: NSRect(x: 0, y: 0, width: W, height: H))
    let start = FlippedView(frame: NSRect(x: 0, y: 0, width: W, height: H))
    let run = FlippedView(frame: NSRect(x: 0, y: 0, width: W, height: H))
    let done = FlippedView(frame: NSRect(x: 0, y: 0, width: W, height: H))
    let license = FlippedView(frame: NSRect(x: 0, y: 0, width: W, height: H))
    let startNote = Theme.label("", size: 11.5, color: Theme.error)
    let runNote = Theme.label("準備しています…", size: 11)
    let bar = CALayer()
    let doneNote = Theme.label("", size: 11.5)
    let doneButton = PillButton("はじめる")
    var busy = false
    var progressTimer: Timer?
    var logPath = ""
    var needsAddInSettings = false

    let res = Bundle.main.resourceURL!
    var version: String { Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "" }
    var pkgURL: URL? {
        (try? FileManager.default.contentsOfDirectory(at: res, includingPropertiesForKeys: nil))?
            .first { $0.pathExtension == "pkg" }
    }

    override init() {
        // 影の分の余白を取った透明な窓に、角丸のカードを置く
        let pad: CGFloat = 24
        window = SetupWindow(contentRect: NSRect(x: 0, y: 0, width: Self.W + pad * 2, height: Self.H + pad * 2),
                             styleMask: [.borderless], backing: .buffered, defer: false)
        super.init()
        window.isOpaque = false
        window.backgroundColor = .clear
        window.hasShadow = true
        window.isMovableByWindowBackground = true
        window.title = "Exner IME \(version) セットアップ"
        window.delegate = self
        window.appearance = NSAppearance(named: .aqua)   // Windows 版と同じ明るい地に固定

        let holder = NSView(frame: window.contentView!.bounds)
        window.contentView = holder
        card.frame = NSRect(x: pad, y: pad, width: Self.W, height: Self.H)
        card.wantsLayer = true
        card.layer?.backgroundColor = Theme.ground.cgColor
        card.layer?.cornerRadius = 12
        card.layer?.borderWidth = 1
        card.layer?.borderColor = NSColor(white: 0, alpha: 0.11).cgColor
        card.layer?.masksToBounds = true
        holder.addSubview(card)

        buildStart()
        buildRun()
        buildDone()
        buildLicense()
        for p in [start, run, done, license] { card.addSubview(p) }

        // 閉じる (右上の ×)
        let close = LinkButton("✕", size: 12, color: Theme.faint)
        close.frame = NSRect(x: Self.W - 34, y: 10, width: 22, height: 22)
        close.onClick = { [weak self] in self?.tryClose() }
        card.addSubview(close)

        show(start)
        window.center()
    }

    // はじめ: 輪・「Exner 日本語入力」・ボタン・ライセンスと版。座標は Windows 版と同じ (440×340 の中の位置)
    func buildStart() {
        start.addSubview(RingView(frame: NSRect(x: 158, y: 44, width: 124, height: 124), thickness: 124 * 21 / 123))
        if let logo = NSImage(contentsOf: res.appendingPathComponent("logo.png")),
           let cg = logo.cgImage(forProposedRect: nil, context: nil, hints: nil) {
            // Logo.png (3 倍の絵) から「Exner」と「日本語入力」を切り出す (Windows 版と同じ箱)
            let exH: CGFloat = 29, exW = exH * 234 / 67
            let jaH: CGFloat = 21.8, jaW = jaH * 362 / 73, jaDrop = jaH * 5 / 73
            if let ex = cg.cropping(to: CGRect(x: 155, y: 42, width: 234, height: 67)) {
                // 「Exner」はロゴのグラデで塗る: 切り出した字を型にしてグラデを抜く
                let v = NSView(frame: NSRect(x: 220 - 6 - exW, y: 209 - exH + exH / 67, width: exW, height: exH))
                v.wantsLayer = true
                let g = Theme.gradientLayer()
                g.frame = v.bounds
                let m = CALayer()
                m.frame = v.bounds
                m.contents = ex
                m.contentsGravity = .resize
                g.mask = m
                v.layer?.addSublayer(g)
                start.addSubview(v)
            }
            if let ja = cg.cropping(to: CGRect(x: 406, y: 40, width: 362, height: 73)) {
                let iv = NSImageView(frame: NSRect(x: 220 + 6, y: 209 - jaH + jaDrop, width: jaW, height: jaH))
                iv.image = NSImage(cgImage: ja, size: NSSize(width: jaW, height: jaH))
                iv.imageScaling = .scaleAxesIndependently
                start.addSubview(iv)
            }
        }
        let install = PillButton("インストール", width: 222, height: 42, fontSize: 14.5)
        install.frame.origin = NSPoint(x: 109, y: 231)
        install.onClick = { [weak self] in self?.install() }
        start.addSubview(install)

        let lic = LinkButton("ライセンス")
        lic.onClick = { [weak self] in self?.license.isHidden = false }
        let ver = Theme.label("v\(version)", size: 11)
        ver.sizeToFit()
        let total = lic.frame.width + 10 + ver.frame.width
        lic.frame.origin = NSPoint(x: (Self.W - total) / 2, y: 282)
        ver.frame.origin = NSPoint(x: lic.frame.maxX + 10, y: 282 + (lic.frame.height - ver.frame.height) / 2)
        start.addSubview(lic)
        start.addSubview(ver)

        startNote.frame = NSRect(x: 24, y: 306, width: Self.W - 48, height: 30)
        startNote.isHidden = true
        start.addSubview(startNote)
    }

    // インストール中: 回る輪と進み具合
    func buildRun() {
        let spin = SpinnerView(size: 64)
        spin.frame.origin = NSPoint(x: (Self.W - 64) / 2, y: 96)
        run.addSubview(spin)
        let title = Theme.label("インストール中", size: 15, bold: true)
        title.frame = NSRect(x: 0, y: 178, width: Self.W, height: 22)
        run.addSubview(title)
        let track = NSView(frame: NSRect(x: 110, y: 214, width: 220, height: 4))
        track.wantsLayer = true
        track.layer?.backgroundColor = Theme.track.cgColor
        track.layer?.cornerRadius = 2
        track.layer?.masksToBounds = true
        let g = Theme.gradientLayer()
        g.frame = track.bounds
        bar.frame = CGRect(x: 0, y: 0, width: 0, height: 4)
        bar.backgroundColor = NSColor.black.cgColor
        g.mask = bar
        track.layer?.addSublayer(g)
        run.addSubview(track)
        runNote.frame = NSRect(x: 0, y: 228, width: Self.W, height: 18)
        run.addSubview(runNote)
    }

    // 準備ができました
    func buildDone() {
        done.addSubview(RingView(frame: NSRect(x: (Self.W - 72) / 2, y: 64, width: 72, height: 72), thickness: 72 * 21 / 123))
        let title = Theme.label("準備ができました", size: 18, bold: true)
        title.frame = NSRect(x: 0, y: 156, width: Self.W, height: 26)
        done.addSubview(title)
        doneNote.frame = NSRect(x: 30, y: 190, width: Self.W - 60, height: 40)
        done.addSubview(doneNote)
        doneButton.frame.origin = NSPoint(x: (Self.W - 200) / 2, y: 246)
        doneButton.onClick = { [weak self] in self?.finish() }
        done.addSubview(doneButton)
    }

    // ライセンスの全文 (はじめの画面の上に重ねる)
    func buildLicense() {
        license.wantsLayer = true
        license.layer?.backgroundColor = Theme.ground.cgColor
        let scroll = NSScrollView(frame: NSRect(x: 24, y: 40, width: Self.W - 48, height: Self.H - 40 - 64))
        scroll.hasVerticalScroller = true
        scroll.drawsBackground = false
        scroll.borderType = .noBorder
        let tv = NSTextView(frame: scroll.bounds)
        tv.isEditable = false
        tv.drawsBackground = false
        tv.font = NSFont.monospacedSystemFont(ofSize: 10.5, weight: .regular)
        tv.textColor = Theme.ink
        tv.string = (try? String(contentsOf: res.appendingPathComponent("LICENSE.txt"), encoding: .utf8)) ?? ""
        tv.autoresizingMask = [.width]
        scroll.documentView = tv
        license.addSubview(scroll)
        let close = PillButton("閉じる", width: 140, height: 34, fontSize: 13)
        close.frame.origin = NSPoint(x: (Self.W - 140) / 2, y: Self.H - 52)
        close.onClick = { [weak self] in self?.license.isHidden = true }
        license.addSubview(close)
        license.isHidden = true
    }

    func show(_ page: NSView) {
        for p in [start, run, done] { p.isHidden = (p !== page) }
        license.isHidden = true
    }

    func setNote(_ text: String) {
        startNote.stringValue = text
        startNote.isHidden = text.isEmpty
    }

    func setBar(_ f: Double) {
        CATransaction.begin()
        CATransaction.setAnimationDuration(0.25)
        bar.frame = CGRect(x: 0, y: 0, width: 220 * max(0, min(1, f)), height: 4)
        CATransaction.commit()
    }

    // MARK: インストール

    func install() {
        guard !busy else { return }
        guard let pkg = pkgURL else { setNote("インストーラーの中身 (.pkg) が見つかりません。"); return }
        busy = true
        setNote("")
        show(run)
        setBar(0.02)
        logPath = NSTemporaryDirectory() + "exner-install-\(UUID().uuidString).log"
        FileManager.default.createFile(atPath: logPath, contents: nil)
        // この画面から入れたときは、postinstall がキーボードの設定を勝手に開かないよう印を置く
        FileManager.default.createFile(atPath: "/tmp/exner-setup-running", contents: nil)
        let shell = "/usr/sbin/installer -pkg \(quote(pkg.path)) -target / -verboseR > \(quote(logPath)) 2>&1"
        let script = "do shell script \(appleQuote(shell)) with administrator privileges with prompt \"Exner IME をインストールします。\""
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
        p.arguments = ["-e", script]
        let err = Pipe()
        p.standardError = err
        p.terminationHandler = { [weak self] proc in
            let msg = String(data: err.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
            DispatchQueue.main.async { self?.installEnded(status: proc.terminationStatus, message: msg) }
        }
        progressTimer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { [weak self] _ in self?.pollProgress() }
        do { try p.run() } catch { installEnded(status: -1, message: error.localizedDescription) }
    }

    func pollProgress() {
        // installer -verboseR は「installer:%12.3」のような行で進み具合を出す
        guard let s = try? String(contentsOfFile: logPath, encoding: .utf8) else { return }
        var pct: Double?
        var phase: String?
        for line in s.split(separator: "\n") {
            if line.hasPrefix("installer:%"), let v = Double(line.dropFirst("installer:%".count)) { pct = v }
            if line.hasPrefix("installer:PHASE:") { phase = String(line.dropFirst("installer:PHASE:".count)) }
        }
        if let pct = pct { setBar(0.02 + 0.98 * pct / 100) }
        if phase != nil { runNote.stringValue = (pct ?? 0) < 90 ? "ファイルをコピーしています…" : "設定を構成しています…" }
    }

    func installEnded(status: Int32, message: String) {
        progressTimer?.invalidate()
        try? FileManager.default.removeItem(atPath: "/tmp/exner-setup-running")
        busy = false
        if status == 0 {
            setBar(1)
            try? FileManager.default.removeItem(atPath: logPath)
            registerAndCheck()
            show(done)
            return
        }
        show(start)
        if message.contains("-128") {   // パスワードの窓で「キャンセル」
            setNote("インストールには管理者の許可が必要です。もう一度「インストール」を押してください。")
        } else {
            setNote("インストールできませんでした。記録: \(logPath)")
        }
    }

    /// 入力ソースとして登録し、有効になったかを見る。macOS が有効にさせてくれないときは設定で足してもらう
    func registerAndCheck() {
        let app = URL(fileURLWithPath: "/Library/Input Methods/ExnerIME.app")
        TISRegisterInputSource(app as CFURL)
        var enabled = false
        if let list = TISCreateInputSourceList(nil, true)?.takeRetainedValue() as? [TISInputSource] {
            for src in list {
                guard let raw = TISGetInputSourceProperty(src, kTISPropertyInputSourceID) else { continue }
                let sid = Unmanaged<CFString>.fromOpaque(raw).takeUnretainedValue() as String
                guard sid.hasPrefix("jp.exner.inputmethod.ExnerIME") else { continue }
                TISEnableInputSource(src)
                if let e = TISGetInputSourceProperty(src, kTISPropertyInputSourceIsEnabled),
                   CFBooleanGetValue(Unmanaged<CFBoolean>.fromOpaque(e).takeUnretainedValue()) { enabled = true }
            }
        }
        needsAddInSettings = !enabled
        if needsAddInSettings {
            doneNote.stringValue = "最後に、キーボードの設定の「入力ソース」→「編集…」→「＋」→「日本語」から Exner IME を追加してください。"
            doneButton.title = "設定を開く"
        } else {
            doneNote.stringValue = "Control ＋ Space で入力方法を切り替えて、\nExner IME を選んでください。"
            doneButton.title = "はじめる"
        }
    }

    func finish() {
        if needsAddInSettings, let url = URL(string: "x-apple.systempreferences:com.apple.Keyboard-Settings.extension") {
            NSWorkspace.shared.open(url)
        }
        NSApp.terminate(nil)
    }

    func tryClose() {
        if busy { return }   // 入れている途中は閉じない
        NSApp.terminate(nil)
    }

    func quote(_ s: String) -> String { "'" + s.replacingOccurrences(of: "'", with: "'\\''") + "'" }
    func appleQuote(_ s: String) -> String { "\"" + s.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "\"", with: "\\\"") + "\"" }
}

// MARK: - 起動

final class AppDelegate: NSObject, NSApplicationDelegate {
    var controller: SetupController?
    func applicationDidFinishLaunching(_ notification: Notification) {
        controller = SetupController()
        controller?.window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
