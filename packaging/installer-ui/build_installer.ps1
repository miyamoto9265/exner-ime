# インストーラーの画面（ExnerSetup.cs）をビルドし、Inno Setup のインストーラーを中に埋め込んで 1 つの exe にする。
# Windows に最初から入っている .NET Framework 4.8 の csc を使う（追加で入れるものはない）。build.ps1 から呼ぶ。
param(
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$Core,       # Inno Setup で作ったインストーラー
    [Parameter(Mandatory = $true)][int]$FileCount,     # 進み具合の分母: Inno が置くファイルの数
    [Parameter(Mandatory = $true)][string]$Out
)
$ErrorActionPreference = "Stop"
$root = Resolve-Path "$PSScriptRoot\..\.."
$fw = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319"
$csc = "$fw\csc.exe"
if (-not (Test-Path $csc)) { throw ".NET Framework 4 の csc が見つかりません: $csc" }

$work = Join-Path $root "build\installer-ui"
New-Item -ItemType Directory -Force $work | Out-Null
# 版と、進み具合の分母
[IO.File]::WriteAllText("$work\Info.txt", "$Version`n$FileCount`n", (New-Object Text.UTF8Encoding $false))
$v4 = ($Version -replace '[^0-9.]', '') + ".0"
@"
using System.Reflection;
[assembly: AssemblyTitle("Exner IME セットアップ")]
[assembly: AssemblyProduct("Exner IME")]
[assembly: AssemblyCompany("xoughn")]
[assembly: AssemblyCopyright("(c) 2026 xoughn")]
[assembly: AssemblyVersion("$v4")]
[assembly: AssemblyFileVersion("$v4")]
[assembly: AssemblyInformationalVersion("$Version")]
"@ | Set-Content -Encoding UTF8 "$work\AssemblyInfo.cs"

$cscArgs = @(
    "/nologo", "/target:winexe", "/optimize+", "/platform:anycpu", "/codepage:65001",
    "/out:$Out",
    "/win32icon:$root\assets\app.ico",
    "/win32manifest:$PSScriptRoot\app.manifest",
    "/lib:$fw\WPF",
    "/r:PresentationFramework.dll", "/r:PresentationCore.dll", "/r:WindowsBase.dll", "/r:System.Xaml.dll",
    "/resource:$Core,Core.exe",
    "/resource:$root\assets\installer\logo.png,Logo.png",
    "/resource:$root\assets\installer\tile.png,Tile.png",
    "/resource:$root\LICENSE,License.txt",
    "/resource:$work\Info.txt,Info.txt",
    "$PSScriptRoot\ExnerSetup.cs", "$work\AssemblyInfo.cs"
)
& $csc @cscArgs
if ($LASTEXITCODE -ne 0) { throw "インストーラーの画面のビルドに失敗しました" }
