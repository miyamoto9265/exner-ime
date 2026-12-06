# Exner IME の exe とインストーラを作る。
#   準備: python -m venv .venv; .\.venv\Scripts\pip install -r requirements.txt
#         winget install JRSoftware.InnoSetup MartinStorsjo.LLVM-MinGW.UCRT
#   実行: .\build.ps1      → dist\exner-ime-<版>-setup.exe
# 外部コマンドは標準エラーに進み具合を書くので、失敗は終了コードで判断する
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot

$python = ".\.venv\Scripts\python.exe"
$version = (& $python -c "import sys; sys.path.insert(0, 'src'); import exner; print(exner.__version__)").Trim()
Write-Host "Exner IME $version"
if (-not (Select-String -Path packaging\version_info.txt -SimpleMatch "'$version'" -Quiet)) {
    throw "packaging\version_info.txt の版が $version になっていません（exe の版の表記）"
}

if (-not (Test-Path models\lm\model.onnx)) { throw "手元のモデルがありません (python tools\export_lm.py で作る。学習済みのモデル models\lm-ft-e1 が必要)" }

& $python -m unittest discover -s tests -q 2>&1 | Out-Host
if ($LASTEXITCODE -ne 0) { throw "テストに失敗しました" }

& "$PSScriptRoot\tip\build.ps1" | Out-Host
if (-not (Test-Path build\tip\ExnerTIP32.dll)) { throw "入力方式の DLL を作れませんでした" }

& $python -m PyInstaller packaging\exner-ime.spec --noconfirm --clean `
    --distpath build\pyinstaller\dist --workpath build\pyinstaller\work 2>&1 | Select-Object -Last 3 | Out-Host
if ($LASTEXITCODE -ne 0) { throw "PyInstaller に失敗しました" }

$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup 6 が見つかりません (winget install JRSoftware.InnoSetup)" }
& $iscc "/DAppVersion=$version" /Q packaging\exner-ime.iss 2>&1 | Out-Host
if ($LASTEXITCODE -ne 0) { throw "インストーラの作成に失敗しました" }

Get-Item "dist\exner-ime-$version-setup.exe" | Select-Object Name, @{n = "MB"; e = { [math]::Round($_.Length / 1MB, 1) } }
