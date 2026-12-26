// Exner IME の入力方式本体 (TSF テキストサービス)。
//
// 各アプリに読み込まれ、キー入力を名前付きパイプで ExnerIME.exe (変換と AI を担当) に渡す。
// 返ってきた「確定する文字」と「入力中の文字」を、TSF の作法でアプリの文書に反映する。
// ExnerIME.exe とつながらないときは、キーをそのままアプリに渡す(英字が打てなくなることはない)。
#define INITGUID
#include "common.h"
#include <initguid.h>
#include <inputscope.h>
#include <string>
#include <vector>

HINSTANCE g_hInst = nullptr;
LONG g_refs = 0;

namespace {

const wchar_t *kMsgWndClass = L"ExnerTipMessageWindow";
const UINT WM_EXNER_REFRESH = WM_APP + 1;
const UINT WM_EXNER_MODE = WM_APP + 2;
const DWORD kCallTimeoutMs = 800;
const int kContextChars = 120;

// ------------------------------------------------------------------ 文字列

std::string ToUtf8(const std::wstring &s) {
    if (s.empty()) return {};
    int n = WideCharToMultiByte(CP_UTF8, 0, s.data(), (int)s.size(), nullptr, 0, nullptr, nullptr);
    std::string out(n, '\0');
    WideCharToMultiByte(CP_UTF8, 0, s.data(), (int)s.size(), out.data(), n, nullptr, nullptr);
    return out;
}

std::wstring FromUtf8(const std::string &s) {
    if (s.empty()) return {};
    int n = MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), nullptr, 0);
    std::wstring out(n, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), out.data(), n);
    return out;
}

// タブと改行を含めて送れるように \t \n \\ を書き換える
std::wstring Escape(const std::wstring &s) {
    std::wstring out;
    for (wchar_t c : s) {
        if (c == L'\\') out += L"\\\\";
        else if (c == L'\t') out += L"\\t";
        else if (c == L'\n') out += L"\\n";
        else if (c == L'\r') out += L"\\r";
        else out += c;
    }
    return out;
}

std::wstring Unescape(const std::wstring &s) {
    std::wstring out;
    for (size_t i = 0; i < s.size(); i++) {
        if (s[i] == L'\\' && i + 1 < s.size()) {
            wchar_t c = s[++i];
            out += c == L't' ? L'\t' : c == L'n' ? L'\n' : c == L'r' ? L'\r' : c;
        } else {
            out += s[i];
        }
    }
    return out;
}

std::vector<std::wstring> Split(const std::wstring &s) {
    std::vector<std::wstring> parts(1);
    for (wchar_t c : s) {
        if (c == L'\t') parts.emplace_back();
        else parts.back() += c;
    }
    return parts;
}

// ------------------------------------------------------------------ ExnerIME.exe とのやりとり

std::wstring PipeName() {
    DWORD session = 0;
    ProcessIdToSessionId(GetCurrentProcessId(), &session);
    return L"\\\\.\\pipe\\ExnerIME." + std::to_wstring(session);
}

// メッセージ単位の名前付きパイプ。待ちすぎてアプリを固めないよう、必ず時間切れを付ける
class Pipe {
public:
    ~Pipe() { Close(); }

    bool Connected() const { return h_ != INVALID_HANDLE_VALUE; }

    bool Connect() {
        Close();
        h_ = CreateFileW(PipeName().c_str(), GENERIC_READ | GENERIC_WRITE, 0, nullptr, OPEN_EXISTING,
                         FILE_FLAG_OVERLAPPED, nullptr);
        if (h_ == INVALID_HANDLE_VALUE) return false;
        DWORD mode = PIPE_READMODE_MESSAGE;
        SetNamedPipeHandleState(h_, &mode, nullptr, nullptr);
        ev_ = CreateEventW(nullptr, TRUE, FALSE, nullptr);
        return true;
    }

    void Close() {
        if (h_ != INVALID_HANDLE_VALUE) CloseHandle(h_);
        if (ev_) CloseHandle(ev_);
        h_ = INVALID_HANDLE_VALUE;
        ev_ = nullptr;
    }

    bool Send(const std::wstring &msg, DWORD timeout = kCallTimeoutMs) {
        std::string data = ToUtf8(msg);
        DWORD n = 0;
        return Io(false, data.data(), (DWORD)data.size(), &n, timeout, nullptr);
    }

    // stop が合図されたら読むのをやめて false を返す
    bool Receive(std::wstring &msg, DWORD timeout, HANDLE stop = nullptr) {
        std::string data;
        char buf[8192];
        for (;;) {
            DWORD n = 0;
            bool more = false;
            if (!Io(true, buf, sizeof(buf), &n, timeout, stop, &more)) return false;
            data.append(buf, n);
            if (!more) break;
        }
        msg = FromUtf8(data);
        return true;
    }

    bool Call(const std::wstring &req, std::wstring &resp) {
        if (!Connected()) return false;
        if (Send(req) && Receive(resp, kCallTimeoutMs)) return true;
        Close();  // 応答がない: 次の呼び出しでつなぎ直す
        return false;
    }

private:
    bool Io(bool read, void *buf, DWORD len, DWORD *done, DWORD timeout, HANDLE stop, bool *more = nullptr) {
        OVERLAPPED ov = {};
        ov.hEvent = ev_;
        ResetEvent(ev_);
        BOOL ok = read ? ReadFile(h_, buf, len, nullptr, &ov) : WriteFile(h_, buf, len, nullptr, &ov);
        DWORD err = ok ? ERROR_SUCCESS : GetLastError();
        if (!ok && err != ERROR_IO_PENDING && err != ERROR_MORE_DATA) {
            Close();
            return false;
        }
        if (!ok && err == ERROR_IO_PENDING) {
            HANDLE waits[2] = {ev_, stop};
            DWORD r = WaitForMultipleObjects(stop ? 2 : 1, waits, FALSE, timeout);
            if (r != WAIT_OBJECT_0) {
                CancelIoEx(h_, &ov);
                GetOverlappedResult(h_, &ov, done, TRUE);
                if (r == WAIT_TIMEOUT && stop) return false;  // 合図待ちの読み込みで時間切れ: 接続は生かす
                Close();
                return false;
            }
        }
        if (!GetOverlappedResult(h_, &ov, done, FALSE)) {
            if (GetLastError() == ERROR_MORE_DATA && more) {
                *more = true;
                return true;
            }
            Close();
            return false;
        }
        if (more) *more = false;
        return true;
    }

    HANDLE h_ = INVALID_HANDLE_VALUE;
    HANDLE ev_ = nullptr;
};

bool IsOwnProcess() {
    wchar_t path[MAX_PATH];
    GetModuleFileNameW(nullptr, path, MAX_PATH);
    const wchar_t *name = wcsrchr(path, L'\\');
    return name && _wcsicmp(name + 1, L"ExnerIME.exe") == 0;
}

bool IsAppContainer() {
    HANDLE token = nullptr;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return false;
    DWORD is = 0, len = 0;
    GetTokenInformation(token, TokenIsAppContainer, &is, sizeof(is), &len);
    CloseHandle(token);
    return is != 0;
}

// 管理者として動くアプリ(インストーラーなど)やサービスか。そこから起動すると ExnerIME.exe も同じ権限で動いてしまう
bool IsAboveMediumIntegrity() {
    HANDLE token = nullptr;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return true;
    BYTE buf[64];
    DWORD len = 0;
    bool above = true;
    if (GetTokenInformation(token, TokenIntegrityLevel, buf, sizeof(buf), &len)) {
        PSID sid = reinterpret_cast<TOKEN_MANDATORY_LABEL *>(buf)->Label.Sid;
        DWORD level = *GetSidSubAuthority(sid, *GetSidSubAuthorityCount(sid) - 1);
        above = level > SECURITY_MANDATORY_MEDIUM_RID;
    }
    CloseHandle(token);
    return above;
}

// ExnerIME.exe が動いていなければ起動する(インストール先はレジストリに書いてある)。
// 管理者のアプリからは起動しない(ログイン時の自動起動か、普通のアプリが起動したものを使う)
void LaunchBackend() {
    static DWORD last = 0;
    DWORD now = GetTickCount();
    if (last && now - last < 10000) return;
    last = now;
    if (IsAppContainer() || IsAboveMediumIntegrity()) return;
    if (GetSystemMetrics(SM_SHUTTINGDOWN)) return;  // ログオフ・シャットダウン中は起動しない
    wchar_t self[MAX_PATH];
    DWORD n = GetModuleFileNameW(nullptr, self, MAX_PATH);
    if (n >= 13 && _wcsicmp(self + n - 13, L"\\ExnerIME.exe") == 0) return;  // ExnerIME.exe 自身の窓からは起動しない
    // 同時に複数のアプリから起動しても、ExnerIME.exe 側の多重起動の防止(ミューテックス)で 1 つだけ残る
    wchar_t dir[MAX_PATH];
    DWORD size = sizeof(dir);
    if (RegGetValueW(HKEY_LOCAL_MACHINE, L"Software\\ExnerIME", L"InstallDir", RRF_RT_REG_SZ | RRF_SUBKEY_WOW6464KEY,
                     nullptr, dir, &size) != ERROR_SUCCESS)
        return;
    std::wstring exe = std::wstring(dir) + L"\\ExnerIME.exe";
    STARTUPINFOW si = {sizeof(si)};
    PROCESS_INFORMATION pi = {};
    std::wstring cmd = L"\"" + exe + L"\"";
    if (CreateProcessW(exe.c_str(), cmd.data(), nullptr, nullptr, FALSE, DETACHED_PROCESS, nullptr, dir, &si, &pi)) {
        CloseHandle(pi.hThread);
        CloseHandle(pi.hProcess);
    }
}

std::wstring ClientId() {
    return std::to_wstring(GetCurrentProcessId()) + L":" + std::to_wstring(GetCurrentThreadId());
}

// ------------------------------------------------------------------ 入力中の文字の見た目

enum AttrKind { kAttrInput = 0, kAttrConverted = 1, kAttrTarget = 2, kAttrCount = 3 };

