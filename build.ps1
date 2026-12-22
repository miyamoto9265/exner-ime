# Exner IME の exe とインストーラを作る。
#   準備: python -m venv .venv; .\.venv\Scripts\pip install -r requirements.txt
#         winget install JRSoftware.InnoSetup MartinStorsjo.LLVM-MinGW.UCRT
#   実行: .\build.ps1      → dist\exner-ime-<版>-setup.exe（画面は packaging\installer-ui、中身は Inno Setup）
#                            dist\exner-ime-<版>-update.exe（自動更新用の小さいもの。AI モデルと辞書を前の版から写す）
#                            dist\exner-ime-<版>-update.reuse.json（↑が使える条件。publish_download.py が読む）
#         -Spec <PyInstaller の spec>  別の spec で作るとき（既定は packaging\exner-ime.spec）
# 外部コマンドは標準エラーに進み具合を書くので、失敗は終了コードで判断する
param([string]$Spec = "packaging\exner-ime.spec")
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot

$python = ".\.venv\Scripts\python.exe"
$version = (& $python -c "import sys; sys.path.insert(0, 'src'); import exner; print(exner.__version__)").Trim()
Write-Host "Exner IME $version"

if (-not (Test-Path models\lm\model.onnx)) { throw "手元のモデルがありません (python tools\export_lm.py で作る。学習済みのモデル models\lm-ft-e1 が必要)" }
# Exner LM はインストーラーに同梱する（別に入れさせない）。exner-lm-v1.0-int8.zip を models\exner-lm に展開しておく
foreach ($f in "model.int8.onnx", "tokenizer.json", "exner-lm.json") {
    if (-not (Test-Path "models\exner-lm\$f")) { throw "Exner LM がありません: models\exner-lm\$f（exner-lm-v1.0-int8.zip をここに展開する）" }
}

& $python -m unittest discover -s tests -q 2>&1 | Out-Host
if ($LASTEXITCODE -ne 0) { throw "テストに失敗しました" }

& "$PSScriptRoot\tip\build.ps1" | Out-Host
if (-not (Test-Path build\tip\ExnerTIP32.dll)) { throw "入力方式の DLL を作れませんでした" }

& $python -m PyInstaller $Spec --noconfirm --clean `
    --distpath build\pyinstaller\dist --workpath build\pyinstaller\work 2>&1 | Select-Object -Last 3 | Out-Host
if ($LASTEXITCODE -ne 0) { throw "PyInstaller に失敗しました" }

# 版をまたいで使い回すモデルと辞書の一覧（_internal\reuse.json）と、更新用インストーラーの部品
& $python tools\reuse_manifest.py build\pyinstaller\dist\ExnerIME\_internal --iss build\inno\reuse | Out-Host
if ($LASTEXITCODE -ne 0) { throw "reuse.json を作れませんでした" }

$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup 6 が見つかりません (winget install JRSoftware.InnoSetup)" }
# アンインストールの画面（Inno が {app} に入れ、「設定 → アプリ」から呼ばれる）
New-Item -ItemType Directory -Force build\installer-ui | Out-Null
& "$PSScriptRoot\packaging\installer-ui\build_installer.ps1" -Uninstaller -Version $version -Out "build\installer-ui\ExnerUninstall.exe"
# Inno Setup のインストーラー（中身）。そのままでも動くが、配るのは下の画面つきの exe
$stamp = Get-Date -Format "yyyyMMddHHmmss"
& $iscc "/DAppVersion=$version" "/DBuildStamp=$stamp" /Q "/O$PSScriptRoot\build\inno" "/Fexner-ime-$version-core" packaging\exner-ime.iss 2>&1 | Out-Host
if ($LASTEXITCODE -ne 0) { throw "インストーラの作成に失敗しました" }
# 自動更新用（モデルと辞書を入れず、前の版のフォルダーから写す）
& $iscc "/DAppVersion=$version" "/DBuildStamp=$stamp" /DReuse /Q "/O$PSScriptRoot\build\inno" "/Fexner-ime-$version-update-core" packaging\exner-ime.iss 2>&1 | Out-Host
if ($LASTEXITCODE -ne 0) { throw "更新用インストーラの作成に失敗しました" }

# インストーラーの画面（packaging\installer-ui）に中身を埋め込んで dist\exner-ime-<版>-setup.exe にする
$files = (Get-ChildItem build\pyinstaller\dist\ExnerIME -Recurse -File).Count + 7  # DLL 2・tipctl・アイコン・LICENSE・THIRD_PARTY_NOTICES・ExnerUninstall
New-Item -ItemType Directory -Force dist | Out-Null
& "$PSScriptRoot\packaging\installer-ui\build_installer.ps1" -Version $version -Core "build\inno\exner-ime-$version-core.exe" `
    -FileCount $files -Out "dist\exner-ime-$version-setup.exe"

& "$PSScriptRoot\packaging\installer-ui\build_installer.ps1" -Version $version -Core "build\inno\exner-ime-$version-update-core.exe" `
    -FileCount $files -Out "dist\exner-ime-$version-update.exe"
Copy-Item build\pyinstaller\dist\ExnerIME\_internal\reuse.json "dist\exner-ime-$version-update.reuse.json" -Force

Get-Item "dist\exner-ime-$version-setup.exe", "dist\exner-ime-$version-update.exe" | Select-Object Name, @{n = "MB"; e = { [math]::Round($_.Length / 1MB, 1) } }
