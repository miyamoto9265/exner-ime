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
class FlippedView: NSView {
    override var isFlipped: Bool { true }
}

/// 丸いボタン (グラデの地に白い文字)。マウスが乗ると明るく・影が濃く、押している間は沈む (縮んで暗く)。Windows 版と同じ
final class PillButton: NSView {
    var onClick: (() -> Void)?
    private let body = CALayer()
    private let grad = Theme.gradientLayer()
    private let hi = CALayer(), lo = CALayer()
    private let text: NSTextField
    private var inside = false
    var title: String { get { text.stringValue } set { text.stringValue = newValue } }

    init(_ title: String, width: CGFloat = 200, height: CGFloat = 40, fontSize: CGFloat = 14) {
        text = Theme.label(title, size: fontSize, bold: true, color: .white)
        super.init(frame: NSRect(x: 0, y: 0, width: width, height: height))
        wantsLayer = true
        layer?.masksToBounds = false
        body.frame = bounds
        body.cornerRadius = height / 2
        body.masksToBounds = true
        grad.frame = bounds
        body.addSublayer(grad)
        hi.frame = bounds; hi.backgroundColor = NSColor.white.cgColor; hi.opacity = 0
        lo.frame = bounds; lo.backgroundColor = Theme.hex("#0B3B34").cgColor; lo.opacity = 0
        body.addSublayer(hi)
        body.addSublayer(lo)
        // 影 (色 #1E7864)。影を落とすのは外側の層、角丸で切るのは内側の層
        let shadow = CALayer()
        shadow.frame = bounds
        shadow.shadowPath = CGPath(roundedRect: bounds, cornerWidth: height / 2, cornerHeight: height / 2, transform: nil)
        shadow.shadowColor = Theme.hex("#1E7864").cgColor
        shadow.shadowOpacity = 0.28
        shadow.shadowRadius = 8
        shadow.shadowOffset = CGSize(width: 0, height: -5)
        layer?.addSublayer(shadow)
        layer?.addSublayer(body)
        self.shadowLayer = shadow
        let textH = ceil(text.intrinsicContentSize.height)   // 字の高さで上下の真ん中に置く
        text.frame = NSRect(x: 0, y: (height - textH) / 2, width: width, height: textH)
        addSubview(text)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect], owner: self))
    }
    private var shadowLayer: CALayer!

    required init?(coder: NSCoder) { fatalError() }

    private func to(scale: CGFloat, blur: CGFloat, depth: CGFloat, opacity: Float, hiOp: Float, loOp: Float) {
        CATransaction.begin()
        CATransaction.setAnimationDuration(0.11)
        let t = CATransform3DMakeScale(scale, scale, 1)
        for l in [body, shadowLayer!] {
            l.anchorPoint = CGPoint(x: 0.5, y: 0.5)
            l.position = CGPoint(x: bounds.midX, y: bounds.midY)
            l.transform = t
        }
        shadowLayer.shadowRadius = blur / 2
        shadowLayer.shadowOffset = CGSize(width: 0, height: -depth)
        shadowLayer.shadowOpacity = opacity
        hi.opacity = hiOp
        lo.opacity = loOp
        CATransaction.commit()
    }

    override func mouseEntered(with event: NSEvent) { inside = true; to(scale: 1, blur: 22, depth: 7, opacity: 0.40, hiOp: 0.14, loOp: 0) }
    override func mouseExited(with event: NSEvent) { inside = false; to(scale: 1, blur: 16, depth: 5, opacity: 0.28, hiOp: 0, loOp: 0) }
    override func mouseDown(with event: NSEvent) { to(scale: 0.97, blur: 8, depth: 2, opacity: 0.24, hiOp: 0, loOp: 0.16) }
    override func mouseUp(with event: NSEvent) {
        let hit = bounds.contains(convert(event.locationInWindow, from: nil))
        to(scale: 1, blur: hit ? 22 : 16, depth: hit ? 7 : 5, opacity: hit ? 0.40 : 0.28, hiOp: hit ? 0.14 : 0, loOp: 0)
        if hit { onClick?() }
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

/// ロード画面の動き (Windows 版の Loader と同じ): 同じ大きさの 3 つの円が 1 つの円の道を 120° ずつ回って
/// 席 (大・中・小) を入れ替える。前に置いたガラスの板の下では、円をぼかして透けて見せる。
final class LoaderView: FlippedView {
    static let W: CGFloat = 240, H: CGFloat = 200, T: CGFloat = 84   // 板の一辺
    static let K = T / 200                                             // ロゴの作図 (板 200) からの縮尺
    static let R = 88 * K, D = 150 * K, Spread = 0.13, Size = 0.3, Step = 1.8
    private var sharp: [CALayer] = [], blurred: [CALayer] = []
    private var timer: Timer?
    private var t0 = Date()

    init(tile: NSImage?) {
        super.init(frame: NSRect(x: 0, y: 0, width: Self.W, height: Self.H))
        wantsLayer = true
        layerUsesCoreImageFilters = true
        let cols = [Theme.stops[0], Theme.stops[8], Theme.stops[4]]
        let blurBox = CALayer()   // 板の形に切り抜いた、ぼかした円の層
        blurBox.frame = CGRect(x: Self.W / 2 - Self.T / 2, y: Self.H / 2 - Self.T / 2, width: Self.T, height: Self.T)
        blurBox.cornerRadius = Self.T * 0.23
        blurBox.masksToBounds = true
        for c in cols {
            let a = CALayer()
            a.backgroundColor = c.cgColor
            layer?.addSublayer(a)
            sharp.append(a)
            let b = CALayer()
            b.backgroundColor = c.cgColor
            if let f = CIFilter(name: "CIGaussianBlur") {
                f.setValue(12, forKey: kCIInputRadiusKey)
                b.filters = [f]
            }
            blurBox.addSublayer(b)
            blurred.append(b)
        }
        layer?.addSublayer(blurBox)
        // ガラスの板 (png は周りに 40px の余白つき、3 倍の解像度)
        if let tile = tile {
            let iv = CALayer()
            iv.contents = tile
            iv.contentsGravity = .resize
            iv.frame = CGRect(x: Self.W / 2 - Self.T / 2 - 40, y: Self.H / 2 - Self.T / 2 - 40, width: 164, height: 169)
            layer?.addSublayer(iv)
        }
        place(0)
    }

    required init?(coder: NSCoder) { fatalError() }

    func start() {
        guard timer == nil else { return }
        t0 = Date()
        let tm = Timer(timeInterval: 1.0 / 60, repeats: true) { [weak self] _ in
            guard let self = self else { return }
            let s = Date().timeIntervalSince(self.t0) / Self.Step
            let n = floor(s)
            self.place(n * 120 + 120 * Self.ease(s - n))
        }
        RunLoop.main.add(tm, forMode: .common)
        timer = tm
    }

    func stop() {
        timer?.invalidate()
        timer = nil
        place(0)
    }

    private func place(_ t: Double) {
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        let ox = Self.W / 2 - Self.T / 2, oy = Self.H / 2 - Self.T / 2
        for i in 0..<3 {
            let ang = rad(t + Double(i) * 120 - 135)
            let r = Double(Self.R) * (1 + Self.Spread * sin(rad(2 * t + Double(i) * 77)))
            let d = Double(Self.D) * (1 + Self.Size * cos(ang + rad(105)))
            let x = Double(Self.W) / 2 + cos(ang) * r - d / 2, y = Double(Self.H) / 2 + sin(ang) * r - d / 2
            let f = CGRect(x: x, y: y, width: d, height: d)
            sharp[i].frame = f
            sharp[i].cornerRadius = CGFloat(d / 2)
            blurred[i].frame = f.offsetBy(dx: -ox, dy: -oy)
            blurred[i].cornerRadius = CGFloat(d / 2)
        }
        CATransaction.commit()
    }

    private func rad(_ deg: Double) -> Double { deg * Double.pi / 180 }

    // cubic-bezier(.5,.15,.5,.85)
    static func ease(_ x: Double) -> Double {
        let x1 = 0.5, y1 = 0.15, x2 = 0.5, y2 = 0.85
        var lo = 0.0, hi = 1.0, u = x
        for _ in 0..<30 {
            u = (lo + hi) / 2
            let bx = 3 * (1 - u) * (1 - u) * u * x1 + 3 * (1 - u) * u * u * x2 + u * u * u
            if bx < x { lo = u } else { hi = u }
        }
        return 3 * (1 - u) * (1 - u) * u * y1 + 3 * (1 - u) * u * u * y2 + u * u * u
    }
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
    var previewing = false   // 画面の確認中はインストールしない
    var progressTimer: Timer?
    var logPath = ""
    var needsAddInSettings = false
    var wasInstalled = false   // 入れ直し (更新) かどうか。入れ直しでは再起動するまで入力メニューの一覧に戻らないことがある
    lazy var tileImage: NSImage? = NSImage(contentsOf: res.appendingPathComponent("tile.png"))
    lazy var loader = LoaderView(tile: tileImage)
    lazy var restLoader = LoaderView(tile: tileImage)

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

        startNote.frame = NSRect(x: 24, y: 302, width: Self.W - 48, height: 36)
        startNote.isHidden = true
        start.addSubview(startNote)
    }

    // インストール中: 回る輪と進み具合
    func buildRun() {
        loader.frame.origin = NSPoint(x: (Self.W - LoaderView.W) / 2, y: 46)
        run.addSubview(loader)
        let title = Theme.label("インストール中", size: 15, bold: true)
        title.frame = NSRect(x: 0, y: 226, width: Self.W, height: 22)
        run.addSubview(title)
        let track = NSView(frame: NSRect(x: 110, y: 262, width: 220, height: 4))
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
        runNote.frame = NSRect(x: 0, y: 276, width: Self.W, height: 18)
        run.addSubview(runNote)
    }

    // 準備ができました
    func buildDone() {
        // 止まったロード画面の絵を 0.8 倍で (Windows 版と同じ)
        // 枠を 0.8 倍にして、中身 (240×200 の座標) をそのまま縮めて描かせる
        restLoader.frame = NSRect(x: (Self.W - LoaderView.W * 0.8) / 2, y: 22, width: LoaderView.W * 0.8, height: LoaderView.H * 0.8)
        restLoader.bounds = NSRect(x: 0, y: 0, width: LoaderView.W, height: LoaderView.H)
        done.addSubview(restLoader)
        let title = Theme.label("準備ができました", size: 18, bold: true)
        title.frame = NSRect(x: 0, y: 168, width: Self.W, height: 26)
        done.addSubview(title)
        doneNote.frame = NSRect(x: 30, y: 200, width: Self.W - 60, height: 54)   // 3 行分
        done.addSubview(doneNote)
        doneButton.frame.origin = NSPoint(x: (Self.W - 200) / 2, y: 256)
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
        if page === run { loader.start() } else { loader.stop() }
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
        guard !busy, !previewing else { return }
        guard let pkg = pkgURL else { setNote(Self.noteNoPkg); return }
        wasInstalled = FileManager.default.fileExists(atPath: "/Library/Input Methods/ExnerIME.app")
        busy = true   // 2 回目の押下は上の guard で止まる (管理者の確認は 1 回だけ出る)
        setNote("")
        runNote.stringValue = "準備しています…"   // やり直したときに前の文が残らないように
        show(run)     // 押したらすぐ回る輪の画面にして、動いていることが分かるようにする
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
            setNote(Self.noteCancelled)
        } else {
            // 記録は、画面に書ける短い場所へ写す
            let keep = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/ExnerIME-install.log")
            try? FileManager.default.removeItem(at: keep)
            try? FileManager.default.copyItem(at: URL(fileURLWithPath: logPath), to: keep)
            setNote(Self.noteFailed)
        }
    }

    /// 入力ソースとして登録し、有効になったかを見る。macOS が有効にさせてくれないときは設定で足してもらう
    /// 有効かどうかは「有効な入力ソースの一覧」(TISCreateInputSourceList の includeAllInstalled = false) に入っているかで見る。
    /// kTISPropertyInputSourceIsEnabled は追加される前から true を返すことがある (macOS 27 で確認) ので使わない
    func registerAndCheck() {
        let app = URL(fileURLWithPath: "/Library/Input Methods/ExnerIME.app")
        TISRegisterInputSource(app as CFURL)
        let prefix = "jp.exner.inputmethod.ExnerIME"
        func ids(_ all: Bool) -> [(TISInputSource, String)] {
            guard let list = TISCreateInputSourceList(nil, all)?.takeRetainedValue() as? [TISInputSource] else { return [] }
            return list.compactMap { src in
                guard let raw = TISGetInputSourceProperty(src, kTISPropertyInputSourceID) else { return nil }
                let sid = Unmanaged<CFString>.fromOpaque(raw).takeUnretainedValue() as String
                return sid.hasPrefix(prefix) ? (src, sid) : nil
            }
        }
        for (src, _) in ids(true) { TISEnableInputSource(src) }
        let enabled = ids(false).contains { $0.1 == prefix + ".Japanese" }
        needsAddInSettings = !enabled
        if needsAddInSettings {
            setDoneNote(Self.doneAdd)
            doneButton.title = "設定を開く"
        } else if wasInstalled {
            setDoneNote(Self.doneUpdated)
            doneButton.title = "閉じる"
        } else {
            setDoneNote(Self.doneNew)
            doneButton.title = "はじめる"
        }
    }

    /// 終わりの画面の説明。行の高さは Windows 版と同じ 18
    func setDoneNote(_ text: String) {
        let ps = NSMutableParagraphStyle()
        ps.alignment = .center
        ps.minimumLineHeight = 18
        ps.maximumLineHeight = 18
        doneNote.attributedStringValue = NSAttributedString(string: text, attributes: [
            .font: doneNote.font ?? Theme.font(11.5), .foregroundColor: Theme.ink, .paragraphStyle: ps])
    }

    // 画面に出す文。欄に収まるかは --check-text で確かめる (build_setup.sh がビルドのたびに走らせる)
    static let noteNoPkg = "インストーラーの中身 (.pkg) が見つかりません。"
    static let noteCancelled = "管理者の許可が必要です。もう一度お試しください。"
    static let noteFailed = "インストールできませんでした。\n記録: ~/Library/Logs/ExnerIME-install.log"
    static let doneAdd = "設定の「入力ソース」→「編集…」→「＋」→「日本語」で、\nExner IME を追加してください。"
    static let doneUpdated = "Mac を再起動すると新しいバージョンに切り替わります。"
    static let doneNew = "入力メニューから Exner IME を選んでください。\n出ないときは、Mac を再起動してください。"

    /// 文が欄からはみ出して途切れないか。はみ出すものを返す
    func clippedTexts() -> [String] {
        func fits(_ t: NSTextField) -> Bool {
            let need = t.cell!.cellSize(forBounds: NSRect(x: 0, y: 0, width: t.frame.width, height: 10_000)).height
            return need <= t.frame.height + 0.5
        }
        var bad: [String] = []
        for s in [Self.noteNoPkg, Self.noteCancelled, Self.noteFailed] {
            setNote(s)
            if !fits(startNote) { bad.append(s) }
        }
        for s in [Self.doneAdd, Self.doneUpdated, Self.doneNew] {
            setDoneNote(s)
            if !fits(doneNote) { bad.append(s) }
        }
        return bad
    }

    /// 画面の確認用: --preview:updated・new・add・cancelled・failed・run で、インストールせずにその画面を出す
    func preview(_ page: String) {
        previewing = true
        switch page {
        case "run": show(run); setBar(0.5)
        case "cancelled": setNote(Self.noteCancelled)
        case "failed": setNote(Self.noteFailed)
        case "add": setDoneNote(Self.doneAdd); doneButton.title = "設定を開く"; show(done)
        case "new": setDoneNote(Self.doneNew); show(done)
        default: setDoneNote(Self.doneUpdated); doneButton.title = "閉じる"; show(done)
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
        if CommandLine.arguments.contains("--check-text") {
            let bad = controller?.clippedTexts() ?? []
            for s in bad { print("欄に収まらない文: \(s)") }
            exit(bad.isEmpty ? 0 : 1)
        }
        if let a = CommandLine.arguments.first(where: { $0.hasPrefix("--preview:") }) {
            controller?.preview(String(a.dropFirst("--preview:".count)))
        }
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