class DisplayAttributeInfo : public ITfDisplayAttributeInfo {
public:
    explicit DisplayAttributeInfo(AttrKind kind = kAttrInput) : kind_(kind) { InterlockedIncrement(&g_refs); }
    virtual ~DisplayAttributeInfo() { InterlockedDecrement(&g_refs); }

    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) override {
        if (riid == IID_IUnknown || riid == IID_ITfDisplayAttributeInfo) {
            *ppv = static_cast<ITfDisplayAttributeInfo *>(this);
            AddRef();
            return S_OK;
        }
        *ppv = nullptr;
        return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&refs_); }
    STDMETHODIMP_(ULONG) Release() override {
        LONG r = InterlockedDecrement(&refs_);
        if (!r) delete this;
        return r;
    }
    STDMETHODIMP GetGUID(GUID *pguid) override {
        if (!pguid) return E_INVALIDARG;
        *pguid = kind_ == kAttrTarget ? GUID_ExnerAttrTarget
               : kind_ == kAttrConverted ? GUID_ExnerAttrConverted
               : GUID_ExnerAttrInput;
        return S_OK;
    }
    STDMETHODIMP GetDescription(BSTR *desc) override {
        if (!desc) return E_INVALIDARG;
        const wchar_t *s = kind_ == kAttrTarget ? L"Exner IME 注目文節"
                         : kind_ == kAttrConverted ? L"Exner IME 変換文節"
                         : L"Exner IME 入力中";
        *desc = SysAllocString(s);
        return *desc ? S_OK : E_OUTOFMEMORY;
    }
    STDMETHODIMP GetAttributeInfo(TF_DISPLAYATTRIBUTE *pda) override {
        if (!pda) return E_INVALIDARG;
        *pda = Attr(kind_);
        return S_OK;
    }
    STDMETHODIMP SetAttributeInfo(const TF_DISPLAYATTRIBUTE *) override { return E_NOTIMPL; }
    STDMETHODIMP Reset() override { return S_OK; }

    static TF_DISPLAYATTRIBUTE Attr(AttrKind kind) {
        TF_DISPLAYATTRIBUTE a = {};
        a.crText.type = TF_CT_NONE;
        a.crBk.type = TF_CT_NONE;
        a.crLine.type = TF_CT_NONE;
        if (kind == kAttrTarget) {
            a.lsStyle = TF_LS_SOLID;
            a.fBoldLine = TRUE;  // 注目文節は太い実線(文節区切りが一目で分かる)
            a.bAttr = TF_ATTR_TARGET_CONVERTED;
        } else if (kind == kAttrConverted) {
            a.lsStyle = TF_LS_SOLID;
            a.fBoldLine = FALSE;  // 非注目文節は細い実線
            a.bAttr = TF_ATTR_CONVERTED;
        } else {
            a.lsStyle = TF_LS_DOT;  // 未変換の入力中は点線
            a.fBoldLine = FALSE;
            a.bAttr = TF_ATTR_INPUT;
        }
        return a;
    }

private:
    LONG refs_ = 1;
    AttrKind kind_;
};

class EnumDisplayAttributeInfo : public IEnumTfDisplayAttributeInfo {
public:
    EnumDisplayAttributeInfo() { InterlockedIncrement(&g_refs); }
    virtual ~EnumDisplayAttributeInfo() { InterlockedDecrement(&g_refs); }

    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) override {
        if (riid == IID_IUnknown || riid == IID_IEnumTfDisplayAttributeInfo) {
            *ppv = static_cast<IEnumTfDisplayAttributeInfo *>(this);
            AddRef();
            return S_OK;
        }
        *ppv = nullptr;
        return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&refs_); }
    STDMETHODIMP_(ULONG) Release() override {
        LONG r = InterlockedDecrement(&refs_);
        if (!r) delete this;
        return r;
    }
    STDMETHODIMP Clone(IEnumTfDisplayAttributeInfo **ppEnum) override {
        auto *e = new EnumDisplayAttributeInfo();
        e->pos_ = pos_;
        *ppEnum = e;
        return S_OK;
    }
    STDMETHODIMP Next(ULONG count, ITfDisplayAttributeInfo **info, ULONG *fetched) override {
        ULONG n = 0;
        while (n < count && pos_ < (ULONG)kAttrCount) {
            info[n++] = new DisplayAttributeInfo((AttrKind)pos_++);
        }
        if (fetched) *fetched = n;
        return n == count ? S_OK : S_FALSE;
    }
    STDMETHODIMP Reset() override {
        pos_ = 0;
        return S_OK;
    }
    STDMETHODIMP Skip(ULONG count) override {
        ULONG avail = pos_ < (ULONG)kAttrCount ? (ULONG)kAttrCount - pos_ : 0;
        ULONG step = count < avail ? count : avail;
        pos_ += step;
        return step == count ? S_OK : S_FALSE;
    }

private:
    LONG refs_ = 1;
    ULONG pos_ = 0;
};

// ------------------------------------------------------------------ テキストサービス

// ------------------------------------------------------------------ 言語バーの「入力モード」の項目
// Windows 8 以降のタスクバーの入力インジケーターと入力方式の一覧(Win+Space)は、この項目のアイコンを使う。
// 無いと言語の略号(「日本」)が出る。アイコンは tip.rc の 2 番(あ、日本語)と 3 番(A、英字)。左クリックで切り替え、右クリックでメニューを出す。

// {2C77A81E-41CC-4178-A3A7-5F8A987568E6}
const GUID GUID_LBI_INPUTMODE_ = {0x2c77a81e, 0x41cc, 0x4178, {0xa3, 0xa7, 0x5f, 0x8a, 0x98, 0x75, 0x68, 0xe6}};

#ifndef TF_LBI_ICON
#define TF_LBI_ICON 0x00000001
#define TF_LBI_TOOLTIP 0x00000004
#endif

// llvm-mingw の ctfutb.h には言語バーのボタンの宣言が無いので、Windows SDK と同じ並びで書く
#ifndef TF_LBI_STYLE_BTN_BUTTON
#define TF_LBI_STYLE_SHOWNINTRAY 0x00000002
#define TF_LBI_STYLE_BTN_BUTTON 0x00010000
typedef enum { TF_LBI_CLK_RIGHT = 1, TF_LBI_CLK_LEFT = 2 } TfLBIClick;
struct ITfMenu : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE AddMenuItem(UINT uId, DWORD dwFlags, HBITMAP hbmp, HBITMAP hbmpMask,
                                                  const WCHAR *pch, ULONG cch, ITfMenu **ppMenu) = 0;
};
// {28C7F1D0-DE25-11D2-AFDD-00105A2799B5}
static const IID IID_ITfLangBarItemButton_ = {0x28c7f1d0, 0xde25, 0x11d2, {0xaf, 0xdd, 0x00, 0x10, 0x5a, 0x27, 0x99, 0xb5}};
#define IID_ITfLangBarItemButton IID_ITfLangBarItemButton_
struct ITfLangBarItemButton : public ITfLangBarItem {
    virtual HRESULT STDMETHODCALLTYPE OnClick(TfLBIClick click, POINT pt, const RECT *prcArea) = 0;
    virtual HRESULT STDMETHODCALLTYPE InitMenu(ITfMenu *pMenu) = 0;
    virtual HRESULT STDMETHODCALLTYPE OnMenuSelect(UINT wID) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetIcon(HICON *phIcon) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetText(BSTR *pbstrText) = 0;
};
#endif

class InputModeItem : public ITfLangBarItemButton, public ITfSource {
public:
    explicit InputModeItem(class TextService *ts) : ts_(ts) { InterlockedIncrement(&g_refs); }
    // 日本語入力のオン/オフが変わった: 表示を あ/A に描き直してもらう
    void SetOn(bool on) {
        if (on == on_) return;
        on_ = on;
        if (sink_) sink_->OnUpdate(TF_LBI_ICON | TF_LBI_TOOLTIP);
    }
    virtual ~InputModeItem() {
        if (sink_) sink_->Release();
        InterlockedDecrement(&g_refs);
    }
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) override {
        if (riid == IID_IUnknown || riid == IID_ITfLangBarItem || riid == IID_ITfLangBarItemButton)
            *ppv = static_cast<ITfLangBarItemButton *>(this);
        else if (riid == IID_ITfSource)
            *ppv = static_cast<ITfSource *>(this);
        else {
            *ppv = nullptr;
            return E_NOINTERFACE;
        }
        AddRef();
        return S_OK;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&refs_); }
    STDMETHODIMP_(ULONG) Release() override {
        LONG r = InterlockedDecrement(&refs_);
        if (!r) delete this;
        return r;
    }
    // ITfLangBarItem
    STDMETHODIMP GetInfo(TF_LANGBARITEMINFO *info) override {
        if (!info) return E_INVALIDARG;
        info->clsidService = CLSID_Exner;
        info->guidItem = GUID_LBI_INPUTMODE_;
        info->dwStyle = TF_LBI_STYLE_BTN_BUTTON | TF_LBI_STYLE_SHOWNINTRAY;
        info->ulSort = 0;
        lstrcpynW(info->szDescription, L"Exner IME", TF_LBI_DESC_MAXLEN);
        return S_OK;
    }
    STDMETHODIMP GetStatus(DWORD *status) override {
        if (!status) return E_INVALIDARG;
        *status = 0;
        return S_OK;
    }
    STDMETHODIMP Show(BOOL) override { return S_OK; }
    STDMETHODIMP GetTooltipString(BSTR *tip) override {
        if (!tip) return E_INVALIDARG;
        *tip = SysAllocString(on_ ? L"Exner IME — 日本語（右クリックで設定・辞書）"
                                  : L"Exner IME — 英字（右クリックで設定・辞書）");
        return *tip ? S_OK : E_OUTOFMEMORY;
    }
    // ITfLangBarItemButton
    STDMETHODIMP OnClick(TfLBIClick click, POINT pt, const RECT *) override;
    STDMETHODIMP InitMenu(ITfMenu *pMenu) override {
        if (!pMenu) return E_INVALIDARG;
        auto add = [&](UINT id, const wchar_t *label) {
            pMenu->AddMenuItem(id, 0, nullptr, nullptr, label, (ULONG)wcslen(label), nullptr);
        };
        add(1, L"設定…");
        add(2, L"ユーザー辞書（単語登録）…");
        add(3, L"AI で変換（オン/オフ）");
        add(4, L"ライブ変換（オン/オフ）");
        add(5, L"シークレットモード（オン/オフ）");
        return S_OK;
    }
    STDMETHODIMP OnMenuSelect(UINT wID) override;
    STDMETHODIMP GetIcon(HICON *icon) override {
        if (!icon) return E_INVALIDARG;
        int cx = GetSystemMetrics(SM_CXSMICON), cy = GetSystemMetrics(SM_CYSMICON);
        *icon = (HICON)LoadImageW(g_hInst, MAKEINTRESOURCEW(on_ ? 2 : 3), IMAGE_ICON, cx, cy, LR_DEFAULTCOLOR);
        return *icon ? S_OK : E_FAIL;
    }
    STDMETHODIMP GetText(BSTR *text) override {
        if (!text) return E_INVALIDARG;
        *text = SysAllocString(L"Exner IME");
        return *text ? S_OK : E_OUTOFMEMORY;
    }
    // ITfSource
    STDMETHODIMP AdviseSink(REFIID riid, IUnknown *punk, DWORD *cookie) override {
        if (riid != IID_ITfLangBarItemSink) return CONNECT_E_CANNOTCONNECT;
        if (sink_) return CONNECT_E_ADVISELIMIT;
        if (!punk || !cookie) return E_INVALIDARG;
        if (FAILED(punk->QueryInterface(IID_ITfLangBarItemSink, (void **)&sink_))) return E_NOINTERFACE;
        *cookie = kCookie;
        return S_OK;
    }
    STDMETHODIMP UnadviseSink(DWORD cookie) override {
        if (cookie != kCookie || !sink_) return CONNECT_E_NOCONNECTION;
        sink_->Release();
        sink_ = nullptr;
        return S_OK;
    }

