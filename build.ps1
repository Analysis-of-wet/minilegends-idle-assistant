<#
.SYNOPSIS
    构建 Mini Legends Idle 挂机助手的发布包。

.DESCRIPTION
    用 PyInstaller 打出单文件 exe（助手为无控制台 GUI 子系统，内置 pywebview 隐藏导入），
    然后把「运行所需」的文件（含 assets/panel_icons 真实物品贴图）收集到 dist/<版本>/，
    压成 zip 并生成 SHA-256 校验文件。运行时的 exe 不需要 Python 或任何依赖。

    依赖（仅构建用）：
        pip install pyinstaller pywebview pycryptodome

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File build.ps1
    powershell -ExecutionPolicy Bypass -File build.ps1 -Version 0.4.39
#>
[CmdletBinding()]
param(
    [string]$Version = "0.4.39",
    [switch]$SkipClean
)

$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $Root
try {
    $OutDir = Join-Path $Root "dist\MLIAssistant-$Version"
    $BuildDir = Join-Path $Root "build\_work"
    $ZipName = "MLIAssistant-$Version.zip"
    $ZipPath = Join-Path $Root "dist\$ZipName"

    Write-Host "==> 构建 $Version" -ForegroundColor Cyan
    Write-Host "    工作目录 $Root"

    if (-not $SkipClean) {
        foreach ($p in @($BuildDir, $OutDir)) {
            if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Recurse -Force }
        }
    }
    New-Item -ItemType Directory -Force -Path $OutDir, $BuildDir, (Join-Path $Root 'dist\_exe') | Out-Null
    $BundledVersionFile = Join-Path $BuildDir 'VERSION.txt'
    Set-Content -LiteralPath $BundledVersionFile -Value "MLIAssistant $Version" -Encoding UTF8

    # ---- 1. 两个单文件 exe ------------------------------------------------
    $pyiCommon = @(
        '--noconfirm', '--clean', '--onefile',
        '--distpath', (Join-Path $Root 'dist\_exe'),
        '--workpath', $BuildDir,
        '--specpath', $BuildDir
    )

    Write-Host "==> MLIAssistant.exe（无控制台 + pywebview 原生窗口）"
    $assistantArgs = $pyiCommon + @(
        '--noconsole',
        '--name', 'MLIAssistant',
        '--hidden-import', 'webview.platforms.winforms',
        '--hidden-import', 'webview.platforms.edgechromium',
        '--hidden-import', 'webview.platforms.win32',
        '--hidden-import', 'clr',
        '--add-data', ((Join-Path $Root 'assets\panel_icons') + ';assets\panel_icons'),
        '--add-data', ((Join-Path $Root 'gdscript\live_sync_bridge.gd') + ';.'),
        '--add-data', ($BundledVersionFile + ';.'),
        (Join-Path $Root 'mli_assistant.py')
    )
    python -m PyInstaller @assistantArgs
    if ($LASTEXITCODE -ne 0) { throw "MLIAssistant 构建失败" }

    Write-Host "==> MLIPackTool.exe"
    $packArgs = $pyiCommon + @(
        '--console',
        '--name', 'MLIPackTool',
        '--add-data', ((Join-Path $Root 'gdscript\live_sync_bridge.gd') + ';.'),
        (Join-Path $Root 'mli_pck_patch.py')
    )
    python -m PyInstaller @packArgs
    if ($LASTEXITCODE -ne 0) { throw "MLIPackTool 构建失败" }

    # ---- 2. 收集运行所需文件（缺一个都不出包）----------------------------
    Copy-Item (Join-Path $Root 'dist\_exe\MLIAssistant.exe') $OutDir -Force
    Copy-Item (Join-Path $Root 'dist\_exe\MLIPackTool.exe') $OutDir -Force
    Copy-Item (Join-Path $Root 'gdscript\live_sync_bridge.gd') $OutDir -Force
    Copy-Item (Join-Path $Root 'README.md') $OutDir -Force
    Copy-Item (Join-Path $Root 'LICENSE') $OutDir -Force
    Copy-Item (Join-Path $Root 'CHANGELOG.md') $OutDir -Force
    New-Item -ItemType Directory -Force -Path (Join-Path $OutDir 'docs') | Out-Null
    Copy-Item (Join-Path $Root 'docs\*.md') (Join-Path $OutDir 'docs') -Force
    # 面板真实物品贴图：装备图集 / 材料缩略图 / tiles.json
    Copy-Item (Join-Path $Root 'assets') $OutDir -Recurse -Force
    Set-Content -LiteralPath (Join-Path $OutDir 'VERSION.txt') -Value "MLIAssistant $Version" -Encoding UTF8

    $required = @(
        'MLIAssistant.exe', 'MLIPackTool.exe', 'live_sync_bridge.gd', 'VERSION.txt',
        'README.md', 'LICENSE', 'CHANGELOG.md',
        'docs\FEATURES.md', 'docs\ARCHITECTURE.md', 'docs\TROUBLESHOOTING.md',
        'assets\panel_icons\tiles.json', 'assets\panel_icons\material_tiles.json',
        'assets\panel_icons\page_0.webp', 'assets\panel_icons\page_4.webp',
        'assets\panel_icons\material_sheet.webp', 'assets\panel_icons\material_rarity.webp'
    )
    foreach ($rel in $required) {
        $p = Join-Path $OutDir $rel
        if (-not (Test-Path -LiteralPath $p)) {
            throw "发布包不完整，缺少：$rel"
        }
        if ((Get-Item -LiteralPath $p).Length -le 0) {
            throw "发布包文件为空：$rel"
        }
    }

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

    # ---- 4. 压缩包 + SHA-256 校验文件 ------------------------------------
    if (Test-Path -LiteralPath $ZipPath) { Remove-Item -LiteralPath $ZipPath -Force }
    Compress-Archive -Path (Join-Path $OutDir '*') -DestinationPath $ZipPath -CompressionLevel Optimal
    $hash = (Get-FileHash -LiteralPath $ZipPath -Algorithm SHA256).Hash.ToLowerInvariant()
    $sumLine = "$hash  $ZipName"
    Set-Content -LiteralPath "$ZipPath.sha256" -Value $sumLine -Encoding ASCII
    Set-Content -LiteralPath (Join-Path $Root 'dist\SHA256SUMS.txt') -Value $sumLine -Encoding ASCII

    Write-Host ""
    Write-Host "==> 完成：$ZipPath" -ForegroundColor Green
    Write-Host "    SHA-256: $hash"
    Write-Host "    校验文件：$ZipPath.sha256 / dist\SHA256SUMS.txt"
    Get-ChildItem $OutDir | Select-Object Name, Length | Format-Table -AutoSize
    Write-Host "==> 包内文件数：$((Get-ChildItem $OutDir -Recurse -File).Count)"
}
finally {
    Pop-Location
}
