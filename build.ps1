<#
.SYNOPSIS
    构建 Mini Legends Idle 挂机助手的发布包。

.DESCRIPTION
    用 PyInstaller 打出两个单文件 exe，然后把「运行所需」的文件收集到
    dist/<版本>/ 并压成 zip。运行时的 exe 不需要 Python 或任何依赖。

    依赖（仅构建用）：
        pip install pyinstaller pywebview

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File build.ps1
    powershell -ExecutionPolicy Bypass -File build.ps1 -Version 0.4.1
#>
[CmdletBinding()]
param(
    [string]$Version = "0.4.0",
    [switch]$SkipClean
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $Root
try {
    $OutDir = Join-Path $Root "dist\MLIAssistant-$Version"
    $BuildDir = Join-Path $Root "build\_work"

    Write-Host "==> 构建 $Version" -ForegroundColor Cyan
    Write-Host "    工作目录 $Root"

    if (-not $SkipClean) {
        foreach ($p in @($BuildDir, $OutDir)) {
            if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Recurse -Force }
        }
    }
    New-Item -ItemType Directory -Force -Path $OutDir, $BuildDir | Out-Null

    # ---- 1. 两个单文件 exe ------------------------------------------------
    $common = @(
        '--noconfirm', '--clean', '--onefile', '--console',
        '--distpath', (Join-Path $Root 'dist\_exe'),
        '--workpath', $BuildDir,
        '--specpath', $BuildDir
    )

    Write-Host "==> MLIAssistant.exe"
    python -m PyInstaller @common --name MLIAssistant mli_assistant.py
    if ($LASTEXITCODE -ne 0) { throw "MLIAssistant 构建失败" }

    Write-Host "==> MLIPackTool.exe"
    python -m PyInstaller @common --name MLIPackTool `
        --add-data "gdscript\live_sync_bridge.gd;." mli_pck_patch.py
    if ($LASTEXITCODE -ne 0) { throw "MLIPackTool 构建失败" }

    # ---- 2. 收集运行所需文件 ---------------------------------------------
    Copy-Item (Join-Path $Root 'dist\_exe\MLIAssistant.exe') $OutDir -Force
    Copy-Item (Join-Path $Root 'dist\_exe\MLIPackTool.exe') $OutDir -Force
    Copy-Item (Join-Path $Root 'gdscript\live_sync_bridge.gd') $OutDir -Force
    Copy-Item (Join-Path $Root 'README.md') $OutDir -Force
    Copy-Item (Join-Path $Root 'LICENSE') $OutDir -Force
    Copy-Item (Join-Path $Root 'CHANGELOG.md') $OutDir -Force
    New-Item -ItemType Directory -Force -Path (Join-Path $OutDir 'docs') | Out-Null
    Copy-Item (Join-Path $Root 'docs\*.md') (Join-Path $OutDir 'docs') -Force

    # ---- 3. 隐私检查（不通过就不出包）------------------------------------
    Write-Host "==> 隐私检查"
    $check = @('privacy_check.py')
    foreach ($name in @('MLIAssistant.exe', 'MLIPackTool.exe')) {
        $check += @('--exe', (Join-Path $OutDir $name))
    }
    python @check
    if ($LASTEXITCODE -ne 0) {
        throw "隐私检查未通过，已中止打包（见上面列出的条目）"
    }

    # ---- 4. 压缩包 -------------------------------------------------------
    $zip = Join-Path $Root "dist\MLIAssistant-$Version.zip"
    if (Test-Path -LiteralPath $zip) { Remove-Item -LiteralPath $zip -Force }
    Compress-Archive -Path (Join-Path $OutDir '*') -DestinationPath $zip
    Write-Host "==> 完成：$zip" -ForegroundColor Green

    Get-ChildItem $OutDir | Select-Object Name, Length | Format-Table -AutoSize
}
finally {
    Pop-Location
}