private:
    static const DWORD kCookie = 0x45786e72;
    LONG refs_ = 1;
    ITfLangBarItemSink *sink_ = nullptr;
    class TextService *ts_;
    bool on_ = false;
};

class TextService;

// 文書に手を加えるのは TSF が渡す edit cookie の中でしかできないので、操作ごとに小さなクラスにする
class EditSession : public ITfEditSession {
public:
    explicit EditSession(TextService *ts, ITfContext *ctx);
    virtual ~EditSession();
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) override {
        if (riid == IID_IUnknown || riid == IID_ITfEditSession) {
            *ppv = static_cast<ITfEditSession *>(this);
            AddRef();
            return S_OK;
        }
        *ppv = nullptr;
        return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&refs_); }
    STDMETHODIMP_(ULONG) Release() override {
        LONG r = InterlockedDecrement(&refs_);
        if (!r) delete this;
        return r;
    }

protected:
    TextService *ts_;
    ITfContext *ctx_;

private:
    LONG refs_ = 1;
};

struct PreservedKeySpec {
    GUID guid;
    TF_PRESERVEDKEY pk;
    int exnerMods;
    const wchar_t *desc;
};

// Windows の WM_SYSKEYDOWN 等で OS/メニューに吸われてしまう切り替えキーを TSF に保持登録する。
// OnPreservedKey の中で ExnerIME.exe に TEST を聞き、設定で無効なら *eaten = FALSE でアプリへそのまま通す。
const PreservedKeySpec kPreservedKeys[] = {
    // Alt + ` (US 配列の IME 切り替え: Alt + VK_OEM_3)
    {{0x9b6e0d11, 0x3f24, 0x4b77, {0x92, 0x51, 0x4e, 0x71, 0x80, 0x15, 0x00, 0x01}}, {0xC0, TF_MOD_ALT}, 4, L"Exner IME 切り替え (Alt+`)"},
    // Alt + 半角/全角 (JIS 配列: Alt + VK_KANJI)
    {{0x9b6e0d11, 0x3f24, 0x4b77, {0x92, 0x51, 0x4e, 0x71, 0x80, 0x15, 0x00, 0x02}}, {0x19, TF_MOD_ALT}, 4, L"Exner IME 切り替え (Alt+半角/全角)"},
    // 半角/全角 (0x19, 0xF3, 0xF4)
    {{0x9b6e0d11, 0x3f24, 0x4b77, {0x92, 0x51, 0x4e, 0x71, 0x80, 0x15, 0x00, 0x03}}, {0x19, 0}, 0, L"Exner IME 切り替え (半角/全角)"},
    {{0x9b6e0d11, 0x3f24, 0x4b77, {0x92, 0x51, 0x4e, 0x71, 0x80, 0x15, 0x00, 0x04}}, {0xF3, 0}, 0, L"Exner IME 切り替え (半角/全角)"},
    {{0x9b6e0d11, 0x3f24, 0x4b77, {0x92, 0x51, 0x4e, 0x71, 0x80, 0x15, 0x00, 0x05}}, {0xF4, 0}, 0, L"Exner IME 切り替え (半角/全角)"},
    // Ctrl + Space (設定が off または JIS 自動のときは *eaten = FALSE でアプリへそのまま渡す)
    {{0x9b6e0d11, 0x3f24, 0x4b77, {0x92, 0x51, 0x4e, 0x71, 0x80, 0x15, 0x00, 0x06}}, {0x20, TF_MOD_CONTROL}, 2, L"Exner IME 切り替え (Ctrl+Space)"},
    // Shift + CapsLock / 英数 (設定で有効にしたときだけ反応)
    {{0x9b6e0d11, 0x3f24, 0x4b77, {0x92, 0x51, 0x4e, 0x71, 0x80, 0x15, 0x00, 0x07}}, {0x14, TF_MOD_SHIFT}, 1, L"Exner IME 切り替え (Shift+CapsLock)"},
    {{0x9b6e0d11, 0x3f24, 0x4b77, {0x92, 0x51, 0x4e, 0x71, 0x80, 0x15, 0x00, 0x08}}, {0xF0, 0}, 0, L"Exner IME 切り替え (英数)"},
};

// コードポイント単位のオフセットを UTF-16 (wchar_t) のインデックスに変換する(サロゲートペアの絵文字を割らない)
size_t Utf16Offset(const std::wstring &s, int cpOffset) {
    if (cpOffset <= 0) return 0;
    size_t i = 0;
    int cp = 0;
    while (i < s.size() && cp < cpOffset) {
        if (s[i] >= 0xD800 && s[i] <= 0xDBFF && i + 1 < s.size() && s[i + 1] >= 0xDC00 && s[i + 1] <= 0xDFFF)
            i += 2;
        else
            i += 1;
        cp++;
    }
    return i;
}

int ParseInt(const std::wstring &s, int defVal = 0) {
    if (s.empty()) return defVal;
    wchar_t *end = nullptr;
    long v = wcstol(s.c_str(), &end, 10);
    return end && end != s.c_str() ? (int)v : defVal;
}

