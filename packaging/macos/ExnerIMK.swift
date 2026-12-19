// macOS (Apple Silicon) 用 Exner IME InputMethodKit フロントエンド。
// Xcode プロジェクト不要、swiftc 1 コマンドでビルドできる単一ファイル構成。
// Python 側の変換デーモン(exner.posix_ipc)と ~/Library/Application Support/ExnerIME/exner.sock で通信する。

import Cocoa
import InputMethodKit

// MARK: - UNIX ドメインソケット通信 & デーモン自動起動

final class EngineSocket {
    static let shared = EngineSocket()
    private let supportDir: String = {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        return "\(home)/Library/Application Support/ExnerIME"
    }()
    var socketPath: String { "\(supportDir)/exner.sock" }

    private func connectFD() -> Int32 {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        if fd < 0 { return -1 }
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

    private func ensureDaemon() {
        var fd = connectFD()
        if fd >= 0 {
            close(fd)
            return
        }
        let launcher = "\(supportDir)/libexec/exner-daemon"
        guard FileManager.default.isExecutableFile(atPath: launcher) else { return }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: launcher)
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        try? proc.run()
        for _ in 0..<25 {
            usleep(60_000)
            fd = connectFD()
            if fd >= 0 {
                close(fd)
                return
            }
        }
    }

    func request(clientID: String, line: String) -> String? {
        var fd = connectFD()
        if fd < 0 {
            ensureDaemon()
            fd = connectFD()
        }
        if fd < 0 { return nil }
        defer { close(fd) }

        let payload = "CLIENT\t\(clientID)\n\(line)\n"
        let ok = payload.withCString { ptr -> Bool in
            let total = strlen(ptr)
            var sent = 0
            while sent < total {
                let n = write(fd, ptr.advanced(by: sent), total - sent)
                if n <= 0 { return false }
                sent += n
            }
            return true
        }
        if !ok { return nil }

        var data = Data()
        var buf = [UInt8](repeating: 0, count: 4096)
        var newlines = 0
        while newlines < 2 {
            let n = read(fd, &buf, buf.count)
            if n <= 0 { break }
            for i in 0..<n {
                if buf[i] == 0x0A { newlines += 1 }
            }
            data.append(buf, count: n)
        }
        guard let text = String(data: data, encoding: .utf8) else { return nil }
        let lines = text.split(separator: "\n", omittingEmptySubsequences: false)
        return lines.count >= 2 ? String(lines[1]) : nil
    }
}

// MARK: - フォーカスを奪わない候補ウィンドウ (NSPanel)

struct ViewPayload: Decodable {
    let note: String
    let page: String?
    let segs: [[AnyDecodable]]
    let cands: [[AnyDecodable]]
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

final class CandidatePanel: NSPanel {
    static let shared = CandidatePanel()
    private let stack = NSStackView()

    private init() {
        super.init(
            contentRect: NSRect(x: 0, y: 0, width: 220, height: 120),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: true
        )
        isFloatingPanel = true
        level = .popUpMenu
        hasShadow = true
        backgroundColor = NSColor.windowBackgroundColor
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]

        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 2
        stack.edgeInsets = NSEdgeInsets(top: 6, left: 8, bottom: 6, right: 8)
        contentView = stack
    }

    func hidePanel() {
        orderOut(nil)
    }

    func render(jsonText: String, caretRect: NSRect) {
        guard let data = jsonText.data(using: .utf8),
              jsonText != "null",
              let view = try? JSONDecoder().decode(ViewPayload.self, from: data),
              !view.cands.isEmpty else {
            hidePanel()
            return
        }
        stack.arrangedSubviews.forEach { stack.removeArrangedSubview($0); $0.removeFromSuperview() }

        for item in view.cands {
            guard item.count >= 5 else { continue }
            let num = item[0].intValue ?? 0
            let cand = item[1].stringValue ?? ""
            let selected = item[2].boolValue ?? false
            let aiPick = item[3].boolValue ?? false
            let desc = item[4].stringValue ?? ""

            let row = NSTextField(labelWithString: "")
            row.font = NSFont.systemFont(ofSize: 13)
            var line = "\(num)  \(cand)"
            if aiPick { line += " •" }
            if !desc.isEmpty { line += "   \(desc)" }
            row.stringValue = line
            row.drawsBackground = true
            row.backgroundColor = selected ? NSColor.selectedContentBackgroundColor.withAlphaComponent(0.22) : .clear
            row.textColor = NSColor.labelColor
            stack.addArrangedSubview(row)
        }

        if let page = view.page, !page.isEmpty {
            let footer = NSTextField(labelWithString: view.note.isEmpty ? page : "\(view.note)   \(page)")
            footer.font = NSFont.systemFont(ofSize: 10)
            footer.textColor = NSColor.secondaryLabelColor
            stack.addArrangedSubview(footer)
        }

        stack.layoutSubtreeIfNeeded()
        let size = stack.fittingSize
        let w = max(size.width, 180)
        let h = max(size.height, 36)
        var x = caretRect.origin.x
        var y = caretRect.origin.y - h - 4
        if let screen = NSScreen.main?.visibleFrame {
            x = min(max(screen.minX, x), screen.maxX - w)
            if y < screen.minY {
                y = caretRect.maxY + 4
            }
        }
        setFrame(NSRect(x: x, y: y, width: w, height: h), display: true)
        orderFrontRegardless()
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
    private lazy var clientID: String = "mac:\(ObjectIdentifier(self).hashValue)"
    private var composing = false

    override func activateServer(_ sender: Any!) {
        super.activateServer(sender)
    }

    override func deactivateServer(_ sender: Any!) {
        _ = EngineSocket.shared.request(clientID: clientID, line: "FOCUS")
        composing = false
        CandidatePanel.shared.hidePanel()
        super.deactivateServer(sender)
    }

    override func commitComposition(_ sender: Any!) {
        _ = EngineSocket.shared.request(clientID: clientID, line: "ENDED")
        composing = false
        CandidatePanel.shared.hidePanel()
        super.commitComposition(sender)
    }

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
        case 49:
            if flags.contains(.control) { return (0xF3, 0, "") } // Ctrl+Space で切り替え
            return (0x20, mods, "")            // Space
        case 51:     return (0x08, mods, "")   // Delete (BackSpace)
        case 117:    return (0x2E, mods, "")   // Forward Delete
        case 53:     return (0x1B, mods, "")   // Escape
        case 123:    return (0x25, mods, "")   // Left
        case 124:    return (0x27, mods, "")   // Right
        case 125:    return (0x28, mods, "")   // Down
        case 126:    return (0x26, mods, "")   // Up
        case 97:     return (0x75, mods, "")   // F6
        case 98:     return (0x76, mods, "")   // F7
        case 101:    return (0x78, mods, "")   // F9
        case 102:    return (-102, 0, "")      // JIS 英数キー
        case 104:    return (-104, 0, "")      // JIS かなキー
        default: break
        }

