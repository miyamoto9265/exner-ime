// Exner IME の入力方式 (TSF テキストサービス) で共通に使う宣言。
#pragma once
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <msctf.h>
#include <olectl.h>

// Exner IME の識別子 (変えると別の入力方式として扱われる)
// {E65CA52F-D7D2-40B8-ABA6-A7FE331EF14B}
static const CLSID CLSID_Exner = {0xe65ca52f, 0xd7d2, 0x40b8, {0xab, 0xa6, 0xa7, 0xfe, 0x33, 0x1e, 0xf1, 0x4b}};
// {C3DA9F26-E12A-4BCD-8631-EFD2C743A979}
static const GUID GUID_ExnerProfile = {0xc3da9f26, 0xe12a, 0x4bcd, {0x86, 0x31, 0xef, 0xd2, 0xc7, 0x43, 0xa9, 0x79}};
// 入力中の文字の見た目 (下線: 未変換=点線、変換文節=細実線、注目文節=太実線)
// {D8A97335-F98C-475A-8808-B9F5AA88E150}
static const GUID GUID_ExnerAttrInput = {0xd8a97335, 0xf98c, 0x475a, {0x88, 0x08, 0xb9, 0xf5, 0xaa, 0x88, 0xe1, 0x50}};
// {D8A97336-F98C-475A-8808-B9F5AA88E150}
static const GUID GUID_ExnerAttrConverted = {0xd8a97336, 0xf98c, 0x475a, {0x88, 0x08, 0xb9, 0xf5, 0xaa, 0x88, 0xe1, 0x50}};
// {D8A97337-F98C-475A-8808-B9F5AA88E150}
static const GUID GUID_ExnerAttrTarget = {0xd8a97337, 0xf98c, 0x475a, {0x88, 0x08, 0xb9, 0xf5, 0xaa, 0x88, 0xe1, 0x50}};

static const LANGID EXNER_LANGID = MAKELANGID(LANG_JAPANESE, SUBLANG_JAPANESE_JAPAN);

// 古い mingw のヘッダーにないもの
#ifndef RRF_SUBKEY_WOW6464KEY
#define RRF_SUBKEY_WOW6464KEY 0x00010000
#endif
#ifndef TF_CLIENTID_NULL
#define TF_CLIENTID_NULL ((TfClientId)0)
#endif
#ifndef TF_INVALID_GUIDATOM
#define TF_INVALID_GUIDATOM ((TfGuidAtom)0)
#endif
#ifndef TF_IPPMF_FORSESSION
#define TF_IPPMF_FORSESSION 0x20000000
#define TF_IPPMF_DONTCARECURRENTINPUTLANGUAGE 0x00000004
#endif
#ifndef TF_IPP_FLAG_ENABLED
#define TF_IPP_FLAG_ENABLED 0x00000002
#endif
static const GUID GUID_TFCAT_TIPCAP_IMMERSIVESUPPORT_ = {0x13a016df, 0x560b, 0x46cd, {0x94, 0x7a, 0x4c, 0x3a, 0xf1, 0xe0, 0xe3, 0x5d}};
static const GUID GUID_TFCAT_TIPCAP_SYSTRAYSUPPORT_ = {0x25504fb4, 0x7bab, 0x4bc1, {0x9c, 0x69, 0xcf, 0x81, 0x89, 0x0f, 0x0e, 0xf5}};
// 入力モード（あ/A）を Windows に知らせる。この印がない IME には、タスクバーと Win+Space の一覧に言語の略称「日本」が出る
static const GUID GUID_TFCAT_TIPCAP_INPUTMODECOMPARTMENT_ = {0xccf05dd7, 0x4a87, 0x11d7, {0xa6, 0xe2, 0x00, 0x06, 0x5b, 0x84, 0x43, 0x5c}};
static const GUID GUID_COMPARTMENT_KEYBOARD_OPENCLOSE_ = {0x58273aad, 0x01bb, 0x4164, {0x95, 0xc6, 0x75, 0x5b, 0xa0, 0xb5, 0x16, 0x2d}};
static const GUID GUID_COMPARTMENT_KEYBOARD_INPUTMODE_CONVERSION_ = {0xccf05dd8, 0x4a87, 0x11d7, {0xa6, 0xe2, 0x00, 0x06, 0x5b, 0x84, 0x43, 0x5c}};
static const IID IID_ITfTextInputProcessorEx_ = {0x6e4e2102, 0xf9cd, 0x433d, {0xb4, 0x96, 0x30, 0x3c, 0xe0, 0x3a, 0x65, 0x07}};
static const IID IID_ITfDisplayAttributeProvider_ = {0xfee47777, 0x163c, 0x4769, {0x99, 0x6a, 0x6e, 0x9c, 0x50, 0xad, 0x8f, 0x54}};
static const IID IID_ITfFunction_ = {0xdb593490, 0x098f, 0x11d3, {0x8d, 0xf0, 0x00, 0x10, 0x5a, 0x27, 0x99, 0xb5}};
static const IID IID_ITfFnReconversion_ = {0x4cea93c0, 0x0a58, 0x11d3, {0x8d, 0xf0, 0x00, 0x10, 0x5a, 0x27, 0x99, 0xb5}};

struct ITfTextInputProcessorEx_ : public ITfTextInputProcessor {
    virtual HRESULT STDMETHODCALLTYPE ActivateEx(ITfThreadMgr *ptim, TfClientId tid, DWORD dwFlags) = 0;
};

struct ITfDisplayAttributeProvider_ : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE EnumDisplayAttributeInfo(IEnumTfDisplayAttributeInfo **ppEnum) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetDisplayAttributeInfo(REFGUID guid, ITfDisplayAttributeInfo **ppInfo) = 0;
};

struct ITfCandidateList_;
struct ITfFunction_ : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE GetDisplayName(BSTR *pbstrName) = 0;
};

struct ITfFnReconversion_ : public ITfFunction_ {
    virtual HRESULT STDMETHODCALLTYPE QueryRange(ITfRange *pRange, ITfRange **ppNewRange, BOOL *pfConvertable) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetReconversion(ITfRange *pRange, ITfCandidateList_ **ppCandList) = 0;
    virtual HRESULT STDMETHODCALLTYPE Reconvert(ITfRange *pRange) = 0;
};

extern HINSTANCE g_hInst;
extern LONG g_refs;