class TextService : public ITfTextInputProcessorEx_,
                    public ITfThreadMgrEventSink,
                    public ITfKeyEventSink,
                    public ITfCompositionSink,
                    public ITfCompartmentEventSink,
                    public ITfDisplayAttributeProvider_,
                    public ITfFunctionProvider,
                    public ITfFnReconversion_ {
public:
    TextService() { InterlockedIncrement(&g_refs); }
    virtual ~TextService() { InterlockedDecrement(&g_refs); }

    // IUnknown
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) override {
        if (riid == IID_IUnknown || riid == IID_ITfTextInputProcessor || riid == IID_ITfTextInputProcessorEx_)
            *ppv = static_cast<ITfTextInputProcessorEx_ *>(this);
        else if (riid == IID_ITfThreadMgrEventSink)
            *ppv = static_cast<ITfThreadMgrEventSink *>(this);
        else if (riid == IID_ITfKeyEventSink)
            *ppv = static_cast<ITfKeyEventSink *>(this);
        else if (riid == IID_ITfCompositionSink)
            *ppv = static_cast<ITfCompositionSink *>(this);
        else if (riid == IID_ITfCompartmentEventSink)
            *ppv = static_cast<ITfCompartmentEventSink *>(this);
        else if (riid == IID_ITfDisplayAttributeProvider_)
            *ppv = static_cast<ITfDisplayAttributeProvider_ *>(this);
        else if (riid == IID_ITfFunctionProvider)
            *ppv = static_cast<ITfFunctionProvider *>(this);
        else if (riid == IID_ITfFunction_ || riid == IID_ITfFnReconversion_)
            *ppv = static_cast<ITfFnReconversion_ *>(this);
        else {
            *ppv = nullptr;
            return E_NOINTERFACE;
        }
        AddRef();
        return S_OK;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&refs_); }
    STDMETHODIMP_(ULONG) Release() override {
        LONG r = InterlockedDecrement(&refs_);
        if (!r) delete this;
        return r;
    }

    // ITfTextInputProcessor(Ex)
    STDMETHODIMP Activate(ITfThreadMgr *tm, TfClientId cid) override { return ActivateEx(tm, cid, 0); }

    STDMETHODIMP ActivateEx(ITfThreadMgr *tm, TfClientId cid, DWORD) override {
        tm_ = tm;
        tm_->AddRef();
        cid_ = cid;
        disabled_ = IsOwnProcess();
        clientId_ = ClientId();

        ITfSource *source = nullptr;
        if (SUCCEEDED(tm_->QueryInterface(IID_ITfSource, (void **)&source))) {
            source->AdviseSink(IID_ITfThreadMgrEventSink, static_cast<ITfThreadMgrEventSink *>(this), &tmCookie_);
            source->Release();
        }
        ITfKeystrokeMgr *keys = nullptr;
        if (SUCCEEDED(tm_->QueryInterface(IID_ITfKeystrokeMgr, (void **)&keys))) {
            keys->AdviseKeyEventSink(cid_, static_cast<ITfKeyEventSink *>(this), TRUE);
            if (!disabled_) {
                for (const auto &sp : kPreservedKeys)
                    keys->PreserveKey(cid_, sp.guid, &sp.pk, sp.desc, (ULONG)wcslen(sp.desc));
                preserved_ = true;
            }
            keys->Release();
        }
        ITfSourceSingle *single = nullptr;
        if (!disabled_ && SUCCEEDED(tm_->QueryInterface(IID_ITfSourceSingle, (void **)&single))) {
            if (SUCCEEDED(single->AdviseSingleSink(cid_, IID_ITfFunctionProvider,
                                                   static_cast<ITfFunctionProvider *>(this))))
                funcAdvised_ = true;
            single->Release();
        }
        ITfCategoryMgr *cat = nullptr;
        if (SUCCEEDED(CoCreateInstance(CLSID_TF_CategoryMgr, nullptr, CLSCTX_INPROC_SERVER, IID_ITfCategoryMgr,
                                       (void **)&cat))) {
            cat->RegisterGUID(GUID_ExnerAttrInput, &attrAtom_);
            cat->RegisterGUID(GUID_ExnerAttrConverted, &attrConvAtom_);
            cat->RegisterGUID(GUID_ExnerAttrTarget, &attrTargetAtom_);
            cat->Release();
        }
        ITfLangBarItemMgr *lbm = nullptr;
        if (SUCCEEDED(tm_->QueryInterface(IID_ITfLangBarItemMgr, (void **)&lbm))) {
            modeItem_ = new InputModeItem(this);
            if (FAILED(lbm->AddItem(modeItem_))) {
                modeItem_->Release();
                modeItem_ = nullptr;
            }
            lbm->Release();
        }
        CreateMessageWindow();
        if (!disabled_) {
            EnsureConnected();  // つながらなければ中で ExnerIME.exe を起動する
            SyncMode();
            AdviseOpenClose(true);
            stopEvents_ = CreateEventW(nullptr, TRUE, FALSE, nullptr);
            AddRef();
            eventsThread_ = CreateThread(nullptr, 0, EventsThread, this, 0, nullptr);
        }
        return S_OK;
    }

    STDMETHODIMP Deactivate() override {
        AdviseOpenClose(false);
        if (stopEvents_) SetEvent(stopEvents_);
        if (eventsThread_) {
            WaitForSingleObject(eventsThread_, 2000);
            CloseHandle(eventsThread_);
            eventsThread_ = nullptr;
        }
        if (stopEvents_) {
            CloseHandle(stopEvents_);
            stopEvents_ = nullptr;
        }
        if (comp_) {  // 入力中だった文字はそのまま残す
            comp_->Release();
            comp_ = nullptr;
            Notify(L"ENDED");
        }
        if (compCtx_) {
            compCtx_->Release();
            compCtx_ = nullptr;
        }
        if (funcAdvised_ && tm_) {
            ITfSourceSingle *single = nullptr;
            if (SUCCEEDED(tm_->QueryInterface(IID_ITfSourceSingle, (void **)&single))) {
                single->UnadviseSingleSink(cid_, IID_ITfFunctionProvider);
                single->Release();
            }
            funcAdvised_ = false;
        }
        ITfKeystrokeMgr *keys = nullptr;
        if (tm_ && SUCCEEDED(tm_->QueryInterface(IID_ITfKeystrokeMgr, (void **)&keys))) {
            if (preserved_) {
                for (const auto &sp : kPreservedKeys) keys->UnpreserveKey(sp.guid, &sp.pk);
                preserved_ = false;
            }
            keys->UnadviseKeyEventSink(cid_);
            keys->Release();
        }
        ITfSource *source = nullptr;
        if (tm_ && tmCookie_ != TF_INVALID_COOKIE && SUCCEEDED(tm_->QueryInterface(IID_ITfSource, (void **)&source))) {
            source->UnadviseSink(tmCookie_);
            source->Release();
            tmCookie_ = TF_INVALID_COOKIE;
        }
        if (modeItem_) {
            ITfLangBarItemMgr *lbm = nullptr;
            if (tm_ && SUCCEEDED(tm_->QueryInterface(IID_ITfLangBarItemMgr, (void **)&lbm))) {
                lbm->RemoveItem(modeItem_);
                lbm->Release();
            }
            modeItem_->Release();
            modeItem_ = nullptr;
        }
        if (msgWnd_) {
            DestroyWindow(msgWnd_);
            msgWnd_ = nullptr;
        }
        pipe_.Close();
        if (tm_) {
            tm_->Release();
            tm_ = nullptr;
        }
        return S_OK;
    }

    // ITfThreadMgrEventSink
    STDMETHODIMP OnInitDocumentMgr(ITfDocumentMgr *) override { return S_OK; }
    STDMETHODIMP OnUninitDocumentMgr(ITfDocumentMgr *) override { return S_OK; }
    STDMETHODIMP OnSetFocus(ITfDocumentMgr *, ITfDocumentMgr *) override {
        if (!disabled_) Notify(L"FOCUS");  // 別の入力欄に移った: 文脈を捨てる
        return S_OK;
    }
    STDMETHODIMP OnPushContext(ITfContext *) override { return S_OK; }
    STDMETHODIMP OnPopContext(ITfContext *) override { return S_OK; }

    // ITfKeyEventSink
    STDMETHODIMP OnSetFocus(BOOL) override { return S_OK; }

    STDMETHODIMP OnTestKeyDown(ITfContext *ctx, WPARAM wp, LPARAM lp, BOOL *eaten) override {
        *eaten = FALSE;
        if (disabled_ || PassThrough(ctx) || !EnsureConnected()) return S_OK;
        unsigned vk = NormalizeVk(wp, lp);
        int mods = KeyMods();
        if (!comp_ && vk == VK_CONVERT && (mods & (2 | 4 | 8)) == 0 && HasSelection(ctx)) {
            *eaten = TRUE;
            return S_OK;
        }
        std::wstring resp;
        if (pipe_.Call(L"TEST\t" + KeyArgsWithMods(vk, mods), resp)) *eaten = resp == L"1";
        return S_OK;
    }

    STDMETHODIMP OnKeyDown(ITfContext *ctx, WPARAM wp, LPARAM lp, BOOL *eaten) override;

    STDMETHODIMP OnTestKeyUp(ITfContext *, WPARAM, LPARAM, BOOL *eaten) override {
        *eaten = FALSE;
        return S_OK;
    }
    STDMETHODIMP OnKeyUp(ITfContext *, WPARAM wp, LPARAM lp, BOOL *eaten) override {
        *eaten = FALSE;
        if (!disabled_ && (wp == VK_MENU || wp == VK_LMENU || wp == VK_RMENU) && pipe_.Connected()) {
            unsigned vk = NormalizeVk(wp, lp);
            Notify(L"MOD_UP\t" + std::to_wstring(vk));
        }
        return S_OK;
    }
    STDMETHODIMP OnPreservedKey(ITfContext *ctx, REFGUID rguid, BOOL *eaten) override;

    // ITfCompositionSink: アプリ側が入力中の文字を確定させた(クリックで別の場所に移ったなど)
    STDMETHODIMP OnCompositionTerminated(TfEditCookie, ITfComposition *comp) override {
        if (comp_ == comp) {
            comp_->Release();
            comp_ = nullptr;
            if (compCtx_) {
                compCtx_->Release();
                compCtx_ = nullptr;
            }
            Notify(L"ENDED");
        }
        return S_OK;
    }

    // ITfCompartmentEventSink: タスクバーの「あ/A」を押されたなど、外から日本語入力のオン/オフが変わった
    STDMETHODIMP OnChange(REFGUID guid) override {
        if (guid != GUID_COMPARTMENT_KEYBOARD_OPENCLOSE_ || syncing_ || disabled_) return S_OK;
        bool open = GetOpenClose();
        if (open == modeOn_) return S_OK;
        modeOn_ = open;
        if (EnsureConnected()) {
            std::wstring resp;
            pipe_.Call(std::wstring(L"SETMODE\t") + (open ? L"1" : L"0"), resp);
        }
        SetConversion(open);
        if (modeItem_) modeItem_->SetOn(open);
        return S_OK;
    }

    // ITfDisplayAttributeProvider
    STDMETHODIMP EnumDisplayAttributeInfo(IEnumTfDisplayAttributeInfo **ppEnum) override {
        *ppEnum = new ::EnumDisplayAttributeInfo();
        return S_OK;
    }
    STDMETHODIMP GetDisplayAttributeInfo(REFGUID guid, ITfDisplayAttributeInfo **info) override {
        if (!info) return E_INVALIDARG;
        if (guid == GUID_ExnerAttrInput) {
            *info = new DisplayAttributeInfo(kAttrInput);
            return S_OK;
        }
        if (guid == GUID_ExnerAttrConverted) {
            *info = new DisplayAttributeInfo(kAttrConverted);
            return S_OK;
        }
        if (guid == GUID_ExnerAttrTarget) {
            *info = new DisplayAttributeInfo(kAttrTarget);
            return S_OK;
        }
        *info = nullptr;
        return E_INVALIDARG;
    }

    // ITfFunctionProvider & ITfFnReconversion (右クリックメニューやアプリの「再変換」要求に対応)
    STDMETHODIMP GetType(GUID *guid) override {
        if (!guid) return E_INVALIDARG;
        static const GUID kGuidNull = {};
        *guid = kGuidNull;
        return S_OK;
    }
    STDMETHODIMP GetDescription(BSTR *desc) override {
        if (!desc) return E_INVALIDARG;
        *desc = SysAllocString(L"Exner IME Function Provider");
        return *desc ? S_OK : E_OUTOFMEMORY;
    }
    STDMETHODIMP GetFunction(REFGUID rguid, REFIID riid, IUnknown **func) override {
        if (!func) return E_INVALIDARG;
        *func = nullptr;
        static const GUID kGuidNull = {};
        if (rguid != kGuidNull && rguid != CLSID_Exner) return E_NOINTERFACE;
        if (riid == IID_ITfFnReconversion_ || riid == IID_ITfFunction_ || riid == IID_IUnknown) {
            *func = static_cast<ITfFnReconversion_ *>(this);
            AddRef();
            return S_OK;
        }
        return E_NOINTERFACE;
    }
    STDMETHODIMP GetDisplayName(BSTR *name) override {
        if (!name) return E_INVALIDARG;
        *name = SysAllocString(L"再変換");
        return *name ? S_OK : E_OUTOFMEMORY;
    }
    STDMETHODIMP QueryRange(ITfRange *range, ITfRange **newRange, BOOL *convertable) override;
    STDMETHODIMP GetReconversion(ITfRange *, ITfCandidateList_ **candList) override {
        if (candList) *candList = nullptr;
        return E_NOTIMPL;
    }
    STDMETHODIMP Reconvert(ITfRange *range) override;

    // ---- edit session から使う
    bool IsPasswordField(TfEditCookie ec, ITfContext *ctx);
    void Apply(TfEditCookie ec, ITfContext *ctx, const std::wstring &commit, const std::wstring &text, bool hasText,
               int caretCp = -1, int deleteBackCp = 0, ITfRange *replaceRange = nullptr, int focusLenCp = 0);
    std::wstring ReadContext(TfEditCookie ec, ITfContext *ctx);
    void ReadSelectionAndContext(TfEditCookie ec, ITfContext *ctx, ITfRange *target, std::wstring &selOut,
                                 std::wstring &beforeOut);
    void Refresh();
    void SyncMode();
    void ToggleMode();
    void OpenTrayMenu(POINT pt);
    void OnLangBarMenu(UINT id);