        guard let chars = event.characters, let scalar = chars.unicodeScalars.first,
              scalar.value > 0x20 && scalar.value <= 0x7E else {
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

    override func handle(_ event: NSEvent!, client sender: Any!) -> Bool {
        guard let event = event, event.type == .keyDown,
              let client = sender as? IMKTextInput,
              let mapped = mapKey(event) else {
            return false
        }

        // JIS 英数(-102) / かな(-104) は現在のモードを確認して必要時のみトグルを送る
        if mapped.vk == -102 || mapped.vk == -104 {
            let wantOn = (mapped.vk == -104)
            let curOn = (EngineSocket.shared.request(clientID: clientID, line: "MODE") == "1")
            if curOn != wantOn {
                if let resp = EngineSocket.shared.request(clientID: clientID, line: "KEY\t243\t0\t\t") {
                    applyResponse(resp, client: client)
                }
            }
            return true
        }

        let doc = escapeTSV(surroundingContext(client))
        let cmd = "KEY\t\(mapped.vk)\t\(mapped.mods)\t\(doc)\t\(escapeTSV(mapped.ch))"
        guard let resp = EngineSocket.shared.request(clientID: clientID, line: cmd) else {
            return false
        }
        return applyResponse(resp, client: client)
    }

    @discardableResult
    private func applyResponse(_ resp: String, client: IMKTextInput) -> Bool {
        let parts = resp.split(separator: "\t", omittingEmptySubsequences: false).map(String.init)
        let eat = (parts.first == "1")
        let commit = parts.count > 1 ? unescapeTSV(parts[1]) : ""
        let disp = parts.count > 2 ? unescapeTSV(parts[2]) : ""

        if !commit.isEmpty {
            client.insertText(commit, replacementRange: NSRange(location: NSNotFound, length: NSNotFound))
        }
        if !disp.isEmpty {
            composing = true
            let attr = NSAttributedString(
                string: disp,
                attributes: [.underlineStyle: NSUnderlineStyle.single.rawValue]
            )
            client.setMarkedText(
                attr,
                selectionRange: NSRange(location: disp.utf16.count, length: 0),
                replacementRange: NSRange(location: NSNotFound, length: NSNotFound)
            )
            var rect = NSRect(x: 200, y: 200, width: 1, height: 18)
            _ = client.attributes(forCharacterIndex: 0, lineHeightRectangle: &rect)
            if let viewJSON = EngineSocket.shared.request(clientID: clientID, line: "VIEW") {
                CandidatePanel.shared.render(jsonText: viewJSON, caretRect: rect)
            }
            // Exner LM が非同期計算中の場合(waiting)、80ms 後に STATE を 1 回取りに行く
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.08) { [weak self] in
                guard let self = self, self.composing else { return }
                if let st = EngineSocket.shared.request(clientID: self.clientID, line: "STATE") {
                    let sp = st.split(separator: "\t", omittingEmptySubsequences: false).map(String.init)
                    let c2 = sp.count > 1 ? unescapeTSV(sp[1]) : ""
                    let d2 = sp.count > 2 ? unescapeTSV(sp[2]) : ""
                    if !c2.isEmpty || d2 != disp {
                        self.applyResponse(st, client: client)
                    } else if let vj = EngineSocket.shared.request(clientID: self.clientID, line: "VIEW") {
                        CandidatePanel.shared.render(jsonText: vj, caretRect: rect)
                    }
                }
            }
        } else {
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
}

// MARK: - エントリポイント

let app = NSApplication.shared
let bundleID = Bundle.main.bundleIdentifier ?? "jp.exner.inputmethod.ExnerIME"
let server = IMKServer(name: "ExnerIME_1_Connection", bundleIdentifier: bundleID)
withExtendedLifetime(server) {
    app.run()
}
