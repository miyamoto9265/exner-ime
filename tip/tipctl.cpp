// Sakiyomi を、いまのユーザーのキーボード一覧に入れる・外す・切り替える小さな道具。
//   tipctl add       … 一覧に入れる(インストール後に、管理者ではなく本人として実行する)
//   tipctl remove    … 一覧から外す
//   tipctl activate  … いま使う入力方式を Sakiyomi にする(テスト用)
//   tipctl status    … 一覧に入っているか(0/1 を表示)
//   tipctl save / restore <save の出力> … いまの入力方式を控える・戻す(テスト用)
#define INITGUID
#include "common.h"
#include <cstdio>
#include <string>

typedef BOOL(WINAPI *InstallLayoutOrTipFn)(LPCWSTR, DWORD);
static const DWORD ILOT_UNINSTALL = 0x00000001;

static std::wstring GuidString(REFGUID g) {
    wchar_t buf[64];
    StringFromGUID2(g, buf, 64);
    return buf;
}

static std::wstring TipString() {
    wchar_t lang[8];
    swprintf(lang, 8, L"%04X", SAKIYOMI_LANGID);
    return std::wstring(lang) + L":" + GuidString(CLSID_Sakiyomi) + GuidString(GUID_SakiyomiProfile);
}

static int InstallLayout(DWORD flags) {
    HMODULE input = LoadLibraryW(L"input.dll");
    auto fn = input ? (InstallLayoutOrTipFn)GetProcAddress(input, "InstallLayoutOrTip") : nullptr;
    if (!fn) return 2;
    return fn(TipString().c_str(), flags) ? 0 : 1;
}

static int Activate() {
    ITfInputProcessorProfileMgr *mgr = nullptr;
    if (FAILED(CoCreateInstance(CLSID_TF_InputProcessorProfiles, nullptr, CLSCTX_INPROC_SERVER,
                                IID_ITfInputProcessorProfileMgr, (void **)&mgr)))
        return 2;
    HRESULT hr = mgr->ActivateProfile(TF_PROFILETYPE_INPUTPROCESSOR, SAKIYOMI_LANGID, CLSID_Sakiyomi,
                                      GUID_SakiyomiProfile, nullptr, TF_IPPMF_FORSESSION | TF_IPPMF_DONTCARECURRENTINPUTLANGUAGE);
    mgr->Release();
    return SUCCEEDED(hr) ? 0 : 1;
}

// いまの入力方式を、restore に渡せる1行で表示する(テストの前後で元に戻すため)
static int Save() {
    ITfInputProcessorProfileMgr *mgr = nullptr;
    if (FAILED(CoCreateInstance(CLSID_TF_InputProcessorProfiles, nullptr, CLSCTX_INPROC_SERVER,
                                IID_ITfInputProcessorProfileMgr, (void **)&mgr)))
        return 2;
    TF_INPUTPROCESSORPROFILE p = {};
    HRESULT hr = mgr->GetActiveProfile(GUID_TFCAT_TIP_KEYBOARD, &p);
    mgr->Release();
    if (FAILED(hr)) return 1;
    wprintf(L"%lu %04X %s %s %llx\n", p.dwProfileType, p.langid, GuidString(p.clsid).c_str(),
            GuidString(p.guidProfile).c_str(), (unsigned long long)(ULONG_PTR)p.hkl);
    return 0;
}

static int Restore(int argc, wchar_t **argv) {
    if (argc < 7) return 2;
    DWORD type = wcstoul(argv[2], nullptr, 10);
    LANGID lang = (LANGID)wcstoul(argv[3], nullptr, 16);
    CLSID clsid;
    GUID profile;
    if (FAILED(CLSIDFromString(argv[4], &clsid)) || FAILED(CLSIDFromString(argv[5], &profile))) return 2;
    HKL hkl = (HKL)(ULONG_PTR)wcstoull(argv[6], nullptr, 16);
    ITfInputProcessorProfileMgr *mgr = nullptr;
    if (FAILED(CoCreateInstance(CLSID_TF_InputProcessorProfiles, nullptr, CLSCTX_INPROC_SERVER,
                                IID_ITfInputProcessorProfileMgr, (void **)&mgr)))
        return 2;
    HRESULT hr = mgr->ActivateProfile(type, lang, clsid, profile, hkl,
                                      TF_IPPMF_FORSESSION | TF_IPPMF_DONTCARECURRENTINPUTLANGUAGE);
    mgr->Release();
    return SUCCEEDED(hr) ? 0 : 1;
}

static int Status() {
    ITfInputProcessorProfileMgr *mgr = nullptr;
    if (FAILED(CoCreateInstance(CLSID_TF_InputProcessorProfiles, nullptr, CLSCTX_INPROC_SERVER,
                                IID_ITfInputProcessorProfileMgr, (void **)&mgr)))
        return 2;
    TF_INPUTPROCESSORPROFILE p = {};
    HRESULT hr = mgr->GetProfile(TF_PROFILETYPE_INPUTPROCESSOR, SAKIYOMI_LANGID, CLSID_Sakiyomi, GUID_SakiyomiProfile,
                                 nullptr, &p);
    mgr->Release();
    bool enabled = SUCCEEDED(hr) && (p.dwFlags & TF_IPP_FLAG_ENABLED);
    wprintf(L"%d\n", enabled ? 1 : 0);
    return 0;
}

int wmain(int argc, wchar_t **argv) {
    if (argc < 2) {
        fwprintf(stderr, L"usage: tipctl add|remove|activate|status\n");
        return 2;
    }
    CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    std::wstring cmd = argv[1];
    int rc = 2;
    if (cmd == L"add") rc = InstallLayout(0);
    else if (cmd == L"remove") rc = InstallLayout(ILOT_UNINSTALL);
    else if (cmd == L"activate") rc = Activate();
    else if (cmd == L"status") rc = Status();
    else if (cmd == L"save") rc = Save();
    else if (cmd == L"restore") rc = Restore(argc, argv);
    CoUninitialize();
    return rc;
}