private:
    bool HasSelection(ITfContext *ctx);
    bool ProcessKey(ITfContext *ctx, unsigned vk, int mods);
    // キーを ExnerIME.exe に送らず、そのままアプリに渡す欄か
    bool PassThrough(ITfContext *ctx);
    static bool ContextFlag(ITfContext *ctx, REFGUID guid) {
        ITfCompartmentMgr *mgr = nullptr;
        if (FAILED(ctx->QueryInterface(IID_ITfCompartmentMgr, (void **)&mgr))) return false;
        bool on = false;
        ITfCompartment *c = nullptr;
        if (SUCCEEDED(mgr->GetCompartment(guid, &c))) {
            VARIANT v;
            VariantInit(&v);
            if (c->GetValue(&v) == S_OK && v.vt == VT_I4) on = v.lVal != 0;
            VariantClear(&v);
            c->Release();
        }
        mgr->Release();
        return on;
    }
    ITfCompartment *Compartment(REFGUID guid) {
        ITfCompartmentMgr *mgr = nullptr;
        ITfCompartment *c = nullptr;
        if (tm_ && SUCCEEDED(tm_->QueryInterface(IID_ITfCompartmentMgr, (void **)&mgr))) {
            mgr->GetCompartment(guid, &c);
            mgr->Release();
        }
        return c;
    }
    void SetCompartment(REFGUID guid, LONG value) {
        ITfCompartment *c = Compartment(guid);
        if (!c) return;
        VARIANT v;
        VariantInit(&v);
        v.vt = VT_I4;
        v.lVal = value;
        c->SetValue(cid_, &v);
        c->Release();
    }
    bool GetOpenClose() {
        ITfCompartment *c = Compartment(GUID_COMPARTMENT_KEYBOARD_OPENCLOSE_);
        if (!c) return modeOn_;
        VARIANT v;
        VariantInit(&v);
        bool open = modeOn_;
        if (c->GetValue(&v) == S_OK && v.vt == VT_I4) open = v.lVal != 0;
        c->Release();
        return open;
    }
    void SetConversion(bool on) {
        // かな入力ではなくローマ字・全角・ひらがな(TF_CONVERSIONMODE_NATIVE | FULLSHAPE | ROMAN)
        SetCompartment(GUID_COMPARTMENT_KEYBOARD_INPUTMODE_CONVERSION_, on ? 0x0019 : 0x0000);
    }
    void AdviseOpenClose(bool on) {
        if (on == (ocCookie_ != TF_INVALID_COOKIE)) return;
        ITfCompartment *c = Compartment(GUID_COMPARTMENT_KEYBOARD_OPENCLOSE_);
        if (!c) return;
        ITfSource *src = nullptr;
        if (SUCCEEDED(c->QueryInterface(IID_ITfSource, (void **)&src))) {
            if (on)
                src->AdviseSink(IID_ITfCompartmentEventSink, static_cast<ITfCompartmentEventSink *>(this), &ocCookie_);
            else
                src->UnadviseSink(ocCookie_);
            if (!on) ocCookie_ = TF_INVALID_COOKIE;
            src->Release();
        }
        c->Release();
    }

    static DWORD WINAPI EventsThread(void *param);
    static LRESULT CALLBACK MsgWndProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp);

    void CreateMessageWindow() {
        static bool registered = false;
        if (!registered) {
            WNDCLASSW wc = {};
            wc.lpfnWndProc = MsgWndProc;
            wc.hInstance = g_hInst;
            wc.lpszClassName = kMsgWndClass;
            registered = RegisterClassW(&wc) != 0 || GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
        }
        msgWnd_ = CreateWindowExW(0, kMsgWndClass, L"", 0, 0, 0, 0, 0, HWND_MESSAGE, nullptr, g_hInst, nullptr);
        if (msgWnd_) SetWindowLongPtrW(msgWnd_, GWLP_USERDATA, (LONG_PTR)this);
    }

    bool EnsureConnected() {
        if (pipe_.Connected()) return true;
        DWORD now = GetTickCount();
        if (lastConnect_ && now - lastConnect_ < 1000) return false;  // 起動していないときに毎キー試さない
        lastConnect_ = now;
        if (!pipe_.Connect()) {
            LaunchBackend();  // 途中で止まった(インストールで入れ替えたなど)ときも、打てば起動し直す。10 秒に 1 回まで
            return false;
        }
        std::wstring resp;
        return pipe_.Call(L"HELLO\t" + clientId_, resp);
    }

    void Notify(const std::wstring &msg) {
        std::wstring resp;
        if (pipe_.Connected()) pipe_.Call(msg, resp);
    }

    static unsigned NormalizeVk(WPARAM wp, LPARAM lp) {
        if (wp == VK_MENU) return (lp & (1L << 24)) ? VK_RMENU : VK_LMENU;
        return (unsigned)wp;
    }

    static int KeyMods() {
        return (GetKeyState(VK_SHIFT) < 0 ? 1 : 0) | (GetKeyState(VK_CONTROL) < 0 ? 2 : 0) |
               (GetKeyState(VK_MENU) < 0 ? 4 : 0) |
               ((GetKeyState(VK_LWIN) < 0 || GetKeyState(VK_RWIN) < 0) ? 8 : 0) |
               ((GetKeyState(VK_CAPITAL) & 1) ? 16 : 0);
    }

    static std::wstring KeyArgsWithMods(unsigned vk, int mods) {
        return std::to_wstring(vk) + L"\t" + std::to_wstring(mods);
    }

    LONG refs_ = 1;
    ITfThreadMgr *tm_ = nullptr;
    TfClientId cid_ = TF_CLIENTID_NULL;
    DWORD tmCookie_ = TF_INVALID_COOKIE;
    TfGuidAtom attrAtom_ = TF_INVALID_GUIDATOM;
    TfGuidAtom attrConvAtom_ = TF_INVALID_GUIDATOM;
    TfGuidAtom attrTargetAtom_ = TF_INVALID_GUIDATOM;
    ITfComposition *comp_ = nullptr;
    ITfContext *compCtx_ = nullptr;
    Pipe pipe_;
    DWORD lastConnect_ = 0;
    HWND msgWnd_ = nullptr;
    HANDLE eventsThread_ = nullptr, stopEvents_ = nullptr;
    bool disabled_ = false;
    bool preserved_ = false;
    bool funcAdvised_ = false;
    InputModeItem *modeItem_ = nullptr;
    DWORD ocCookie_ = TF_INVALID_COOKIE;
    bool modeOn_ = false, syncing_ = false;
    std::wstring clientId_;
};

EditSession::EditSession(TextService *ts, ITfContext *ctx) : ts_(ts), ctx_(ctx) {
    ts_->AddRef();
    ctx_->AddRef();
}

EditSession::~EditSession() {
    ctx_->Release();
    ts_->Release();
}

class ReadContextSession : public EditSession {
public:
    using EditSession::EditSession;
    STDMETHODIMP DoEditSession(TfEditCookie ec) override {
        text = ts_->ReadContext(ec, ctx_);
        return S_OK;
    }
    std::wstring text;
};

class ReadSelectionSession : public EditSession {
public:
    ReadSelectionSession(TextService *ts, ITfContext *ctx, ITfRange *target = nullptr)
        : EditSession(ts, ctx), target_(target) {
        if (target_) target_->AddRef();
    }
    ~ReadSelectionSession() override {
        if (target_) target_->Release();
    }
    STDMETHODIMP DoEditSession(TfEditCookie ec) override {
        ts_->ReadSelectionAndContext(ec, ctx_, target_, selected, before);
        return S_OK;
    }
    std::wstring selected, before;

private:
    ITfRange *target_;
};

class ApplySession : public EditSession {
public:
    ApplySession(TextService *ts, ITfContext *ctx, std::wstring commit, std::wstring text, bool hasText,
                 int caretCp = -1, int deleteBackCp = 0, ITfRange *replaceRange = nullptr, int focusLenCp = 0)
        : EditSession(ts, ctx),
          commit_(std::move(commit)),
          text_(std::move(text)),
          hasText_(hasText),
          caretCp_(caretCp),
          deleteBackCp_(deleteBackCp),
          replaceRange_(replaceRange),
          focusLenCp_(focusLenCp) {
        if (replaceRange_) replaceRange_->AddRef();
    }
    ~ApplySession() override {
        if (replaceRange_) replaceRange_->Release();
    }
    STDMETHODIMP DoEditSession(TfEditCookie ec) override {
        ts_->Apply(ec, ctx_, commit_, text_, hasText_, caretCp_, deleteBackCp_, replaceRange_, focusLenCp_);
        return S_OK;
    }

private:
    std::wstring commit_, text_;
    bool hasText_;
    int caretCp_;
    int deleteBackCp_;
    ITfRange *replaceRange_;
    int focusLenCp_;
};

class PasswordCheckSession : public EditSession {
public:
    using EditSession::EditSession;
    STDMETHODIMP DoEditSession(TfEditCookie ec) override {
        password = ts_->IsPasswordField(ec, ctx_);
        return S_OK;
    }
    bool password = false;
};

// パスワード欄や、アプリが入力方式を止めた欄(昔ながらの Win32 のパスワード欄など)では何もしない。
// 打った文字を ExnerIME.exe に送らないので、変換も学習も記録もされない。
// 入力中の文字があるときは、確定や取り消しのキーを受けるために調べない。
bool TextService::PassThrough(ITfContext *ctx) {
    if (!ctx) return true;
    if (comp_) return false;
    if (ContextFlag(ctx, GUID_COMPARTMENT_KEYBOARD_DISABLED) || ContextFlag(ctx, GUID_COMPARTMENT_EMPTYCONTEXT))
        return true;
    auto *s = new PasswordCheckSession(this, ctx);
    HRESULT hr = E_FAIL;
    bool password = SUCCEEDED(ctx->RequestEditSession(cid_, s, TF_ES_SYNC | TF_ES_READ, &hr)) && SUCCEEDED(hr) &&
                    s->password;
    s->Release();
    return password;
}

// 欄の InputScope (アプリが知らせる欄の種類) に IS_PASSWORD があるか
bool TextService::IsPasswordField(TfEditCookie ec, ITfContext *ctx) {
    ITfReadOnlyProperty *prop = nullptr;
    if (FAILED(ctx->GetAppProperty(GUID_PROP_INPUTSCOPE, &prop)) || !prop) return false;
    bool password = false;
    TF_SELECTION sel = {};
    ULONG fetched = 0;
    if (SUCCEEDED(ctx->GetSelection(ec, TF_DEFAULT_SELECTION, 1, &sel, &fetched)) && fetched) {
        VARIANT v;
        VariantInit(&v);
        if (SUCCEEDED(prop->GetValue(ec, sel.range, &v)) && v.vt == VT_UNKNOWN && v.punkVal) {
            ITfInputScope *scope = nullptr;
            if (SUCCEEDED(v.punkVal->QueryInterface(IID_ITfInputScope, (void **)&scope))) {
                InputScope *scopes = nullptr;
                UINT n = 0;
                if (SUCCEEDED(scope->GetInputScopes(&scopes, &n)) && scopes) {
                    for (UINT i = 0; i < n; i++)
                        if (scopes[i] == IS_PASSWORD) password = true;
                    CoTaskMemFree(scopes);
                }
                scope->Release();
            }
        }
        VariantClear(&v);
        sel.range->Release();
    }
    prop->Release();
    return password;
}

