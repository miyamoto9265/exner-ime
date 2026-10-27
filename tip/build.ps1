# 入力方式の DLL (64 ビット・32 ビット) と tipctl.exe を作る。llvm-mingw が必要。
#   winget install MartinStorsjo.LLVM-MinGW.UCRT
param([string]$Out = "$PSScriptRoot\..\build\tip")
$ErrorActionPreference = "Continue"

$clang = Get-Command x86_64-w64-mingw32-clang++ -ErrorAction SilentlyContinue
if (-not $clang) {
    $pkg = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Directory -ErrorAction SilentlyContinue |
        Where-Object Name -like "MartinStorsjo.LLVM-MinGW*" | Select-Object -First 1
    $found = if ($pkg) { Get-ChildItem $pkg.FullName -Recurse -Filter x86_64-w64-mingw32-clang++.exe | Select-Object -First 1 }
    if (-not $found) { throw "llvm-mingw が見つかりません (winget install MartinStorsjo.LLVM-MinGW.UCRT)" }
    $env:Path = "$($found.DirectoryName);$env:Path"
}

New-Item -ItemType Directory -Force $Out | Out-Null
$common = @("-O2", "-std=c++17", "-municode", "-static", "-DUNICODE", "-D_UNICODE", "-Wall", "-Wno-unknown-pragmas")
$libs = @("-lole32", "-loleaut32", "-luuid", "-ladvapi32", "-luser32")

foreach ($arch in @(@{t = "x86_64"; name = "SakiyomiTIP64.dll" }, @{t = "i686"; name = "SakiyomiTIP32.dll" })) {
    $cc = "$($arch.t)-w64-mingw32-clang++"
    $res = "$Out\tip_$($arch.t).res.o"
    & "$($arch.t)-w64-mingw32-windres" "$PSScriptRoot\tip.rc" -O coff -o $res
    if ($LASTEXITCODE -ne 0) { throw "windres ($($arch.t)) に失敗しました" }
    # 登録済みの DLL はアプリに読み込まれていて上書きできないが、名前は変えられるのでよけておく
    $target = "$Out\$($arch.name)"
    if (Test-Path $target) {
        Get-ChildItem "$target.old-*" -ErrorAction SilentlyContinue | Remove-Item -ErrorAction SilentlyContinue
        Rename-Item $target "$($arch.name).old-$(Get-Date -Format yyyyMMddHHmmss)"
    }
    $extra = @()
    if ($arch.t -eq "i686") { $extra += "-Wl,--kill-at" }  # 32 ビットの書き出し名から @n を外す
    & $cc @common -shared -o "$Out\$($arch.name)" "$PSScriptRoot\tip.cpp" "$PSScriptRoot\tip.def" $res @extra @libs
    if ($LASTEXITCODE -ne 0) { throw "$($arch.name) のビルドに失敗しました" }
}
& x86_64-w64-mingw32-clang++ @common -o "$Out\tipctl.exe" "$PSScriptRoot\tipctl.cpp" @libs
if ($LASTEXITCODE -ne 0) { throw "tipctl.exe のビルドに失敗しました" }
Get-ChildItem "$Out\*" -Include *.dll, *.exe | Select-Object Name, Length
