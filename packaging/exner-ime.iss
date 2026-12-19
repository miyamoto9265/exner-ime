; Inno Setup のインストーラ設定。build.ps1 から使う。
; 入力方式として Windows に登録するため、管理者権限でインストールする。
#define AppName "Exner IME"
#define ExeName "ExnerIME"
#ifndef AppVersion
  #define AppVersion "0.4.0"
#endif

[Setup]
AppId={{6A1F3C2E-5B7D-4E8A-9C21-5A4B3D2E1F70}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Exner IME
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=admin
OutputDir=..\dist
OutputBaseFilename=exner-ime-{#AppVersion}-setup
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\{#ExeName}.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; 入力方式の DLL はエクスプローラーや検索などにも読み込まれていて閉じられないので、アプリを閉じようとしない
; (DLL は版ごとのフォルダーに入れるので、上書きしなくてよい)
CloseApplications=no
RestartIfNeededByRun=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "japanese"; MessagesFile: "compiler:Languages\Japanese.isl"

[Files]
Source: "..\build\pyinstaller\dist\{#ExeName}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; 同じ版を入れ直すと、アプリに読み込まれている DLL は消せない: そのときは再起動で置き換える(restartreplace)
; 入力方式の本体。使用中の古い版はそのまま残り、新しく起動したアプリから新しい版が読み込まれる
Source: "..\build\tip\ExnerTIP64.dll"; DestDir: "{app}\{#AppVersion}"; Flags: ignoreversion regserver 64bit restartreplace uninsrestartdelete
Source: "..\build\tip\ExnerTIP32.dll"; DestDir: "{app}\{#AppVersion}"; Flags: ignoreversion regserver 32bit restartreplace uninsrestartdelete
Source: "..\build\tip\tipctl.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD_PARTY_NOTICES.txt"; DestDir: "{app}"; Flags: ignoreversion

[Registry]
; 入力方式の DLL が ExnerIME.exe を見つけて起動するため
Root: HKLM64; Subkey: "Software\{#ExeName}"; ValueType: string; ValueName: "InstallDir"; ValueData: "{app}"; Flags: uninsdeletekey

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#ExeName}.exe"

[Run]
; ストアアプリなど、隔離されたアプリからも DLL を読めるようにする
Filename: "{sys}\icacls.exe"; Parameters: """{app}"" /grant *S-1-15-2-1:(OI)(CI)RX *S-1-15-2-2:(OI)(CI)RX /T /Q"; Flags: runhidden
; インストールした本人のキーボード一覧に入れ、ログイン時に起動するようにする
Filename: "{app}\{#ExeName}.exe"; Parameters: "--setup"; Flags: runasoriginaluser runhidden waituntilterminated
Filename: "{app}\{#ExeName}.exe"; Description: "{#AppName} を起動する"; Flags: runasoriginaluser nowait postinstall skipifsilent

[UninstallRun]
Filename: "{cmd}"; Parameters: "/C taskkill /IM {#ExeName}.exe /F"; Flags: runhidden; RunOnceId: "StopApp"
Filename: "{app}\{#ExeName}.exe"; Parameters: "--unsetup"; Flags: runhidden waituntilterminated; RunOnceId: "Unsetup"

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
// 使われていない古い版の DLL を消す(使用中のものは消えずに残るが、害はない)
procedure RemoveOldDllsByPrefix(Dir: String; Prefix: String);
var
  Found: TFindRec;
begin
  if FindFirst(Dir + '\' + Prefix, Found) then
  try
    repeat
      if (Found.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0) and (Found.Name <> '{#AppVersion}') then
        DelTree(Dir + '\' + Found.Name, True, True, True);
    until not FindNext(Found);
  finally
    FindClose(Found);
  end;
end;

procedure RemoveOldDlls();
var
  Dir: String;
begin
  Dir := ExpandConstant('{app}');
  RemoveOldDllsByPrefix(Dir, '0.*');
  RemoveOldDllsByPrefix(Dir, '1.*');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  Exec(ExpandConstant('{cmd}'), '/C taskkill /IM {#ExeName}.exe /F', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    RemoveOldDlls();
end;