bool TextService::HasSelection(ITfContext *ctx) {
    if (!ctx) return false;
    auto *s = new ReadSelectionSession(this, ctx);
    HRESULT hr = E_FAIL;
    bool ok = SUCCEEDED(ctx->RequestEditSession(cid_, s, TF_ES_SYNC | TF_ES_READ, &hr)) && SUCCEEDED(hr) &&
              !s->selected.empty() && s->selected.size() <= 64;
    s->Release();
    return ok;
}

// KEY_EX 応答: "<0/1>\t<確定する文字>\t<入力中の文字>\t<カーソル位置>\t<直前削除文字数>\t<注目文節長>"
bool TextService::ProcessKey(ITfContext *ctx, unsigned vk, int mods) {
    if (disabled_ || PassThrough(ctx) || !EnsureConnected()) return false;
    if (!comp_ && vk == VK_CONVERT && (mods & (2 | 4 | 8)) == 0) {
        auto *rs = new ReadSelectionSession(this, ctx);
        HRESULT hr = S_OK;
        ctx->RequestEditSession(cid_, rs, TF_ES_SYNC | TF_ES_READ, &hr);
        std::wstring sel = rs->selected, before = rs->before;
        rs->Release();
        if (!sel.empty() && sel.size() <= 64) {
            std::wstring resp;
            if (pipe_.Call(L"RECONVERT\t" + Escape(sel) + L"\t" + Escape(before), resp)) {
                auto parts = Split(resp);
                if (parts.size() >= 3 && parts[0] == L"1" && !parts[2].empty()) {
                    int caret = parts.size() >= 4 ? ParseInt(parts[3], -1) : -1;
                    int focusLen = parts.size() >= 6 ? ParseInt(parts[5], 0) : 0;
                    auto *as = new ApplySession(this, ctx, Unescape(parts[1]), Unescape(parts[2]), true, caret, 0,
                                                nullptr, focusLen);
                    ctx->RequestEditSession(cid_, as, TF_ES_SYNC | TF_ES_READWRITE, &hr);
                    as->Release();
                    return true;
                }
            }
        }
    }
    // 未入力時の Ctrl+F7: 選択文字列があればそれを単語登録画面の「語」に引き渡す(IME オフ時は TEST=0 なので通さない)
    if (!comp_ && vk == VK_F7 && mods == 2) {
        std::wstring testResp;
        if (!pipe_.Call(L"TEST\t" + KeyArgsWithMods(vk, mods), testResp) || testResp != L"1") return false;
        auto *rs = new ReadSelectionSession(this, ctx);
        HRESULT hr = S_OK;
        ctx->RequestEditSession(cid_, rs, TF_ES_SYNC | TF_ES_READ, &hr);
        std::wstring sel = rs->selected;
        rs->Release();
        if (!sel.empty() && sel.size() <= 64) {
            std::wstring resp;
            pipe_.Call(L"OPEN_DICT\t" + Escape(sel), resp);
            return true;
        }
    }
    std::wstring before;
    if (!comp_) {  // 打ち始め: カーソルの前の文章を文脈として渡す
        auto *s = new ReadContextSession(this, ctx);
        HRESULT hr = S_OK;
        ctx->RequestEditSession(cid_, s, TF_ES_SYNC | TF_ES_READ, &hr);
        before = s->text;
        s->Release();
    }
    std::wstring resp;
    if (!pipe_.Call(L"KEY_EX\t" + KeyArgsWithMods(vk, mods) + L"\t" + Escape(before), resp)) return false;
    auto parts = Split(resp);
    if (parts.size() < 3 || parts[0] != L"1") return false;
    int caret = parts.size() >= 4 ? ParseInt(parts[3], -1) : -1;
    int delBack = parts.size() >= 5 ? ParseInt(parts[4], 0) : 0;
    int focusLen = parts.size() >= 6 ? ParseInt(parts[5], 0) : 0;
    auto *s = new ApplySession(this, ctx, Unescape(parts[1]), Unescape(parts[2]), !parts[2].empty(), caret, delBack,
                               nullptr, focusLen);
    HRESULT hr = S_OK;
    ctx->RequestEditSession(cid_, s, TF_ES_SYNC | TF_ES_READWRITE, &hr);
    s->Release();
    return true;
}

STDMETHODIMP TextService::OnKeyDown(ITfContext *ctx, WPARAM wp, LPARAM lp, BOOL *eaten) {
    *eaten = ProcessKey(ctx, NormalizeVk(wp, lp), KeyMods()) ? TRUE : FALSE;
    return S_OK;
}

STDMETHODIMP TextService::OnPreservedKey(ITfContext *ctx, REFGUID rguid, BOOL *eaten) {
    *eaten = FALSE;
    if (disabled_ || PassThrough(ctx) || !EnsureConnected()) return S_OK;
    for (const auto &sp : kPreservedKeys) {
        if (sp.guid == rguid) {
            int mods = (KeyMods() & 16) | sp.exnerMods;
            std::wstring resp;
            if (!pipe_.Call(L"TEST\t" + KeyArgsWithMods(sp.pk.uVKey, mods), resp) || resp != L"1") return S_OK;
            if (ProcessKey(ctx, sp.pk.uVKey, mods)) {
                *eaten = TRUE;
                SyncMode();  // タスクバーの「あ/A」を即座に同期する
            }
            return S_OK;
        }
    }
    return S_OK;
}

STDMETHODIMP TextService::QueryRange(ITfRange *range, ITfRange **newRange, BOOL *convertable) {
    if (!range || !convertable) return E_INVALIDARG;
    *convertable = FALSE;
    if (newRange) *newRange = nullptr;
    if (disabled_ || comp_) return S_OK;
    ITfContext *ctx = nullptr;
    if (FAILED(range->GetContext(&ctx)) || !ctx) return S_OK;
    auto *rs = new ReadSelectionSession(this, ctx, range);
    HRESULT hr = E_FAIL;
    if (SUCCEEDED(ctx->RequestEditSession(cid_, rs, TF_ES_SYNC | TF_ES_READ, &hr)) && SUCCEEDED(hr) &&
        !rs->selected.empty() && rs->selected.size() <= 64) {
        *convertable = TRUE;
        if (newRange) range->Clone(newRange);
    }
    rs->Release();
    ctx->Release();
    return S_OK;
}

STDMETHODIMP TextService::Reconvert(ITfRange *range) {
    if (!range || disabled_ || comp_ || !EnsureConnected()) return E_FAIL;
    ITfContext *ctx = nullptr;
    if (FAILED(range->GetContext(&ctx)) || !ctx) return E_FAIL;
    auto *rs = new ReadSelectionSession(this, ctx, range);
    HRESULT hr = E_FAIL;
    ctx->RequestEditSession(cid_, rs, TF_ES_SYNC | TF_ES_READ, &hr);
    std::wstring sel = rs->selected, before = rs->before;
    rs->Release();
    HRESULT ret = E_FAIL;
    if (!sel.empty() && sel.size() <= 64) {
        std::wstring resp;
        if (pipe_.Call(L"RECONVERT\t" + Escape(sel) + L"\t" + Escape(before), resp)) {
            auto parts = Split(resp);
            if (parts.size() >= 3 && parts[0] == L"1" && !parts[2].empty()) {
                int caret = parts.size() >= 4 ? ParseInt(parts[3], -1) : -1;
                int focusLen = parts.size() >= 6 ? ParseInt(parts[5], 0) : 0;
                auto *as = new ApplySession(this, ctx, Unescape(parts[1]), Unescape(parts[2]), true, caret, 0, range,
                                            focusLen);
                if (SUCCEEDED(ctx->RequestEditSession(cid_, as, TF_ES_SYNC | TF_ES_READWRITE, &hr))) ret = S_OK;
                as->Release();
            }
        }
    }
    ctx->Release();
    return ret;
}

std::wstring TextService::ReadContext(TfEditCookie ec, ITfContext *ctx) {
    TF_SELECTION sel = {};
    ULONG fetched = 0;
    if (FAILED(ctx->GetSelection(ec, TF_DEFAULT_SELECTION, 1, &sel, &fetched)) || !fetched) return {};
    std::wstring out;
    ITfRange *r = nullptr;
    if (SUCCEEDED(sel.range->Clone(&r))) {
        r->Collapse(ec, TF_ANCHOR_START);
        LONG shifted = 0;
        r->ShiftStart(ec, -kContextChars, &shifted, nullptr);
        wchar_t buf[kContextChars + 1];
        ULONG cch = 0;
        if (SUCCEEDED(r->GetText(ec, 0, buf, kContextChars, &cch))) out.assign(buf, cch);
        r->Release();
    }
    sel.range->Release();
    return out;
}

void TextService::ReadSelectionAndContext(TfEditCookie ec, ITfContext *ctx, ITfRange *target, std::wstring &selOut,
                                          std::wstring &beforeOut) {
    selOut.clear();
    beforeOut.clear();
    ITfRange *base = nullptr;
    if (target) {
        target->Clone(&base);
    } else {
        TF_SELECTION sel = {};
        ULONG fetched = 0;
        if (SUCCEEDED(ctx->GetSelection(ec, TF_DEFAULT_SELECTION, 1, &sel, &fetched)) && fetched) base = sel.range;
    }
    if (!base) return;
    BOOL empty = TRUE;
    if (SUCCEEDED(base->IsEmpty(ec, &empty)) && !empty) {
        wchar_t sbuf[129];
        ULONG scch = 0;
        if (SUCCEEDED(base->GetText(ec, 0, sbuf, 128, &scch))) selOut.assign(sbuf, scch);
    }
    ITfRange *r = nullptr;
    if (SUCCEEDED(base->Clone(&r))) {
        r->Collapse(ec, TF_ANCHOR_START);
        LONG shifted = 0;
        r->ShiftStart(ec, -kContextChars, &shifted, nullptr);
        wchar_t buf[kContextChars + 1];
        ULONG cch = 0;
        if (SUCCEEDED(r->GetText(ec, 0, buf, kContextChars, &cch))) beforeOut.assign(buf, cch);
        r->Release();
    }
    base->Release();
}

static void SetCaretAfter(TfEditCookie ec, ITfContext *ctx, ITfRange *range) {
    ITfRange *caret = nullptr;
    if (SUCCEEDED(range->Clone(&caret))) {
        caret->Collapse(ec, TF_ANCHOR_END);
        TF_SELECTION sel = {};
        sel.range = caret;
        sel.style.ase = TF_AE_NONE;
        sel.style.fInterimChar = FALSE;
        ctx->SetSelection(ec, 1, &sel);
        caret->Release();
    }
}

