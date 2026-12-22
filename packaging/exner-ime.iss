; Inno Setup のインストーラ設定。build.ps1 から使う。
; 入力方式として Windows に登録するため、管理者権限でインストールする。
#define AppName "Exner IME"
#define ExeName "ExnerIME"
#ifndef AppVersion
  #define AppVersion "0.4.0"
#endif
; 本体(ExnerIME.exe と _internal)と入力方式の DLL を入れるフォルダー。ビルドごとに名前を変え、
; 動いている古い版を上書きしない(インストール中も古い版で日本語が打てる。最後に一瞬で切り替える)
#ifndef BuildStamp
  #define BuildStamp GetDateTimeString('yyyymmddhhnnss', '', '')
#endif
#define DllDir AppVersion + "-" + BuildStamp
; 小さい更新用(/DReuse): AI モデルと辞書(tools/reuse_manifest.py の REUSE_DIRS)を入れず、
; 前の版のフォルダーから写す。前の版のファイルが reuse.json と合わなければ何もせずに終わる(終了コード 1)。
; 配布済みの Exner はそれを確かめてからこちらを取る(src/exner/updater.py)。新規インストールは全部入りだけ

[Setup]
AppId={{6A1F3C2E-5B7D-4E8A-9C21-5A4B3D2E1F70}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=xoughn
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=admin
OutputDir=..\dist
OutputBaseFilename=exner-ime-{#AppVersion}-setup
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\{#DllDir}\{#ExeName}.exe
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
; 本体。ビルドごとの新しいフォルダーに入れるので、動いている古い本体はそのまま(止めるのは最後の一瞬だけ)
#ifdef Reuse
Source: "..\build\pyinstaller\dist\{#ExeName}\*"; DestDir: "{app}\{#DllDir}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "\_internal\models\exner-lm,\_internal\models\lm,\_internal\mozcpy\dic"
#else
Source: "..\build\pyinstaller\dist\{#ExeName}\*"; DestDir: "{app}\{#DllDir}"; Flags: ignoreversion recursesubdirs createallsubdirs
#endif
; 入力方式の一覧(Win+Space)のアイコン。版によらない場所に置き、DLL の登録はこれを指す
; (DLL を指すと、更新で古い版のフォルダーが消えたあと再起動まで「日本」の略号になる)
Source: "..\assets\app.ico"; DestDir: "{app}"; DestName: "ExnerIME.ico"; Flags: ignoreversion
; 入力方式の DLL。同じく新しいフォルダーに入れるので、使用中の古い DLL を上書きしない(再起動で置き換える予約にならない)。
; 開いているアプリは古い DLL のまま動き、新しく開いたアプリから新しい DLL が読み込まれる
; アンインストールで使用中のため消せなかった DLL は、uninsrestartdelete で再起動時の削除にしない
; (それだと再起動前に同じ版を入れ直すと、同じパスに削除の予約があるため Inno が「再起動が必要」で止まる)。
; 代わりに {app} の外のごみ箱へ移してから、そちらを再起動時に消す(MoveLockedToTrash)
Source: "..\build\tip\ExnerTIP64.dll"; DestDir: "{app}\{#DllDir}"; Flags: ignoreversion regserver 64bit
Source: "..\build\tip\ExnerTIP32.dll"; DestDir: "{app}\{#DllDir}"; Flags: ignoreversion regserver 32bit
Source: "..\build\tip\tipctl.exe"; DestDir: "{app}"; Flags: ignoreversion
; アンインストールの画面。「設定 → アプリ」からはこれが開き、裏で unins000.exe を無音で動かす(UninstallString を書き換える)
Source: "..\build\installer-ui\ExnerUninstall.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD_PARTY_NOTICES.txt"; DestDir: "{app}"; Flags: ignoreversion

#ifdef Reuse
#include "..\build\inno\reuse-files.iss"
#endif

[Registry]
; 入力方式の DLL とインストーラーの画面が ExnerIME.exe を見つけて起動するため(本体のある版のフォルダー)
Root: HKLM64; Subkey: "Software\{#ExeName}"; ValueType: string; ValueName: "InstallDir"; ValueData: "{app}\{#DllDir}"; Flags: uninsdeletekey

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#DllDir}\{#ExeName}.exe"

[Run]
; ストアアプリなど、隔離されたアプリからも DLL を読めるようにする
Filename: "{sys}\icacls.exe"; Parameters: """{app}"" /grant *S-1-15-2-1:(OI)(CI)RX *S-1-15-2-2:(OI)(CI)RX /T /Q"; Flags: runhidden
; インストールした本人のキーボード一覧に入れ、ログイン時に新しい版を起動するようにする。
; その直前に古い版の本体を止め(BeforeInstall)、すぐ新しい版を起動する。止まっているのは一瞬だけ
Filename: "{app}\{#DllDir}\{#ExeName}.exe"; Parameters: "--setup"; Flags: runasoriginaluser runhidden waituntilterminated; BeforeInstall: StopOldApp
; 新しい版の起動。画面付きのインストーラー(無音実行)では、画面の側が昇格していない本人として起動する。
; ここで起動すると、画面が UAC で昇格させた Inno からは「元のユーザー」も昇格したままなので、管理者の ExnerIME.exe になってしまう
Filename: "{app}\{#DllDir}\{#ExeName}.exe"; Description: "{#AppName} を起動する"; Flags: runasoriginaluser nowait postinstall skipifsilent

[UninstallRun]
Filename: "{cmd}"; Parameters: "/C taskkill /IM {#ExeName}.exe /F"; Flags: runhidden; RunOnceId: "StopApp"
Filename: "{app}\{#DllDir}\{#ExeName}.exe"; Parameters: "--unsetup"; Flags: runhidden waituntilterminated; RunOnceId: "Unsetup"

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
const
  RunOnceKey = 'Software\Microsoft\Windows\CurrentVersion\RunOnce';
  MOVEFILE_DELAY_UNTIL_REBOOT = 4;

function MoveFileEx(lpExistingFileName: String; lpNewFileName: Cardinal; dwFlags: Cardinal): Boolean;
  external 'MoveFileExW@kernel32.dll stdcall';
function MoveFile(lpExistingFileName, lpNewFileName: String): Boolean;
  external 'MoveFileW@kernel32.dll stdcall';

// 消せないフォルダーを、次に管理者がログオンしたときに消す(RunOnce)
procedure DeleteOnLogon(Path: String);
begin
  RegWriteStringValue(HKLM64, RunOnceKey,
    'ExnerIMEClean' + IntToStr(Abs(Random(2147483647))),
    ExpandConstant('{cmd}') + ' /C rd /S /Q "' + Path + '"');
end;

// 使用中の入力方式の DLL を捨てる場所。{app} と同じドライブ(C:)の外なので、読み込まれたままでも名前を変えて移せる
function TrashDir(): String;
begin
  Result := ExpandConstant('{commonappdata}\{#AppName}\trash');
end;

// Dir の中の使用中の DLL(*.dll)を {app} の外のごみ箱へ移し、移した先を再起動時に消す予約をする。
// これで Dir 自体はすぐ消せ、同じパスへの再インストールが再起動を待たずに通る
procedure MoveLockedToTrash(Dir: String);
var
  Found: TFindRec;
  Src, Dst, Stamp: String;
begin
  if FindFirst(Dir + '\*.dll', Found) then
  try
    repeat
      if Found.Attributes and FILE_ATTRIBUTE_DIRECTORY = 0 then
      begin
        Src := Dir + '\' + Found.Name;
        if not DeleteFile(Src) then
        begin
          ForceDirectories(TrashDir());
          Stamp := GetDateTimeString('yyyymmddhhnnss', #0, #0);
          Dst := TrashDir() + '\' + Stamp + '-' + IntToStr(Random(1000000)) + '-' + Found.Name;
          if MoveFile(Src, Dst) then
          begin
            Log('Moved in-use ' + Src + ' to ' + Dst);
            MoveFileEx(Dst, 0, MOVEFILE_DELAY_UNTIL_REBOOT);
          end
          else
            Log('Could not move in-use ' + Src + ' (' + IntToStr(DLLGetLastError) + ')');
        end;
      end;
    until not FindNext(Found);
  finally
    FindClose(Found);
  end;
end;

// {app} の下の版のフォルダーすべてについて MoveLockedToTrash
procedure MoveLockedUnder(AppDir: String);
var
  Found: TFindRec;
begin
  if FindFirst(AppDir + '\*', Found) then
  try
    repeat
      if (Found.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0) and (Found.Name <> '.') and (Found.Name <> '..') then
        MoveLockedToTrash(AppDir + '\' + Found.Name);
    until not FindNext(Found);
  finally
    FindClose(Found);
  end;
end;

// ごみ箱の、もう使われていない DLL を消す(使用中のものは再起動時の削除の予約が残っている)
procedure EmptyTrash();
var
  Found: TFindRec;
begin
  if FindFirst(TrashDir() + '\*', Found) then
  try
    repeat
      if Found.Attributes and FILE_ATTRIBUTE_DIRECTORY = 0 then
        DeleteFile(TrashDir() + '\' + Found.Name);
    until not FindNext(Found);
  finally
    FindClose(Found);
  end;
end;

// 前のアンインストール(や古い版の片付け)が、次のログオンで {app} や今から入れる版のフォルダーを消すよう
// RunOnce に予約していたら取り消す(そのままだと、入れ直した版が次のログオンで消えてしまう)
procedure CancelLogonDeletes();
var
  Names: TArrayOfString;
  I: Integer;
  Cmd, App: String;
begin
  App := Lowercase(ExpandConstant('{app}'));
  if RegGetValueNames(HKLM64, RunOnceKey, Names) then
    for I := 0 to GetArrayLength(Names) - 1 do
      if Pos('exnerimeclean', Lowercase(Names[I])) = 1 then
        if RegQueryStringValue(HKLM64, RunOnceKey, Names[I], Cmd) then
        begin
          Cmd := Lowercase(Cmd);
          if (Pos('"' + App + '"', Cmd) > 0) or (Pos('"' + App + '\{#DllDir}"', Cmd) > 0) then
          begin
            Log('Cancel RunOnce ' + Names[I] + ': ' + Cmd);
            RegDeleteValue(HKLM64, RunOnceKey, Names[I]);
          end;
        end;
end;

// 使われていない古い版のフォルダー(本体と DLL)を消す(使用中のものは消えずに残るが、害はない)
procedure RemoveOldDllsByPrefix(Dir: String; Prefix: String);
var
  Found: TFindRec;
begin
  if FindFirst(Dir + '\' + Prefix, Found) then
  try
    repeat
      if (Found.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0) and (Found.Name <> '{#DllDir}') then
      begin
        MoveLockedToTrash(Dir + '\' + Found.Name);
        DelTree(Dir + '\' + Found.Name, True, True, True);
        // 使用中で消せなければ、次のログオンで消す(次のインストールでも消し直す)
        if DirExists(Dir + '\' + Found.Name) then
          DeleteOnLogon(Dir + '\' + Found.Name);
      end;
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

// ファイルを全部置き終えてから、古い版の本体を止める(新しい版はこの直後に起動する)
procedure StopOldApp();
var
  Code: Integer;
begin
  Exec(ExpandConstant('{cmd}'), '/C taskkill /IM {#ExeName}.exe /F', '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

// 1.0.0 より前の作りで {app} の直下に置いていた本体を消す(止めた後なので消せる。消せなければ次のログオンで)
procedure RemoveOldRootApp();
var
  Dir: String;
begin
  Dir := ExpandConstant('{app}');
  if FileExists(Dir + '\{#ExeName}.exe') then
    if not DeleteFile(Dir + '\{#ExeName}.exe') then
      RegWriteStringValue(HKLM64, 'Software\Microsoft\Windows\CurrentVersion\RunOnce',
        'ExnerIMECleanExe', ExpandConstant('{cmd}') + ' /C del /F /Q "' + Dir + '\{#ExeName}.exe"');
  if DirExists(Dir + '\_internal') then
  begin
    DelTree(Dir + '\_internal', True, True, True);
    if DirExists(Dir + '\_internal') then
      DeleteOnLogon(Dir + '\_internal');
  end;
end;

// 「設定 → アプリ」のアンインストールで、インストーラーと同じ見た目の画面を開く
procedure PointUninstallToUi();
var
  Key: String;
begin
  Key := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{#emit SetupSetting("AppId")}_is1';
  StringChangeEx(Key, '{{', '{', True);
  if RegValueExists(HKLM64, Key, 'UninstallString') then
    RegWriteStringValue(HKLM64, Key, 'UninstallString', '"' + ExpandConstant('{app}') + '\ExnerUninstall.exe"');
end;

#ifdef Reuse
var
  OldDir: String;  // 前の版の本体のフォルダー(InstallDir)。写し終えるまで変わらないよう最初に読む

function ReuseFileOk(Path, Sha: String): Boolean;
begin
  Result := False;
  if not FileExists(Path) then
  begin
    Log('Reuse: missing ' + Path);
    Exit;
  end;
  try
    Result := CompareText(GetSHA256OfFile(Path), Sha) = 0;
  except
    Result := False;
  end;
  if not Result then
    Log('Reuse: differs ' + Path);
end;

#include "..\build\inno\reuse-code.iss"

function OldInternal(Param: String): String;
begin
  Result := OldDir + '\_internal';
end;

function InitializeSetup(): Boolean;
begin
  Result := RegQueryStringValue(HKLM64, 'Software\{#ExeName}', 'InstallDir', OldDir) and
    ReuseFilesOk(OldDir + '\_internal');
  if not Result then
    Log('Reuse: previous version not usable, use the full installer');
end;
#endif

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
  begin
    CancelLogonDeletes();
    EmptyTrash();
  end;
  if CurStep = ssDone then
    PointUninstallToUi();
  if CurStep = ssPostInstall then
  begin
    RemoveOldRootApp();
    RemoveOldDlls();
  end;
end;

// アンインストールで、使用中で残った DLL はごみ箱へ移し、それでも消えなければ次のログオンで消す
function FromUi(): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/EXNERUI') = 0 then
      Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
  begin
    // 登録解除のあとも使用中で消えずに残った DLL を {app} の外へ移し、{app} をすぐ消す
    if DirExists(ExpandConstant('{app}')) then
    begin
      MoveLockedUnder(ExpandConstant('{app}'));
      DelTree(ExpandConstant('{app}'), True, True, True);
    end;
    if DirExists(ExpandConstant('{app}')) then
      DeleteOnLogon(ExpandConstant('{app}'));
    // unins000.exe を直に動かしたときも、本人のデータ(モデル・設定・覚えた変換・記録)を残さない。
    // 画面から動かしたとき(/EXNERUI)は、画面が本人として消す(ユーザー辞書を残すかを選べる)
    if not FromUi() then
    begin
      DelTree(ExpandConstant('{localappdata}\{#AppName}'), True, True, True);
      DelTree(ExpandConstant('{userappdata}\{#AppName}'), True, True, True);
    end;
  end;
end;