static void SetCaretInRange(TfEditCookie ec, ITfContext *ctx, ITfRange *range, const std::wstring &text, int caretCp) {
    size_t woff = caretCp >= 0 ? Utf16Offset(text, caretCp) : text.size();
    if (woff >= text.size()) {
        SetCaretAfter(ec, ctx, range);
        return;
    }
    ITfRange *caret = nullptr;
    if (SUCCEEDED(range->Clone(&caret))) {
        caret->Collapse(ec, TF_ANCHOR_START);
        LONG shifted = 0;
        if (woff > 0) caret->ShiftEnd(ec, (LONG)woff, &shifted, nullptr);
        caret->Collapse(ec, TF_ANCHOR_END);
        TF_SELECTION sel = {};
        sel.range = caret;
        sel.style.ase = TF_AE_NONE;
        sel.style.fInterimChar = FALSE;
        ctx->SetSelection(ec, 1, &sel);
        caret->Release();
    }
}

void TextService::Apply(TfEditCookie ec, ITfContext *ctx, const std::wstring &commit, const std::wstring &text,
                        bool hasText, int caretCp, int deleteBackCp, ITfRange *replaceRange, int focusLenCp) {
    ITfProperty *attr = nullptr;
    ctx->GetProperty(GUID_PROP_ATTRIBUTE, &attr);

    // 0. 直前の確定の取り消し (Ctrl+BackSpace): カーソル直前の確定済み文字を消してから変換状態を復元する
    if (deleteBackCp > 0 && !comp_) {
        TF_SELECTION sel = {};
        ULONG fetched = 0;
        if (SUCCEEDED(ctx->GetSelection(ec, TF_DEFAULT_SELECTION, 1, &sel, &fetched)) && fetched) {
            ITfRange *probe = nullptr;
            LONG wlen = (LONG)deleteBackCp;
            if (SUCCEEDED(sel.range->Clone(&probe))) {
                probe->Collapse(ec, TF_ANCHOR_START);
                LONG maxShift = (LONG)(deleteBackCp * 2);
                LONG shifted = 0;
                probe->ShiftStart(ec, -maxShift, &shifted, nullptr);
                std::wstring buf((size_t)(maxShift + 1), L'\0');
                ULONG cch = 0;
                if (SUCCEEDED(probe->GetText(ec, 0, buf.data(), (ULONG)maxShift, &cch)) && cch > 0) {
                    buf.resize(cch);
                    // 末尾から deleteBackCp コードポイント分の wchar_t 長を数える
                    size_t idx = buf.size();
                    int rem = deleteBackCp;
                    while (idx > 0 && rem > 0) {
                        if (idx >= 2 && buf[idx - 1] >= 0xDC00 && buf[idx - 1] <= 0xDFFF &&
                            buf[idx - 2] >= 0xD800 && buf[idx - 2] <= 0xDBFF)
                            idx -= 2;
                        else
                            idx -= 1;
                        rem--;
                    }
                    wlen = (LONG)(buf.size() - idx);
                }
                probe->Release();
            }
            ITfRange *delR = nullptr;
            if (wlen > 0 && SUCCEEDED(sel.range->Clone(&delR))) {
                delR->Collapse(ec, TF_ANCHOR_START);
                LONG shifted = 0;
                delR->ShiftStart(ec, -wlen, &shifted, nullptr);
                delR->SetText(ec, 0, L"", 0);
                SetCaretAfter(ec, ctx, delR);
                delR->Release();
            }
            sel.range->Release();
        }
    }

    // 1. 確定: 入力中の文字を確定する文字に置き換えて終える(入力中でなければ、その場に入れる)
    if (!commit.empty() || (!hasText && comp_)) {
        ITfRange *r = nullptr;
        if (comp_ && SUCCEEDED(comp_->GetRange(&r))) {
            r->SetText(ec, 0, commit.c_str(), (LONG)commit.size());
            if (attr) attr->Clear(ec, r);
            SetCaretAfter(ec, ctx, r);
            r->Release();
            comp_->EndComposition(ec);
            comp_->Release();
            comp_ = nullptr;
            if (compCtx_) {
                compCtx_->Release();
                compCtx_ = nullptr;
            }
        } else if (!commit.empty()) {
            ITfInsertAtSelection *ins = nullptr;
            if (SUCCEEDED(ctx->QueryInterface(IID_ITfInsertAtSelection, (void **)&ins))) {
                if (SUCCEEDED(ins->InsertTextAtSelection(ec, 0, commit.c_str(), (LONG)commit.size(), &r))) {
                    SetCaretAfter(ec, ctx, r);
                    r->Release();
                }
                ins->Release();
            }
        }
    }

    // 2. 入力中の文字: なければ始め、文字を差し替え、下線(未変換=点線、変換文節=細実線、注目文節=太実線)を付ける
    if (hasText) {
        if (!comp_) {
            ITfContextComposition *cc = nullptr;
            ITfRange *start = nullptr;
            if (replaceRange) {
                replaceRange->Clone(&start);
            } else {
                ITfInsertAtSelection *ins = nullptr;
                if (SUCCEEDED(ctx->QueryInterface(IID_ITfInsertAtSelection, (void **)&ins))) {
                    ins->InsertTextAtSelection(ec, TF_IAS_QUERYONLY, nullptr, 0, &start);
                    ins->Release();
                }
            }
            if (start && SUCCEEDED(ctx->QueryInterface(IID_ITfContextComposition, (void **)&cc))) {
                if (SUCCEEDED(cc->StartComposition(ec, start, static_cast<ITfCompositionSink *>(this), &comp_)) &&
                    comp_) {
                    compCtx_ = ctx;
                    compCtx_->AddRef();
                }
            }
            if (cc) cc->Release();
            if (start) start->Release();
        }
        ITfRange *r = nullptr;
        if (comp_ && SUCCEEDED(comp_->GetRange(&r))) {
            r->SetText(ec, 0, text.c_str(), (LONG)text.size());
            ITfRange *focusRange = nullptr;
            if (focusLenCp > 0) {
                TfGuidAtom baseAtom = attrConvAtom_ != TF_INVALID_GUIDATOM ? attrConvAtom_ : attrAtom_;
                if (attr && baseAtom != TF_INVALID_GUIDATOM) {
                    VARIANT v = {};
                    v.vt = VT_I4;
                    v.lVal = (LONG)baseAtom;
                    attr->SetValue(ec, r, &v);
                }
                int startCp = caretCp >= 0 ? caretCp : 0;
                size_t wStart = Utf16Offset(text, startCp);
                size_t wEnd = Utf16Offset(text, startCp + focusLenCp);
                if (wEnd > wStart && SUCCEEDED(r->Clone(&focusRange))) {
                    focusRange->Collapse(ec, TF_ANCHOR_START);
                    LONG shifted = 0;
                    focusRange->ShiftEnd(ec, (LONG)wEnd, &shifted, nullptr);
                    if (wStart > 0) focusRange->ShiftStart(ec, (LONG)wStart, &shifted, nullptr);
                    TfGuidAtom targetAtom = attrTargetAtom_ != TF_INVALID_GUIDATOM ? attrTargetAtom_ : baseAtom;
                    if (attr && targetAtom != TF_INVALID_GUIDATOM) {
                        VARIANT vt = {};
                        vt.vt = VT_I4;
                        vt.lVal = (LONG)targetAtom;
                        attr->SetValue(ec, focusRange, &vt);
                    }
                }
            } else if (attr && attrAtom_ != TF_INVALID_GUIDATOM) {
                VARIANT v = {};
                v.vt = VT_I4;
                v.lVal = (LONG)attrAtom_;
                attr->SetValue(ec, r, &v);
            }
            SetCaretInRange(ec, ctx, r, text, caretCp);
            // 候補ウィンドウを注目文節(未変換時は入力全体)のすぐ下に出すため、画面上の位置を知らせる
            ITfContextView *view = nullptr;
            if (SUCCEEDED(ctx->GetActiveView(&view))) {
                RECT rc = {};
                BOOL clipped = FALSE;
                if (SUCCEEDED(view->GetTextExt(ec, focusRange ? focusRange : r, &rc, &clipped)))
                    Notify(L"RECT\t" + std::to_wstring(rc.left) + L"\t" + std::to_wstring(rc.top) + L"\t" +
                           std::to_wstring(rc.right) + L"\t" + std::to_wstring(rc.bottom));
                view->Release();
            }
            if (focusRange) focusRange->Release();
            r->Release();
        }
    }
    if (attr) attr->Release();
}

// AI の結果や候補クリックが後から届いたとき、ExnerIME.exe から知らせが来たら入力中の文字を取り直す
void TextService::Refresh() {
    if (!comp_ || !compCtx_) return;
    std::wstring resp;
    if (!pipe_.Call(L"STATE_EX", resp)) return;
    auto parts = Split(resp);
    if (parts.size() < 3) return;
    int caret = parts.size() >= 4 ? ParseInt(parts[3], -1) : -1;
    int delBack = parts.size() >= 5 ? ParseInt(parts[4], 0) : 0;
    int focusLen = parts.size() >= 6 ? ParseInt(parts[5], 0) : 0;
    auto *s = new ApplySession(this, compCtx_, Unescape(parts[1]), Unescape(parts[2]), !parts[2].empty(), caret,
                               delBack, nullptr, focusLen);
    HRESULT hr = S_OK;
    compCtx_->RequestEditSession(cid_, s, TF_ES_ASYNCDONTCARE | TF_ES_READWRITE, &hr);
    s->Release();
}

// ExnerIME.exe の日本語入力のオン/オフを聞いて、Windows に知らせる(タスクバーの「あ/A」)
void TextService::SyncMode() {
    std::wstring resp;
    if (!EnsureConnected() || !pipe_.Call(L"MODE", resp)) return;
    modeOn_ = resp == L"1";
    syncing_ = true;
    SetCompartment(GUID_COMPARTMENT_KEYBOARD_OPENCLOSE_, modeOn_ ? 1 : 0);
    SetConversion(modeOn_);
    syncing_ = false;
    if (modeItem_) modeItem_->SetOn(modeOn_);
}

// タスクバーの あ/A を左クリック: 日本語入力のオン/オフを切り替える
void TextService::ToggleMode() {
    std::wstring resp;
    if (disabled_ || !EnsureConnected()) return;
    pipe_.Call(std::wstring(L"SETMODE\t") + (modeOn_ ? L"0" : L"1"), resp);
    SyncMode();
}

// タスクバーの あ/A を右クリック: ExnerIME.exe のトレイメニューをその座標に出す
void TextService::OpenTrayMenu(POINT pt) {
    std::wstring resp;
    if (disabled_ || !EnsureConnected()) return;
    pipe_.Call(L"TRAY_MENU\t" + std::to_wstring(pt.x) + L"\t" + std::to_wstring(pt.y), resp);
}

// TSF 言語バーホスト経由のメニュー選択
void TextService::OnLangBarMenu(UINT id) {
    std::wstring resp;
    if (disabled_ || !EnsureConnected()) return;
    if (id == 1) pipe_.Call(L"OPEN_SETTINGS", resp);
    else if (id == 2) pipe_.Call(L"OPEN_DICT", resp);
    else if (id == 3) pipe_.Call(L"TOGGLE_SETTING\tai_enabled", resp);
    else if (id == 4) pipe_.Call(L"TOGGLE_SETTING\tlive_conversion", resp);
    else if (id == 5) pipe_.Call(L"TOGGLE_SETTING\tsecret_mode", resp);
}

STDMETHODIMP InputModeItem::OnClick(TfLBIClick click, POINT pt, const RECT *) {
    if (!ts_) return S_OK;
    if (click == TF_LBI_CLK_LEFT) ts_->ToggleMode();
    else if (click == TF_LBI_CLK_RIGHT) ts_->OpenTrayMenu(pt);
    return S_OK;
}

STDMETHODIMP InputModeItem::OnMenuSelect(UINT wID) {
    if (ts_) ts_->OnLangBarMenu(wID);
    return S_OK;
}

LRESULT CALLBACK TextService::MsgWndProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    if (msg == WM_EXNER_REFRESH || msg == WM_EXNER_MODE) {
        auto *ts = (TextService *)GetWindowLongPtrW(hwnd, GWLP_USERDATA);
        if (ts && msg == WM_EXNER_REFRESH) ts->Refresh();
        if (ts && msg == WM_EXNER_MODE) ts->SyncMode();
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wp, lp);
}

// ExnerIME.exe からの知らせを待つ。切れたらつなぎ直す
DWORD WINAPI TextService::EventsThread(void *param) {
    auto *ts = (TextService *)param;
    Pipe events;
    while (WaitForSingleObject(ts->stopEvents_, 0) == WAIT_TIMEOUT) {
        if (!events.Connected()) {
            // このスレッドではなく、入力方式が動いているスレッドの ID で名乗る
            if (!events.Connect() || !events.Send(L"EVENTS\t" + ts->clientId_)) {
                events.Close();
                if (WaitForSingleObject(ts->stopEvents_, 1000) != WAIT_TIMEOUT) break;
                continue;
            }
        }
        std::wstring msg;
        if (!events.Receive(msg, 5000, ts->stopEvents_)) continue;
        if (msg == L"REFRESH" && ts->msgWnd_) PostMessageW(ts->msgWnd_, WM_EXNER_REFRESH, 0, 0);
        if (msg == L"MODE" && ts->msgWnd_) PostMessageW(ts->msgWnd_, WM_EXNER_MODE, 0, 0);
    }
    ts->Release();
    return 0;
}

}  // namespace

// ------------------------------------------------------------------ クラスファクトリと登録

namespace {

class ClassFactory : public IClassFactory {
public:
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) override {
        if (riid == IID_IUnknown || riid == IID_IClassFactory) {
            *ppv = static_cast<IClassFactory *>(this);
            AddRef();
            return S_OK;
        }
        *ppv = nullptr;
        return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() override {
        InterlockedIncrement(&g_refs);
        return 2;
    }
    STDMETHODIMP_(ULONG) Release() override {
        InterlockedDecrement(&g_refs);
        return 1;
    }
    STDMETHODIMP CreateInstance(IUnknown *outer, REFIID riid, void **ppv) override {
        *ppv = nullptr;
        if (outer) return CLASS_E_NOAGGREGATION;
        auto *ts = new TextService();
        HRESULT hr = ts->QueryInterface(riid, ppv);
        ts->Release();
        return hr;
    }
    STDMETHODIMP LockServer(BOOL lock) override {
        if (lock) InterlockedIncrement(&g_refs);
        else InterlockedDecrement(&g_refs);
        return S_OK;
    }
};

ClassFactory g_factory;

std::wstring GuidString(REFGUID g) {
    wchar_t buf[64];
    StringFromGUID2(g, buf, 64);
    return buf;
}

const GUID kCategories[] = {GUID_TFCAT_TIP_KEYBOARD, GUID_TFCAT_DISPLAYATTRIBUTEPROVIDER,
                            GUID_TFCAT_TIPCAP_IMMERSIVESUPPORT_, GUID_TFCAT_TIPCAP_SYSTRAYSUPPORT_,
                            GUID_TFCAT_TIPCAP_INPUTMODECOMPARTMENT_};

}  // namespace

BOOL WINAPI DllMain(HINSTANCE inst, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        g_hInst = inst;
        DisableThreadLibraryCalls(inst);
    }
    return TRUE;
}

STDAPI DllGetClassObject(REFCLSID clsid, REFIID riid, void **ppv) {
    if (clsid != CLSID_Exner) {
        *ppv = nullptr;
        return CLASS_E_CLASSNOTAVAILABLE;
    }
    return g_factory.QueryInterface(riid, ppv);
}

STDAPI DllCanUnloadNow() { return g_refs <= 0 ? S_OK : S_FALSE; }

STDAPI DllRegisterServer() {
    wchar_t path[MAX_PATH];
    GetModuleFileNameW(g_hInst, path, MAX_PATH);
    std::wstring key = L"Software\\Classes\\CLSID\\" + GuidString(CLSID_Exner);
    HKEY h = nullptr;
    if (RegCreateKeyExW(HKEY_LOCAL_MACHINE, key.c_str(), 0, nullptr, 0, KEY_WRITE, nullptr, &h, nullptr) != ERROR_SUCCESS)
        return SELFREG_E_CLASS;
    RegSetValueExW(h, nullptr, 0, REG_SZ, (const BYTE *)L"Exner IME", sizeof(L"Exner IME"));
    RegCloseKey(h);
    if (RegCreateKeyExW(HKEY_LOCAL_MACHINE, (key + L"\\InprocServer32").c_str(), 0, nullptr, 0, KEY_WRITE, nullptr, &h,
                        nullptr) != ERROR_SUCCESS)
        return SELFREG_E_CLASS;
    RegSetValueExW(h, nullptr, 0, REG_SZ, (const BYTE *)path, (DWORD)((wcslen(path) + 1) * sizeof(wchar_t)));
    RegSetValueExW(h, L"ThreadingModel", 0, REG_SZ, (const BYTE *)L"Apartment", sizeof(L"Apartment"));
    RegCloseKey(h);

    HRESULT init = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    HRESULT hr = E_FAIL;
    ITfInputProcessorProfileMgr *mgr = nullptr;
    if (SUCCEEDED(CoCreateInstance(CLSID_TF_InputProcessorProfiles, nullptr, CLSCTX_INPROC_SERVER,
                                   IID_ITfInputProcessorProfileMgr, (void **)&mgr))) {
        const wchar_t *desc = L"Exner IME";
        // 入力方式の一覧(Win+Space)のアイコン。DLL はビルドごとのフォルダーに入り、更新のたびにパスが変わって
        // 古いフォルダーは消える。Windows は一覧のアイコンのパスを再起動まで覚えていることがあり、DLL を指すと
        // 更新のあと消えたファイルを読みにいき、アイコンの代わりに言語の略号「日本」が出る。
        // そこで版によらない {app}\ExnerIME.ico(インストーラーが置く)を指す。無ければ従来どおり DLL の 1 ICON
        std::wstring icon = path;
        size_t cut = icon.find_last_of(L'\\');
        if (cut != std::wstring::npos) cut = icon.find_last_of(L'\\', cut - 1);
        if (cut != std::wstring::npos) {
            std::wstring ico = icon.substr(0, cut) + L"\\ExnerIME.ico";
            if (GetFileAttributesW(ico.c_str()) != INVALID_FILE_ATTRIBUTES) icon = ico;
        }
        hr = mgr->RegisterProfile(CLSID_Exner, EXNER_LANGID, GUID_ExnerProfile, desc, (ULONG)wcslen(desc),
                                  icon.c_str(), (ULONG)icon.size(), 0, nullptr, 0, TRUE, 0);
        mgr->Release();
    }
    ITfCategoryMgr *cat = nullptr;
    if (SUCCEEDED(hr) && SUCCEEDED(CoCreateInstance(CLSID_TF_CategoryMgr, nullptr, CLSCTX_INPROC_SERVER,
                                                    IID_ITfCategoryMgr, (void **)&cat))) {
        for (const GUID &c : kCategories) cat->RegisterCategory(CLSID_Exner, c, CLSID_Exner);
        cat->Release();
    }
    if (SUCCEEDED(init)) CoUninitialize();
    return SUCCEEDED(hr) ? S_OK : SELFREG_E_CLASS;
}

STDAPI DllUnregisterServer() {
    HRESULT init = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    ITfCategoryMgr *cat = nullptr;
    if (SUCCEEDED(CoCreateInstance(CLSID_TF_CategoryMgr, nullptr, CLSCTX_INPROC_SERVER, IID_ITfCategoryMgr,
                                   (void **)&cat))) {
        for (const GUID &c : kCategories) cat->UnregisterCategory(CLSID_Exner, c, CLSID_Exner);
        cat->Release();
    }
    ITfInputProcessorProfileMgr *mgr = nullptr;
    if (SUCCEEDED(CoCreateInstance(CLSID_TF_InputProcessorProfiles, nullptr, CLSCTX_INPROC_SERVER,
                                   IID_ITfInputProcessorProfileMgr, (void **)&mgr))) {
        mgr->UnregisterProfile(CLSID_Exner, EXNER_LANGID, GUID_ExnerProfile, 0);
        mgr->Release();
    }
    if (SUCCEEDED(init)) CoUninitialize();
    RegDeleteTreeW(HKEY_LOCAL_MACHINE, (L"Software\\Classes\\CLSID\\" + GuidString(CLSID_Exner)).c_str());
    // 上の登録解除は Category と LanguageProfile のキーを空のまま残すので、TIP のキーごと消す(64・32 ビットの両方の見え方)
    for (REGSAM view : {KEY_WOW64_64KEY, KEY_WOW64_32KEY}) {
        HKEY ctf = nullptr;
        if (RegOpenKeyExW(HKEY_LOCAL_MACHINE, L"Software\\Microsoft\\CTF\\TIP", 0, KEY_ALL_ACCESS | view, &ctf) ==
            ERROR_SUCCESS) {
            RegDeleteTreeW(ctf, GuidString(CLSID_Exner).c_str());
            RegDeleteKeyExW(ctf, GuidString(CLSID_Exner).c_str(), view, 0);
            RegCloseKey(ctf);
        }
    }
    return S_OK;
}
